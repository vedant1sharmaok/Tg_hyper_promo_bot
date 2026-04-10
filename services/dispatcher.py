import asyncio
import io
import logging
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import KeyboardButtonRow, KeyboardButtonUrl
from config import API_ID, API_HASH
from database import db

logger       = logging.getLogger("services.dispatcher")
accounts_col = db.accounts
logs_col     = db.logs


async def _download_media_bytes(file_id: str) -> bytes | None:
    import os, httpx
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        logger.error("BOT_TOKEN not set — cannot download media")
        return None
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.get(
                f"https://api.telegram.org/bot{bot_token}/getFile",
                params={"file_id": file_id},
            )
            data = resp.json()
            if not data.get("ok"):
                logger.error(f"getFile failed for {file_id[:30]}: {data}")
                return None
            file_path = data["result"]["file_path"]
            dl = await client.get(
                f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
            )
            return dl.content
    except Exception as e:
        logger.error(f"_download_media_bytes error: {e}")
        return None


def _build_telethon_buttons(buttons: list[dict]):
    """
    Convert campaign button dicts to Telethon inline keyboard rows.
    Each button: {"text": "...", "url": "...", "color": "green"}
    Returns a list of KeyboardButtonRow for use in send_file/send_message.
    """
    if not buttons:
        return None
    rows = []
    for btn in buttons:
        text = btn.get("text", "Button")
        url  = btn.get("url", "https://t.me/")
        rows.append(KeyboardButtonRow(buttons=[KeyboardButtonUrl(text=text, url=url)]))
    return rows


