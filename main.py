import logging
import asyncio
import html
import time
import os
import sys
import filelock
from logging.handlers import TimedRotatingFileHandler
from fastapi import FastAPI
from aiogram import Bot, Dispatcher, Router, F, types, BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, Update
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
from contextlib import asynccontextmanager
from dotenv import load_dotenv
from typing import Callable, Any, Awaitable

load_dotenv()

from config import ADMINS  # noqa: placed after load_dotenv so .env is loaded first

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        # daily rotation; old files are removed by services/log_maintenance (admin: Backup & Logs)
        TimedRotatingFileHandler("bot.log", when="midnight", backupCount=0, encoding="utf-8"),
    ]
)
logger = logging.getLogger("main")

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    logger.critical("BOT_TOKEN is missing in .env — cannot start")
    sys.exit(1)

bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp  = Dispatcher(storage=MemoryStorage())

# Falcron Ads UI layer: premium emoji + coloured/icon buttons for EVERYTHING the bot sends
# (aiogram calls and the raw Bot API calls). Falls back to plain emoji automatically.
from utils.tg_ui_layer import install_aiogram_layer, install_httpx_layer
install_aiogram_layer(bot)
install_httpx_layer()
from utils.tg_ui_layer import make_lang_middleware
dp.update.outer_middleware(make_lang_middleware())     # whose language replies / toasts must use

# ── Item 10: Ban check middleware ─────────────────────────────────────────────

class BanCheckMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Update, dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: dict[str, Any],
    ) -> Any:
        uid = None
        try:
            if hasattr(event, "message") and event.message:
                uid = event.message.from_user.id if event.message.from_user else None
            elif hasattr(event, "callback_query") and event.callback_query:
                uid = event.callback_query.from_user.id
            elif hasattr(event, "from_user") and event.from_user:
                uid = event.from_user.id
        except Exception:
            pass

        if uid:
            from database import users_col
            from config import ADMINS as ADMINS  # noqa: keep for BanCheck
            if uid not in ADMINS:
                try:
                    user = await users_col.find_one({"telegram_id": uid}, {"is_banned": 1})
                    if user and user.get("is_banned"):
                        try:
                            await bot.send_message(uid, "🚫 <b>Access blocked</b> - <i>you have been banned from using this bot.</i>")
                        except Exception:
                            pass
                        return
                except Exception:
                    pass

        return await handler(event, data)

dp.update.outer_middleware(BanCheckMiddleware())

# 5-minute inactivity timeout + spam / duplicate-input protection for campaign wizards
from utils.wizard_guard import WizardGuardMiddleware
dp.message.middleware(WizardGuardMiddleware())
dp.callback_query.middleware(WizardGuardMiddleware())

# ── Register handlers ─────────────────────────────────────────────────────────

logger.info("Loading handlers...")
try:
    from handlers.user           import router as user_router
    from handlers.admin          import router as admin_router
    from handlers.account        import router as account_router
    from handlers.campaign       import router as campaign_router
    from handlers.logs           import router as logs_router
    from handlers.scraper        import router as scraper_router
    from handlers.ai             import router as ai_router
    from handlers.admin_panel    import router as admin_panel_router
    from handlers.import_export  import router as import_export_router
    from handlers.session_backup import router as session_backup_router
    from handlers.referral       import router as referral_router
    from handlers.sos            import router as sos_router
    from handlers.profile        import router as profile_router
    from handlers.reseller       import router as reseller_router
    from handlers.admin_backup   import router as admin_backup_router
    from handlers.autodm         import router as autodm_router
    from handlers.multi_campaign import router as multi_campaign_router
    logger.info("All handlers imported successfully")
except Exception as e:
    logger.critical(f"Failed to import handlers: {e}", exc_info=True)
    sys.exit(1)

