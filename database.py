import logging
import os
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("database")

# FIX: was MONGO_URI in old version, now unified to MONGODB_URI
MONGODB_URI = os.getenv("MONGODB_URI")

if not MONGODB_URI:
    logger.critical("MONGODB_URI is missing in .env")
    raise ValueError("MONGODB_URI is missing in .env file.")

logger.info("Connecting to MongoDB...")
mongo_client  = AsyncIOMotorClient(MONGODB_URI)
db            = mongo_client.tgPromoDB

users_col     = db.users
campaigns_col = db.campaigns
accounts_col  = db.accounts
logs_col      = db.logs

async def test_mongo_connection():
    try:
        await db.command("ping")
        logger.info("MongoDB connection successful")
        return True
    except Exception as e:
        logger.error(f"MongoDB connection failed: {e}")
        return False
