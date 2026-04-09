import logging
import os
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("database")

# ── Multi-DB support ──────────────────────────────────────────────────────────
# Primary URI required. Additional URIs (MONGODB_URI_2, MONGODB_URI_3, ...)
# are used for overflow / secondary storage when primary is near capacity.

_URIS = []
for _i in range(1, 6):
    _key = "MONGODB_URI" if _i == 1 else f"MONGODB_URI_{_i}"
    _uri = os.getenv(_key)
    if _uri:
        _URIS.append(_uri)

if not _URIS:
    logger.critical("MONGODB_URI is missing in .env")
    raise ValueError("MONGODB_URI is missing in .env file.")

# Build one client per URI
_clients = [AsyncIOMotorClient(u) for u in _URIS]
_dbs     = [c.tgPromoDB for c in _clients]

# Primary DB (index 0) — used for all standard operations
db = _dbs[0]

users_col         = db.users
campaigns_col     = db.campaigns
accounts_col      = db.accounts
logs_col          = db.logs
settings_col      = db.bot_settings
payments_col      = db.payments
force_join_col    = db.force_join
welcome_media_col = db.welcome_media
referrals_col     = db.referrals


def get_db(index: int = 0):
    """Return db at given index (0-based). Falls back to primary if index OOB."""
    if 0 <= index < len(_dbs):
        return _dbs[index]
    return _dbs[0]


def get_all_dbs() -> list:
    return list(_dbs)


def db_count() -> int:
    return len(_dbs)


async def test_mongo_connection():
    try:
        await db.command("ping")
        return True
    except Exception as e:
        logger.error(f"MongoDB connection failed: {e}")
        return False


# ── Settings helpers ──────────────────────────────────────────────────────────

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
    return {
        "accounts":  await get_setting("premium_account_limit",  0),
        "campaigns": await get_setting("premium_campaign_limit", 0),
    }

async def get_payment_maintenance(method: str = "all") -> bool:
    """
    Check maintenance for a specific payment method or globally.
    method: 'all' | 'stars' | 'upi' | 'crypto' | 'manual'
    Returns True if that method is under maintenance.
    """
    if method == "all":
        return bool(await get_setting("payment_maintenance", False))
    return bool(await get_setting(f"payment_maintenance_{method}", False))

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
    return await get_setting("bot_username", "mypromobot")

async def get_premium_plans() -> list:
    plans = await get_setting("premium_plans", [])
    if not plans:
        return [{
            "id":          "basic",
            "name":        "Basic Premium",
            "description": "Unlimited accounts & campaigns, coloured buttons, bio untouched.",
            "stars":       500,
            "inr":         199,
            "usd":         3,
            "days":        30,
            "accounts":    0,
            "campaigns":   0,
        }]
    return plans

async def set_premium_plans(plans: list):
    await set_setting("premium_plans", plans)

# ── Referral helpers ──────────────────────────────────────────────────────────

async def get_referral_settings() -> dict:
    return {
        "enabled":        await get_setting("referral_enabled", True),
        "points_per_ref": await get_setting("referral_points_per_ref", 1),
        "redeem_enabled": await get_setting("referral_redeem_enabled", True),
        "redeem_points":  await get_setting("referral_redeem_points", 15),
        "redeem_days":    await get_setting("referral_redeem_days", 7),
    }

async def get_user_referral(uid: int) -> dict:
    doc = await referrals_col.find_one({"uid": uid})
    if not doc:
        doc = {"uid": uid, "points": 0, "referred_by": None, "referrals": []}
        await referrals_col.insert_one(doc)
    return doc

async def add_referral_points(uid: int, points: int):
    await referrals_col.update_one({"uid": uid}, {"$inc": {"points": points}}, upsert=True)