dp.include_router(user_router)
dp.include_router(admin_router)
dp.include_router(account_router)
dp.include_router(autodm_router)           # before campaign_router: its /cancel is state-specific
dp.include_router(multi_campaign_router)
dp.include_router(campaign_router)
dp.include_router(logs_router)
dp.include_router(scraper_router)
dp.include_router(ai_router)
dp.include_router(admin_panel_router)
dp.include_router(import_export_router)
dp.include_router(session_backup_router)
dp.include_router(referral_router)
dp.include_router(sos_router)
dp.include_router(profile_router)
dp.include_router(reseller_router)
dp.include_router(admin_backup_router)

# ── Nothing may fail silently ────────────────────────────────────────────────
# 1) a handler that raises used to leave the user with NO reply at all (aiogram only logs it)
# 2) a button from an old menu / a message for a step that already timed out matched no handler
#    and also got no reply. Both now answer, so "no response" can no longer hide a problem.

_HARMLESS_ERRORS = (
    "message is not modified", "query is too old", "query id is invalid", "message to edit not found",
    "message can't be edited", "bot was blocked", "user is deactivated", "chat not found",
)
_HARMLESS_CLASSES = {"TelegramForbiddenError", "TelegramRetryAfter", "TelegramNetworkError", "TelegramServerError"}


async def report_unhandled_error(event):
    exc = getattr(event, "exception", None)
    text = f"{exc.__class__.__name__}: {exc}"
    harmless = exc.__class__.__name__ in _HARMLESS_CLASSES or any(h in str(exc).lower() for h in _HARMLESS_ERRORS)
    if harmless:
        logger.warning(f"Ignored harmless handler error: {text[:200]}")
        return True
    logger.error(f"Unhandled handler error: {text}", exc_info=exc)
    try:
        upd = getattr(event, "update", None)
        cq  = getattr(upd, "callback_query", None)
        msg = getattr(upd, "message", None)
        user = cq.from_user if cq else (msg.from_user if msg else None)
        detail = ""
        if user and user.id in ADMINS:
            detail = f"\n<code>{html.escape(text[:300])}</code>"      # technical detail for admins only
        if cq:
            await cq.answer("⚠️ Something went wrong. Please try again.", show_alert=True)
        elif msg:
            await msg.answer("⚠️ <b>Something went wrong.</b> Please try again, or open /start." + detail)
    except Exception:
        pass
    return True


try:
    dp.errors.register(report_unhandled_error)
except Exception as _e:                                  # never let the reporter itself block startup
    logger.warning(f"error reporter not installed: {_e}")

_fallback_router = Router()


@_fallback_router.callback_query()
async def stale_button(call: types.CallbackQuery):
    try:
        await call.answer("⌛ This button is no longer active. Please open the menu again with /start.", show_alert=True)
    except Exception:
        pass


@_fallback_router.message(F.chat.type == "private")
async def stray_message(msg: types.Message, state: FSMContext):
    # Only admins are told: they are the ones typing links/IDs into multi-step panels, and a lost step
    # (bot restarted, 10-minute timeout) otherwise looks exactly like "no response after input".
    if not msg.from_user or msg.from_user.id not in ADMINS:
        return
    if (msg.text or "").startswith("/"):
        return
    raw = await state.get_state()
    if raw:
        await msg.answer(f"ℹ️ No handler accepted this message in step <code>{html.escape(raw)}</code>. "
                         "Open /panel and start the action again.")
    else:
        await msg.answer("ℹ️ No step is waiting for input right now (it may have timed out, or the bot was "
                         "restarted). Open /panel and start the action again.")


dp.include_router(_fallback_router)        # LAST: only receives what no other router handled


# ── Two copies of the bot on one token = "no response after input" ───────────
# Step state lives in memory. If another copy (old deployment, a laptop, a second host) polls with the same
# token, Telegram splits the updates between the copies: the button press reaches one, the typed link the other,
# and the second copy knows nothing about the step. aiogram only LOGS this ("Conflict: terminated by other
# getUpdates request"), so tell the owner (at most once every 6 hours).

