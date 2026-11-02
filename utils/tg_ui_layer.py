"""
Central outgoing-UI layer.

Two small hooks make every message and every button of the bot use the new UI
without touching each handler:

  1. install_aiogram_layer(bot)  - session middleware for everything sent through aiogram
  2. install_httpx_layer()       - patch for the raw Bot API calls (httpx) used by the
                                   styled-button helpers and several handlers

What they do on the way out (see utils/premium_emoji.py and utils/button_style.py):

  * normal emoji  -> custom (premium) emoji, when the bot may use them
  * buttons       -> coloured style + premium icon
  * tags for a bot that may NOT use premium emoji are stripped (no more 400 errors)
  * if Telegram still refuses the fancy version, the same request is repeated once
    in plain form, so a UI problem can never stop a message from being delivered.
"""
from __future__ import annotations

import logging

from utils.premium_emoji import (
    is_bot_premium, premiumize_html, premiumize_entities, strip_premium_emojis,
)
from utils.button_style import decorate_markup_dict

logger = logging.getLogger("utils.tg_ui_layer")

# method -> (text field, entities field)
_TEXT_FIELDS = {
    "sendMessage": ("text", "entities"),
    "editMessageText": ("text", "entities"),
    "sendPhoto": ("caption", "caption_entities"),
    "sendVideo": ("caption", "caption_entities"),
    "sendAnimation": ("caption", "caption_entities"),
    "sendDocument": ("caption", "caption_entities"),
    "sendAudio": ("caption", "caption_entities"),
    "sendVoice": ("caption", "caption_entities"),
    "copyMessage": ("caption", "caption_entities"),
    "editMessageCaption": ("caption", "caption_entities"),
}
_MARKUP_METHODS = set(_TEXT_FIELDS) | {"editMessageReplyMarkup"}

# aiogram class name -> Bot API method name
_AIO_NAMES = {
    "SendMessage": "sendMessage", "EditMessageText": "editMessageText",
    "SendPhoto": "sendPhoto", "SendVideo": "sendVideo", "SendAnimation": "sendAnimation",
    "SendDocument": "sendDocument", "SendAudio": "sendAudio", "SendVoice": "sendVoice",
    "CopyMessage": "copyMessage", "EditMessageCaption": "editMessageCaption",
    "EditMessageReplyMarkup": "editMessageReplyMarkup",
}

_STATUS = ("✅", "❌", "⚠", "⏳", "🚫", "🎉", "✔", "☑", "🔴", "🟢")


def restyle_text(text: str) -> str:
    """
    New text style for old messages: a plain one-line headline that starts with a status
    emoji ("✅ Campaign saved!") becomes bold ("✅ <b>Campaign saved!</b>").
    Anything that already has formatting, is long, or is part of a status list is untouched.
    """
    try:
        if not text or not text.startswith(_STATUS):
            return text
        first, sep, rest = text.partition("\n")
        if "<" in first or ">" in first or len(first) > 90:
            return text
        if rest and not rest.startswith("\n"):          # next line directly follows -> maybe a list
            if rest.lstrip().startswith(_STATUS):
                return text
        i = 1
        while i < len(first) and first[i] in "\ufe0f ":
            i += 1
        head, body = first[:i], first[i:].strip()
        if not body:
            return text
        return f"{head.rstrip()} <b>{body}</b>" + sep + rest
    except Exception:
        return text


_RETRY_HINTS = ("emoji", "entit", "icon", "style", "button", "custom")


def _worth_retry(description: str) -> bool:
    d = (description or "").lower()
    return any(h in d for h in _RETRY_HINTS) and "not modified" not in d


# ── shared dict transformer (raw Bot API payloads) ────────────────────────────

def _strip_style(markup: dict) -> dict:
    """Remove colour + icon from every button (last-resort plain form)."""
    if not isinstance(markup, dict) or "inline_keyboard" not in markup:
        return markup
    new = dict(markup)
    new["inline_keyboard"] = [
        [{k: v for k, v in b.items() if k not in ("style", "icon_custom_emoji_id")} if isinstance(b, dict) else b
         for b in row]
        for row in markup["inline_keyboard"]
    ]
    return new


