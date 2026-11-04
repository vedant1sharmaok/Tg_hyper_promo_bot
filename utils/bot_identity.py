"""
utils/bot_identity.py — the bot's REAL @username, asked from Telegram (getMe).

Never read from the DB settings: "bot_username" / "watermark_bot_username" are
admin-editable text used for account bios, and can be stale or a different name.
Links the bot hands out (referral links ...) must always use the live username.
"""
from __future__ import annotations

import logging
import os
import time

import httpx

logger = logging.getLogger("utils.bot_identity")

_cache = {"name": "", "ts": 0.0}
_TTL = 3600


async def get_live_bot_username(bot=None) -> str:
    """Username (no @) of this bot as reported by Telegram; '' if it cannot be fetched."""
    now = time.monotonic()
    if _cache["name"] and now - _cache["ts"] < _TTL:
        return _cache["name"]
    name = ""
    if bot is not None:
        try:
            name = (await bot.get_me()).username or ""
        except Exception as e:
            logger.warning(f"bot.get_me() failed: {e}")
    if not name:
        tok = os.getenv("BOT_TOKEN")
        if tok:
            try:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.get(f"https://api.telegram.org/bot{tok}/getMe")
                    name = (r.json().get("result") or {}).get("username") or ""
            except Exception as e:
                logger.warning(f"getMe via HTTP failed: {e}")
    if name:
        _cache.update(name=name, ts=now)
        return name
    return _cache["name"]          # stale value is better than nothing
