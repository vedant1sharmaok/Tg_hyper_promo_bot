import logging
import os
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.types import FSInputFile
from database import accounts_col
from utils.sessions import string_to_session_file

router = Router()
logger = logging.getLogger("handlers.session_backup")

@router.message(Command("backup_sessions"))
async def backup_sessions(msg: types.Message):
    user_id  = msg.from_user.id
    logger.info(f"User {user_id} requested session backup")
    accounts = await accounts_col.find({"owner_id": user_id}).to_list(5)

    if not accounts:
        return await msg.answer("🔐 You have no linked sessions.")

    os.makedirs("sessions", exist_ok=True)
    sent = 0
    for i, acc in enumerate(accounts, 1):
        filename = f"sessions/{user_id}_{i}.session"
        try:
            # FIX: string_to_session_file is async — must be awaited
            await string_to_session_file(acc["session_string"], filename)
            await msg.answer_document(
                FSInputFile(filename),
                caption=f"📦 Session {i} — {acc.get('phone', 'unknown')}"
            )
            sent += 1
            logger.info(f"Sent session backup {i} to user {user_id}")
        except Exception as e:
            logger.error(f"Failed to backup session {i} for user {user_id}: {e}")
            await msg.answer(f"⚠️ Session {i} backup failed: {e}")

    if sent == 0:
        await msg.answer("❌ All session backups failed. Check logs.")
    else:
        await msg.answer(f"✅ Sent {sent}/{len(accounts)} session backups.")
