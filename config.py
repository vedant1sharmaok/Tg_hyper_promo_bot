import os
from dotenv import load_dotenv

load_dotenv()

API_ID = 23053980
API_HASH = "9f7cb9215fa0007089951c86d31d0128"
BOT_TOKEN = "7959729043:AAFLplbhMZf_UrSYVRm13SMxU60uLZzEiqY"
MONGODB_URI = "mongodb+srv://vedant:Vedantxpandit@autopromo.apgiicm.mongodb.net/?appName=Autopromo"
ADMINS = list(map(int, os.getenv("ADMINS_ID", "").split(",")))
OPENAI_KEY = os.getenv("OPENAI_KEY") or "your-openai-key"
ADMINS = [5685358346, 987654321]  # Replace with real Telegram user IDs
