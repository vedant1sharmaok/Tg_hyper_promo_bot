import asyncio
from aiogram import Bot, Dispatcher
from config.config import config
from database.db import init_db
from handlers import campaign, account, scraper  # keep your existing routers
from handlers.message import schedule_existing_campaigns

async def main():
    await init_db()

    # Use HTML (your handlers already send emojis/HTML-safe text)
    bot = Bot(token=config.BOT_TOKEN, parse_mode="HTML")
    dp = Dispatcher()

    # Register routers (preserve your existing structure)
    dp.include_router(account.router)
    dp.include_router(scraper.router)
    dp.include_router(campaign.router)

    # Resume pending campaigns on startup
    asyncio.create_task(schedule_existing_campaigns())

    # Start polling (ensure only ONE instance runs in your deployment)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
    
