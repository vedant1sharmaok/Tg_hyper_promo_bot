import asyncio
import logging
from typing import List
from bson import ObjectId
from services.campaigns import get_active_campaigns
from services.accounts import get_user_accounts
from services.dispatcher import dispatch_campaign
from database import db

logger = logging.getLogger("handlers.message")


async def schedule_existing_campaigns():
    """Called on startup to resume all active campaigns."""
    try:
        campaigns = await get_active_campaigns()
        logger.info(f"Resuming {len(campaigns)} active campaigns on startup")
        for c in campaigns:
            asyncio.create_task(schedule_campaign(str(c["_id"])))
    except Exception as e:
        logger.error(f"schedule_existing_campaigns error: {e}")


async def schedule_campaign(campaign_id):
    """Run a single campaign by its DB _id string."""
    try:
        campaign = await db.campaigns.find_one({"_id": ObjectId(campaign_id)})
    except Exception as e:
        logger.error(f"Could not fetch campaign {campaign_id}: {e}")
        return

    if not campaign:
        logger.warning(f"Campaign {campaign_id} not found in DB")
        return

    logger.info(f"Starting campaign: {campaign.get('name')} (id={campaign_id})")

    # FIX: accounts_used may be "/all" or "phone1,phone2" string
    # resolve to list before passing to dispatcher
    accounts_used = campaign.get("accounts_used", "/all")

    if accounts_used == "/all":
        accounts = await get_user_accounts(campaign["owner_id"])
    else:
        if isinstance(accounts_used, str):
            phones = [p.strip() for p in accounts_used.split(",") if p.strip()]
        else:
            phones = accounts_used

        accounts = await db.accounts.find(
            {"phone": {"$in": phones}}
        ).to_list(100)

    if not accounts:
        logger.warning(f"Campaign {campaign_id}: no accounts available, aborting")
        return

    try:
        await dispatch_campaign(campaign)
        logger.info(f"Campaign {campaign.get('name')} completed")
    except Exception as e:
        logger.error(f"Campaign {campaign_id} dispatch error: {e}", exc_info=True)
