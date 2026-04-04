import os
from dotenv import load_dotenv

load_dotenv()

API_ID = os.getenv('API_ID')
API_HASH = os.getenv('API_HASH')
BOT_TOKEN = os.getenv("BOT_TOKEN")
MONGODB_URI = "mongodb+srv://vedant:Vedantxpandit@autopromo.apgiicm.mongodb.net/?appName=Autopromo"
ADMINS = list(map(int, os.getenv("ADMINS_ID", "").split(",")))
OPENAI_KEY = os.getenv("OPENAI_KEY") or "your-openai-key"
ADMINS = [5685358346, 987654321]  # Replace with real Telegram user IDs