def transform_payload(method: str, payload: dict, premium: bool, plain: bool = False) -> dict:
    """Return a new payload with new-UI emoji / buttons applied. Never raises.
    plain=True is the fallback form: no premium emoji, no button colours/icons."""
    try:
        premium = premium and not plain
        p = dict(payload)
        tf = _TEXT_FIELDS.get(method)
        if tf and isinstance(p.get(tf[0]), str):
            key, ekey = tf
            pm = str(getattr(p.get("parse_mode"), "value", p.get("parse_mode")) or "")
            if pm.upper() == "HTML":
                txt = restyle_text(p[key])
                p[key] = premiumize_html(txt) if premium else strip_premium_emojis(txt)
            elif not pm and premium:
                ents = premiumize_entities(p[key], p.get(ekey))
                if ents:
                    p[ekey] = ents
        if method in _MARKUP_METHODS and isinstance(p.get("reply_markup"), dict):
            p["reply_markup"] = decorate_markup_dict(p["reply_markup"], premium and not plain)
            if plain:
                p["reply_markup"] = _strip_style(p["reply_markup"])
        return p
    except Exception as e:  # pragma: no cover
        logger.warning(f"transform_payload failed ({method}): {e}")
        return payload


# ── httpx hook ────────────────────────────────────────────────────────────────

def install_httpx_layer() -> None:
    import httpx
    if getattr(httpx.AsyncClient.post, "_ui_layer", False):
        return
    orig_post = httpx.AsyncClient.post

    async def post(self, url, *args, **kwargs):
        first_kwargs, fallback_kwargs = kwargs, None
        try:
            payload = kwargs.get("json")
            su = str(url)
            if isinstance(payload, dict) and "api.telegram.org/bot" in su:
                method = su.split("?")[0].rsplit("/", 1)[-1]
                if method in _TEXT_FIELDS or method in _MARKUP_METHODS:
                    premium = await is_bot_premium()
                    first_kwargs = dict(kwargs, json=transform_payload(method, payload, premium))
                    # always keep a plain version: if Telegram rejects an icon / colour / premium
                    # emoji, the message is re-sent once without them
                    fallback_kwargs = dict(kwargs, json=transform_payload(method, payload, False, plain=True))
        except Exception as e:  # pragma: no cover
            logger.warning(f"httpx ui layer: {e}")
            first_kwargs, fallback_kwargs = kwargs, None

        resp = await orig_post(self, url, *args, **first_kwargs)
        if fallback_kwargs is not None and resp.status_code == 400:
            try:
                desc = resp.json().get("description", "")
            except Exception:
                desc = ""
            if _worth_retry(desc):
                logger.warning(f"Telegram refused premium UI ({desc}) - retrying in plain form")
                resp = await orig_post(self, url, *args, **fallback_kwargs)
        return resp

    post._ui_layer = True
    httpx.AsyncClient.post = post


# ── aiogram hook ──────────────────────────────────────────────────────────────

def _effective_parse_mode(bot, method):
    pm = getattr(method, "parse_mode", None)
    if pm is not None and not isinstance(pm, str) and hasattr(pm, "name") and not hasattr(pm, "value"):
        # aiogram "Default('parse_mode')" sentinel -> the bot's default
        name = pm.name
        pm = getattr(bot, name, None)
        if pm is None:
            pm = getattr(getattr(bot, "default", None), name, None)
    return str(getattr(pm, "value", pm) or "")


def _convert_method(bot, method, premium: bool, plain: bool = False):
    name = _AIO_NAMES.get(type(method).__name__)
    if not name:
        return method
    update = {}
    tf = _TEXT_FIELDS.get(name)
    if tf:
        key, ekey = tf
        text = getattr(method, key, None)
        if isinstance(text, str):
            pm = _effective_parse_mode(bot, method)
            if pm.upper() == "HTML":
                txt = restyle_text(text)
                update[key] = premiumize_html(txt) if premium else strip_premium_emojis(txt)
            elif not pm and premium:
                ents = premiumize_entities(text, getattr(method, ekey, None))
                if ents:
                    update[ekey] = ents
    rm = getattr(method, "reply_markup", None)
    if rm is not None and hasattr(rm, "inline_keyboard") and hasattr(rm, "model_dump"):
        md = decorate_markup_dict(rm.model_dump(exclude_none=True), premium and not plain)
        update["reply_markup"] = _strip_style(md) if plain else md
    if not update:
        return method
    return method.model_copy(update=update)


async def aiogram_ui_middleware(make_request, bot, method):
    try:
        premium = await is_bot_premium()
        converted = _convert_method(bot, method, premium)
    except Exception as e:  # pragma: no cover
        logger.warning(f"aiogram ui layer: {e}")
        premium, converted = False, method
    try:
        return await make_request(bot, converted)
    except Exception as e:
        if converted is not method and type(e).__name__ == "TelegramBadRequest" and _worth_retry(str(e)):
            logger.warning(f"Telegram refused the new UI ({e}) - retrying in plain form")
            return await make_request(bot, _convert_method(bot, method, False, plain=True))
        raise


def install_aiogram_layer(bot) -> None:
    bot.session.middleware(aiogram_ui_middleware)
