import os
import asyncio
import logging
from fastapi import FastAPI, Request
from aiogram import Bot, Dispatcher
from aiogram.types import Update
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from config import BOT_TOKEN
from handlers.user import register_user_handlers
from handlers.admin import register_admin_handlers
from handlers import account, campaign, logs, scraper, ai, admin_panel, import_export, session_backup
from api import api_router
from scheduler import daily_report

# Bot and Dispatcher setup
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(bot=bot, storage=MemoryStorage())

# Register handlers and include routers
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

# FastAPI app setup
app = FastAPI()
app.include_router(api_router, prefix="/api")

# Webhook URL setup
WEBHOOK_PATH = "/webhook/"
WEBHOOK_URL = f"{os.getenv('APP_URL')}{WEBHOOK_PATH}"

@app.get("/health")
def health():
    return {"status": "ok"}

# Set bot commands
async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Start the bot"),
        BotCommand(command="help", description="How it works"),
        BotCommand(command="language", description="Choose language"),
    ]
    await bot.set_my_commands(commands)

# Scheduler loop (for daily reports)
async def scheduler_loop():
    import datetime
    IST = datetime.datetime.now().astimezone().tzinfo
    while True:
        now = datetime.datetime.now(tz=IST)
        if now.hour == 9 and now.minute < 2:
            await daily_report(bot)
            await asyncio.sleep(120)
        await asyncio.sleep(60)

# Set webhook for Telegram bot
async def set_webhook():
    await bot.set_webhook(WEBHOOK_URL)

# FastAPI webhook route for handling incoming updates
@app.post("/webhook/")
async def webhook(request: Request):
    json_str = await request.json()
    update = Update(**json_str)
    await dp.process_update(update)

@app.on_event("startup")
async def on_startup():
    await set_bot_commands(bot)
    asyncio.create_task(scheduler_loop())
    asyncio.create_task(set_webhook())  # Set webhook when app starts

# Run the application using Uvicorn or another ASGI server
