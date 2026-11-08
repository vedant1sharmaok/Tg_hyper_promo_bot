import asyncio
import io
import logging
import os
import re
from datetime import datetime
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import KeyboardButtonRow, KeyboardButtonUrl
from config import API_ID, API_HASH
from database import db, add_free_usage_seconds, get_free_tier_settings
from utils.premium_emoji import strip_premium_emojis
from utils.html_entities import TelethonHtml, has_custom_emoji

# Campaign text is the USER's content, sent by the user's own account. It must reach the groups
# exactly as written: their custom emoji keep their own ids, plain emoji are NOT swapped for the
# bot's emoji style (that conversion is only for the bot's own messages).
_PM        = TelethonHtml(keep_custom=True)
_PM_NO_CUSTOM = TelethonHtml(keep_custom=False)
_REFUSED = ("emoji", "entities", "unsupported", "document", "premium")
from utils.message_bag import MessageBag

logger       = logging.getLogger("services.dispatcher")
accounts_col = db.accounts
logs_col     = db.logs


async def _download_media_bytes(file_id: str) -> bytes | None:
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        logger.error("BOT_TOKEN not set")
        return None
    try:
        import httpx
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
            dl = await client.get(f"https://api.telegram.org/file/bot{bot_token}/{file_path}")
            return dl.content
    except Exception as e:
        logger.error(f"_download_media_bytes error: {e}")
        return None


