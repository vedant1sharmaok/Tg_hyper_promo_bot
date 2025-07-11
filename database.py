from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv
import os

# Load environment variables
load_dotenv()

# Get MongoDB URI from environment variables
MONGODB_URI = os.getenv("MONGODB_URI")

if not MONGODB_URI:
    raise ValueError("MONGODB_URI is missing in .env file.")

# MongoDB client setup
mongo_client = AsyncIOMotorClient(MONGODB_URI)

# Access the database
db = mongo_client.get_database()

# Define collections
users_col = db.users
campaigns_col = db.campaigns
accounts_col = db.accounts
logs_col = db.logs

# Example function to test the connection
async def test_mongo_connection():
    try:
        # Send a ping to the MongoDB server
        await db.command("ping")
        print("Successfully connected to MongoDB Atlas")
    except Exception as e:
        print(f"Failed to connect to MongoDB: {e}")
  
