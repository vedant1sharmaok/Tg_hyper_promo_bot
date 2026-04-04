import asyncio
import logging
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from config import API_ID, API_HASH
from database import db

logger       = logging.getLogger("services.dispatcher")
accounts_col = db.accounts
logs_col     = db.logs


async def dispatch_campaign(campaign):
    """
    Send a campaign to all its target groups using the assigned accounts.
    Checks campaign status in DB before each group — stops immediately if
    status is changed to 'paused' or 'stopped' while running.
    """
    groups       = campaign["target_groups"]
    text         = campaign.get("text", "")
    media        = campaign.get("media_path")
    account_ids  = campaign["accounts_used"]
    delay_group  = int(campaign.get("interval_between_groups", 10))
    delay_msg    = int(campaign.get("interval_between_messages", 15))
    forward_from = campaign.get("forward_from")
    campaign_id  = campaign["_id"]

    # Resolve accounts list
    if account_ids == "/all":
        accounts = await accounts_col.find(
            {"owner_id": campaign["owner_id"]}
        ).to_list(100)
    else:
        if isinstance(account_ids, str):
            phones = [p.strip() for p in account_ids.split(",") if p.strip()]
        elif isinstance(account_ids, list):
            phones = account_ids
        else:
            phones = []

        if not phones:
            logger.warning(f"[{campaign['name']}] No valid account phones parsed.")
            return

        accounts = await accounts_col.find(
            {"phone": {"$in": phones}}
        ).to_list(100)

    if not accounts:
        logger.warning(f"[{campaign['name']}] No accounts found in DB.")
        return

    logger.info(f"[{campaign['name']}] Starting — {len(groups)} groups, {len(accounts)} accounts")

    for acc in accounts:
        client = TelegramClient(
            StringSession(acc["session_string"]), API_ID, API_HASH
        )
        try:
            await client.connect()

            if not await client.is_user_authorized():
                logger.warning(f"[{campaign['name']}] Account {acc['phone']} not authorized, skipping.")
                continue

            for group in groups:

                # ── Status check before every group send ──────────────────────
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current:
                    logger.warning(f"[{campaign['name']}] Campaign deleted mid-run, stopping.")
                    return
                if current.get("status") in ("paused", "stopped"):
                    logger.info(f"[{campaign['name']}] Status is '{current['status']}', halting dispatch.")
                    return
                # ─────────────────────────────────────────────────────────────

                try:
                    if forward_from:
                        parts    = forward_from.strip("/").split("/")
                        src_chat = parts[-2]
                        msg_id   = int(parts[-1])
                        await client.forward_messages(
                            entity=group, messages=msg_id, from_peer=src_chat
                        )
                    elif media:
                        await client.send_file(group, media, caption=text)
                    else:
                        await client.send_message(group, text)

                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "success",
                    })
                    logger.info(f"[{campaign['name']}] ✅ Sent to @{group} via {acc['phone']}")
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except FloodWaitError as e:
                    logger.warning(f"[{campaign['name']}] FloodWait {e.seconds}s on @{group}")
                    await asyncio.sleep(e.seconds + 5)

                except asyncio.CancelledError:
                    logger.info(f"[{campaign['name']}] Task cancelled during @{group} send.")
                    raise

                except Exception as e:
                    logger.error(f"[{campaign['name']}] ❌ Failed @{group}: {e}")
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "failed",
                        "error":         str(e),
                    })

        except asyncio.CancelledError:
            logger.info(f"[{campaign['name']}] Dispatch task was cancelled.")
            raise

        except Exception as e:
            logger.error(f"[{campaign['name']}] Account {acc['phone']} connection error: {e}")
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