class _ConflictAlert(logging.Handler):
    _last = -1e9

    def emit(self, record):
        try:
            text = record.getMessage()
            if "Conflict" not in text and "TelegramConflictError" not in text:
                return
            now = time.monotonic()
            if now - _ConflictAlert._last < 6 * 3600 or not ADMINS:
                return
            _ConflictAlert._last = now
            asyncio.get_running_loop().create_task(_send_conflict_alert())
        except Exception:
            pass


async def _send_conflict_alert():
    try:
        await bot.send_message(
            ADMINS[0],
            "⚠️ <b>Another copy of this bot is running with the same token.</b>\n\n"
            "Telegram splits incoming messages between the copies, so multi-step actions (OTP login, "
            "Bulk Join / Bulk Start, wizards) lose their step and get no reply.\n\n"
            "Stop the other copy (old deployment, local machine, second host).")
    except Exception:
        pass


logging.getLogger("aiogram").addHandler(_ConflictAlert())
logger.info("All routers registered")

try:
    from api import api_router
except Exception as e:
    logger.warning(f"API router import failed (non-fatal): {e}")
    api_router = None

try:
    from scheduler import daily_report
except Exception as e:
    logger.warning(f"Scheduler import failed (non-fatal): {e}")
    daily_report = None

BOT_LOCK_FILE = "/tmp/bot.lock"


@asynccontextmanager
async def lifespan(app: FastAPI):
    lock = filelock.FileLock(BOT_LOCK_FILE, timeout=0)
    try:
        lock.acquire()
        logger.info("Acquired bot instance lock")
    except filelock.Timeout:
        logger.warning("Another bot instance is already running — skipping polling")
        yield
        return

    try:
        try:
            from database import db
            await db.command("ping")
            logger.info("MongoDB connection OK")
        except Exception as e:
            logger.error(f"MongoDB connection FAILED: {e}")

        try:
            await asyncio.wait_for(bot.delete_webhook(drop_pending_updates=True), timeout=15)
            logger.info("Webhook cleared")
        except Exception as e:
            logger.warning(f"delete_webhook failed ({e})")

        try:
            await set_bot_commands(bot)
        except Exception as e:
            logger.warning(f"set_bot_commands failed ({e})")

        asyncio.create_task(run_polling())
        try:
            from services import i18n
            await i18n.ensure_indexes()
            if os.getenv("I18N_WARMUP", "1") != "0":
                async def _warm():
                    await asyncio.sleep(45)            # let the bot settle first
                    await i18n.warmup()
                asyncio.create_task(_warm())           # pre-translate every static text after a deploy
        except Exception as e:
            logger.warning(f"translation warm-up not started: {e}")
        from services.db_backup import backup_loop
        from services.log_maintenance import cleanup_loop as local_log_cleanup_loop
        asyncio.create_task(backup_loop(bot))                  # DB backup to channel (interval from admin panel)
        asyncio.create_task(local_log_cleanup_loop())          # trim/rotate local log files
        asyncio.create_task(_resume_campaigns())               # restart every "active" campaign
        asyncio.create_task(scheduler_loop())
        asyncio.create_task(auto_log_cleanup_loop())
        asyncio.create_task(premium_expiry_check_loop())
        asyncio.create_task(bio_tag_refresh_loop())
        asyncio.create_task(premium_warning_loop())            # Item 3
        asyncio.create_task(inactive_campaign_cleanup_loop())  # Item 6
        asyncio.create_task(free_tier_reset_loop())            # Item 2
        asyncio.create_task(stopped_campaign_cleanup_loop())   # Item 14
        try:
            from services.autodm import autodm_manager
            asyncio.create_task(autodm_manager.start())        # Auto-DM listeners
        except Exception as e:
            logger.warning(f"Auto-DM manager failed to start: {e}")
        logger.info("Bot is live ✅")
        yield

    except Exception as e:
        logger.critical(f"Lifespan startup error: {e}", exc_info=True)
        yield
    finally:
        try:
            lock.release()
        except Exception:
            pass

app = FastAPI(lifespan=lifespan)

if api_router:
    app.include_router(api_router, prefix="/api")


@app.get("/")
async def root():
    return {"status": "running"}

