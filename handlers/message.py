import asyncio
import logging
from bson import ObjectId
from services.campaigns import get_active_campaigns
from services.accounts import get_user_accounts
from services.dispatcher import dispatch_campaign
from database import db

logger = logging.getLogger("handlers.message")


async def schedule_existing_campaigns():
    """Called on startup — resumes all active campaigns and registers their tasks."""
    from campaign_tasks import task_registry
    campaigns = await get_active_campaigns()
    logger.info(f"Resuming {len(campaigns)} active campaigns on startup")
    for c in campaigns:
        cid  = str(c["_id"])
        task = asyncio.create_task(schedule_campaign(cid))
        task_registry.register(cid, task)


async def schedule_campaign(campaign_id: str):
    """Fetch and run a single campaign by its _id string."""
    try:
        campaign = await db.campaigns.find_one({"_id": ObjectId(campaign_id)})
    except Exception as e:
        logger.error(f"schedule_campaign: could not fetch {campaign_id}: {e}")
        return

    if not campaign:
        logger.warning(f"schedule_campaign: campaign {campaign_id} not found")
        return

    if campaign.get("status") not in ("active",):
        logger.info(f"schedule_campaign: {campaign_id} status is '{campaign.get('status')}', skipping.")
        return

    logger.info(f"schedule_campaign: starting '{campaign.get('name')}' ({campaign_id})")

    try:
        await dispatch_campaign(campaign)
    except asyncio.CancelledError:
        logger.info(f"schedule_campaign: task for {campaign_id} was cancelled.")
    except Exception as e:
        logger.error(f"schedule_campaign: dispatch error for {campaign_id}: {e}", exc_info=True)
