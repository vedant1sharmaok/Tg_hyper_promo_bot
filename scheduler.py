import asyncio
import os
import glob
import logging
from datetime import datetime, timedelta
from database import logs_col, users_col, get_setting
from aiogram import Bot
from collections import defaultdict
import pytz

IST = pytz.timezone("Asia/Kolkata")
logger = logging.getLogger("scheduler")


async def daily_report(bot: Bot):
    """
    Item 3: Send separate report per campaign per user (not all-in-one).
    """
    logger.info("Running daily campaign reports...")

    start_time = datetime.now(tz=IST) - timedelta(days=1)
    logs = await logs_col.find({"timestamp": {"$gte": start_time}}).to_list(500)

    # {uid: {campaign_name: {success, failed}}}
    report_data = defaultdict(lambda: defaultdict(lambda: {"success": 0, "failed": 0}))

    for log in logs:
        uid   = log.get("account_owner")
        cname = log.get("campaign_name") or log.get("campaign", "Unnamed")
        if not uid:
            continue
        status = log.get("status")
        if status == "success":
            report_data[uid][cname]["success"] += 1
        else:
            report_data[uid][cname]["failed"] += 1

    for user_id, campaigns in report_data.items():
        # Item 3: one message per campaign — not one bulk message
        for cname, stats in campaigns.items():
            text = (
                f"📊 <b>Campaign Report: {cname}</b>\n\n"
                f"✅ Sent:   {stats['success']}\n"
                f"❌ Failed: {stats['failed']}"
            )
            try:
                await bot.send_message(user_id, text)
            except Exception as e:
                logger.warning(f"Could not send report to {user_id}: {e}")
            # Small gap so Telegram doesn't merge the messages
            await asyncio.sleep(0.5)


async def daily_spam_check(bot: Bot):
    """Item 4: Daily @SpamBot check for all accounts."""
    try:
        from services.spam_check import run_daily_spam_check
        await run_daily_spam_check(bot)
    except Exception as e:
        logger.error(f"daily_spam_check error: {e}")


async def delete_old_local_logs(log_dir: str = ".", max_age_days: int = 7):
    """
    Item 8: Delete locally-saved log files older than max_age_days.
    Runs daily. Only touches *.log files in log_dir.
    """
    cutoff = datetime.utcnow() - timedelta(days=max_age_days)
    deleted = 0
    for pattern in ("*.log", "logs/*.log"):
        for path in glob.glob(os.path.join(log_dir, pattern)):
            try:
                mtime = datetime.utcfromtimestamp(os.path.getmtime(path))
                if mtime < cutoff:
                    os.remove(path)
                    deleted += 1
                    logger.info(f"Deleted old log file: {path}")
            except Exception as e:
                logger.warning(f"Could not delete {path}: {e}")
    logger.info(f"Log cleanup: {deleted} files removed (>{max_age_days} days old)")


async def daily_db_backup(bot: Bot):
    """
    Item 14: Upload DB backup to admin-configured channel every 24 hours.
    Exports all collections as JSON and sends as a document.
    """
    try:
        channel = await get_setting("db_backup_channel", "")
        if not channel:
            logger.info("DB backup: no channel configured, skipping.")
            return

        from database import (
            users_col, campaigns_col, accounts_col,
            settings_col, payments_col, referrals_col,
        )
        import json, io, tempfile

        backup: dict = {}
        for col, name in [
            (users_col,     "users"),
            (campaigns_col, "campaigns"),
            (accounts_col,  "accounts"),
            (settings_col,  "bot_settings"),
            (payments_col,  "payments"),
            (referrals_col, "referrals"),
        ]:
            docs = await col.find({}).to_list(50000)
            # Convert ObjectId / datetime to string for JSON serialization
            def _serial(obj):
                if hasattr(obj, "isoformat"):
                    return obj.isoformat()
                return str(obj)
            backup[name] = json.loads(json.dumps(docs, default=_serial))

        timestamp = datetime.utcnow().strftime("%Y-%m-%d_%H-%M")
        filename  = f"db_backup_{timestamp}.json"
        data      = json.dumps(backup, indent=2, ensure_ascii=False).encode("utf-8")
        buf       = io.BytesIO(data)
        buf.name  = filename

        from aiogram.types import BufferedInputFile
        doc = BufferedInputFile(data, filename=filename)
        await bot.send_document(
            channel,
            doc,
            caption=f"🗃️ <b>Database Backup</b>\n<code>{timestamp} UTC</code>",
        )
        logger.info(f"DB backup sent to {channel}")
    except Exception as e:
        logger.error(f"daily_db_backup error: {e}")


async def run_all_daily_tasks(bot: Bot):
    """Master daily runner — call this once from main.py scheduler loop."""
    await daily_report(bot)
    await daily_spam_check(bot)
    # DB backup and local log cleanup now run on their own schedules:
    #   services/db_backup.backup_loop and services/log_maintenance.cleanup_loop (see main.py)
