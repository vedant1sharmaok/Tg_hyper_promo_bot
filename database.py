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
autodm_col        = db.autodm_settings     # per-user Auto-DM settings
autodm_seen_col   = db.autodm_seen         # chats already answered by Auto-DM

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

# ── Settings ────────────────────────────────────────────────────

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
    """Admin-set "bot_username" if there is one, otherwise the real username asked from Telegram
    (never the old hard-coded placeholder, which ended up in users' bios)."""
    v = await get_setting("bot_username", "")
    if v:
        return v
    from utils.bot_identity import get_live_bot_username
    return (await get_live_bot_username()) or "mypromobot"

# ── Plan variables ────────────────────────────────────────────────────────────
# 0 = unlimited for every numeric limit.  Booleans are real bools.
PLAN_DEFAULTS = {
    "accounts":       0,      # max linked Telegram accounts
    "campaigns":      0,      # max campaigns
    "max_groups":     0,      # max target groups per campaign
    "max_messages":   10,     # max messages in a multi-message campaign (hard cap 10)
    "min_delay":      0,      # minimum seconds allowed between groups (0 = no floor)
    "autojoin_daily": 0,      # max auto-joins per day (all accounts together)
    "auto_dm":        True,   # Auto-DM feature
    "auto_reply":     True,   # in-group auto-reply to replies on campaign posts
    "forward_post":   True,   # forward-post campaigns
}
MULTI_MESSAGE_HARD_CAP = 10

async def get_premium_plans() -> list:
    plans = await get_setting("premium_plans", [])
    if not plans:
        return [dict(PLAN_DEFAULTS, id="basic", name="Basic Premium",
                     description="Unlimited accounts & campaigns.", stars=500,
                     inr=199, usd=3, days=30, accounts=0, campaigns=0)]
    # older plans saved before the extra variables existed get safe defaults
    return [dict(PLAN_DEFAULTS, **p) for p in plans]

async def set_premium_plans(plans: list):
    await set_setting("premium_plans", plans)

# ── Referral ────────────────────────────────────────────────────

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

# ── Item 2: Monthly free usage tracking ─────────────────────────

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
        # New month: reset the counter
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

# ── Item 5: SOS messaging ───────────────────────────────────────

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

# ── Item 12/13: Reseller helpers ────────────────────────────────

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

# ── Multi-DB cleanup helpers ────────────────────────────────────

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


# ═════════════════════════════════════════════════════════════════════════════
# Per-user limits (single source of truth)
# ═════════════════════════════════════════════════════════════════════════════

def _lim(v):
    """0 / None / negative  ->  None (unlimited)."""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


async def get_user_limits(uid: int, user: dict | None = None) -> dict:
    """
    Effective limits for a user.  ``None`` means unlimited.

    Priority:  owner/admin  >  premium (plan snapshot stored on the user)
               >  premium (global premium limits)  >  free tier settings.
    """
    from config import ADMINS
    if user is None:
        user = await users_col.find_one({"telegram_id": uid})

    if uid in ADMINS:
        return {
            "tier": "owner", "accounts": None, "campaigns": None, "max_groups": None,
            "max_messages": MULTI_MESSAGE_HARD_CAP, "min_delay": 0, "autojoin_daily": None,
            "auto_dm": True, "auto_reply": True, "forward_post": True,
        }

    if user and user.get("is_premium"):
        glob = await get_premium_limits()
        snap = dict(user.get("premium_limits") or {})
        # legacy single-value overrides written by older payment code
        if "accounts" not in snap and user.get("premium_account_limit_override"):
            snap["accounts"] = user["premium_account_limit_override"]
        if "campaigns" not in snap and user.get("premium_campaign_limit_override"):
            snap["campaigns"] = user["premium_campaign_limit_override"]
        acc  = snap.get("accounts",  glob["accounts"])
        camp = snap.get("campaigns", glob["campaigns"])
        mm   = snap.get("max_messages", PLAN_DEFAULTS["max_messages"])
        return {
            "tier": "premium",
            "accounts":       _lim(acc),
            "campaigns":      _lim(camp),
            "max_groups":     _lim(snap.get("max_groups", 0)),
            "max_messages":   min(MULTI_MESSAGE_HARD_CAP, _lim(mm) or MULTI_MESSAGE_HARD_CAP),
            "min_delay":      int(snap.get("min_delay", 0) or 0),
            "autojoin_daily": _lim(snap.get("autojoin_daily", 0)),
            "auto_dm":        bool(snap.get("auto_dm",       PLAN_DEFAULTS["auto_dm"])),
            "auto_reply":     bool(snap.get("auto_reply",    PLAN_DEFAULTS["auto_reply"])),
            "forward_post":   bool(snap.get("forward_post",  PLAN_DEFAULTS["forward_post"])),
        }

    free = await get_free_limits()
    return {
        "tier": "free",
        "accounts":       _lim(free["accounts"]),
        "campaigns":      _lim(free["campaigns"]),
        "max_groups":     _lim(await get_setting("free_max_groups", 0)),
        "max_messages":   min(MULTI_MESSAGE_HARD_CAP,
                              _lim(await get_setting("free_max_messages", MULTI_MESSAGE_HARD_CAP))
                              or MULTI_MESSAGE_HARD_CAP),
        "min_delay":      int(await get_setting("free_min_delay", 0) or 0),
        "autojoin_daily": _lim(await get_setting("free_autojoin_daily", 0)),
        "auto_dm":        bool(await get_setting("free_auto_dm", True)),
        "auto_reply":     False,      # premium feature (unchanged behaviour)
        "forward_post":   bool(await get_setting("free_forward_post", True)),
    }


