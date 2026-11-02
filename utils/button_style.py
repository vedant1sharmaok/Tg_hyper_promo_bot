"""
Button look & feel for the whole bot (Falcron Ads UI).

Every inline button that leaves the bot goes through decorate_button():

  * style   -> Telegram's coloured buttons: primary (blue) / success (green) /
               danger (red). Buttons with no explicit style get one from their
               label / callback (see auto_style). Navigation buttons (Back,
               Main Menu ...) are left neutral on purpose so real actions stand out.
  * icon    -> when the bot may use custom emoji, the leading emoji of the label is
               moved into `icon_custom_emoji_id` (premium icon in front of the text).

Works on plain dicts, so it can be used for aiogram buttons, raw Bot API
payloads and SB_ROW() buttons alike. It never raises.
"""
from __future__ import annotations

import re

from utils.premium_emoji import split_leading_emoji, emoji_id_for

STYLES = {"primary", "success", "danger"}
_ALIASES = {"blue": "primary", "orange": "primary", "green": "success", "red": "danger"}

_NAV_EMOJI = ("🏠", "🔙", "◀", "⬅", "↩")
_NAV_WORDS = re.compile(r"\b(back|main menu|home|dashboard menu|return)\b", re.I)
_NAV_CB = re.compile(r"(_back$|^back|^noop$)")

_DANGER_EMOJI = ("🗑", "❌", "🚫", "⏹", "🚨", "🛑")
_DANGER = re.compile(r"\b(delete|remove|cancel|ban|stop|clear|reject|decline|disable|block|terminate|wipe|reset|revoke|kick)\b", re.I)
_DANGER_CB = re.compile(r"(delete|remove|_del_|cancel|ban|stop|clear|reject|decline|disable|block|wipe|revoke|kick)")

_SUCCESS_EMOJI = ("✅", "➕", "▶", "⏭", "🟢", "☑", "✔", "🚀", "🎉", "💎", "🎁")
_SUCCESS = re.compile(
    r"\b(confirm|save|start|activate|approve|accept|add|create|new|join|pay|buy|unlock|resume|"
    r"enable|done|send|verify|verified|restart|continue|get|upgrade|export|import|apply|yes)\b", re.I)
_SUCCESS_CB = re.compile(r"(confirm|save|start|activate|approve|accept|_add|add_|create|_new|new_|join|pay_|"
                         r"resume|enable|verify|restart|continue|upgrade|apply|check_joined)")


def normalize_style(style):
    if not style:
        return None
    style = _ALIASES.get(str(style).lower(), str(style).lower())
    return style if style in STYLES else None


def is_nav(text: str, callback_data: str | None) -> bool:
    t = text or ""
    if t.lstrip().startswith(_NAV_EMOJI) or _NAV_WORDS.search(t):
        return True
    return bool(callback_data and _NAV_CB.search(callback_data))


def auto_style(text: str, callback_data: str | None = None, url: str | None = None) -> str | None:
    """Pick a colour for a button that has none. None = neutral (Telegram default)."""
    t, cb = text or "", (callback_data or "").lower()
    if is_nav(t, cb):
        return None
    if t.lstrip().startswith(_DANGER_EMOJI) or _DANGER.search(t) or (cb and _DANGER_CB.search(cb)):
        return "danger"
    if t.lstrip().startswith(_SUCCESS_EMOJI) or _SUCCESS.search(t) or (cb and _SUCCESS_CB.search(cb)):
        return "success"
    return "primary"


def decorate_button(btn: dict, premium: bool = False) -> dict:
    """Return a copy of a button dict with style (+ premium icon). Idempotent."""
    try:
        b = dict(btn)
        label = b.get("text") or ""
        cb, url = b.get("callback_data"), b.get("url")

        explicit = normalize_style(b.get("style"))
        if is_nav(label, cb):
            b.pop("style", None)                       # neutral navigation
        elif explicit:
            # an old blanket "success/primary" must not hide a destructive action
            b["style"] = "danger" if (explicit != "danger" and auto_style(label, cb, url) == "danger") else explicit
        else:
            st = auto_style(label, cb, url)
            if st:
                b["style"] = st
            else:
                b.pop("style", None)

        if premium and not b.get("icon_custom_emoji_id") and not b.get("pay"):
            emo, rest = split_leading_emoji(label)
            cid = emoji_id_for(emo) if emo else None
            if cid and rest:
                b["icon_custom_emoji_id"] = cid
                b["text"] = rest
        return b
    except Exception:
        return btn


def strip_icons(btn: dict, restore_emoji: bool = True) -> dict:
    """Undo the premium icon (fallback when Telegram refuses it)."""
    b = dict(btn)
    b.pop("icon_custom_emoji_id", None)
    return b


def decorate_rows(rows: list, premium: bool = False) -> list:
    """rows: [[btn, ...], btn, ...] -> same shape, every button decorated."""
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            out.append(decorate_button(row, premium))
        else:
            out.append([decorate_button(b, premium) if isinstance(b, dict) else b for b in row])
    return out


def decorate_markup_dict(markup: dict, premium: bool = False) -> dict:
    """{"inline_keyboard": [[...]]} -> decorated copy (other markup types untouched)."""
    if not isinstance(markup, dict) or "inline_keyboard" not in markup:
        return markup
    new = dict(markup)
    new["inline_keyboard"] = [
        [decorate_button(b, premium) if isinstance(b, dict) else b for b in row]
        for row in markup["inline_keyboard"]
    ]
    return new
