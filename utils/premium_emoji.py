"""
Premium Emoji Safety Utility
=============================
Telegram bots render <emoji id="...">fallback</emoji> tags ONLY when
the bot account has an active Telegram Premium subscription.

Without premium, sending these tags causes:
  400 Bad Request: can't parse entities: Unsupported start tag "emoji"

This module strips those tags when the bot is not premium, keeping the
inner fallback Unicode emoji so messages still render correctly.

──────────────────────────────────────────────────────────────────────
SETUP: Add to your Railway / Render environment variables:
    BOT_IS_PREMIUM=true      ← if your bot account HAS premium
    BOT_IS_PREMIUM=false     ← if it does NOT (tags will be stripped)
──────────────────────────────────────────────────────────────────────
"""

import os
import re
import time
import logging

logger = logging.getLogger("utils.premium_emoji")

# Cache DB result so we don't query on every message
_premium_cache: bool | None = None
_cache_time: float = 0.0
_CACHE_TTL = 300  # seconds

# ── Regex ──────────────────────────────────────────────────────────────────────
# Matches ALL known Telegram custom-emoji tag formats:
#
#   With quotes (double or single):
#     <emoji id="12345678">🔥</emoji>
#     <emoji id='12345678'>🔥</emoji>
#     <tg-emoji emoji-id="12345678">🔥</tg-emoji>
#
#   WITHOUT quotes (this is what Telegram actually stores in many cases):
#     <emoji id=12345678>🔥</emoji>          ← quotes are OPTIONAL
#     <tg-emoji emoji-id=12345678>🔥</tg-emoji>
#
# The original regex required quotes — that's why strip silently failed.
# Quotes are now optional: ["\']? ... ["\']?
_EMOJI_TAG_RE = re.compile(
    r'<(?:emoji\s+id=["\']?[\d]+["\']?'
    r'|tg-emoji\s+emoji-id=["\']?[\d]+["\']?)>'
    r'(.*?)'
    r'</(?:emoji|tg-emoji)>',
    re.DOTALL | re.IGNORECASE
)


async def is_bot_premium() -> bool:
    """
    Returns True if the bot account has Telegram Premium.

    Check order:
      1. BOT_IS_PREMIUM=true/1/yes  env var → True  (fastest, no I/O)
      2. BOT_IS_PREMIUM=false/0/no  env var → False
      3. DB setting "bot_is_premium"         → dynamic toggle from admin panel
      4. Default: False (safe — strips emoji tags rather than crashing)
    """
    global _premium_cache, _cache_time

    env_val = os.getenv("BOT_IS_PREMIUM", "").strip().lower()
    if env_val in ("1", "true", "yes"):
        return True
    if env_val in ("0", "false", "no"):
        return False

    # DB fallback with TTL cache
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
    Synchronously strip all <emoji>/<tg-emoji> tags, keeping inner fallback char.
    Handles both quoted and unquoted emoji IDs.
    Safe to call anywhere without await.
    """
    if not text:
        return text
    return _EMOJI_TAG_RE.sub(r'\1', text)


async def safe_text(text: str) -> str:
    """
    Return text safe to send via Bot API regardless of premium status.
      Premium=True  → return unchanged  (tags render as animated emoji)
      Premium=False → strip tags, keep Unicode fallback chars
    """
    if not text:
        return text
    if await is_bot_premium():
        return text
    return strip_premium_emojis(text)


def invalidate_premium_cache():
    """Call this after admin toggles the bot_is_premium DB setting."""
    global _premium_cache, _cache_time
    _premium_cache = None
    _cache_time = 0.0
