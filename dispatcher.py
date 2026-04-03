# dispatcher.py — full fixed file

import asyncio
from datetime import datetime
from telethon import TelegramClient           # FIX: async import, not telethon.sync
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from config import API_ID, API_HASH
from database import db

accounts_col = db.accounts
logs_col     = db.logs


async def dispatch_campaign(campaign):
    groups       = campaign["target_groups"]
    text         = campaign.get("text", "")
    media        = campaign.get("media_path")
    account_ids  = campaign["accounts_used"]        # list of phones or "/all"
    delay_group  = campaign["interval_between_groups"]
    delay_msg    = campaign["interval_between_messages"]
    forward_from = campaign.get("forward_from")

    # FIX: query by phone (string), not _id — accounts_used stores phone numbers
    if account_ids == "/all":
        accounts = await accounts_col.find(
            {"owner_id": campaign["owner_id"]}
        ).to_list(100)
    else:
        phones = [p.strip() for p in account_ids.split(",") if p.strip()]
        accounts = await accounts_col.find(
            {"phone": {"$in": phones}}
        ).to_list(100)

    if not accounts:
        print(f"[{campaign['name']}] No accounts found.")
        return

    for acc in accounts:
        # FIX: async TelegramClient instead of sync
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        await client.connect()

        try:
            if not await client.is_user_authorized():
                print(f"[{campaign['name']}] Account {acc['phone']} not authorized, skipping.")
                continue

            for group in groups:
                try:
                    if forward_from:
                        parts    = forward_from.split("/")
                        src_chat = parts[-2]
                        msg_id   = int(parts[-1])
                        await client.forward_messages(
                            entity=group, messages=msg_id, from_peer=src_chat
                        )
                    elif media:
                        await client.send_file(group, media, caption=text)
                    else:
                        await client.send_message(group, text)

                    # FIX: correct log for success (was logging "failed" status on success)
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "success"
                    })
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except FloodWaitError as e:
                    print(f"[{campaign['name']}] FloodWait {e.seconds}s on {group}")
                    await asyncio.sleep(e.seconds + 3)

                except Exception as e:
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "failed",
                        "error":         str(e)
                    })

        finally:
            await client.disconnect()    # FIX: always disconnect
