import logging
import os
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("database")

MONGODB_URI = os.getenv("MONGODB_URI")
if not MONGODB_URI:
    logger.critical("MONGODB_URI is missing in .env")
    raise ValueError("MONGODB_URI is missing in .env file.")

mongo_client      = AsyncIOMotorClient(MONGODB_URI)
db                = mongo_client.tgPromoDB

users_col         = db.users
campaigns_col     = db.campaigns
accounts_col      = db.accounts
logs_col          = db.logs
settings_col      = db.bot_settings
payments_col      = db.payments
force_join_col    = db.force_join
welcome_media_col = db.welcome_media

async def test_mongo_connection():
    try:
        await db.command("ping")
        return True
    except Exception as e:
        logger.error(f"MongoDB connection failed: {e}")
        return False

async def get_setting(key: str, default=None):
    doc = await settings_col.find_one({"key": key})
    return doc["value"] if doc else default

async def set_setting(key: str, value):
    await settings_col.update_one({"key": key}, {"$set": {"value": value}}, upsert=True)

async def get_free_limits():
    return {
        "accounts":  await get_setting("free_account_limit",  3),
        "campaigns": await get_setting("free_campaign_limit", 2),
    }

async def get_premium_limits():
    """Limits for premium users. 0 = unlimited."""
    return {
        "accounts":  await get_setting("premium_account_limit",  0),
        "campaigns": await get_setting("premium_campaign_limit", 0),
    }

async def get_payment_maintenance() -> bool:
    """Returns True if payment system is under maintenance."""
    return bool(await get_setting("payment_maintenance", False))

async def get_force_join_channels():
    docs = await force_join_col.find({}).to_list(50)
    return [d["username"] for d in docs]

async def add_force_join_channel(username: str):
    username = username.lstrip("@")
    existing = await force_join_col.find_one({"username": username})
    if not existing:
        await force_join_col.insert_one({"username": username})
        return True
    return False

async def remove_force_join_channel(username: str):
    username = username.lstrip("@")
    res = await force_join_col.delete_one({"username": username})
    return res.deleted_count > 0

async def get_auto_join_channels():
    return await get_setting("auto_join_channels", [])

async def get_bot_username():
    return await get_setting("bot_username", "falcronadsbot")

async def get_premium_plans() -> list:
    """Return list of premium plan dicts: {name, stars, days, accounts, campaigns}"""
    plans = await get_setting("premium_plans", [])
    if not plans:
        return [{
            "id": "basic",
            "name": "Basic Premium",
            "stars": await get_setting("stars_price", 500),
            "days": await get_setting("premium_days", 30),
            "accounts": 0,
            "campaigns": 0,
        }]
    return plans

async def set_premium_plans(plans: list):
    await set_setting("premium_plans", plans)
