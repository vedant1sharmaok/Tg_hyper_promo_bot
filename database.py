import logging
import os
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("database")

_URIS = []
for _i in range(1, 6):
    _key = "MONGODB_URI" if _i == 1 else f"MONGODB_URI_{_i}"
    _uri = os.getenv(_key)
    if _uri:
        _URIS.append(_uri)

if not _URIS:
    logger.critical("MONGODB_URI is missing in .env")
    raise ValueError("MONGODB_URI is missing in .env file.")

_clients = [AsyncIOMotorClient(u) for u in _URIS]
_dbs     = [c.tgPromoDB for c in _clients]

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
sos_col           = db.sos_messages        # Item 5
resellers_col     = db.resellers           # Items 12/13
withdrawals_col   = db.withdrawals         # Item 13

def get_db(index: int = 0):
    return _dbs[index] if 0 <= index < len(_dbs) else _dbs[0]

def get_all_dbs() -> list: return list(_dbs)
def db_count() -> int: return len(_dbs)

async def test_mongo_connection():
    try: await db.command("ping"); return True
    except Exception as e: logger.error(f"MongoDB connection failed: {e}"); return False

async def ping_all_dbs() -> list[dict]:
    results = []
    for i, d in enumerate(_dbs):
        label = "Primary" if i == 0 else f"Secondary {i}"
        try: await d.command("ping"); results.append({"index": i, "label": label, "status": "ok"})
        except Exception as e: results.append({"index": i, "label": label, "status": f"FAIL: {e}"})
    return results

# Ã¢ÂÂÃ¢ÂÂ Settings Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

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
    if method == "all":
        return bool(await get_setting("payment_maintenance", False))
    return bool(await get_setting(f"payment_maintenance_{method}", False))

async def get_force_join_channels():
    docs = await force_join_col.find({}).to_list(50)
    return [d["username"] for d in docs]

async def add_force_join_channel(username: str):
    username = username.lstrip("@")
    if not await force_join_col.find_one({"username": username}):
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
        return [{"id": "basic", "name": "Basic Premium",
                 "description": "Unlimited accounts & campaigns.", "stars": 500,
                 "inr": 199, "usd": 3, "days": 30, "accounts": 0, "campaigns": 0}]
    return plans

async def set_premium_plans(plans: list):
    await set_setting("premium_plans", plans)

# Ã¢ÂÂÃ¢ÂÂ Referral Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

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
        doc = {"uid": uid, "points": 0, "referred_by": None, "referrals": [], "pending_referral": None}
        await referrals_col.insert_one(doc)
    return doc

async def add_referral_points(uid: int, points: int):
    await referrals_col.update_one({"uid": uid}, {"$inc": {"points": points}}, upsert=True)

# Ã¢ÂÂÃ¢ÂÂ Item 2: Monthly free usage tracking Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

async def get_free_tier_settings() -> dict:
    return {
        "enabled":         await get_setting("free_tier_enabled", True),
        "monthly_minutes": await get_setting("free_tier_monthly_minutes", 300),  # 5 hours default
    }

async def get_user_free_usage(uid: int) -> dict:
    """Returns seconds used this month for free tier."""
    import datetime
    doc = await users_col.find_one({"telegram_id": uid}, {"free_seconds_used": 1, "free_usage_month": 1})
    now = datetime.datetime.utcnow()
    month_key = f"{now.year}-{now.month:02d}"
    stored_month = doc.get("free_usage_month") if doc else None
    if stored_month != month_key:
        # New month Ã¢ÂÂ reset
        await users_col.update_one(
            {"telegram_id": uid},
            {"$set": {"free_seconds_used": 0, "free_usage_month": month_key}},
            upsert=True
        )
        return {"seconds_used": 0, "month": month_key}
    return {"seconds_used": doc.get("free_seconds_used", 0) if doc else 0, "month": month_key}

async def add_free_usage_seconds(uid: int, seconds: int):
    import datetime
    now = datetime.datetime.utcnow()
    month_key = f"{now.year}-{now.month:02d}"
    await users_col.update_one(
        {"telegram_id": uid},
        {"$inc": {"free_seconds_used": seconds}, "$set": {"free_usage_month": month_key}},
        upsert=True
    )

# Ã¢ÂÂÃ¢ÂÂ Item 5: SOS messaging Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

async def create_sos_message(from_uid: int, from_username: str, text: str, bot_msg_id: int) -> str:
    """Store SOS message. Returns inserted id string."""
    import datetime
    doc = {
        "from_uid": from_uid,
        "from_username": from_username,
        "text": text,
        "bot_msg_id": bot_msg_id,  # message id in admin's chat
        "created_at": datetime.datetime.utcnow(),
        "status": "open",
    }
    res = await sos_col.insert_one(doc)
    return str(res.inserted_id)

# Ã¢ÂÂÃ¢ÂÂ Item 12/13: Reseller helpers Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

async def get_reseller(uid: int) -> dict | None:
    return await resellers_col.find_one({"uid": uid})

async def is_reseller(uid: int) -> bool:
    return bool(await resellers_col.find_one({"uid": uid}))

async def add_reseller_earnings(uid: int, amount: float, method: str):
    """Add earnings to reseller account."""
    field_map = {"inr": "earnings_inr", "stars": "earnings_stars", "crypto": "earnings_crypto"}
    field = field_map.get(method, "earnings_inr")
    await resellers_col.update_one(
        {"uid": uid},
        {"$inc": {field: amount}},
        upsert=True
    )

# Ã¢ÂÂÃ¢ÂÂ Multi-DB cleanup helpers Ã¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂÃ¢ÂÂ

async def delete_campaign_all_dbs(campaign_id: str):
    from bson import ObjectId
    oid = ObjectId(campaign_id)
    camp = await db.campaigns.find_one({"_id": oid}, {"name": 1})
    camp_name = camp.get("name") if camp else None
    for d in _dbs:
        try: await d.campaigns.delete_one({"_id": oid})
        except Exception as e: logger.warning(f"delete_campaign_all_dbs error: {e}")
        if camp_name:
            try: await d.logs.delete_many({"campaign": camp_name})
            except Exception as e: logger.warning(f"delete_campaign_all_dbs logs error: {e}")
    logger.info(f"Campaign {campaign_id} deleted from {len(_dbs)} DB(s)")

async def delete_account_all_dbs(owner_id: int, identifier: str):
    query = {"owner_id": owner_id, "$or": [{"phone": identifier}, {"username": identifier.lstrip("@")}]}
    deleted = 0
    for d in _dbs:
        try:
            res = await d.accounts.delete_one(query)
            deleted += res.deleted_count
        except Exception as e: logger.warning(f"delete_account_all_dbs error: {e}")
    return deleted > 0

async def delete_welcome_media_all_dbs(media_type: str):
    for d in _dbs:
        try: await d.welcome_media.delete_one({"type": media_type})
        except Exception as e: logger.warning(f"delete_welcome_media_all_dbs error: {e}")

async def delete_old_logs_all_dbs(cutoff_datetime):
    total = 0
    for d in _dbs:
        try:
            res = await d.logs.delete_many({"timestamp": {"$lt": cutoff_datetime}})
            total += res.deleted_count
        except Exception as e: logger.warning(f"delete_old_logs_all_dbs error: {e}")
    return total

async def upsert_account_all_dbs(doc: dict):
    for d in _dbs:
        try:
            await d.accounts.update_one(
                {"owner_id": doc["owner_id"], "phone": doc["phone"]},
                {"$set": doc}, upsert=True
            )
        except Exception as e: logger.warning(f"upsert_account_all_dbs error: {e}")
