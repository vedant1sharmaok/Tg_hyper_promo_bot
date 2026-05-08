"""
Styled inline buttons via raw Telegram Bot API.

Telegram supports a non-documented "style" field on inline keyboard buttons:
  "primary"  -> Blue  (default URL button color)
  "success"  -> Green
  "danger"   -> Red

Also supports:
  "icon_custom_emoji_id" -> Premium emoji icon on button

These are sent via raw Bot API JSON (httpx), NOT via aiogram's type system
since aiogram strips unknown fields. Works for bot-sent messages only
(not Telethon user-account messages which use MTProto).

Usage:
    from utils.styled_buttons import send_styled, StyledButton, SB_ROW

    await send_styled(
        bot_token=token,
        chat_id=uid,
        text="Hello",
        rows=[
            SB_ROW("Join Channel", url="https://t.me/mychan", style="success"),
            SB_ROW("Visit Site",   url="https://example.com", style="primary"),
            SB_ROW("Delete",       url="https://example.com", style="danger"),
        ]
    )
"""

import httpx
import logging
import os
from typing import Optional
from utils.premium_emoji import safe_text as _safe_text

logger = logging.getLogger("utils.styled_buttons")

_STYLE_MAP = {
    "blue":    "primary",
    "green":   "success",
    "red":     "danger",
    "orange":  "primary",   # no orange in Telegram â fallback to blue
    "primary": "primary",
    "success": "success",
    "danger":  "danger",
}


def SB_ROW(
    text: str,
    url: str = None,
    callback_data: str = None,
    style: str = "primary",
    emoji_id: str = None,
) -> dict:
    """Build a single styled button dict."""
    btn = {"text": text}
    if url:
        btn["url"] = url
    if callback_data:
        btn["callback_data"] = callback_data
    tg_style = _STYLE_MAP.get(style, "primary")
    btn["style"] = tg_style
    if emoji_id:
        btn["icon_custom_emoji_id"] = emoji_id
    return btn


def build_styled_keyboard(rows: list[list[dict] | dict]) -> list[list[dict]]:
    """
    Accepts either:
      - list of single button dicts (each becomes its own row), or
      - list of lists (explicit rows)
    Returns properly nested [[btn, btn], [btn]] structure.
    """
    result = []
    for row in rows:
        if isinstance(row, dict):
            result.append([row])
        elif isinstance(row, list):
            result.append(row)
    return result


async def send_styled(
    chat_id: int | str,
    text: str,
    rows: list,
    parse_mode: str = "HTML",
    bot_token: str = None,
    photo_file_id: str = None,
    video_file_id: str = None,
    disable_web_page_preview: bool = True,
) -> dict | None:
    """
    Send a message with styled inline buttons via raw Bot API.
    Returns the API response dict or None on error.
    """
    token = bot_token or os.getenv("BOT_TOKEN")
    if not token:
        logger.error("BOT_TOKEN not set â cannot send styled message")
        return None

    # Try sending with premium emoji tags first.
    # If bot owner has Telegram Premium → emoji render as animated.
    # If not → Telegram returns 400, we auto-strip tags and retry with plain emoji.
    keyboard = build_styled_keyboard(rows)
    reply_markup = {"inline_keyboard": keyboard}
    base = f"https://api.telegram.org/bot{token}"

    async def _do_send(txt: str):
        """Inner send — returns (response_dict, used_text)."""
        async with httpx.AsyncClient(timeout=30) as client:
            if photo_file_id:
                payload = {
                    "chat_id": chat_id, "photo": photo_file_id,
                    "caption": txt, "parse_mode": parse_mode,
                    "reply_markup": reply_markup,
                }
                resp = await client.post(f"{base}/sendPhoto", json=payload)
            elif video_file_id:
                payload = {
                    "chat_id": chat_id, "video": video_file_id,
                    "caption": txt, "parse_mode": parse_mode,
                    "reply_markup": reply_markup,
                }
                resp = await client.post(f"{base}/sendVideo", json=payload)
            else:
                payload = {
                    "chat_id": chat_id, "text": txt,
                    "parse_mode": parse_mode,
                    "reply_markup": reply_markup,
                    "disable_web_page_preview": disable_web_page_preview,
                }
                resp = await client.post(f"{base}/sendMessage", json=payload)
            return resp.json()

    try:
        data = await _do_send(text)
        if not data.get("ok"):
            err_desc = data.get("description", "")
            # Auto-fallback: if premium emoji not supported, strip and retry
            if "Unsupported start tag" in err_desc and "emoji" in err_desc:
                from utils.premium_emoji import strip_premium_emojis
                stripped = strip_premium_emojis(text)
                logger.info("send_styled: premium emoji not supported, retrying with plain emoji")
                data = await _do_send(stripped)
                if not data.get("ok"):
                    logger.warning(f"send_styled retry failed: {data}")
            else:
                logger.warning(f"send_styled API error: {data}")
        return data
    except Exception as e:
        logger.error(f"send_styled error: {e}")
        return None


async def edit_styled(
    chat_id: int | str,
    message_id: int,
    text: str,
    rows: list,
    parse_mode: str = "HTML",
    bot_token: str = None,
) -> dict | None:
    """Edit an existing message's text and styled keyboard."""
    token = bot_token or os.getenv("BOT_TOKEN")
    if not token:
        return None

    # Try with premium emoji first; fallback to plain if not supported.
    keyboard = build_styled_keyboard(rows)
    base_url = f"https://api.telegram.org/bot{token}/editMessageText"

    async def _do_edit(txt: str):
        async with httpx.AsyncClient(timeout=30) as client:
            payload = {
                "chat_id":      chat_id,
                "message_id":   message_id,
                "text":         txt,
                "parse_mode":   parse_mode,
                "reply_markup": {"inline_keyboard": keyboard},
            }
            resp = await client.post(base_url, json=payload)
            return resp.json()

    try:
        data = await _do_edit(text)
        if not data.get("ok"):
            err_desc = data.get("description", "")
            if "Unsupported start tag" in err_desc and "emoji" in err_desc:
                from utils.premium_emoji import strip_premium_emojis
                stripped = strip_premium_emojis(text)
                logger.info("edit_styled: premium emoji not supported, retrying with plain emoji")
                data = await _do_edit(stripped)
                if not data.get("ok"):
                    logger.warning(f"edit_styled retry failed: {data}")
            else:
                logger.warning(f"edit_styled API error: {data}")
        return data
    except Exception as e:
        logger.error(f"edit_styled error: {e}")
        return None


def campaign_buttons_to_styled_rows(buttons: list[dict]) -> list[list[dict]]:
    """
    Convert saved campaign button dicts to styled Bot API rows.
    Input: [{"text": "Join", "url": "https://...", "color": "green"}, ...]
    Output: [[{"text": "Join", "url": "...", "style": "success"}], ...]
    """
    rows = []
    for btn in buttons:
        rows.append([SB_ROW(
            text=btn["text"],
            url=btn.get("url", ""),
            style=btn.get("color", "blue"),
        )])
    return rows
