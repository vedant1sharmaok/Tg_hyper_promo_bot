from database import db

accounts_col = db.accounts

# --------- OLD API (kept, enhanced) ---------
async def save_account(user_id, session_str, phone, username, is_active=True, proxy=None):
    """
    Upsert account for this owner. Prevents duplicates by phone OR session_string.
    """
    existing = await accounts_col.find_one({
        "owner_id": user_id,
        "$or": [{"phone": phone}, {"session_string": session_str}]
    })

    doc = {
        "owner_id": user_id,
        "session_string": session_str,
        "phone": phone,
        "username": username,
        "active": is_active,
        "proxy": proxy
    }

    if existing:
        await accounts_col.update_one({"_id": existing["_id"]}, {"$set": doc})
        return existing["_id"]
    await accounts_col.insert_one(doc)
    return True


async def get_user_accounts(user_id):
    return await accounts_col.find({"owner_id": user_id}).to_list(100)

# (kept) original duplicate checker by phone
async def check_duplicate_account(user_id, phone):
    # Telegram reports phones as digits only ("9198..."), users type "+9198...": match either spelling.
    from utils.phone import phone_variants
    variants = phone_variants(phone) or [phone]
    account = await accounts_col.find_one({"owner_id": user_id, "phone": {"$in": variants}})
    return bool(account)

# --------- NEW HELPERS (added) ---------
async def check_duplicate_account_by_session(user_id, session_str):
    existing = await accounts_col.find_one({"owner_id": user_id, "session_string": session_str})
    return existing is not None

async def remove_account(user_id, identifier):
    """
    identifier: phone or username
    """
    res = await accounts_col.delete_one({
        "owner_id": user_id,
        "$or": [{"phone": identifier}, {"username": identifier}]
    })
    return res.deleted_count > 0

async def update_proxy(user_id, identifier, proxy: dict | None):
    """
    Update/clear proxy for an account (by phone or username)
    proxy example: {"scheme":"socks5","host":"1.2.3.4","port":1080,"username":"u","password":"p"}
    """
    await accounts_col.update_one(
        {"owner_id": user_id, "$or": [{"phone": identifier}, {"username": identifier}]},
        {"$set": {"proxy": proxy}}
    )
    