@app.get("/health")
async def health_check():
    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=10)
        return {"status": "ok", "bot": me.username}
    except Exception as e:
        return {"status": "error", "detail": str(e)}


async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start",               description="🏠 Main Menu"),
        BotCommand(command="help",                description="❓ Help"),
        BotCommand(command="add_account",         description="📱 Add account via OTP"),
        BotCommand(command="add_account_session", description="📋 Add account via session"),
        BotCommand(command="my_accounts",         description="🔐 List accounts"),
        BotCommand(command="remove_account",      description="❌ Remove account"),
        BotCommand(command="new_campaign",        description="📣 Create new campaign"),
        BotCommand(command="my_campaigns",        description="📋 Manage campaigns"),
        BotCommand(command="forward_post",        description="🔗 Forward post as campaign"),
        BotCommand(command="multi_campaign",      description="🎲 Multi-message campaign"),
        BotCommand(command="autodm",              description="💬 Auto DM for new chats"),
        BotCommand(command="cancel",              description="❌ Cancel current setup"),
        BotCommand(command="scrape_groups",       description="🔍 Search public groups"),
        BotCommand(command="groups",              description="👥 List joined groups"),
        BotCommand(command="autojoin",            description="🚀 Auto-join groups"),
        BotCommand(command="my_logs",             description="📊 Campaign logs"),
        BotCommand(command="backup_sessions",     description="💾 Backup sessions"),
        BotCommand(command="referral",            description="👥 Referral link"),
        BotCommand(command="panel",               description="🛠️ Admin panel (admin only)"),
    ]
    await bot.set_my_commands(commands)


async def _resume_campaigns():
    """Campaigns marked 'active' in the DB have no running task after a restart/redeploy."""
    try:
        await asyncio.sleep(5)
        from handlers.message import schedule_existing_campaigns
        await schedule_existing_campaigns()
    except Exception as e:
        logger.error(f"resume campaigns failed: {e}", exc_info=True)


async def scheduler_loop():
    import datetime, pytz
    IST = pytz.timezone("Asia/Kolkata")
    logger.info("Scheduler loop started")
    while True:
        try:
            now = datetime.datetime.now(tz=IST)
            # 09:00 IST — daily reports, spam check, DB backup, log file cleanup
            if now.hour == 9 and now.minute < 2:
                from scheduler import run_all_daily_tasks
                await run_all_daily_tasks(bot)
                await asyncio.sleep(120)
            await asyncio.sleep(60)
        except Exception as e:
            logger.error(f"Scheduler error: {e}")
            await asyncio.sleep(60)


# ── Item 18: System lock command + middleware ──────────────────────────────────

class SystemLockMiddleware(BaseMiddleware):
    """
    Item 18: Block all non-admin interactions when system_locked=True in DB.
    The /lock and /unlock admin commands toggle this setting.
    """
    async def __call__(self, handler, event, data):
        uid = None
        try:
            if hasattr(event, "message") and event.message:
                uid = event.message.from_user.id if event.message.from_user else None
                text = (event.message.text or "").strip()
                # Always allow lock/unlock commands through
                if text in ("/lock", "/unlock"):
                    return await handler(event, data)
            elif hasattr(event, "callback_query") and event.callback_query:
                uid = event.callback_query.from_user.id
        except Exception:
            pass

        if uid and uid not in ADMINS:
            try:
                from database import get_setting
                locked = await get_setting("system_locked", False)
                if locked:
                    try:
                        if hasattr(event, "message") and event.message:
                            await bot.send_message(
                                uid,
                                "🔒 <b>Bot is temporarily locked for maintenance.</b>\n\n"
                                "Please try again later."
                            )
                        elif hasattr(event, "callback_query") and event.callback_query:
                            await event.callback_query.answer(
                                "🔒 Bot locked for maintenance.", show_alert=True
                            )
                    except Exception:
                        pass
                    return  # Drop the event
            except Exception:
                pass

        return await handler(event, data)


dp.update.outer_middleware(SystemLockMiddleware())


