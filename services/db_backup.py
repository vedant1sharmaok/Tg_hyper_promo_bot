"""
services/db_backup.py — scheduled full-database backup to a Telegram channel.

Output (usable / restorable):
  • every collection of EVERY configured MongoDB (primary + MONGODB_URI_2..5), not a hand-picked list
  • one file per collection in MongoDB Extended JSON, one document per line (NDJSON)
        -> restore with:  mongoimport --uri "<uri>" --db <db> --collection <name> --file <name>.json
    ObjectId / datetime / int64 keep their exact types (a plain json.dumps turned them into strings)
  • documents are streamed to disk, so a big database never has to fit in RAM
  • files are zipped and split into parts <= ~45 MB (Telegram bots can upload 50 MB max)
  • MANIFEST.json (counts per collection) + RESTORE.txt are included in part 1

Scheduling: services.db_backup.backup_loop() checks every few minutes whether a backup is due.
The time of the last successful backup is stored in the database, so a restart or redeploy
neither skips a backup nor sends a second one.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import zipfile
from datetime import datetime, timedelta

from bson import json_util

logger = logging.getLogger("services.db_backup")

PART_RAW_BYTES   = 15 * 1024 * 1024     # split a collection file after ~15 MB of JSON
ZIP_ROLL_BYTES   = 30 * 1024 * 1024     # start a new zip once the current one passes ~30 MB
CHECK_EVERY      = 600                  # seconds between "is a backup due?" checks
RETRY_AFTER_FAIL = 3600                 # don't hammer the channel after a failure
DEFAULT_INTERVAL_H = 24

_lock = asyncio.Lock()

RESTORE_TXT = """RESTORE
=======
Each *.json file is one collection in MongoDB Extended JSON, one document per line.
Folder name = database (db1 = primary). Files named X.part2.json etc. belong to collection X
(import every part).

  mongoimport --uri "mongodb+srv://..." --db tgPromoDB --collection users --file db1/users.json

