import asyncio
from typing import List
from database.db import get_all_active_campaigns, get_campaign_by_id
from services.accounts import get_accounts_for_campaign
from services.sender import send_message_with_account

# Preserved: resume on startup
async def schedule_existing_campaigns():
    campaigns = await get_all_active_campaigns()
    for c in campaigns:
        # fire-and-forget each campaign
        asyncio.create_task(schedule_campaign(c["id"]))

# Preserved: run a single campaign
async def schedule_campaign(campaign_id: int):
    campaign = await get_campaign_by_id(campaign_id)
    if not campaign:
        return

    text: str = campaign["text"]
    media = campaign.get("media")  # Telegram file_id or None
    delay_groups: int = int(campaign.get("delay_groups", 10))
    delay_messages: int = int(campaign.get("delay_messages", 15))

    # groups may be list or comma-separated string; normalize
    groups_raw = campaign["groups"]
    if isinstance(groups_raw, str):
        groups: List[str] = [g.strip().lstrip("@") for g in groups_raw.split(",") if g.strip()]
    else:
        groups = [g.strip().lstrip("@") for g in groups_raw]

    accounts = await get_accounts_for_campaign(campaign_id)
    if not accounts:
        print(f"[campaign:{campaign_id}] No accounts available.")
        return

    for group in groups:
        for acc in accounts:
            try:
                await send_message_with_account(
                    session_string=acc["session_string"],
                    target_username=group,
                    text=text,
                    media_file_id=media
                )
            except Exception as e:
                print(f"[campaign:{campaign_id}] send error in @{group} with acc {acc.get('id')} -> {e}")
            await asyncio.sleep(delay_messages)
        await asyncio.sleep(delay_groups)
  
