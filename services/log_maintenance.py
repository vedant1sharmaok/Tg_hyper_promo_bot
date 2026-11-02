"""
services/log_maintenance.py — keep the log files on the VPS from growing forever.

Why the old cleanup never worked: it deleted *.log files older than N days by modification
time, but bot.log is written to all the time, so it was never "old" and kept growing.

Now:
  • main.py writes bot.log through a daily-rotating handler (bot.log, bot.log.2026-11-01, ...)
  • clean_local_logs() deletes rotated files that were not touched for ``retention_days``
    (default 30) and, if the total is still above ``max_total_mb``, the oldest ones first
  • an oversized *active* bot.log (e.g. the huge file already on the VPS) is trimmed to its
    most recent part, so it shrinks immediately instead of waiting for the next rotation
  • settings: log_retention_days (30), log_max_total_mb (200)  — editable in the admin panel
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import time

logger = logging.getLogger("services.log_maintenance")

ACTIVE_LOG        = "bot.log"
ACTIVE_MAX_BYTES  = 25 * 1024 * 1024      # trim the live file above this …
ACTIVE_KEEP_BYTES = 5 * 1024 * 1024       # … keeping this much of its tail
CLEAN_EVERY       = 6 * 3600
DEFAULT_RETENTION = 30
DEFAULT_MAX_MB    = 200


def _candidates(log_dir: str) -> list[str]:
    seen, out = set(), []
    for pat in ("*.log", "*.log.*", "logs/*.log", "logs/*.log.*"):
        for p in glob.glob(os.path.join(log_dir, pat)):
            rp = os.path.realpath(p)
            if rp not in seen and os.path.isfile(p):
                seen.add(rp); out.append(p)
    return out


def log_stats(log_dir: str = ".") -> dict:
    files = _candidates(log_dir)
    sizes = [os.path.getsize(p) for p in files]
    return {"files": len(files), "total_bytes": sum(sizes),
            "active_bytes": os.path.getsize(os.path.join(log_dir, ACTIVE_LOG))
            if os.path.exists(os.path.join(log_dir, ACTIVE_LOG)) else 0}


def _trim_active(path: str) -> int:
    """Keep only the tail of an oversized live log. Returns bytes freed."""
    size = os.path.getsize(path)
    if size <= ACTIVE_MAX_BYTES:
        return 0
    with open(path, "rb") as f:
        f.seek(size - ACTIVE_KEEP_BYTES)
        f.readline()                                   # drop the partial first line
        tail = f.read()
    with open(path, "r+b") as f:                       # same inode: the logging handler keeps writing
        f.truncate(0)
        f.write(tail)
    return size - len(tail)


def clean_local_logs(retention_days: int = DEFAULT_RETENTION, max_total_mb: int = DEFAULT_MAX_MB,
                     log_dir: str = ".") -> dict:
    """Synchronous; call through asyncio.to_thread. Returns what was done."""
    now = time.time()
    cutoff = now - max(1, retention_days) * 86400
    active = os.path.realpath(os.path.join(log_dir, ACTIVE_LOG))
    removed, freed, trimmed = 0, 0, 0

    for p in _candidates(log_dir):
        if os.path.realpath(p) == active:
            continue
        try:
            if os.path.getmtime(p) < cutoff:
                sz = os.path.getsize(p); os.remove(p); removed += 1; freed += sz
        except OSError as e:
            logger.warning(f"could not delete {p}: {e}")

    # still too big? drop the oldest rotated files first
    limit = max_total_mb * 1024 * 1024
    rest = [p for p in _candidates(log_dir) if os.path.realpath(p) != active]
    rest.sort(key=os.path.getmtime)
    total = sum(os.path.getsize(p) for p in rest) + (os.path.getsize(active) if os.path.exists(active) else 0)
    while rest and total > limit:
        p = rest.pop(0)
        try:
            sz = os.path.getsize(p); os.remove(p); removed += 1; freed += sz; total -= sz
        except OSError:
            pass

    if os.path.exists(active):
        try:
            trimmed = _trim_active(active)
            freed += trimmed
        except OSError as e:
            logger.warning(f"could not trim {active}: {e}")

    res = {"removed": removed, "freed_bytes": freed, "trimmed_active_bytes": trimmed}
    logger.info(f"log cleanup: {removed} file(s) removed, {freed / 1048576:.1f} MB freed")
    return res


async def clean_now() -> dict:
    from database import get_setting
    days = int(await get_setting("log_retention_days", DEFAULT_RETENTION) or DEFAULT_RETENTION)
    mb   = int(await get_setting("log_max_total_mb", DEFAULT_MAX_MB) or DEFAULT_MAX_MB)
    res = await asyncio.to_thread(clean_local_logs, days, mb)
    res.update(retention_days=days, max_total_mb=mb)
    return res


async def cleanup_loop():
    logger.info("local log cleanup loop started")
    await asyncio.sleep(30)
    while True:
        try:
            await clean_now()
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.error(f"log cleanup loop error: {e}", exc_info=True)
        await asyncio.sleep(CLEAN_EVERY)


def tail_file(path: str, max_bytes: int = 6000) -> str:
    """Last bytes of a file without reading all of it (the old viewer loaded the whole log)."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - max_bytes))
        return f.read().decode("utf-8", errors="replace")
