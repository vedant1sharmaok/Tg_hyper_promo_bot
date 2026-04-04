import logging
import asyncio
import os
import sys
import filelock
from fastapi import FastAPI
from aiogram import Bot, Dispatcher, types
from aiogram.types import BotCommand
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
from contextlib import asynccontextmanager
from dotenv import load_dotenv

load_dotenv()

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ]
)
logger = logging.getLogger("main")

# ── Bot init ──────────────────────────────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    logger.critical("BOT_TOKEN is missing in .env — cannot start")
    sys.exit(1)

logger.info("Initializing bot...")
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp  = Dispatcher(storage=MemoryStorage())

# ── Import handlers ───────────────────────────────────────────────────────────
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
    logger.info("All handlers imported successfully")
except Exception as e:
    logger.critical(f"Failed to import handlers: {e}", exc_info=True)
    sys.exit(1)

dp.include_router(user_router)
dp.include_router(admin_router)
dp.include_router(account_router)
dp.include_router(campaign_router)
dp.include_router(logs_router)
dp.include_router(scraper_router)
dp.include_router(ai_router)
dp.include_router(admin_panel_router)
dp.include_router(import_export_router)
dp.include_router(session_backup_router)
logger.info("All routers registered")

try:
    from api import api_router
    logger.info("API router imported")
except Exception as e:
    logger.warning(f"API router import failed (non-fatal): {e}")
    api_router = None

try:
    from scheduler import daily_report
    logger.info("Scheduler imported")
except Exception as e:
    logger.warning(f"Scheduler import failed (non-fatal): {e}")
    daily_report = None

# ── FastAPI lifespan ──────────────────────────────────────────────────────────
BOT_LOCK_FILE = "/tmp/bot.lock"

@asynccontextmanager
async def lifespan(app: FastAPI):
    lock = filelock.FileLock(BOT_LOCK_FILE, timeout=0)

    # FIX: lock check separated so Timeout doesn't fall into the wrong except block
    try:
        lock.acquire()
        logger.info("Acquired bot instance lock")
    except filelock.Timeout:
        logger.warning("Another bot instance is already running — skipping polling")
        yield
        return

    try:
        # DB check — non-fatal
        try:
            from database import db
            await db.command("ping")
            logger.info("MongoDB connection OK")
        except Exception as e:
            logger.error(f"MongoDB connection FAILED: {e} — continuing anyway")

        # FIX: delete_webhook has a 15s timeout and never crashes startup
        try:
            await asyncio.wait_for(
                bot.delete_webhook(drop_pending_updates=True),
                timeout=15
            )
            logger.info("Webhook cleared, pending updates dropped")
        except Exception as e:
            logger.warning(f"delete_webhook failed ({e}) — continuing anyway")

        # FIX: set_bot_commands is non-fatal
        try:
            await set_bot_commands(bot)
            logger.info("Bot commands set")
        except Exception as e:
            logger.warning(f"set_bot_commands failed ({e}) — continuing anyway")

        # FIX: polling always starts regardless of any failure above
        asyncio.create_task(run_polling())
        asyncio.create_task(scheduler_loop())
        logger.info("Polling and scheduler tasks started — bot is live")

        yield

    except Exception as e:
        logger.critical(f"Lifespan startup error: {e}", exc_info=True)
        yield
    finally:
        try:
            lock.release()
            logger.info("Released bot instance lock")
        except Exception:
            pass

app = FastAPI(lifespan=lifespan)

if api_router:
    app.include_router(api_router, prefix="/api")

@app.get("/health")
async def health_check():
    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=10)
        logger.debug(f"Health check OK — bot: @{me.username}")
        return {"status": "ok", "bot": me.username}
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return {"status": "error", "detail": str(e)}

# ── Bot commands ──────────────────────────────────────────────────────────────
async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start",               description="Start the bot"),
        BotCommand(command="help",                description="How it works"),
        BotCommand(command="add_account",         description="Add Telegram account via OTP"),
        BotCommand(command="add_account_session", description="Add account via session string"),
        BotCommand(command="my_accounts",         description="List linked accounts"),
        BotCommand(command="remove_account",      description="Remove a linked account"),
        BotCommand(command="new_campaign",        description="Create a new campaign"),
        BotCommand(command="my_logs",             description="View your campaign logs"),
        BotCommand(command="groups",              description="List joined groups"),
        BotCommand(command="backup_sessions",     description="Download session backups"),
    ]
    await bot.set_my_commands(commands)
    logger.info(f"Set {len(commands)} bot commands")

# ── Scheduler loop ────────────────────────────────────────────────────────────
async def scheduler_loop():
    import datetime
    import pytz
    IST = pytz.timezone("Asia/Kolkata")
    logger.info("Scheduler loop started")
    while True:
        try:
            now = datetime.datetime.now(tz=IST)
            if now.hour == 9 and now.minute < 2 and daily_report:
                logger.info("Running daily report...")
                await daily_report(bot)
                await asyncio.sleep(120)
            await asyncio.sleep(60)
        except Exception as e:
            logger.error(f"Scheduler error: {e}", exc_info=True)
            await asyncio.sleep(60)

# ── Polling ───────────────────────────────────────────────────────────────────
async def run_polling():
    logger.info("Bot polling starting...")
    while True:
        try:
            await dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types()
            )
        except Exception as e:
            logger.error(f"Polling crashed: {e}", exc_info=True)
            logger.info("Retrying polling in 5s...")
            await asyncio.sleep(5)

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    try:
        import uvicorn
        logger.info("Starting uvicorn on port 8000")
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
