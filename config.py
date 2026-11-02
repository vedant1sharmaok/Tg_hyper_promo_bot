import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("config")

API_ID      = int(os.getenv("API_ID"))
API_HASH    = os.getenv("API_HASH")
BOT_TOKEN   = os.getenv("BOT_TOKEN")
MONGODB_URI = os.getenv("MONGODB_URI")
OPENAI_KEY  = os.getenv("OPENAI_KEY") or "your-openai-key"

ADMINS = [int(x.strip()) for x in (os.getenv("ADMINS_ID") or os.getenv("ADMINS") or "").split(",") if x.strip()]

logger.info(f"Config loaded — API_ID={API_ID}, ADMINS={ADMINS}")
