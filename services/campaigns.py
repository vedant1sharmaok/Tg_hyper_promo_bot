from database import db, delete_campaign_all_dbs
from datetime import datetime
from bson import ObjectId

campaigns_col = db.campaigns


async def save_campaign(
    owner_id, name, text, media_path, target_groups, accounts_used,
    delay_group, delay_msg, repeat_interval: int = 0,
    forward_from: str | None = None,
    forwarded_from: str | None = None,
    forwarded_msg_id: int | None = None,
    media_type: str | None = None,
    buttons: list | None = None,
    auto_reply_message: str = "",
    auto_reply_enabled: bool = False,
    watermark_bot_username: str = "",
    watermark_updates_channel: str = "",
    per_account_groups: dict | None = None,  # Item 8: {phone: [groups]}
):
    doc = {
        "owner_id":                  owner_id,
        "name":                      name,
        "text":                      text,
        "media_path":                media_path,
        "target_groups":             target_groups,
        "accounts_used":             accounts_used,
        "interval_between_groups":   delay_group,
        "interval_between_messages": delay_msg,
        "repeat_interval":           repeat_interval,
        "forward_from":              forward_from or forwarded_from,
        "forwarded_from":            forwarded_from,
        "forwarded_msg_id":          forwarded_msg_id,
        "media_type":                media_type,
        "buttons":                   buttons or [],
        "auto_reply_message":        auto_reply_message,
        "auto_reply_enabled":        auto_reply_enabled,
        "watermark_bot_username":    watermark_bot_username,
        "watermark_updates_channel": watermark_updates_channel,
        "per_account_groups":        per_account_groups or {},
        "status":                    "active",
        "created_at":                datetime.utcnow(),
        "last_run_at":               datetime.utcnow(),
    }
    result = await campaigns_col.insert_one(doc)
    return result.inserted_id


async def get_user_campaigns(user_id):
    return await campaigns_col.find({"owner_id": user_id}).to_list(100)

async def count_user_campaigns(user_id) -> int:
    return await campaigns_col.count_documents({"owner_id": user_id})

async def update_campaign_status(user_id, name: str, new_status: str):
    await campaigns_col.update_one(
        {"owner_id": user_id, "name": name},
        {"$set": {"status": new_status}}
    )

async def delete_campaign(campaign_id: str):
    await delete_campaign_all_dbs(campaign_id)

async def get_active_campaigns():
    return await campaigns_col.find({"status": "active"}).to_list(200)