# Translation: every outgoing message / button / toast is translated for the reader by the outgoing
# UI layer (utils/tg_ui_layer.py + services/i18n.py), installed above. Nothing to do per handler.


@dp.message(Command("i18n_status"))
async def cmd_i18n_status(msg: types.Message):
    """Admin: translation coverage + provider state. /i18n_status warmup  -> start the pre-translation now."""
    from config import ADMINS as admin_ids
    if msg.from_user.id not in admin_ids:
        return
    from services import i18n
    if (msg.text or "").strip().lower().endswith("warmup"):
        asyncio.create_task(i18n.warmup())
        return await msg.answer("🌐 Pre-translation started in the background.")
    cov = await i18n.coverage()
    w = i18n.warmup_state
    lines = [f"{i18n.LANG_LABELS[l]}: {c}/{t}" for l, (c, t) in cov.items()]
    provs = ", ".join(f"{p.name}{'' if p.available() else ' (paused)'}" for p in i18n._providers)
    await msg.answer(
        "🌐 <b>Translation status</b>\n"
        f"Providers: {provs}\n"
        f"Warm-up: {'running' if w['running'] else 'idle'} ({w['done']}/{w['total']}) {w['last_error']}\n"
        f"Cache hits: mem {i18n.stats['mem_hit']} / db {i18n.stats['db_hit']}, "
        f"translated {i18n.stats['translated']}, failed {i18n.stats['failed']}\n\n" + "\n".join(lines))


@dp.message(Command("lock"))
async def cmd_lock(msg: types.Message):
    from config import ADMINS as admin_ids
    if msg.from_user.id not in admin_ids:
        return
    from database import set_setting
    await set_setting("system_locked", True)
    await msg.answer("🔒 <b>System LOCKED.</b> All non-admin interactions are now blocked.")


@dp.message(Command("unlock"))
async def cmd_unlock(msg: types.Message):
    from config import ADMINS as admin_ids
    if msg.from_user.id not in admin_ids:
        return
    from database import set_setting
    await set_setting("system_locked", False)
    await msg.answer("🔓 <b>System UNLOCKED.</b> Bot is accepting interactions again.")


async def auto_log_cleanup_loop():
    """Delete log entries older than 7 days from ALL DBs — runs daily."""
    import datetime
    logger.info("Auto log cleanup loop started")
    while True:
        try:
            await asyncio.sleep(86400)
            cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=7)
            from database import delete_old_logs_all_dbs
            deleted = await delete_old_logs_all_dbs(cutoff)
            if deleted:
                logger.info(f"Auto-cleanup: deleted {deleted} old log entries across all DBs")
        except Exception as e:
            logger.error(f"auto_log_cleanup_loop error: {e}")
            await asyncio.sleep(3600)


async def premium_expiry_check_loop():
    """Hourly: expire premium, freeze excess accounts/campaigns."""
    import datetime
    logger.info("Premium expiry check loop started")
    while True:
        try:
            await asyncio.sleep(3600)
            now = datetime.datetime.utcnow()
            from database import users_col, accounts_col, campaigns_col
            expired = await users_col.find(
                {"is_premium": True, "premium_expiry": {"$lt": now}}
            ).to_list(1000)
            for u in expired:
                uid = u["telegram_id"]
                await users_col.update_one({"_id": u["_id"]}, {"$set": {"is_premium": False}})

                # Item 4: freeze — keep only 1st account and 1st campaign
                await _freeze_user_on_expiry(uid)

                try:
                    await bot.send_message(
                        uid,
                        "⚠️ <b>Premium Expired</b>\n\n"
                        "Your premium membership has expired.\n"
                        "Your accounts have been reduced to 1 and campaigns to 1 (free tier).\n\n"
                        "Use /start → ⭐ Premium to renew and restore all your accounts and campaigns."
                    )
                except Exception:
                    pass
            if expired:
                logger.info(f"Expired premium for {len(expired)} user(s)")
        except Exception as e:
            logger.error(f"premium_expiry_check_loop error: {e}")
            await asyncio.sleep(3600)