Collections whose name ends with .partN: import them all into the SAME collection.
If 'account session strings' were excluded in the admin panel, accounts.json has
session_string = "<redacted>" and those accounts must log in again.
"""


# ── settings helpers ──────────────────────────────────────────────────────────

async def get_config() -> dict:
    from database import get_setting
    return {
        "channel":          await get_setting("db_backup_channel", ""),
        "enabled":          bool(await get_setting("db_backup_enabled", True)),
        "interval_hours":   int(await get_setting("db_backup_interval_hours", DEFAULT_INTERVAL_H) or DEFAULT_INTERVAL_H),
        "include_sessions": bool(await get_setting("db_backup_include_sessions", True)),
        "last_ok_at":       await get_setting("db_backup_last_ok_at", None),
        "last_try_at":      await get_setting("db_backup_last_try_at", None),
        "last_status":      await get_setting("db_backup_last_status", ""),
        "last_size":        await get_setting("db_backup_last_size", 0),
    }


def _chat_id(channel):
    s = str(channel).strip()
    if s.lstrip("-").isdigit():
        return int(s)
    return s if s.startswith("@") else "@" + s.lstrip("@")


def is_due(cfg: dict, now: datetime | None = None) -> bool:
    now = now or datetime.utcnow()
    if not cfg["enabled"] or not cfg["channel"]:
        return False
    ok, tried = cfg["last_ok_at"], cfg["last_try_at"]
    if isinstance(tried, datetime) and (not isinstance(ok, datetime) or tried > ok) \
            and now - tried < timedelta(seconds=RETRY_AFTER_FAIL):
        return False                                   # last attempt failed recently
    if not isinstance(ok, datetime):
        return True
    return now - ok >= timedelta(hours=cfg["interval_hours"]) - timedelta(minutes=5)


# ── dump ──────────────────────────────────────────────────────────────────────

async def _dump_db(db, label: str, out_dir: str, include_sessions: bool) -> dict:
    """Write every collection of ``db`` under out_dir/label/. Returns {collection: doc_count}."""
    folder = os.path.join(out_dir, label)
    os.makedirs(folder, exist_ok=True)
    counts: dict[str, int] = {}
    for name in sorted(await db.list_collection_names()):
        if name.startswith("system."):
            continue
        n, part, written, fh = 0, 1, 0, None

        def path_for(p): return os.path.join(folder, f"{name}.json" if p == 1 else f"{name}.part{p}.json")
        fh = open(path_for(part), "w", encoding="utf-8")
        try:
            async for doc in db[name].find({}):
                if name == "accounts" and not include_sessions and "session_string" in doc:
                    doc["session_string"] = "<redacted>"
                line = json_util.dumps(doc, json_options=json_util.CANONICAL_JSON_OPTIONS,
                                       ensure_ascii=False) + "\n"
                if written + len(line) > PART_RAW_BYTES and written > 0:
                    fh.close(); part += 1; written = 0
                    fh = open(path_for(part), "w", encoding="utf-8")
                fh.write(line); written += len(line); n += 1
                if n % 500 == 0:
                    await asyncio.sleep(0)             # stay responsive while dumping
        finally:
            fh.close()
        counts[name] = n
    return counts


def _zip_parts(src_dir: str, out_dir: str, stamp: str, manifest: dict) -> list[str]:
    """Pack src_dir into one or more zips, each below ~45 MB. Returns the zip paths."""
    files = []
    for root, _, names in os.walk(src_dir):
        for fn in sorted(names):
            full = os.path.join(root, fn)
            files.append((full, os.path.relpath(full, src_dir)))
    files.sort(key=lambda x: x[1])

    archives: list[str] = []
    zf, cur = None, None

    def new_zip():
        nonlocal zf, cur
        if zf: zf.close()
        cur = os.path.join(out_dir, f"db_backup_{stamp}_part{len(archives) + 1}.zip")
        archives.append(cur)
        zf = zipfile.ZipFile(cur, "w", zipfile.ZIP_DEFLATED, compresslevel=6)

    new_zip()
    zf.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
    zf.writestr("RESTORE.txt", RESTORE_TXT)
    for full, rel in files:
        if os.path.getsize(cur) >= ZIP_ROLL_BYTES:
            new_zip()
        zf.write(full, rel)
        zf.fp.flush()
    zf.close()

    # make names say "partXofN"
    total, final = len(archives), []
    for i, p in enumerate(archives, 1):
        np_ = p.replace(f"_part{i}.zip", f"_part{i}of{total}.zip")
        os.rename(p, np_); final.append(np_)
    return final


# ── public API ────────────────────────────────────────────────────────────────

async def run_backup(bot, reason: str = "scheduled") -> tuple[bool, str]:
    """Create + upload a backup now. Returns (ok, human readable result)."""
    from aiogram.types import FSInputFile
    from database import get_all_dbs, set_setting

    if _lock.locked():
        return False, "A backup is already running."
    async with _lock:
        cfg = await get_config()
        if not cfg["channel"]:
            return False, "No backup channel configured."
        chat = _chat_id(cfg["channel"])
        started = datetime.utcnow()
        await set_setting("db_backup_last_try_at", started)
        stamp = started.strftime("%Y-%m-%d_%H-%M")
        try:
            with tempfile.TemporaryDirectory(prefix="dbbackup_") as tmp:
                dump_dir, zip_dir = os.path.join(tmp, "dump"), os.path.join(tmp, "zips")
                os.makedirs(dump_dir); os.makedirs(zip_dir)
                manifest = {"created_utc": started.isoformat(), "reason": reason,
                            "sessions_included": cfg["include_sessions"], "databases": {}}
                for i, d in enumerate(get_all_dbs(), 1):
                    label = f"db{i}"
                    manifest["databases"][label] = {
                        "name": d.name, "collections": await _dump_db(d, label, dump_dir, cfg["include_sessions"])}
                zips = await asyncio.to_thread(_zip_parts, dump_dir, zip_dir, stamp, manifest)

                total_docs = sum(sum(v["collections"].values()) for v in manifest["databases"].values())
                total_cols = sum(len(v["collections"]) for v in manifest["databases"].values())
                size = sum(os.path.getsize(z) for z in zips)
                for i, z in enumerate(zips, 1):
                    cap = (f"🗃️ <b>Database backup</b> ({reason})\n<code>{stamp} UTC</code>\n"
                           f"📦 Part {i}/{len(zips)} · {total_cols} collections · {total_docs} documents"
                           + ("" if cfg["include_sessions"] else "\n🔒 session strings redacted"))
                    for attempt in (1, 2, 3):
                        try:
                            await bot.send_document(chat, FSInputFile(z), caption=cap)
                            break
                        except Exception as e:
                            wait = getattr(e, "retry_after", None)
                            if wait and attempt < 3:
                                await asyncio.sleep(int(wait) + 1); continue
                            raise
                    await asyncio.sleep(1.5)

            msg = f"{len(zips)} file(s), {size / 1048576:.1f} MB, {total_docs} documents in {total_cols} collections"
            await set_setting("db_backup_last_ok_at", datetime.utcnow())
            await set_setting("db_backup_last_status", "✅ " + msg)
            await set_setting("db_backup_last_size", size)
            logger.info(f"DB backup ({reason}) done: {msg}")
            return True, msg
        except Exception as e:
            err = f"{e.__class__.__name__}: {str(e)[:200]}"
            await set_setting("db_backup_last_status", "❌ " + err)
            logger.error(f"DB backup failed: {e}", exc_info=True)
            await _alert_admins(bot, err, reason)
            return False, err


async def _alert_admins(bot, err: str, reason: str):
    if reason != "scheduled":
        return                                   # a manual run already shows the error to the admin
    try:
        from config import ADMINS
        for a in ADMINS:
            try:
                await bot.send_message(
                    a, "⚠️ <b>Scheduled DB backup failed</b>\n"
                       f"<code>{err}</code>\n\nCheck that the bot is an admin of the backup channel. "
                       "It will retry in about an hour.")
            except Exception:
                pass
    except Exception:
        pass


async def backup_loop(bot):
    logger.info("DB backup loop started")
    await asyncio.sleep(60)
    while True:
        try:
            if is_due(await get_config()):
                await run_backup(bot, "scheduled")
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.error(f"backup loop error: {e}", exc_info=True)
        await asyncio.sleep(CHECK_EVERY)
