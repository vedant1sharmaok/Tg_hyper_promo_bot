import asyncio
from fastapi import FastAPI
from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from app.config import BOT_TOKEN
from app.handlers.user import register_user_handlers
from app.handlers.admin import register_admin_handlers
from app.handlers import accounts, campaigns, logs, scraper, ai, admin_panel, import_export, session_backup
from app.api import api_router
from app.scheduler import daily_report

# Bot and Dispatcher setup
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(storage=MemoryStorage())

register_user_handlers(dp)
register_admin_handlers(dp)
dp.include_router(accounts.router)
dp.include_router(campaigns.router)
dp.include_router(logs.router)
dp.include_router(scraper.router)
dp.include_router(ai.router)
dp.include_router(admin_panel.router)
dp.include_router(import_export.router)
dp.include_router(session_backup.router)

app = FastAPI()
app.include_router(api_router, prefix="/api")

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
    asyncio.create_task(dp.start_polling(bot))
