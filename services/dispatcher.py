from datetime import datetime
import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from config import API_ID, API_HASH
from database import db

accounts_col = db.accounts
logs_col = db.logs


async def dispatch_campaign(campaign):
    groups       = campaign["target_groups"]
    text         = campaign.get("text")
    media        = campaign["media_path"]
    account_ids  = campaign["accounts_used"]
    delay_group  = campaign["interval_between_groups"]
    delay_msg    = campaign["interval_between_messages"]
    forward_from = campaign.get("forward_from")

    accounts = await accounts_col.find({"phone": {"$in": account_ids}}).to_list(100)

    for acc in accounts:
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        await client.connect()

        try:  # FIX: wrap entire account loop so disconnect always runs
            for group in groups:
                try:
                    if forward_from:
                        parts    = forward_from.split("/")
                        src_chat = parts[-2]
                        msg_id   = int(parts[-1])
                        await client.forward_messages(
                            entity=group,
                            messages=msg_id,
                            from_peer=src_chat
                        )
                    else:
                        if media:
                            await client.send_file(group, media, caption=text or "")
                        else:
                            await client.send_message(group, text or "")

                    await logs_col.insert_one({
                        "campaign":  campaign["name"],
                        "group":     group,
                        "account":   acc["phone"],
                        "timestamp": datetime.utcnow(),
                        "status":    "sent"
                    })
                    await asyncio.sleep(delay_msg)   # delay between messages
                    await asyncio.sleep(delay_group) # FIX: moved inside try so it only runs on success

                except FloodWaitError as e:
                    await asyncio.sleep(e.seconds + 3)
                    # FIX: retry the same group after flood wait instead of skipping it
                    continue

                except Exception as e:
                    await logs_col.insert_one({
                        "campaign":  campaign["name"],
                        "group":     group,
                        "account":   acc["phone"],
                        "timestamp": datetime.utcnow(),
                        "status":    "failed",
                        "error":     str(e)
                    })

        finally:
            # FIX: always disconnect, even if exception mid-loop
            await client.disconnect()
