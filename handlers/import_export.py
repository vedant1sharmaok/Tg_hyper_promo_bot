"""
handlers/import_export.py — export / import a user's campaigns as JSON.

Fixes over the old version:
  • user.py imports export_campaigns_cmd / import_campaigns_cmd — they didn't exist
    (the 📤/📥 buttons raised ImportError).
  • buttons passed the *bot's* message, so the export used the bot's id, not the user's.
  • the upload handler matched EVERY document in every state; it is now only active
    after the user asked to import.
  • imports ignored campaign limits / duplicate names and accepted arbitrary fields.
    Imported campaigns are whitelisted, limit-checked, uniquely named and come in STOPPED
    so nothing starts sending until the user restarts it.
"""
import io
import json
import logging
import re

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import BufferedInputFile

from database import campaigns_col
from services.campaigns import campaign_name_exists, count_user_campaigns

router = Router()
logger = logging.getLogger("handlers.import_export")

MAX_IMPORT_BYTES = 1_000_000
MAX_IMPORT_CAMPAIGNS = 50

# fields that are safe to carry over (owner, status, ids, timestamps are set by us)
_KEEP = (
    "campaign_type", "messages", "forward_text", "forward_private", "name", "text", "media_path",
    "target_groups", "accounts_used", "interval_between_groups", "interval_between_messages",
    "repeat_interval", "forward_from", "forwarded_from", "forwarded_msg_id", "media_type",
    "buttons", "auto_reply_message", "auto_reply_enabled", "per_account_groups",
)


class ImportStates(StatesGroup):
    waiting_file = State()


async def export_campaigns_cmd(msg: types.Message, uid_override: int | None = None):
    uid = uid_override or msg.from_user.id
    campaigns = await campaigns_col.find({"owner_id": uid}).to_list(200)
    if not campaigns:
        return await msg.answer("📭 You have no campaigns to export.")
    data = [{k: v for k, v in c.items() if k in _KEEP} for c in campaigns]
    raw = json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8")
    await msg.answer_document(BufferedInputFile(raw, filename=f"campaigns_{uid}.json"),
                              caption=f"✅ {len(data)} campaign(s) exported.")


async def import_campaigns_cmd(msg: types.Message, state: FSMContext, uid_override: int | None = None):
    await state.update_data(_uid=uid_override or msg.from_user.id)
    await state.set_state(ImportStates.waiting_file)
    await msg.answer("📥 Send your exported <b>.json</b> file (max 1 MB). /cancel to stop.\n"
                     "<i>Imported campaigns are added as <b>stopped</b> — restart them from My Campaigns.</i>")


@router.message(Command("export_campaigns"))
async def cmd_export(msg: types.Message):
    await export_campaigns_cmd(msg)


@router.message(Command("import_campaigns"))
async def cmd_import(msg: types.Message, state: FSMContext):
    await import_campaigns_cmd(msg, state)


@router.message(Command("cancel"), ImportStates.waiting_file)
async def cancel_import(msg: types.Message, state: FSMContext):
    await state.clear()
    await msg.answer("❌ Import cancelled.")


@router.message(F.document, ImportStates.waiting_file)
async def handle_import_file(msg: types.Message, state: FSMContext):
    from handlers.campaign import _get_campaign_limit
    data = await state.get_data()
    uid = data.get("_uid") or msg.from_user.id
    doc = msg.document
    if not (doc.file_name or "").lower().endswith(".json"):
        return await msg.answer("❌ Please upload a .json file (or /cancel).")
    if (doc.file_size or 0) > MAX_IMPORT_BYTES:
        return await msg.answer("❌ File too large (max 1 MB).")

    buf = io.BytesIO()
    await msg.bot.download(doc, destination=buf)
    try:
        items = json.loads(buf.getvalue().decode("utf-8"))
        if not isinstance(items, list):
            raise ValueError("top level must be a list of campaigns")
    except Exception as e:
        return await msg.answer(f"⚠️ Not a valid export file: {str(e)[:150]}")

    from datetime import datetime
    limit = await _get_campaign_limit(uid)
    have = await count_user_campaigns(uid)
    added, skipped = 0, []
    for raw in items[:MAX_IMPORT_CAMPAIGNS]:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()[:60]
        if not name or name.startswith("/"):
            skipped.append("(unnamed)"); continue
        if have + added >= limit:
            skipped.append(f"{name} (limit reached)"); continue
        if await campaign_name_exists(uid, name):
            skipped.append(f"{name} (name exists)"); continue
        doc_new = {k: raw[k] for k in _KEEP if k in raw}
        doc_new.update(name=name, owner_id=uid, status="stopped",
                       created_at=datetime.utcnow(), last_run_at=datetime.utcnow())
        if not isinstance(doc_new.get("target_groups"), list):
            doc_new["target_groups"] = []
        await campaigns_col.insert_one(doc_new)
        added += 1

    await state.clear()
    txt = f"✅ Imported <b>{added}</b> campaign(s) (stopped)."
    if skipped:
        txt += "\n⚠️ Skipped: " + ", ".join(re.sub(r"[<>&]", "", s) for s in skipped[:8])
    await msg.answer(txt)