async def _freeze_user_on_expiry(uid: int):
    """Item 4: Keep only 1st added account active, deactivate rest. Keep only 1st campaign."""
    from database import accounts_col, campaigns_col
    from campaign_tasks import task_registry

    # Freeze extra accounts — keep first, deactivate others
    all_accounts = await accounts_col.find({"owner_id": uid}).sort("_id", 1).to_list(100)
    for acc in all_accounts[1:]:
        await accounts_col.update_one({"_id": acc["_id"]}, {"$set": {"active": False, "frozen": True}})

    # Keep only first campaign, stop/delete the rest
    all_camps = await campaigns_col.find({"owner_id": uid}).sort("_id", 1).to_list(100)
    for camp in all_camps[1:]:
        cid = str(camp["_id"])
        task_registry.cancel(cid)
        await campaigns_col.update_one({"_id": camp["_id"]}, {"$set": {"status": "stopped"}})


async def premium_warning_loop():
    """Item 3: Daily warning when premium expires in ≤5 days."""
    import datetime
    logger.info("Premium warning loop started")
    await asyncio.sleep(3600)  # Wait 1h before first check
    while True:
        try:
            now = datetime.datetime.utcnow()
            warn_before = now + datetime.timedelta(days=5)
            from database import users_col
            expiring = await users_col.find({
                "is_premium": True,
                "premium_expiry": {"$gte": now, "$lte": warn_before},
                # Only warn once per day: track last warning date
            }).to_list(1000)
            for u in expiring:
                uid       = u["telegram_id"]
                exp       = u["premium_expiry"]
                days_left = max(0, (exp - now).days)
                last_warn = u.get("last_premium_warning")
                today_str = now.strftime("%Y-%m-%d")
                if last_warn == today_str:
                    continue  # Already warned today
                try:
                    await bot.send_message(
                        uid,
                        f"⚠️ <b>Premium Expiring Soon!</b>\n\n"
                        f"Your premium expires in <b>{days_left} day(s)</b> "
                        f"({exp.strftime('%Y-%m-%d')}).\n\n"
                        f"Renew now to keep unlimited accounts, campaigns and features!\n"
                        f"Use /start → ⭐ Premium"
                    )
                    await users_col.update_one(
                        {"_id": u["_id"]},
                        {"$set": {"last_premium_warning": today_str}}
                    )
                except Exception:
                    pass
            await asyncio.sleep(86400)  # Check once per day
        except Exception as e:
            logger.error(f"premium_warning_loop error: {e}")
            await asyncio.sleep(3600)


async def bio_tag_refresh_loop():
    """Every hour, re-append bio/name tags for free accounts."""
    logger.info("Bio tag refresh loop started")
    while True:
        try:
            await asyncio.sleep(3600)
            from database import accounts_col, users_col
            from handlers.account import _refresh_bio_tag
            from config import ADMINS as admin_ids
            accounts = await accounts_col.find({}).to_list(5000)
            for acc in accounts:
                uid = acc.get("owner_id")
                if not uid or uid in admin_ids:
                    continue
                user = await users_col.find_one({"telegram_id": uid})
                if user and user.get("is_premium"):
                    continue
                session = acc.get("session_string")
                if session:
                    try:
                        await _refresh_bio_tag(uid, session)
                    except Exception as e:
                        logger.debug(f"bio_tag_refresh error for {uid}: {e}")
                    await asyncio.sleep(2)
        except Exception as e:
            logger.error(f"bio_tag_refresh_loop error: {e}")
            await asyncio.sleep(3600)


