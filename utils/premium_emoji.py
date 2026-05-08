"""
Premium Emoji Safety Utility
=============================
Telegram bots/accounts only render <emoji id="...">fallback</emoji> tags
when they have an active Telegram Premium subscription.

If premium is not active, those tags cause a 400 Bad Request from the API.

This module:
1. Checks BOT_IS_PREMIUM env var (or DB flag) to know if premium is active.
2. If premium:  passes HTML through unchanged.
3. If not premium: strips <emoji id="...">...</emoji> tags, keeping only the
   inner fallback Unicode emoji so the message still renders correctly.

Setup — add this to your Railway/Render environment:
    BOT_IS_PREMIUM=true

Usage:
    from utils.premium_emoji import safe_text

    text = await safe_text("Hello <emoji id=\"5368...\">fire</emoji> world")
    # -> "Hello fire world"  (if not premium)
    # -> "Hello <emoji id=\"5368...\">fire</emoji> world"  (if premium)
"""

import os
import re
import time
import logging

logger = logging.getLogger("utils.premium_emoji")

# Cache so we don't hit DB on every message
_premium_cache: bool | None = None
_cache_time: float = 0.0
_CACHE_TTL = 300  # seconds

# Matches both Telegram custom emoji tag formats:
#   <emoji id="12345">fallback</emoji>
#   <tg-emoji emoji-id="12345">fallback</tg-emoji>
_EMOJI_TAG_RE = re.compile(
    r'<(?:emoji\s+id=["\'][\d]+["\']|tg-emoji\s+emoji-id=["\'][\d]+["\'])>'
    r'(.*?)'
    r'</(?:emoji|tg-emoji)>',
    re.DOTALL | re.IGNORECASE
)


async def is_bot_premium() -> bool:
    """
    Returns True if the bot account has Telegram Premium.

    Priority order:
      1. BOT_IS_PREMIUM=true/1  env var  -> always True  (fastest path)
      2. BOT_IS_PREMIUM=false/0 env var  -> always False
      3. DB setting "bot_is_premium"     -> dynamic toggle from admin panel
      4. Default: False (safe fallback)
    """
    global _premium_cache, _cache_time

    # --- Env var check (checked every call, no caching needed — it's just os.getenv) ---
    env_val = os.getenv("BOT_IS_PREMIUM", "").strip().lower()
    if env_val in ("1", "true", "yes"):
        return True
    if env_val in ("0", "false", "no"):
        return False

    # --- DB check with TTL cache ---
    now = time.monotonic()
    if _premium_cache is not None and (now - _cache_time) < _CACHE_TTL:
        return _premium_cache

    try:
        from database import get_setting
        val = await get_setting("bot_is_premium", "false")
        result = str(val).strip().lower() in ("1", "true", "yes")
    except Exception as e:
        logger.warning(f"premium_emoji: DB check failed ({e}), defaulting to False")
        result = False

    _premium_cache = result
    _cache_time = now
    return result


def strip_premium_emojis(text: str) -> str:
    """
    Synchronously strip <emoji>/<tg-emoji> tags, keeping the inner fallback char.
    Safe to call anywhere without await.
    """
    return _EMOJI_TAG_RE.sub(r'\1', text)


async def safe_text(text: str) -> str:
    """
    Return text safe to send regardless of premium status.
    If bot is premium  -> return unchanged (tags render as animated emoji).
    If not premium     -> strip custom emoji tags, keep Unicode fallback chars.
    """
    if not text:
        return text
    if await is_bot_premium():
        return text
    return strip_premium_emojis(text)


def invalidate_premium_cache():
    """Call this after admin toggles the bot_is_premium setting."""
    global _premium_cache, _cache_time
    _premium_cache = None
    _cache_time = 0.0
