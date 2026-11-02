"""
Premium Emoji Safety Utility
=============================
Custom ("premium") emoji are sent with <tg-emoji emoji-id="ID">fallback</tg-emoji>
and show up only when Telegram allows the bot to use them: the bot OWNER has
Telegram Premium, or the bot bought extra usernames on Fragment.

Without that, Telegram rejects the tags (400 can't parse entities).

This module
  * converts every normal emoji that has an ID in utils/emoji_map.py into a
    <tg-emoji> tag at send time (premiumize_html / premiumize_entities), so the
    rest of the code can keep writing plain emoji;
  * strips the tags again when the bot is not premium, keeping the fallback
    Unicode emoji so messages still render.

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

from utils.emoji_map import EMOJI_IDS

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
      1. DB setting "bot_is_premium" (admin panel toggle) - when the admin has set it,
         it wins, so the toggle in Admin > Bot Settings really switches premium on/off.
      2. BOT_IS_PREMIUM env var (true/1/yes or false/0/no) - the default until the
         admin toggles it.
      3. Default: False (safe - strips emoji tags rather than crashing)
    """
    global _premium_cache, _cache_time

    env_val = os.getenv("BOT_IS_PREMIUM", "").strip().lower()
    env_result = env_val in ("1", "true", "yes")

    # DB lookup with TTL cache (None = admin never toggled it -> env decides)
    now = time.monotonic()
    if _cache_time and (now - _cache_time) < _CACHE_TTL:
        return env_result if _premium_cache is None else _premium_cache

    db_result = None
    try:
        from database import get_setting
        val = await get_setting("bot_is_premium", None)
        if val is not None:
            db_result = str(val).strip().lower() in ("1", "true", "yes")
    except Exception as e:
        logger.warning(f"premium_emoji: DB check failed ({e}), using BOT_IS_PREMIUM env")

    _premium_cache = db_result
    _cache_time = now
    return env_result if db_result is None else db_result


# ── Plain emoji -> custom emoji ────────────────────────────────────────────────
_VS16 = "\ufe0f"


def _key_pattern(key: str) -> str:
    # every char may be followed by an optional variation selector (U+FE0F)
    return (_VS16 + "?").join(re.escape(c) for c in key) + _VS16 + "?"


_PLAIN_RE = re.compile(
    "(" + "|".join(_key_pattern(k) for k in sorted(EMOJI_IDS, key=len, reverse=True)) + ")"
) if EMOJI_IDS else None

_TAG_SPLIT_RE = re.compile(r"(<[^>]*>)")
_TAG_NAME_RE = re.compile(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)")
_NO_NEST = {"tg-emoji", "code", "pre"}      # custom emoji are not placed inside these
MAX_ENTITIES = 95                           # Telegram allows 100 entities per message


def emoji_id_for(emoji: str) -> str | None:
    """Custom emoji id for a plain emoji (variation selectors ignored) or None."""
    return EMOJI_IDS.get((emoji or "").replace(_VS16, ""))


def split_leading_emoji(label: str):
    """'🏠 Main Menu' -> ('🏠', 'Main Menu'); no mapped leading emoji -> (None, label)."""
    if not label or _PLAIN_RE is None:
        return None, label
    m = _PLAIN_RE.match(label)
    if not m:
        return None, label
    return m.group(1), label[m.end():].lstrip()


def premiumize_html(text: str) -> str:
    """
    Wrap every mapped plain emoji of an HTML-formatted text in <tg-emoji>.
    Tags, attributes, <code>, <pre> and already-converted emoji are left alone.
    Only call this when the bot is premium (see safe_text).
    """
    if not text or _PLAIN_RE is None:
        return text
    parts = _TAG_SPLIT_RE.split(text)
    opening = sum(1 for p in parts if p.startswith("<") and not p.startswith("</"))
    budget = max(0, MAX_ENTITIES - opening)
    out, blocked = [], 0
    for part in parts:
        if part.startswith("<") and part.endswith(">"):
            m = _TAG_NAME_RE.match(part)
            if m:
                name = m.group(2).lower()
                if name in _NO_NEST:
                    blocked += -1 if m.group(1) else 1
                    blocked = max(blocked, 0)
            out.append(part)
            continue
        if blocked or budget <= 0:
            out.append(part)
            continue

        def _sub(mm):
            nonlocal budget
            if budget <= 0:
                return mm.group(0)
            cid = emoji_id_for(mm.group(1))
            if not cid:
                return mm.group(0)
            budget -= 1
            return f'<tg-emoji emoji-id="{cid}">{mm.group(1)}</tg-emoji>'

        out.append(_PLAIN_RE.sub(_sub, part))
    return "".join(out)


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def premiumize_entities(text: str, entities: list | None = None) -> list:
    """
    For texts sent WITHOUT parse_mode: return the entity list (dicts) with a
    custom_emoji entity added for every mapped emoji. The text is not changed.
    """
    ents = [e.model_dump(exclude_none=True) if hasattr(e, "model_dump") else dict(e) for e in (entities or [])]
    if not text or _PLAIN_RE is None:
        return ents
    budget = max(0, MAX_ENTITIES - len(ents))
    for m in _PLAIN_RE.finditer(text):
        if budget <= 0:
            break
        cid = emoji_id_for(m.group(1))
        if not cid:
            continue
        ents.append({
            "type": "custom_emoji",
            "offset": _utf16_len(text[:m.start()]),
            "length": _utf16_len(m.group(1)),
            "custom_emoji_id": cid,
        })
        budget -= 1
    ents.sort(key=lambda e: e["offset"])
    return ents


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
      Premium=True  → plain emoji become <tg-emoji> tags (animated/custom emoji)
      Premium=False → strip tags, keep Unicode fallback chars
    Only for HTML-formatted text.
    """
    if not text:
        return text
    if await is_bot_premium():
        return premiumize_html(text)
    return strip_premium_emojis(text)


def invalidate_premium_cache():
    """Call this after admin toggles the bot_is_premium DB setting."""
    global _premium_cache, _cache_time
    _premium_cache = None
    _cache_time = 0.0