async def inactive_campaign_cleanup_loop():
    """Item 6: Auto-delete stopped campaigns older than 7 days for FREE users."""
    import datetime
    logger.info("Inactive campaign cleanup loop started")
    while True:
        try:
            await asyncio.sleep(86400)  # Once per day
            cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=7)
            from database import campaigns_col, users_col, delete_campaign_all_dbs
            # Find stopped campaigns older than 7 days
            stopped = await campaigns_col.find({
                "status": "stopped",
                "last_run_at": {"$lt": cutoff},
            }).to_list(500)
            deleted = 0
            for camp in stopped:
                uid  = camp.get("owner_id")
                user = await users_col.find_one({"telegram_id": uid})
                # Only auto-delete for free users
                if user and user.get("is_premium"):
                    continue
                from config import ADMINS
                if uid in ADMINS:
                    continue
                cid = str(camp["_id"])
                await delete_campaign_all_dbs(cid)
                deleted += 1
            if deleted:
                logger.info(f"Inactive cleanup: deleted {deleted} stopped campaigns for free users")
        except Exception as e:
            logger.error(f"inactive_campaign_cleanup_loop error: {e}")
            await asyncio.sleep(3600)


async def free_tier_reset_loop():
    """Item 2: Reset free usage counter on the 1st of each month."""
    import datetime
    logger.info("Free tier reset loop started")
    while True:
        try:
            await asyncio.sleep(3600)
            now = datetime.datetime.utcnow()
            if now.day == 1 and now.hour == 0:
                # Reset all users' monthly usage
                from database import users_col
                month_key = f"{now.year}-{now.month:02d}"
                result = await users_col.update_many(
                    {},
                    {"$set": {"free_seconds_used": 0, "free_usage_month": month_key}}
                )
                logger.info(f"Free tier reset: cleared usage for {result.modified_count} users")
                await asyncio.sleep(3600)  # Don't reset twice in same hour
        except Exception as e:
            logger.error(f"free_tier_reset_loop error: {e}")
            await asyncio.sleep(3600)


async def stopped_campaign_cleanup_loop():
    """Item 14: Delete server-side media files for stopped/deleted campaigns."""
    import datetime
    logger.info("Stopped campaign cleanup loop started")
    while True:
        try:
            await asyncio.sleep(3600)
            media_dir = "media_cache"
            if not os.path.isdir(media_dir):
                await asyncio.sleep(3600); continue

            from database import campaigns_col
            # Only campaigns stopped for 7+ days: wiping them straight away made the
            # Restart button (and renewing premium) bring back empty campaigns.
            cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=7)
            stopped = await campaigns_col.find(
                {"status": "stopped", "last_run_at": {"$lt": cutoff}, "_data_cleared": {"$ne": True}},
                {"media_path": 1, "name": 1}
            ).to_list(1000)

            freed = 0
            for camp in stopped:
                media_path = camp.get("media_path")
                if not media_path:
                    continue
                # Build possible filename from file_id
                file_id = media_path.rsplit("/", 1)[-1] if "/" in media_path else media_path
                file_id = file_id.rsplit(".", 1)[0]
                # Delete any cached file with this prefix
                for fname in os.listdir(media_dir):
                    if fname.startswith(file_id[:20]):
                        try:
                            os.remove(os.path.join(media_dir, fname))
                            freed += 1
                        except Exception:
                            pass
                # Clear heavy fields from DB doc to save MongoDB space
                await campaigns_col.update_one(
                    {"_id": camp["_id"]},
                    {"$set": {
                        "target_groups":  [],
                        "accounts_used":  "",
                        "media_path":     None,
                        "text":           "",
                        "_data_cleared":  True,
                    }}
                )
            if freed:
                logger.info(f"Stopped campaign cleanup: removed {freed} cached media files")
        except Exception as e:
            logger.error(f"stopped_campaign_cleanup_loop error: {e}")
            await asyncio.sleep(3600)


async def run_polling():
    logger.info("Bot polling starting...")
    while True:
        try:
            used = [u for u in dp.resolve_used_update_types() if u != "error"]   # "error" is internal, not an update type
            await dp.start_polling(bot, allowed_updates=used)
        except Exception as e:
            logger.error(f"Polling crashed: {e}", exc_info=True)
            await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        import uvicorn
        uvicorn.run(
            "main:app",
            host="0.0.0.0",
            port=int(os.getenv("PORT", 8000)),
            workers=1,
            reload=False,
            log_config=None,
        )
    except Exception as e:
        logger.critical(f"Application failed to start: {e}", exc_info=True)
        sys.exit(1)
