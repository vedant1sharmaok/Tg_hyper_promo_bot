import logging
import asyncio
from fastapi import FastAPI
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
import os
import sys
from contextlib import asynccontextmanager

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Load environment variables
from dotenv import load_dotenv
load_dotenv()

# Retrieve bot token
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing in .env file.")

# Initialize bot and dispatcher
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(storage=MemoryStorage())

# Import handlers
from handlers.user import register_user_handlers
from handlers.admin import register_admin_handlers
from handlers import (
    account, campaign, logs, scraper, 
    ai, admin_panel, import_export, session_backup
)
from api import api_router
from scheduler import daily_report

# Register all handlers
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

# FastAPI app with lifespan management
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage startup and shutdown events"""
    try:
        # Set bot commands
        await set_bot_commands(bot)
        
        # Start scheduler
        asyncio.create_task(scheduler_loop())
        
        # Start bot polling in background
        asyncio.create_task(run_polling())
        
        logger.info("Application startup complete")
        yield
    except Exception as e:
        logger.error(f"Startup error: {e}")
        raise
    finally:
        logger.info("Shutting down...")
        await bot.session.close()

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
    """Run bot polling with proper error handling"""
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Starting bot polling...")
        await dp.start_polling(bot)
    except Exception as e:
        logger.error(f"Polling error: {e}")
        # Implement restart logic with backoff if needed
        await asyncio.sleep(5)
        asyncio.create_task(run_polling())

if __name__ == "__main__":
    try:
        import uvicorn
        uvicorn.run(
            app, 
            host="0.0.0.0", 
            port=8080,
            reload=False,  # Disable reload to prevent multiple instances
            workers=1      # Ensure only one worker process
        )
    except Exception as e:
        logger.error(f"Application failed: {e}")
        sys.exit(1)
