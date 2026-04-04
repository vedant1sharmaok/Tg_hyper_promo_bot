import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("config")

API_ID      = 23053980
API_HASH    = "9f7cb9215fa0007089951c86d31d0128"
BOT_TOKEN   = "7959729043:AAFLplbhMZf_UrSYVRm13SMxU60uLZzEiqY"
MONGODB_URI = "mongodb+srv://vedant:Vedantxpandit@autopromo.apgiicm.mongodb.net/?appName=Autopromo"
OPENAI_KEY  = os.getenv("OPENAI_KEY") or "your-openai-key"

# FIX: ADMINS was defined twice — second line overwrote the first silently.
# Kept your hardcoded list as the single source.
ADMINS = [5685358346, 987654321]

logger.info(f"Config loaded — API_ID={API_ID}, ADMINS={ADMINS}")
