"""
Campaign dispatcher.

Two sending paths:
1. BOT API path  — used when campaign has inline URL buttons, so styled colors work.
2. TELETHON path — used for media sends and plain text without buttons.

Styled button colors (blue/green/red) only work via Bot API, not MTProto.
"""
import asyncio
import io
import logging
import os
import httpx
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from config import API_ID, API_HASH
from database import db

logger       = logging.getLogger("services.dispatcher")
accounts_col = db.accounts
logs_col     = db.logs


# ── Media download ────────────────────────────────────────────────────────────

async def _download_media_bytes(file_id: str) -> bytes | None:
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


# ── Bot API send (styled buttons) ─────────────────────────────────────────────

async def _botapi_send(
    chat_id: int | str,
    text: str,
    buttons: list[dict],
    media_id: str | None,
    media_type: str | None,
    bot_token: str,
) -> bool:
    """
    Send via raw Bot API so the 'style' field is honored.
    Returns True on success.
    """
    from utils.styled_buttons import campaign_buttons_to_styled_rows, build_styled_keyboard

    styled_rows = campaign_buttons_to_styled_rows(buttons)
    reply_markup = {"inline_keyboard": build_styled_keyboard(styled_rows)}
    base = f"https://api.telegram.org/bot{bot_token}"

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if media_id and media_type == "photo":
                payload = {
                    "chat_id":      chat_id,
                    "photo":        media_id,
                    "caption":      text or "",
                    "parse_mode":   "HTML",
                    "reply_markup": reply_markup,
                }
                resp = await client.post(f"{base}/sendPhoto", json=payload)
            elif media_id and media_type in ("video", "animation"):
                payload = {
                    "chat_id":      chat_id,
                    "video":        media_id,
                    "caption":      text or "",
                    "parse_mode":   "HTML",
                    "reply_markup": reply_markup,
                }
                resp = await client.post(f"{base}/sendVideo", json=payload)
            elif media_id and media_type == "document":
                payload = {
                    "chat_id":      chat_id,
                    "document":     media_id,
                    "caption":      text or "",
                    "parse_mode":   "HTML",
                    "reply_markup": reply_markup,
                }
                resp = await client.post(f"{base}/sendDocument", json=payload)
            else:
                payload = {
                    "chat_id":                  chat_id,
                    "text":                     text or "",
                    "parse_mode":               "HTML",
                    "reply_markup":             reply_markup,
                    "disable_web_page_preview": True,
                }
                resp = await client.post(f"{base}/sendMessage", json=payload)

            data = resp.json()
            if data.get("ok"):
                return True
            logger.warning(f"Bot API send failed for {chat_id}: {data.get('description')}")
            return False
    except Exception as e:
        logger.error(f"_botapi_send error: {e}")
        return False


# ── Telethon send (media / no buttons) ───────────────────────────────────────

async def _telethon_send(
    client: TelegramClient,
    group: str,
    text: str,
    media_bytes: bytes | None,
    media_type: str | None,
    acc_is_premium: bool = False,   # Item 9: TG premium flag for the sending account
) -> None:
    """Send via Telethon user account (no styled buttons).
    Item 9: premium accounts send text as-is (preserving premium emoji);
    non-premium accounts have custom emoji tags stripped to avoid broken rendering.
    """
    from utils.premium_emoji import strip_premium_emojis
    safe_text = text if acc_is_premium else strip_premium_emojis(text or "")

    if media_bytes:
        bio = io.BytesIO(media_bytes)
        bio.name = f"media.{_ext_for_type(media_type)}"
        if media_type == "sticker":
            await client.send_file(group, file=io.BytesIO(media_bytes), force_document=False)
            if safe_text:
                await client.send_message(group, safe_text, link_preview=False)
        elif media_type in ("document", "audio", "voice"):
            await client.send_file(
                group, file=io.BytesIO(media_bytes),
                caption=safe_text or None, force_document=True,
            )
        else:
            await client.send_file(
                group, file=io.BytesIO(media_bytes),
                caption=safe_text or None, force_document=False,
            )
    elif safe_text:
        await client.send_message(group, safe_text, link_preview=False)


# ── Main dispatcher ───────────────────────────────────────────────────────────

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

    bot_token    = os.getenv("BOT_TOKEN")
    has_buttons  = bool(buttons)

    # Download media bytes for Telethon path (only when no buttons)
    media_bytes = None
    if media_id and not forward_from and not has_buttons:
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

    logger.info(
        f"[{campaign['name']}] {len(groups)} groups, {len(accounts)} accounts, "
        f"buttons={has_buttons}, path={'botapi' if has_buttons else 'telethon'}"
    )

    for acc in accounts:
        # ── Bot API path: styled buttons ──────────────────────────────────────
        if has_buttons and bot_token:
            for group in groups:
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current or current.get("status") in ("paused", "stopped"):
                    return

                # Resolve @username to numeric chat_id via Bot API
                try:
                    target = f"@{group}" if not group.startswith("@") else group
                    ok = await _botapi_send(
                        chat_id=target,
                        text=text,
                        buttons=buttons,
                        media_id=media_id,
                        media_type=media_type,
                        bot_token=bot_token,
                    )
                    status_val = "success" if ok else "failed"
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        status_val,
                    })
                    if ok:
                        logger.info(f"[{campaign['name']}] (BotAPI) OK -> @{group}")
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"[{campaign['name']}] (BotAPI) FAIL @{group}: {e}")
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "failed",
                        "error":         str(e),
                    })
            continue  # next account

        # ── Telethon path: user accounts (no buttons / forward) ───────────────
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"[{campaign['name']}] {acc['phone']} not authorized, skip.")
                continue

            for group in groups:
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current or current.get("status") in ("paused", "stopped"):
                    return

                try:
                    if forward_from:
                        parts    = str(forward_from).strip("/").split("/")
                        src_chat = parts[-2] if len(parts) >= 2 else parts[0]
                        msg_id   = int(parts[-1])
                        await client.forward_messages(
                            entity=group, messages=msg_id, from_peer=src_chat
                        )
                    else:
                        # Item 9: check if this account has Telegram Premium
                        acc_premium = acc.get("tg_premium", False)
                        if not isinstance(acc_premium, bool):
                            # Auto-detect: query the account's own User object
                            try:
                                me = await client.get_me()
                                acc_premium = bool(getattr(me, "premium", False))
                            except Exception:
                                acc_premium = False
                        await _telethon_send(client, group, text, media_bytes, media_type, acc_premium)

                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": campaign["owner_id"],
                        "timestamp":     datetime.utcnow(),
                        "status":        "success",
                    })
                    logger.info(f"[{campaign['name']}] (Telethon) OK -> @{group} via {acc['phone']}")
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except FloodWaitError as e:
                    logger.warning(f"[{campaign['name']}] FloodWait {e.seconds}s on @{group}")
                    await asyncio.sleep(e.seconds + 5)

                except asyncio.CancelledError:
                    raise

                except Exception as e:
                    logger.error(f"[{campaign['name']}] (Telethon) FAIL @{group}: {e}")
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
        "photo":     "jpg",
        "video":     "mp4",
        "animation": "mp4",
        "gif":       "gif",
        "sticker":   "webp",
        "audio":     "mp3",
        "voice":     "ogg",
        "document":  "bin",
    }.get(media_type or "document", "bin")
