import logging
import os
import io
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.types import BufferedInputFile
from database import accounts_col

router = Router()
logger = logging.getLogger("handlers.session_backup")


async def backup_sessions_cmd(msg: types.Message, uid_override: int = None):
    user_id  = uid_override or msg.from_user.id
    logger.info(f"User {user_id} requested session backup")
    accounts = await accounts_col.find({"owner_id": user_id}).to_list(20)

    if not accounts:
        return await msg.answer("🔐 You have no linked sessions.")

    sent = 0
    for i, acc in enumerate(accounts, 1):
        session_str = acc.get("session_string", "")
        if not session_str:
            await msg.answer(f"⚠️ Session {i} has no session string.")
            continue
        try:
            # Send the session string as a .session text file
            # This is safe — user can import it back via add_account_session
            content = session_str.encode("utf-8")
            phone   = acc.get("phone", "unknown").replace("+", "").replace(" ", "")
            fname   = f"session_{phone}.txt"
            await msg.answer_document(
                BufferedInputFile(content, filename=fname),
                caption=(
                    f"📦 Session {i} — <code>{acc.get('phone','?')}</code>\n"
                    f"@{acc.get('username','?')}\n\n"
                    "<i>Import via: Add Account > Add via Session</i>"
                )
            )
            sent += 1
        except Exception as e:
            logger.error(f"Session backup {i} for {user_id} failed: {e}")
            await msg.answer(f"⚠️ Session {i} backup failed: {e}")

    if sent == 0:
        await msg.answer("❌ All session backups failed.")
    else:
        await msg.answer(f"✅ Sent {sent}/{len(accounts)} session backups.")


@router.message(Command("backup_sessions"))
async def backup_sessions(msg: types.Message):
    await backup_sessions_cmd(msg)
