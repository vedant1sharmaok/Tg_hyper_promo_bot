import asyncio
import os
from fastapi import FastAPI
from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, Update
from aiogram.utils.executor import start_webhook
from dotenv import load_dotenv
from handlers.user import register_user_handlers
from handlers.admin import register_admin_handlers
from handlers import account, campaign, logs, scraper, ai, admin_panel, import_export, session_backup
from api import api_router
from scheduler import daily_report

# Load environment variables
load_dotenv()

# Bot token and app URL from environment variables
BOT_TOKEN = os.getenv("BOT_TOKEN")
APP_URL = os.getenv("APP_URL")

# Bot and Dispatcher setup
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(storage=MemoryStorage())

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

# FastAPI setup
app = FastAPI()
app.include_router(api_router, prefix="/api")

# Health check route
@app.get("/health")
def health():
    return {"status": "ok"}

async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Start the bot"),
        BotCommand(command="help", description="How it works"),
        BotCommand(command="language", description="Choose language"),
    ]
    await bot.set_my_commands(commands)

async def scheduler_loop():
    # Only run if you have a working daily_report and timezone setup!
    import datetime
    IST = datetime.datetime.now().astimezone().tzinfo
    while True:
        now = datetime.datetime.now(tz=IST)
        if now.hour == 9 and now.minute < 2:
            await daily_report(bot)
            await asyncio.sleep(120)
        await asyncio.sleep(60)

@app.on_event("startup")
async def on_startup():
    await set_bot_commands(bot)
    asyncio.create_task(scheduler_loop())

# Webhook related setup
WEBHOOK_PATH = "/webhook/"  # Can be anything
WEBHOOK_URL = f"https://{APP_URL}{WEBHOOK_PATH}"

# Webhook route to handle incoming updates
@app.post(WEBHOOK_PATH)
async def handle_webhook(update: Update):
    await dp.process_update(update)

# Set the webhook
async def set_webhook():
    await bot.set_webhook(WEBHOOK_URL)

@app.on_event("startup")
async def on_startup():
    await set_bot_commands(bot)
    asyncio.create_task(set_webhook())