async def dispatch_campaign(campaign):
    """
    Send a campaign to all its target groups using the assigned accounts.

    Fixes applied:
    - groups list validated before use — prevents 'list index out of range'
    - media sent as correct original type with proper file extension
    - buttons attached via Telethon KeyboardButtonRow (not Bot API)
    - forward campaign uses stored forwarded_from + forwarded_msg_id directly
    - auto-reply sent to the message that was just sent
    - watermark re-checked on every account before sending
    """
    groups       = campaign.get("target_groups", [])
    text         = campaign.get("text", "")
    media_id     = campaign.get("media_path")
    media_type   = campaign.get("media_type")
    account_ids  = campaign["accounts_used"]
    delay_group  = int(campaign.get("interval_between_groups", 10))
    delay_msg    = int(campaign.get("interval_between_messages", 15))
    campaign_id  = campaign["_id"]
    buttons      = campaign.get("buttons", [])
    auto_reply_msg     = campaign.get("auto_reply_message", "")
    auto_reply_enabled = campaign.get("auto_reply_enabled", False)

    # Forward campaign fields — stored as separate fields, not re-parsed from URL
    forwarded_from   = campaign.get("forwarded_from")   # channel username e.g. "mychannel"
    forwarded_msg_id = campaign.get("forwarded_msg_id") # int message id

    # Validate groups list — fixes "list index out of range"
    if not groups or not isinstance(groups, list):
        logger.warning(f"[{campaign['name']}] No valid target groups — skipping.")
        return

    # Download media once per cycle into memory
    media_bytes = None
    if media_id and not forwarded_from:
        raw_id = media_id
        if "/" in media_id:
            raw_id = media_id.rsplit("/", 1)[-1]
            raw_id = raw_id.rsplit(".", 1)[0]
        logger.info(f"[{campaign['name']}] Downloading media for this cycle...")
        media_bytes = await _download_media_bytes(raw_id)
        if media_bytes:
            logger.info(f"[{campaign['name']}] Media downloaded ({len(media_bytes)} bytes)")
        else:
            logger.warning(f"[{campaign['name']}] Media download failed — will send text only")

    # Build Telethon inline buttons once
    tl_buttons = _build_telethon_buttons(buttons) if buttons else None

    # Resolve accounts
    if account_ids == "/all":
        accounts = await accounts_col.find({"owner_id": campaign["owner_id"]}).to_list(100)
    else:
        phones = (
            [p.strip() for p in account_ids.split(",") if p.strip()]
            if isinstance(account_ids, str)
            else (account_ids if isinstance(account_ids, list) else [])
        )
        if not phones:
            logger.warning(f"[{campaign['name']}] No valid account phones parsed.")
            return
        accounts = await accounts_col.find({"phone": {"$in": phones}}).to_list(100)

    if not accounts:
        logger.warning(f"[{campaign['name']}] No accounts found in DB.")
        return

    logger.info(f"[{campaign['name']}] Starting — {len(groups)} groups, {len(accounts)} accounts")

    for acc in accounts:
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"[{campaign['name']}] Account {acc['phone']} not authorized, skipping.")
                continue

            # Item 7: re-apply watermark before this account's send cycle
            await _apply_account_watermark(client, campaign)

            for group in groups:
                if not group:
                    continue

                # Status check before every send — halts on pause/stop
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current:
                    logger.warning(f"[{campaign['name']}] Deleted mid-run, stopping.")
                    return
                if current.get("status") in ("paused", "stopped"):
                    logger.info(f"[{campaign['name']}] Status '{current['status']}' — halting.")
                    return

                try:
                    sent = None

                    if forwarded_from and forwarded_msg_id:
                        # Forward campaign: forward as-is using stored fields directly
                        fwd_msgs = await client.forward_messages(
                            entity=group,
                            messages=int(forwarded_msg_id),
                            from_peer=forwarded_from,
                        )
                        # Auto-reply to the forwarded message
                        if auto_reply_enabled and auto_reply_msg and fwd_msgs:
                            fwd_id = fwd_msgs[0].id if isinstance(fwd_msgs, list) else fwd_msgs.id
                            await asyncio.sleep(1)
                            await client.send_message(group, auto_reply_msg, reply_to=fwd_id)

                    elif media_bytes:
                        # Send media as its correct original type
                        ext_map = {
                            "photo":     ".jpg",
                            "video":     ".mp4",
                            "animation": ".gif",
                            "sticker":   ".webp",
                            "audio":     ".mp3",
                            "voice":     ".ogg",
                            "document":  ".bin",
                        }
                        ext = ext_map.get(media_type or "photo", ".jpg")
                        buf = io.BytesIO(media_bytes)
                        buf.name = f"media{ext}"

                        # force_document=True only for files that must not be re-compressed
                        force_document = media_type in ("document", "audio", "voice")
                        sent = await client.send_file(
                            group,
                            buf,
                            caption=text,
                            buttons=tl_buttons,
                            force_document=force_document,
                        )
                        if auto_reply_enabled and auto_reply_msg and sent:
                            await asyncio.sleep(1)
                            await client.send_message(group, auto_reply_msg, reply_to=sent.id)

                    else:
                        sent = await client.send_message(
                            group, text, buttons=tl_buttons, link_preview=False
                        )
                        if auto_reply_enabled and auto_reply_msg and sent:
                            await asyncio.sleep(1)
                            await client.send_message(group, auto_reply_msg, reply_to=sent.id)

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


async def _apply_account_watermark(client, campaign):
    """
    Item 7: Before each account's send cycle, verify and re-apply the
    bot username + updates channel username into the account bio.
    Only runs if the campaign has watermark settings configured.
    """
    try:
        bot_uname     = campaign.get("watermark_bot_username", "")
        updates_uname = campaign.get("watermark_updates_channel", "")
        if not bot_uname and not updates_uname:
            return

        from telethon.tl.functions.account import UpdateProfileRequest
        me  = await client.get_me()
        bio = me.about or ""

        new_bio = bio
        if bot_uname and f"@{bot_uname}" not in bio:
            new_bio = f"{bio} @{bot_uname}".strip()
        if updates_uname and f"@{updates_uname}" not in new_bio:
            new_bio = f"{new_bio} @{updates_uname}".strip()

        if new_bio != bio:
            await client(UpdateProfileRequest(about=new_bio[:70]))
            logger.info(f"Watermark applied to account {me.phone}")
    except Exception as e:
        logger.warning(f"Watermark apply failed: {e}")