def _build_telethon_buttons(buttons: list[dict]):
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
    Dispatch a campaign to all target groups.
    Item 2:  tracks free usage time and stops when monthly limit reached.
    Item 8:  per_account_groups — each account sends to its own group list.
    Item 9:  parse_mode='html' supports premium emoji tags.
    Item 14: updates last_run_at on every cycle.
    """
    groups       = campaign.get("target_groups", [])
    raw_text     = campaign.get("text", "")
    text         = raw_text            # untouched user content (see _PM above)
    media_id     = campaign.get("media_path")
    media_type   = campaign.get("media_type")
    account_ids  = campaign["accounts_used"]
    delay_group  = int(campaign.get("interval_between_groups", 10))
    delay_msg    = int(campaign.get("interval_between_messages", 15))
    campaign_id  = campaign["_id"]
    buttons      = campaign.get("buttons", [])
    auto_reply_msg     = campaign.get("auto_reply_message", "")
    auto_reply_enabled = campaign.get("auto_reply_enabled", False)
    forwarded_from   = campaign.get("forwarded_from")
    forwarded_msg_id = campaign.get("forwarded_msg_id")
    per_account_groups = campaign.get("per_account_groups", {})  # Item 8
    owner_id = campaign.get("owner_id")

    if not groups or not isinstance(groups, list):
        logger.warning(f"[{campaign['name']}] No valid target groups.")
        return

    # Item 14: stamp last_run_at
    try:
        await db.campaigns.update_one(
            {"_id": campaign_id},
            {"$set": {"last_run_at": datetime.utcnow()}}
        )
    except Exception: pass

    # Download media once
    media_bytes = None
    if media_id and not forwarded_from:
        raw_id = media_id
        if "/" in media_id:
            raw_id = media_id.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        media_bytes = await _download_media_bytes(raw_id)
        if not media_bytes:
            logger.warning(f"[{campaign['name']}] Media download failed — text only")

    # Multi-message campaign: pre-download each message's media once, rotate randomly per group
    multi_msgs = campaign.get("messages") or []
    is_multi   = campaign.get("campaign_type") == "multi" and len(multi_msgs) > 0
    multi_media: dict[str, bytes | None] = {}
    bag = None
    if is_multi:
        for m in multi_msgs:
            fid = m.get("media_path")
            if fid and fid not in multi_media:
                raw_fid = fid.rsplit("/", 1)[-1].rsplit(".", 1)[0] if "/" in fid else fid
                multi_media[fid] = await _download_media_bytes(raw_fid)
        bag = MessageBag(multi_msgs)

    tl_buttons = _build_telethon_buttons(buttons) if buttons else None

    # Resolve accounts
    if account_ids == "/all":
        accounts = await accounts_col.find({"owner_id": owner_id}).to_list(100)
    else:
        phones = (
            [p.strip() for p in account_ids.split(",") if p.strip()]
            if isinstance(account_ids, str) else
            (account_ids if isinstance(account_ids, list) else [])
        )
        if not phones:
            logger.warning(f"[{campaign['name']}] No account phones.")
            return
        accounts = await accounts_col.find({"owner_id": owner_id, "phone": {"$in": phones}}).to_list(100)

    # accounts frozen (premium expired) or marked dead are skipped
    accounts = [a for a in accounts if a.get("active", True) is not False]

    if not accounts:
        logger.warning(f"[{campaign['name']}] No accounts in DB.")
        return

    # Item 2: check free tier before starting
    user = await db.users.find_one({"telegram_id": owner_id})
    is_premium = bool(user and user.get("is_premium")) if user else False
    is_admin_user = owner_id in (await _get_admins())

    logger.info(f"[{campaign['name']}] Starting — {len(groups)} groups, {len(accounts)} accounts")
    cycle_start = datetime.utcnow()

    for acc in accounts:
        # Item 8: use per-account group list if available, else use global list
        phone = acc.get("phone", "")
        acc_groups = per_account_groups.get(phone, groups) if per_account_groups else groups
        if not acc_groups:
            acc_groups = groups

        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"[{campaign['name']}] {acc['phone']} not authorized.")
                from database import set_account_active
                await set_account_active(owner_id, acc["phone"], False, "session expired")
                continue

            # watermark is for free users only - premium users and admins are exempt
            if not is_premium and not is_admin_user:
                await _apply_account_watermark(client, campaign)

            for group in acc_groups:
                if not group:
                    continue

                # Status check
                current = await db.campaigns.find_one({"_id": campaign_id}, {"status": 1})
                if not current:
                    return
                if current.get("status") in ("paused", "stopped"):
                    return

                # Item 2: free tier time check
                if not is_premium and not is_admin_user:
                    stopped = await _check_free_tier_limit(owner_id, campaign, campaign_id)
                    if stopped:
                        return

                try:
                    sent = None
                    # payload for THIS group (random message for multi-message campaigns)
                    g_text, g_media_bytes, g_media_type = text, media_bytes, media_type
                    if is_multi:
                        pick = bag.next()
                        g_text        = pick.get("text", "")
                        g_media_type  = pick.get("media_type")
                        g_media_bytes = multi_media.get(pick.get("media_path"))

                    # Resolve group identifier — Telethon needs int for peer IDs,
                    # accepts @username strings and t.me/+HASH invite links as-is.
                    try:
                        resolved_group = int(group) if group.lstrip("-").isdigit() else group
                    except (ValueError, AttributeError):
                        resolved_group = group
                    group = resolved_group

                    if forwarded_from and forwarded_msg_id:
                        sent = await _forward_or_copy(client, group, forwarded_from, int(forwarded_msg_id))

                    elif g_media_bytes:
                        ext_map = {
                            "photo": ".jpg", "video": ".mp4", "animation": ".gif",
                            "sticker": ".webp", "audio": ".mp3", "voice": ".ogg",
                            "document": ".bin",
                        }
                        ext = ext_map.get(g_media_type or "photo", ".jpg")
                        buf = io.BytesIO(g_media_bytes)
                        buf.name = f"media{ext}"
                        force_document = g_media_type in ("document", "audio", "voice")
                        # Issue 4: try html (premium emoji), fall back if rejected
                        try:
                            sent = await client.send_file(
                                group, buf,
                                caption=g_text,
                                buttons=tl_buttons,
                                force_document=force_document,
                                parse_mode=_PM,
                            )
                        except Exception as _ee:
                            if has_custom_emoji(g_text) and any(k in str(_ee).lower() for k in _REFUSED):
                                buf.seek(0)
                                sent = await client.send_file(
                                    group, buf,
                                    caption=g_text,
                                    buttons=tl_buttons,
                                    force_document=force_document,
                                    parse_mode=_PM_NO_CUSTOM,
                                )
                            else:
                                raise

                    else:
                        # Issue 4: try html (premium emoji), fall back if rejected
                        try:
                            sent = await client.send_message(
                                group, g_text,
                                buttons=tl_buttons,
                                link_preview=False,
                                parse_mode=_PM,
                            )
                        except Exception as _ee:
                            if has_custom_emoji(g_text) and any(k in str(_ee).lower() for k in _REFUSED):
                                sent = await client.send_message(
                                    group, g_text,
                                    buttons=tl_buttons,
                                    link_preview=False,
                                    parse_mode=_PM_NO_CUSTOM,
                                )
                            else:
                                raise

                    # Auto-reply watcher
                    if auto_reply_enabled and auto_reply_msg and sent:
                        asyncio.create_task(
                            _watch_for_replies(acc["session_string"], group, sent.id, auto_reply_msg, campaign["name"])
                        )

                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": owner_id,
                        "timestamp":     datetime.utcnow(),
                        "status":        "success",
                    })
                    logger.info(f"[{campaign['name']}] ✅ @{group}")
                    await asyncio.sleep(delay_msg)
                    await asyncio.sleep(delay_group)

                except FloodWaitError as e:
                    logger.warning(f"[{campaign['name']}] FloodWait {e.seconds}s on @{group}")
                    await asyncio.sleep(e.seconds + 5)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"[{campaign['name']}] ❌ @{group}: {e}")
                    await logs_col.insert_one({
                        "campaign":      campaign["name"],
                        "group":         group,
                        "account":       acc["phone"],
                        "account_owner": owner_id,
                        "timestamp":     datetime.utcnow(),
                        "status":        "failed",
                        "error":         str(e),
                    })

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[{campaign['name']}] Account {acc['phone']} error: {e}")
        finally:
            try: await client.disconnect()
            except Exception: pass

    # Item 2: record how long this cycle took for free users
    if not is_premium and not is_admin_user:
        elapsed = int((datetime.utcnow() - cycle_start).total_seconds())
        await add_free_usage_seconds(owner_id, elapsed)


async def _resolve_source(client, from_peer):
    from services.post_fetcher import resolve_source
    return await resolve_source(client, from_peer)


async def _forward_or_copy(client, group, from_peer, msg_id: int):
    """
    Forward a post (shows "Forwarded from"). If forwarding is impossible — restricted
    channel (noforwards), source not resolvable for this account, ... — re-send the post's
    content as a copy instead, read with the SAME user account (no bot permissions involved).
    """
    try:
        res = await client.forward_messages(entity=group, messages=msg_id, from_peer=from_peer)
        return res[0] if isinstance(res, list) else res
    except FloodWaitError:
        raise
    except Exception as fwd_err:
        logger.info(f"forward failed ({fwd_err.__class__.__name__}: {fwd_err}) → sending a copy instead")
        src = await _resolve_source(client, from_peer)
        post = await client.get_messages(src, ids=msg_id)
        if not post:
            raise RuntimeError("source post no longer available") from fwd_err
        return await client.send_message(group, post)


async def _get_admins() -> list[int]:
    """Get admin IDs from config."""
    try:
        from config import ADMINS
        return list(ADMINS)
    except Exception:
        return []


async def _check_free_tier_limit(owner_id: int, campaign: dict, campaign_id) -> bool:
    """
    Item 2: Check if free user has exceeded monthly usage.
    Returns True if campaign should stop.
    """
    from database import get_user_free_usage, get_free_tier_settings
    settings = await get_free_tier_settings()
    if not settings["enabled"]:
        return False  # Free tier disabled means unlimited

    usage = await get_user_free_usage(owner_id)
    used_min  = usage["seconds_used"] // 60
    limit_min = settings["monthly_minutes"]

    if used_min >= limit_min:
        # Stop the campaign
        await db.campaigns.update_one(
            {"_id": campaign_id},
            {"$set": {"status": "stopped"}}
        )
        logger.info(f"[{campaign['name']}] Free tier limit reached for user {owner_id}")
        # Notify user
        bot_token = os.getenv("BOT_TOKEN")
        if bot_token:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=10) as client:
                    await client.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        json={
                            "chat_id": owner_id,
                            "text": (
                                f"⏱️ <b>Monthly Free Tier Ended</b>\n\n"
                                f"Campaign <b>{campaign['name']}</b> has been stopped.\n\n"
                                f"You've used your <b>{limit_min} minutes</b> of free ad time this month.\n"
                                f"⭐ <b>Upgrade to Premium</b> to run ads 24/7 without limits!"
                            ),
                            "parse_mode": "HTML",
                        }
                    )
            except Exception as e:
                logger.warning(f"Free tier notify failed: {e}")
        return True
    return False


async def _watch_for_replies(session_str: str, group, sent_msg_id: int,
                              reply_text: str, campaign_name: str, watch_seconds: int = 1800):
    """Item 5-fix: Watch for OTHER users replying to our sent message, auto-reply to them."""
    watcher = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await watcher.connect()
        if not await watcher.is_user_authorized():
            return
        replied_to = set()

        @watcher.on(events.NewMessage(chats=group))
        async def handler(event):
            if not event.reply_to or event.reply_to.reply_to_msg_id != sent_msg_id:
                return
            me = await watcher.get_me()
            if event.sender_id == me.id or event.sender_id in replied_to:
                return
            replied_to.add(event.sender_id)
            try:
                try:
                    await watcher.send_message(group, reply_text, reply_to=event.id, parse_mode=_PM)
                except Exception:           # old plain-text auto-replies / unparsable markup
                    await watcher.send_message(group, reply_text, reply_to=event.id, parse_mode=None)
                logger.info(f"[{campaign_name}] Auto-replied in @{group}")
            except Exception as e:
                logger.warning(f"Auto-reply failed: {e}")

        await asyncio.sleep(watch_seconds)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.warning(f"Reply watcher error: {e}")
    finally:
        try: await watcher.disconnect()
        except Exception: pass


async def _apply_account_watermark(client, campaign):
    """
    Item 17: Apply watermark to account bio.
    Priority order:
      1. If admin set watermark_remove_bio=True → clear bio entirely (remove all content).
      2. If admin set watermark_custom_bio → replace full bio with that text.
      3. Legacy: append @bot_username and @updates_channel to existing bio.
    Premium users and owner are exempt (the caller checks this).
    Settings are read live (what the admin set NOW), not from the snapshot stored in the campaign.
    """
    try:
        from telethon.tl.functions.account import UpdateProfileRequest
        from database import get_setting

        remove_bio  = await get_setting("watermark_remove_bio", False)
        custom_bio  = await get_setting("watermark_custom_bio", "")
        bot_uname   = (await get_setting("watermark_bot_username", "") or "").strip().lstrip("@")
        up_uname    = (await get_setting("watermark_updates_channel", "") or "").strip().lstrip("@")

        me  = await client.get_me()
        bio = me.about or ""
        limit = 140 if getattr(me, "premium", False) else 70        # Telegram bio limit

        if remove_bio and not custom_bio:
            # Option: wipe the bio completely
            if bio != "":
                await client(UpdateProfileRequest(about=""))
            return

        if custom_bio:
            # Option: replace entire bio with admin-defined text
            if bio != custom_bio[:limit]:
                await client(UpdateProfileRequest(about=custom_bio[:limit]))
            return

        # Legacy: append watermark tags to existing bio
        tags = [f"@{u}" for u in (bot_uname, up_uname) if u]
        if not tags:
            return
        missing = [t for t in tags if t.lower() not in bio.lower()]
        if not missing:
            return                                              # watermark already complete
        tag_str = " ".join(tags)
        # keep the user's own bio text, minus any partial/old tags, and make sure the watermark fits WHOLE
        base = bio
        for t in tags:
            base = re.sub(re.escape(t), "", base, flags=re.I)
        base = " ".join(base.split())
        room = limit - len(tag_str) - 1
        if room < len(base):
            # Item 17: no room left -> free the "second name" (last name), then shorten the old bio part
            if me.last_name:
                await client(UpdateProfileRequest(last_name=""))
            base = base[:max(room, 0)].rstrip()
        new_bio = f"{base} {tag_str}".strip()
        if new_bio != bio:
            await client(UpdateProfileRequest(about=new_bio[:limit]))
    except Exception as e:
        logger.warning(f"Watermark apply failed: {e}")
