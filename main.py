import logging
import asyncio
import os
import pytz
import sys
import filelock
from fastapi import FastAPI
from aiogram import Bot, Dispatcher, types
from aiogram.types import BotCommand
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
from contextlib import asynccontextmanager
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Initialize bot with lock mechanism
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing in .env file.")

bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(storage=MemoryStorage())

# Import handlers (keep your original imports)
from handlers.user import register_user_handlers
from handlers.admin import register_admin_handlers
from handlers import (
    account, campaign, logs, scraper, 
    ai, admin_panel, import_export, session_backup
)
from api import api_router
from scheduler import daily_report

# Register all handlers (keep your original registrations)
register_user_handlers(dp)
register_admin_handlers(dp)
dp.include_router(account.router)
dp.include_router(campaign.router)
dp.include_router(logs.router)
dp.include_router(scraper.router)
dp.include_router(ai.router)
dp.include_router(admin_panel.router)
dp.include_router(import_export.router)
dp.include_router(session_backup.router)

# Lock file to prevent multiple instances
BOT_LOCK_FILE = "/tmp/bot.lock"

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Managed startup/shutdown with instance locking"""
    lock = filelock.FileLock(BOT_LOCK_FILE, timeout=0)
    
    try:
        # Try to acquire lock (will fail if another instance is running)
        lock.acquire()
        logger.info("Acquired bot instance lock")
        
        # Initialize bot
        await bot.delete_webhook(drop_pending_updates=True)
        await set_bot_commands(bot)
        
        # Start background tasks
        asyncio.create_task(run_polling())
        asyncio.create_task(scheduler_loop())
        
        yield
        
    except filelock.Timeout:
        logger.warning("Another bot instance is already running - skipping polling")
        yield
    finally:
        try:
            lock.release()
            logger.info("Released bot instance lock")
        except:
            pass

app = FastAPI(lifespan=lifespan)
app.include_router(api_router, prefix="/api")

@app.get("/health")
async def health_check():
    return {"status": "ok", "bot": await bot.get_me()}

async def set_bot_commands(bot: Bot):
    """Set bot menu commands"""
    commands = [
        BotCommand(command="start", description="Start the bot"),
        BotCommand(command="help", description="How it works"),
        BotCommand(command="language", description="Choose language"),
    ]
    await bot.set_my_commands(commands)

async def scheduler_loop():
    """Background task for scheduled jobs"""
    import datetime
    IST = datetime.datetime.now().astimezone().tzinfo
    while True:
        try:
            now = datetime.datetime.now(tz=IST)
            if now.hour == 9 and now.minute < 2:
                await daily_report(bot)
                await asyncio.sleep(120)
            await asyncio.sleep(60)
        except Exception as e:
            logger.error(f"Scheduler error: {e}")
            await asyncio.sleep(60)

async def run_polling():
    """Dedicated polling function with error recovery"""
    while True:
        try:
            logger.info("Starting bot polling...")
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
        except Exception as e:
            logger.error(f"Polling error: {e}")
            await asyncio.sleep(5)  # Backoff before retry

if __name__ == "__main__":
    try:
        import uvicorn
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=8000,
            workers=1,
            reload=False,
            log_config=None
        )
    except Exception as e:
        logger.critical(f"Application failed: {e}")
        sys.exit(1)
        
if __name__ == "__main__":
    run()
