"""
Campaign dispatcher — sends messages via Telethon user accounts.
Supports: plain text, media (photo/video/sticker), inline URL buttons,
forward-from-link, and proper media type routing.
"""
import asyncio
import io
import logging
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import (
    InputMediaUploadedPhoto, InputMediaUploadedDocument,
    DocumentAttributeFilename,
)
from config import API_ID, API_HASH
from database import db

logger       = logging.getLogger("services.dispatcher")
accounts_col = db.accounts
logs_col     = db.logs


async def _download_media_bytes(file_id: str) -> bytes | None:
    import os, httpx
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        logger.error("BOT_TOKEN not set")
        return None
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.get(
                f"https://api.telegram.org/bot{bot_token}/getFile",
                params={"file_id": file_id},
            )
            data = resp.json()
            if not data.get("ok"):
                logger.error(f"getFile failed: {data}")
                return None
            file_path = data["result"]["file_path"]
            dl = await client.get(
                f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
            )
            return dl.content
    except Exception as e:
        logger.error(f"_download_media_bytes error: {e}")
        return None


def _build_telethon_buttons(buttons: list) -> list | None:
    """Convert campaign button dicts to Telethon Button rows."""
    if not buttons:
        return None
    try:
        from telethon.tl.types import KeyboardButtonUrl, KeyboardButtonRow, ReplyInlineMarkup
        rows = []
        for btn in buttons:
            rows.append(KeyboardButtonRow(buttons=[
                KeyboardButtonUrl(text=btn["text"], url=btn["url"])
            ]))
        return rows
    except Exception as e:
        logger.warning(f"_build_telethon_buttons failed: {e}")
        return None


async def dispatch_campaign(campaign):
    groups       = campaign["target_groups"]
    text         = campaign.get("text", "")
    media_id     = campaign.get("media_path")
    media_type   = campaign.get("media_type")
    account_ids  = campaign["accounts_used"]
    delay_group  = int(campaign.get("interval_between_groups", 10))
    delay_msg    = int(campaign.get("interval_between_messages", 15))
    forward_from = campaign.get("forward_from") or campaign.get("forwarded_from")
    campaign_id  = campaign["_id"]
    buttons      = campaign.get("buttons", [])

    # Build button markup
    btn_markup = _build_telethon_buttons(buttons) if buttons else None

    # Download media once per cycle
    media_bytes = None
    if media_id and not forward_from:
        raw_id = media_id
        if "/" in media_id:
            raw_id = media_id.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        logger.info(f"[{campaign['name']}] Downloading media...")
        media_bytes = await _download_media_bytes(raw_id)
        if media_bytes:
            logger.info(f"[{campaign['name']}] Media: {len(media_bytes)} bytes, type={media_type}")
        else:
            logger.warning(f"[{campaign['name']}] Media download failed — text only")

    # Resolve accounts
    if account_ids == "/all":
        accounts = await accounts_col.find({"owner_id": campaign["owner_id"]}).to_list(100)
    else:
        phones = (
            [p.strip() for p in account_ids.split(",") if p.strip()]
            if isinstance(account_ids, str)
            else (account_ids if isinstance(account_ids, list) else [])
        )
        accounts = await accounts_col.find({"phone": {"$in": phones}}).to_list(100)

    if not accounts:
        logger.warning(f"[{campaign['name']}] No accounts found.")
        return

    logger.info(f"[{campaign['name']}] {len(groups)} groups, {len(accounts)} accounts")

    for acc in accounts:
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"[{campaign['name']}] {acc['phone']} not authorized, skip.")
                continue

            for group in groups:
                # Status check
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current or current.get("status") in ("paused", "stopped"):
                    return

                try:
                    if forward_from:
                        # Forward from channel/group post
                        parts    = str(forward_from).strip("/").split("/")
                        src_chat = parts[-2] if len(parts) >= 2 else parts[0]
                        msg_id   = int(parts[-1])
                        await client.forward_messages(entity=group, messages=msg_id, from_peer=src_chat)

                    elif media_bytes:
                        bio = io.BytesIO(media_bytes)
                        bio.name = f"media.{_ext_for_type(media_type)}"

                        if media_type == "photo":
                            # Send as photo (not document)
                            await client.send_file(
                                group,
                                file=io.BytesIO(media_bytes),
                                caption=text or None,
                                force_document=False,
                                buttons=btn_markup,
                            )
                        elif media_type in ("video", "animation", "gif"):
                            await client.send_file(
                                group,
                                file=io.BytesIO(media_bytes),
                                caption=text or None,
                                force_document=False,
                                buttons=btn_markup,
                            )
                        elif media_type == "sticker":
                            await client.send_file(
                                group,
                                file=io.BytesIO(media_bytes),
                                force_document=False,
                            )
                            if text:
                                await client.send_message(group, text, buttons=btn_markup)
                        else:
                            # document / audio / voice — send as file
                            await client.send_file(
                                group,
                                file=io.BytesIO(media_bytes),
                                caption=text or None,
                                force_document=True,
                                buttons=btn_markup,
                            )

                    elif text:
                        await client.send_message(group, text, buttons=btn_markup, link_preview=False)

                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "success",
                    })
                    logger.info(f"[{campaign['name']}] OK -> @{group} via {acc['phone']}")
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except FloodWaitError as e:
                    logger.warning(f"[{campaign['name']}] FloodWait {e.seconds}s on @{group}")
                    await asyncio.sleep(e.seconds + 5)

                except asyncio.CancelledError:
                    raise

                except Exception as e:
                    logger.error(f"[{campaign['name']}] FAIL @{group}: {e}")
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
            raise
        except Exception as e:
            logger.error(f"[{campaign['name']}] Account {acc['phone']} error: {e}")
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass


def _ext_for_type(media_type: str | None) -> str:
    return {
        "photo": "jpg",
        "video": "mp4",
        "animation": "mp4",
        "gif": "gif",
        "sticker": "webp",
        "audio": "mp3",
        "voice": "ogg",
        "document": "bin",
    }.get(media_type or "document", "bin")
