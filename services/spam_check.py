"""
Item 4: Daily spam-check service.
Uses @SpamBot to check each registered account for spam status.
Sends DM to the account owner if any account is flagged.
Designed to be called by the scheduler once per day.
"""
import asyncio
from utils.tg_connect import make_client
import logging
import datetime
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import User
from config import API_ID, API_HASH

logger = logging.getLogger("services.spam_check")

SPAMBOT_USERNAME = "SpamBot"
# Phrases @SpamBot uses when account is CLEAN (not spammed)
CLEAN_PHRASES = [
    "good news",
    "no limits",
    "not limited",
    "not found to be",
    "free to use",
    "hasn't been reported",
]


async def check_account_spam_status(session_str: str) -> dict:
    """
    Connect using the account's session, message @SpamBot, and parse the reply.
    Returns:
        {
            "spammed": bool,
            "reply": str,        # raw SpamBot reply text
            "phone": str,
            "username": str,
        }
    """
    client = make_client(session_str)
    result = {"spammed": False, "reply": "", "phone": "unknown", "username": "unknown"}
    try:
        await client.connect()
        if not await client.is_user_authorized():
            result["reply"] = "Session not authorized"
            return result

        me = await client.get_me()
        result["phone"]    = me.phone or "unknown"
        result["username"] = me.username or "unknown"

        # Resolve @SpamBot entity
        spambot = await client.get_entity(SPAMBOT_USERNAME)

        # Capture the next reply from SpamBot using a short-lived listener
        reply_text: list[str] = []

        @client.on(events.NewMessage(from_users=spambot))
        async def _capture(ev):
            reply_text.append(ev.raw_text or "")

        # Send /start to SpamBot — it immediately replies with status
        await client.send_message(spambot, "/start")

        # Wait up to 10 seconds for the reply
        for _ in range(20):
            await asyncio.sleep(0.5)
            if reply_text:
                break

        client.remove_event_handler(_capture)

        raw = reply_text[0] if reply_text else ""
        result["reply"] = raw

        # Determine spammed status — clean if any CLEAN_PHRASES found (case-insensitive)
        raw_lower = raw.lower()
        is_clean = any(phrase in raw_lower for phrase in CLEAN_PHRASES)
        result["spammed"] = not is_clean and bool(raw)  # unknown reply → not flagged

        logger.info(
            f"SpamCheck @{result['username']} ({result['phone']}): "
            f"{'CLEAN' if not result['spammed'] else 'SPAMMED'}"
        )
        return result
    except Exception as e:
        logger.error(f"check_account_spam_status error: {e}")
        result["reply"] = f"Error: {e}"
        return result
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def run_daily_spam_check(bot) -> None:
    """
    Called by the scheduler once per day.
    Iterates all accounts, checks each with @SpamBot,
    and DMs the owner if any account is spammed.
    """
    from database import accounts_col, users_col, get_setting

    enabled = await get_setting("spam_check_enabled", True)
    if not enabled:
        logger.info("Daily spam check is disabled via admin panel.")
        return

    logger.info("Running daily spam check on all accounts...")
    accounts = await accounts_col.find({}).to_list(1000)

    # Group accounts by owner_id
    by_owner: dict[int, list] = {}
    for acc in accounts:
        oid = acc.get("owner_id")
        if oid:
            by_owner.setdefault(oid, []).append(acc)

    for owner_id, owner_accounts in by_owner.items():
        spammed_accounts = []
        for acc in owner_accounts:
            session_str = acc.get("session_string", "")
            if not session_str:
                continue
            try:
                status = await check_account_spam_status(session_str)
                if status["spammed"]:
                    spammed_accounts.append(status)
            except Exception as e:
                logger.warning(f"Spam check failed for owner {owner_id}: {e}")
            # Small delay between accounts to avoid flood
            await asyncio.sleep(3)

        if spammed_accounts:
            lines = ["⚠️ <b>Daily Spam Report</b>\n"]
            lines.append(f"🚨 <b>{len(spammed_accounts)}</b> of your account(s) are spam-flagged:\n")
            for s in spammed_accounts:
                phone    = s.get("phone", "unknown")
                username = s.get("username", "unknown")
                reply    = (s.get("reply") or "")[:200]
                lines.append(
                    f"📱 <code>{phone}</code> (@{username})\n"
                    f"SpamBot: <i>{reply}</i>\n"
                )
            lines.append("\nPlease review these accounts and consider refreshing or replacing them.")
            text = "\n".join(lines)
            try:
                await bot.send_message(owner_id, text)
            except Exception as e:
                logger.warning(f"Could not DM spam report to {owner_id}: {e}")

    logger.info("Daily spam check complete.")