def fmt_limit(v) -> str:
    return "∞" if v is None else str(v)


def plan_to_limits(plan: dict) -> dict:
    """Snapshot of the plan variables that get stored on the user at purchase/grant time."""
    out = {}
    for k, default in PLAN_DEFAULTS.items():
        v = plan.get(k, default)
        out[k] = bool(v) if isinstance(default, bool) else int(v or 0)
    return out


async def apply_plan_to_user(uid: int, plan: dict, expiry, plan_name: str | None = None):
    """Grant premium with the plan's variables.  Re-activates accounts frozen on expiry."""
    await users_col.update_one(
        {"telegram_id": uid},
        {"$set": {
            "is_premium": True,
            "premium_expiry": expiry,
            "premium_plan": plan_name or plan.get("name", "Premium"),
            "premium_limits": plan_to_limits(plan),
            "premium_since": datetime_utcnow(),
        }, "$unset": {"premium_account_limit_override": "", "premium_campaign_limit_override": ""}},
        upsert=True,
    )
    await unfreeze_user_accounts(uid)


def datetime_utcnow():
    import datetime
    return datetime.datetime.utcnow()


# ── Auto-join daily quota ─────────────────────────────────────────────────────

async def consume_autojoin_quota(uid: int, wanted: int, limit: int | None) -> tuple[int, int]:
    """
    Reserve up to ``wanted`` joins for today.  Returns (granted, used_today_before).
    ``limit`` None => unlimited.
    """
    import datetime
    today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
    doc = await users_col.find_one({"telegram_id": uid}, {"autojoin_day": 1, "autojoin_count": 1}) or {}
    used = doc.get("autojoin_count", 0) if doc.get("autojoin_day") == today else 0
    if limit is None:
        granted = wanted
    else:
        granted = max(0, min(wanted, limit - used))
    if granted:
        await users_col.update_one(
            {"telegram_id": uid},
            {"$set": {"autojoin_day": today, "autojoin_count": used + granted}},
            upsert=True,
        )
    return granted, used


# ── Account health ────────────────────────────────────────────────────────────

async def set_account_active(owner_id: int, phone: str, active: bool, reason: str | None = None):
    upd = {"active": active}
    if not active:
        if reason is not None:
            upd["inactive_reason"] = reason
    else:
        upd["inactive_reason"] = ""          # a healthy account never keeps a stale reason
    await accounts_col.update_one({"owner_id": owner_id, "phone": phone}, {"$set": upd})


def account_is_usable(acc: dict) -> bool:
    """Active and not frozen by a plan downgrade. (Missing flags count as usable.)"""
    return acc.get("active", True) is not False and not acc.get("frozen")


def pick_usable_accounts(accounts: list[dict]) -> list[dict]:
    """Usable accounts first (original order kept), then the rest — never drops any."""
    good = [a for a in accounts if account_is_usable(a)]
    rest = [a for a in accounts if not account_is_usable(a) and not a.get("frozen")]
    return good + rest


async def unfreeze_user_accounts(uid: int):
    """Re-enable accounts that were frozen when a plan expired (call on every premium grant)."""
    await accounts_col.update_many(
        {"owner_id": uid, "frozen": True},
        {"$set": {"active": True, "inactive_reason": ""}, "$unset": {"frozen": ""}},
    )


# ── Auto-DM settings ──────────────────────────────────────────────────────────

async def get_autodm(uid: int) -> dict:
    doc = await autodm_col.find_one({"owner_id": uid})
    if not doc:
        doc = {"owner_id": uid, "enabled": False, "message": "", "accounts": [],
               "replies_total": 0}
    return doc


async def save_autodm(uid: int, **fields):
    fields["updated_at"] = datetime_utcnow()
    await autodm_col.update_one({"owner_id": uid}, {"$set": fields}, upsert=True)


# ── Auto-DM rules ─────────────────────────────────────────────────────────────
# A user can have several reply "rules".  Each rule = one message + a mode + the accounts it covers:
#   mode "first" : answer only the FIRST message of a brand-new chat (once per person)
#   mode "every" : answer EVERY incoming private message, instantly
#   accounts     : [] = all of the user's accounts, otherwise the listed phones only
# An account may be covered by one "first" rule AND one "every" rule.  When several rules of the same
# mode cover an account, the one that names the account explicitly beats an "all accounts" rule,
# then the oldest rule wins.

AUTODM_MODES = ("first", "every")
AUTODM_MAX_RULES = 20


def autodm_rules(cfg: dict) -> list[dict]:
    """Rules of a settings doc. Old single-message settings are read as one 'first' rule."""
    if isinstance(cfg.get("rules"), list):
        return [r for r in cfg["rules"] if r.get("mode") in AUTODM_MODES]
    msg = (cfg.get("message") or "").strip()
    if msg:
        return [{"id": "legacy", "mode": "first", "message": msg,
                 "accounts": list(cfg.get("accounts") or [])}]
    return []


def pick_autodm_rule(rules: list[dict], phone: str, mode: str):
    """The rule that answers `mode` messages on account `phone` (or None)."""
    cands = [r for r in rules
             if r.get("mode") == mode and (r.get("message") or "").strip()
             and (not r.get("accounts") or phone in r["accounts"])]
    explicit = [r for r in cands if r.get("accounts")]
    return (explicit or cands or [None])[0]
