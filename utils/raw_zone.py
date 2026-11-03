"""
"Raw zones" - user content that must reach Telegram exactly as the user wrote it.

The outgoing UI layer (utils/tg_ui_layer.py) turns normal emoji into the bot's own premium
emoji, restyles headlines and translates texts into the reader's language. None of that must
happen to the USER'S OWN content (a campaign text, a fetched post, a campaign name ...),
otherwise the preview shows different emoji / translated words than the real post.

    from utils.raw_zone import raw
    await msg.answer(f"<b>Preview</b>\\n{raw(campaign_text)}", parse_mode="HTML")

Everything between the markers is
  * kept untouched by emoji conversion, headline restyle and translation,
  * still HTML-sanitised on its own (so a broken tag in the user's text can't break the message),
  * and the markers themselves are removed before the message is sent.
"""
from __future__ import annotations

import re

OPEN = "\ue000"
CLOSE = "\ue001"
_PH_OPEN = "\ue002"
_PH_CLOSE = "\ue003"

_ZONE_RE = re.compile(f"{OPEN}(.*?){CLOSE}", re.S)
_PH_RE = re.compile(f"{_PH_OPEN}(\\d+){_PH_CLOSE}")


def raw(text) -> str:
    """Mark text as user content (see module doc). None -> empty."""
    if text is None:
        return ""
    return f"{OPEN}{text}{CLOSE}"


def has_zones(text: str) -> bool:
    return bool(text) and OPEN in text


def extract(text: str) -> tuple[str, list[str]]:
    """Replace every raw zone by a one-line placeholder; returns (text, [zone contents])."""
    zones: list[str] = []
    if not has_zones(text):
        return text, zones

    def _sub(m):
        zones.append(m.group(1))
        return f"{_PH_OPEN}{len(zones) - 1}{_PH_CLOSE}"

    return _ZONE_RE.sub(_sub, text), zones


def restore(text: str, zones: list[str], sanitize=None, keep_markers: bool = False) -> str:
    """Put the zone contents back (optionally sanitised, optionally still wrapped in markers)."""
    if not zones:
        return text

    def _sub(m):
        i = int(m.group(1))
        if i >= len(zones):
            return ""
        z = zones[i]
        if sanitize:
            z = sanitize(z)
        return f"{OPEN}{z}{CLOSE}" if keep_markers else z

    return _PH_RE.sub(_sub, text)


def strip_markers(text: str) -> str:
    """Remove markers (and placeholders that lost their zone), keeping the content."""
    if not text:
        return text
    return _PH_RE.sub("", text.replace(OPEN, "").replace(CLOSE, ""))


def is_placeholder_char(ch: str) -> bool:
    return ch in (_PH_OPEN, _PH_CLOSE)


PLACEHOLDER_PATTERN = f"{_PH_OPEN}\\d+{_PH_CLOSE}"
