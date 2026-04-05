import asyncio
import io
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


async def _download_media_bytes(file_id: str) -> bytes | None:
    """
    Download a file from Telegram using the Bot API file_id.
    Returns raw bytes, or None on failure.

    We use httpx (pure async, no bot instance needed) to call the
    Bot API getFile + download endpoints directly.
    Uses the BOT_TOKEN from config.
    """
    import os
    import httpx

    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        logger.error("BOT_TOKEN not set — cannot download media")
        return None

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            # Step 1: resolve file_id → file_path
            resp = await client.get(
                f"https://api.telegram.org/bot{bot_token}/getFile",
                params={"file_id": file_id},
            )
            data = resp.json()
            if not data.get("ok"):
                logger.error(f"getFile failed for {file_id[:30]}: {data}")
                return None

            file_path = data["result"]["file_path"]

            # Step 2: download the actual bytes
            dl = await client.get(
                f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
            )
            return dl.content

    except Exception as e:
        logger.error(f"_download_media_bytes error: {e}")
        return None


async def dispatch_campaign(campaign):
    """
    Send a campaign to all its target groups using the assigned accounts.
    Checks campaign status in DB before each group send — halts immediately
    if status becomes 'paused' or 'stopped'.

    Media handling: media_path stores the Bot API file_id. We download it
    fresh to an in-memory BytesIO before each dispatch cycle so that Koyeb's
    ephemeral filesystem (which resets on every redeploy) is never an issue.
    """
    groups       = campaign["target_groups"]
    text         = campaign.get("text", "")
    media_id     = campaign.get("media_path")   # Bot API file_id or None
    account_ids  = campaign["accounts_used"]
    delay_group  = int(campaign.get("interval_between_groups", 10))
    delay_msg    = int(campaign.get("interval_between_messages", 15))
    forward_from = campaign.get("forward_from")
    campaign_id  = campaign["_id"]

    # ── Download media once per cycle into memory ─────────────────────────────
    media_bytes = None
    if media_id and not forward_from:
        # Strip any legacy local path prefix (e.g. "media_cache/AgAC...jpg")
        # so old campaigns with a path also work
        raw_id = media_id
        if "/" in media_id:
            # extract the file_id part from "media_cache/<file_id>.<ext>"
            raw_id = media_id.rsplit("/", 1)[-1]   # "<file_id>.<ext>"
            raw_id = raw_id.rsplit(".", 1)[0]       # "<file_id>"

        logger.info(f"[{campaign['name']}] Downloading media for this cycle...")
        media_bytes = await _download_media_bytes(raw_id)
        if media_bytes:
            logger.info(f"[{campaign['name']}] Media downloaded ({len(media_bytes)} bytes)")
        else:
            logger.warning(f"[{campaign['name']}] Media download failed — will send text only")

    # ── Resolve accounts ──────────────────────────────────────────────────────
    if account_ids == "/all":
        accounts = await accounts_col.find(
            {"owner_id": campaign["owner_id"]}
        ).to_list(100)
    else:
        phones = (
            [p.strip() for p in account_ids.split(",") if p.strip()]
            if isinstance(account_ids, str)
            else (account_ids if isinstance(account_ids, list) else [])
        )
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

                # ── Status check before every send ────────────────────────────
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current:
                    logger.warning(f"[{campaign['name']}] Deleted mid-run, stopping.")
                    return
                if current.get("status") in ("paused", "stopped"):
                    logger.info(f"[{campaign['name']}] Status '{current['status']}' — halting.")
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
                    elif media_bytes:
                        # Use a fresh BytesIO each send (Telethon consumes the stream)
                        await client.send_file(
                            group,
                            io.BytesIO(media_bytes),
                            caption=text,
                        )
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
