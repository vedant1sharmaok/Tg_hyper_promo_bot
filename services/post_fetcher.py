"""
services/post_fetcher.py — read a channel/group post with the USER's Telegram account.

The old forward-post flow used bot.forward_message(), which only works when the bot is
an admin/member of the source channel. Here the post is read through one of the user's
own linked accounts instead, so the bot needs no permissions anywhere.
"""
from __future__ import annotations
from utils.tg_connect import make_client

import asyncio
import logging

from telethon import TelegramClient
from telethon.extensions import html as tl_html
from telethon.sessions import StringSession

from config import API_ID, API_HASH
from utils.link_parser import PostRef

logger = logging.getLogger("services.post_fetcher")


def media_type_of(m) -> str:
    if getattr(m, "photo", None):     return "photo"
    if getattr(m, "gif", None):       return "animation"
    if getattr(m, "sticker", None):   return "sticker"
    if getattr(m, "voice", None):     return "voice"
    if getattr(m, "video", None):     return "video"
    if getattr(m, "audio", None):     return "audio"
    if getattr(m, "document", None):  return "document"
    if getattr(m, "media", None):     return "other"
    return "text"


async def resolve_source(client: TelegramClient, chat):
    """Resolve a username or -100id. Private ids need the dialog cache, so warm it if needed."""
    try:
        return await client.get_entity(chat)
    except Exception:
        if isinstance(chat, int):
            async for _ in client.iter_dialogs():
                pass
            return await client.get_entity(chat)
        raise


MAX_PREVIEW_MEDIA_BYTES = 20 * 1024 * 1024        # what we are willing to download just to show a preview


def post_link(chat, msg_id) -> str:
    """Public https://t.me/<username>/<id>, private channel https://t.me/c/<id>/<id>."""
    c = str(chat).lstrip("@")
    if c.lstrip("-").isdigit():
        c = c[4:] if c.startswith("-100") else c.lstrip("-")
        return f"https://t.me/c/{c}/{msg_id}"
    return f"https://t.me/{c}/{msg_id}"


async def fetch_post(accounts: list[dict], ref: PostRef, with_media: bool = False) -> dict:
    """
    Try each account until one can read the post.
    Returns dict(text, media_type, title, noforwards, account, chat, msg_id, private)
    Raises RuntimeError with a user-friendly message listing why every account failed.
    """
    from database import pick_usable_accounts, set_account_active
    reasons: list[str] = []
    # healthy accounts first; accounts flagged inactive still get a chance (the flag may be
    # stale after a network hiccup) and are re-activated if they turn out to work.
    # Accounts frozen by a plan downgrade are never used.
    for acc in pick_usable_accounts(accounts):
        phone = acc.get("phone", "?")
        if not acc.get("session_string"):
            reasons.append(f"{phone}: no session stored")
            continue
        client = make_client(acc["session_string"])
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            if not await client.is_user_authorized():
                reasons.append(f"{phone}: session expired — use 🔄 Refresh session")
                continue
            if acc.get("active") is False and acc.get("owner_id") is not None and acc.get("phone"):
                try: await set_account_active(acc["owner_id"], acc["phone"], True)
                except Exception: pass
            entity = await resolve_source(client, ref.chat)
            msg = await client.get_messages(entity, ids=ref.msg_id)
            if not msg:
                reasons.append(f"{phone}: post not found / deleted")
                continue
            text = tl_html.unparse(msg.raw_text or "", msg.entities or [])
            mtype = media_type_of(msg)
            media_bytes, filename = None, None
            if with_media and mtype not in ("text", "other"):
                f = getattr(msg, "file", None)
                if (getattr(f, "size", 0) or 0) <= MAX_PREVIEW_MEDIA_BYTES:
                    media_bytes = await asyncio.wait_for(client.download_media(msg, file=bytes), timeout=90)
                    filename = (getattr(f, "name", None) or "media") + ("" if getattr(f, "name", None) else (getattr(f, "ext", "") or ""))
            return {
                "media_bytes": media_bytes,
                "filename":    filename,
                "link":        post_link(ref.chat, ref.msg_id),
                "text":       text,
                "media_type": media_type_of(msg),
                "title":      getattr(entity, "title", "") or str(ref.chat),
                "noforwards": bool(getattr(entity, "noforwards", False) or getattr(msg, "noforwards", False)),
                "account":    phone,
                "chat":       ref.chat,
                "msg_id":     ref.msg_id,
                "private":    ref.private,
            }
        except Exception as e:
            why = str(e)
            if ref.private and ("not found" in why.lower() or "Cannot find" in why):
                why = "this account is not a member of that private channel"
            reasons.append(f"{phone}: {why[:90]}")
        finally:
            try: await client.disconnect()
            except Exception: pass
    raise RuntimeError("; ".join(reasons) or "no usable account")
