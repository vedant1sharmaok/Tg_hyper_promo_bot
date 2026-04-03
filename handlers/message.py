# handlers/message.py — full fixed file

import asyncio
from typing import List
from services.campaigns import get_active_campaigns   # FIX: correct import
from services.accounts import get_user_accounts       # FIX: use existing function
from services.dispatcher import dispatch_campaign     # FIX: use existing dispatcher

# Preserved: resume on startup
async def schedule_existing_campaigns():
    campaigns = await get_active_campaigns()
    for c in campaigns:
        asyncio.create_task(schedule_campaign(str(c["_id"])))

# Preserved: run a single campaign
async def schedule_campaign(campaign_id):
    from services.campaigns import get_active_campaigns
    from bson import ObjectId
    from database import db

    # FIX: fetch campaign directly from DB using _id
    campaign = await db.campaigns.find_one({"_id": ObjectId(campaign_id)})
    if not campaign:
        print(f"[campaign:{campaign_id}] Not found.")
        return

    # FIX: use correct DB field names matching what save_campaign stores
    accounts_used = campaign.get("accounts_used", "/all")

    if accounts_used == "/all":
        accounts = await get_user_accounts(campaign["owner_id"])
    else:
        ids = [a.strip() for a in accounts_used.split(",") if a.strip()]
        accounts = await db.accounts.find({"phone": {"$in": ids}}).to_list(100)

    if not accounts:
        print(f"[campaign:{campaign_id}] No accounts available.")
        return

    # FIX: pass the full campaign dict — dispatch_campaign reads correct field names
    await dispatch_campaign(campaign)
