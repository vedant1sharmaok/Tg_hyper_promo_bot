"""
Premium Emoji Safety Utility
=============================
Telegram bots/accounts only render <emoji id="...">fallback</emoji> tags
when they have an active Telegram Premium subscription.

If the bot's premium expires, those tags render as garbled bytes (ð±, â, etc.)
on the client side.

This module:
1. Checks BOT_IS_PREMIUM env var (or DB flag) to know if premium is active.
2. If premium:  passes HTML through unchanged.
3. If not premium: strips <emoji id="...">...</emoji> tags, keeping only the
   inner fallback Unicode emoji so the message still renders correctly.

Usage:
    from utils.premium_emoji import safe_text

    text = safe_text("Hello <emoji id=\"5368...\">🔥</emoji> world")
    # → "Hello 🔥 world"  (if not premium)
    # → "Hello <emoji id=\"5368...\">🔥</emoji> world"  (if premium)

For message sending helpers, wrap your caption/text:
    await send_styled(..., text=safe_text(my_text), ...)
"""

import os
import re
import logging

logger = logging.getLogger("utils.premium_emoji")

# Cache so we don't hit DB on every message
_premium_cache: bool | None = None
_cache_ttl = 300  # seconds
import time
_cache_time: float = 0.0

# Regex to match Telegram custom emoji tags (both formats):
#   <emoji id="12345">🔥</emoji>
#   <tg-emoji emoji-id="12345">🔥</tg-emoji>
_EMOJI_TAG_RE = re.compile(
    r'<(?:emoji\s+id=["\'][\d]+["\']|tg-emoji\s+emoji-id=["\'][\d]+["\'])>'
    r'(.*?)'
    r'</(?:emoji|tg-emoji)>',
    re.DOTALL | re.IGNORECASE
)


async def is_bot_premium() -> bool:
    """
    Returns True if the bot account currently has Telegram Premium.
    Checks (in order):
      1. BOT_IS_PREMIUM=true/1 env var  → always premium
      2. BOT_IS_PREMIUM=false/0         → never premium
      3. DB flag "bot_is_premium"       → dynamic toggle from admin panel
      4. Default: False (safe fallback)
    """
    global _premium_cache, _cache_time

    env_val = os.getenv("BOT_IS_PREMIUM", "").strip().lower()
    if env_val in ("1", "true", "yes"):
        return True
    if env_val in ("0", "false", "no"):
        return False

    # Check cache
    now = time.monotonic()
    if _premium_cache is not None and (now - _cache_time) < _cache_ttl:
        return _premium_cache

    # Fall back to DB setting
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
    Synchronously strip <emoji>/<tg-emoji> tags, keeping the inner fallback.
    Safe to call anywhere without await.
    """
    return _EMOJI_TAG_RE.sub(r'\1', text)


async def safe_text(text: str) -> str:
    """
    Return text safe to send regardless of premium status.
    If bot is premium → return unchanged.
    If not premium   → strip custom emoji tags, keep Unicode fallback chars.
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
