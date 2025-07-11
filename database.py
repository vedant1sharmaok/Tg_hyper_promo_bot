from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv
import os

# Load environment variables from .env file
load_dotenv()

# Get MongoDB URI from environment variables
MONGODB_URI = os.getenv("MONGODB_URI")

if not MONGODB_URI:
    raise ValueError("MONGODB_URI is missing in .env file.")

# Create an asynchronous MongoDB client
mongo_client = AsyncIOMotorClient(MONGODB_URI)

# Explicitly set the default database (replace 'tgPromoDB' with your actual database name)
db = mongo_client.tgPromoDB  # Replace 'tgPromoDB' with your actual MongoDB database name

# Define collections
users_col = db.users
campaigns_col = db.campaigns
accounts_col = db.accounts
logs_col = db.logs

# Optionally: Test MongoDB connection
async def test_mongo_connection():
    try:
        # Send a ping to the MongoDB server
        await db.command("ping")
        print("Successfully connected to MongoDB Atlas")
    except Exception as e:
        print(f"Failed to connect to MongoDB: {e}")
