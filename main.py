import logging
import asyncio
from fastapi import FastAPI
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
import os

# Load the environment variables
from dotenv import load_dotenv
load_dotenv()

# Retrieve bot token from the .env file
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing in .env file.")

# Bot and Dispatcher setup
bot = Bot(token=BOT_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher(storage=MemoryStorage())  # Initialize dispatcher without the bot instance
dp.bot = bot  # Assign the bot instance to the dispatcher

# Import the necessary handlers for the bot
from handlers.user import register_user_handlers
from handlers.admin import register_admin_handlers
from handlers import account, campaign, logs, scraper, ai, admin_panel, import_export, session_backup
from api import api_router
from scheduler import daily_report

# Register all the user and admin handlers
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

# Health check endpoint
@app.get("/health")
def health():
    return {"status": "ok"}

# Function to set up bot commands
async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Start the bot"),
        BotCommand(command="help", description="How it works"),
        BotCommand(command="language", description="Choose language"),
    ]
    await bot.set_my_commands(commands)

# Function for the scheduler loop (if applicable)
async def scheduler_loop():
    import datetime
    IST = datetime.datetime.now().astimezone().tzinfo
    while True:
        now = datetime.datetime.now(tz=IST)
        if now.hour == 9 and now.minute < 2:
            await daily_report(bot)
            await asyncio.sleep(120)
        await asyncio.sleep(60)

# Main startup event
@app.on_event("startup")
async def on_startup():
    try:
        # Delete any existing webhook before starting polling
        await bot.delete_webhook()

        # Setting bot commands on startup
        await set_bot_commands(bot)

        # Start the scheduler loop in the background
        asyncio.create_task(scheduler_loop())

        # Start polling
        logging.info("Bot is starting polling...")
        await dp.start_polling(bot)
    except Exception as e:
        logging.error(f"Error during startup: {e}")


# Main entry point
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)  # Log all info and above
    try:
        # Running the FastAPI application (main web server)
        import uvicorn
        uvicorn.run(app, host="0.0.0.0", port=8080)
    except Exception as e:
        logging.error(f"Error running the server: {e}")
