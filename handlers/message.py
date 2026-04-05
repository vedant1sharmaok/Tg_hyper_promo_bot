import asyncio
import logging
from bson import ObjectId
from services.campaigns import get_active_campaigns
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
    """
    Fetch and run a campaign in a repeat loop until it is paused/stopped/deleted.

    The loop works like this:
      1. Fetch the campaign from DB and confirm it is still 'active'.
      2. Run one full dispatch cycle (all groups × all accounts).
      3. Wait for repeat_interval seconds (stored on the campaign doc).
      4. Go back to step 1.

    The task can be cancelled at any point by task_registry.cancel(cid), which
    is what pause/stop/delete all do.
    """
    logger.info(f"schedule_campaign: loop started for {campaign_id}")

    while True:
        # ── 1. Fetch fresh campaign state from DB ─────────────────────────────
        try:
            campaign = await db.campaigns.find_one({"_id": ObjectId(campaign_id)})
        except Exception as e:
            logger.error(f"schedule_campaign: DB fetch error for {campaign_id}: {e}")
            await asyncio.sleep(30)
            continue

        if not campaign:
            logger.warning(f"schedule_campaign: campaign {campaign_id} not found — stopping loop.")
            return

        status = campaign.get("status")
        if status != "active":
            logger.info(f"schedule_campaign: {campaign_id} status='{status}' — stopping loop.")
            return

        # ── 2. Run one full dispatch cycle ────────────────────────────────────
        logger.info(f"schedule_campaign: dispatching '{campaign.get('name')}' ({campaign_id})")
        try:
            await dispatch_campaign(campaign)
        except asyncio.CancelledError:
            logger.info(f"schedule_campaign: task for {campaign_id} was cancelled.")
            return
        except Exception as e:
            logger.error(f"schedule_campaign: dispatch error for {campaign_id}: {e}", exc_info=True)
            # Don't stop the loop on a dispatch error — wait then retry
            await asyncio.sleep(60)
            continue

        # ── 3. Check status again after dispatch (may have been stopped mid-run) ──
        try:
            refreshed = await db.campaigns.find_one({"_id": ObjectId(campaign_id)}, {"status": 1})
        except Exception:
            refreshed = None

        if not refreshed or refreshed.get("status") != "active":
            logger.info(f"schedule_campaign: {campaign_id} stopped/paused after dispatch — exiting loop.")
            return

        # ── 4. Wait repeat_interval before next cycle ─────────────────────────
        repeat_interval = int(campaign.get("repeat_interval", 0))
        if repeat_interval <= 0:
            # No repeat configured — run once and stop
            logger.info(f"schedule_campaign: '{campaign.get('name')}' has no repeat interval — ran once, done.")
            await db.campaigns.update_one(
                {"_id": ObjectId(campaign_id)},
                {"$set": {"status": "stopped"}}
            )
            return

        logger.info(
            f"schedule_campaign: '{campaign.get('name')}' cycle done — "
            f"next run in {repeat_interval}s"
        )
        try:
            await asyncio.sleep(repeat_interval)
        except asyncio.CancelledError:
            logger.info(f"schedule_campaign: sleep for {campaign_id} was cancelled.")
            return
