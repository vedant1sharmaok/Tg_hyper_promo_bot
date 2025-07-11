import os
from dotenv import load_dotenv

load_dotenv()

API_ID = os.getenv('API_ID')
API_HASH = os.getenv('API_HASH')
BOT_TOKEN = os.getenv("BOT_TOKEN")
MONGODB_URI = os.getenv("MONGO_URI")
ADMINS_ID = list(map(int, os.getenv("ADMINS_ID", "").split(",")))
OPENAI_KEY = os.getenv("OPENAI_KEY") or "your-openai-key"
ADMINS = [123456789, 987654321]  # Replace with real Telegram user IDs
