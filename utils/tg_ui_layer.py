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
from utils.html_safe import sanitize_html, plain_text
from utils import raw_zone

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
# methods whose single text is only translated (toasts / alerts)
_TRANSLATE_ONLY = {"answerCallbackQuery": "text"}

# aiogram class name -> Bot API method name
_AIO_NAMES = {
    "SendMessage": "sendMessage", "EditMessageText": "editMessageText",
    "SendPhoto": "sendPhoto", "SendVideo": "sendVideo", "SendAnimation": "sendAnimation",
    "SendDocument": "sendDocument", "SendAudio": "sendAudio", "SendVoice": "sendVoice",
    "CopyMessage": "copyMessage", "EditMessageCaption": "editMessageCaption",
    "EditMessageReplyMarkup": "editMessageReplyMarkup",
    "AnswerCallbackQuery": "answerCallbackQuery",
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


def _html_text(text: str, premium: bool) -> str:
    """HTML text -> repaired, restyled, premium-emoji'd. User content (raw zones) is only repaired."""
    body, zones = raw_zone.extract(text)
    body = sanitize_html(restyle_text(body))
    body = premiumize_html(body) if premium else strip_premium_emojis(body)
    if premium:
        zone_fix = sanitize_html
    else:
        def zone_fix(z):
            return strip_premium_emojis(sanitize_html(z))
    return raw_zone.restore(body, zones, sanitize=zone_fix, keep_markers=True)


def _convert_payload(method: str, payload: dict, premium: bool, plain: bool = False) -> dict:
    """New-UI emoji / buttons / HTML repair. Raw-zone markers are KEPT (translation step needs them)."""
    try:
        premium = premium and not plain
        p = dict(payload)
        tf = _TEXT_FIELDS.get(method)
        if tf and isinstance(p.get(tf[0]), str):
            key, ekey = tf
            pm = str(getattr(p.get("parse_mode"), "value", p.get("parse_mode")) or "")
            if pm.upper() == "HTML":
                p[key] = _html_text(p[key], premium)
            elif not pm:
                if raw_zone.has_zones(p[key]):
                    p[key] = raw_zone.strip_markers(p[key])
                elif premium:
                    ents = premiumize_entities(p[key], p.get(ekey))
                    if ents:
                        p[ekey] = ents
        if method in _MARKUP_METHODS and isinstance(p.get("reply_markup"), dict):
            p["reply_markup"] = decorate_markup_dict(p["reply_markup"], premium)
            if plain:
                p["reply_markup"] = _strip_style(p["reply_markup"])
        return p
    except Exception as e:  # pragma: no cover
        logger.warning(f"convert_payload failed ({method}): {e}")
        return payload


def _finalize_payload(p: dict) -> dict:
    """Remove raw-zone markers from every text the user will see."""
    out = dict(p)
    for key in ("text", "caption"):
        if isinstance(out.get(key), str) and (raw_zone.OPEN in out[key] or raw_zone.CLOSE in out[key]):
            out[key] = raw_zone.strip_markers(out[key])
    rm = out.get("reply_markup")
    if isinstance(rm, dict) and "inline_keyboard" in rm:
        rows = []
        for row in rm["inline_keyboard"]:
            new_row = []
            for b in row:
                if isinstance(b, dict) and isinstance(b.get("text"), str) and (raw_zone.OPEN in b["text"] or raw_zone.CLOSE in b["text"]):
                    b = dict(b, text=raw_zone.strip_markers(b["text"]))
                new_row.append(b)
            rows.append(new_row)
        out["reply_markup"] = dict(rm, inline_keyboard=rows)
    return out


def transform_payload(method: str, payload: dict, premium: bool, plain: bool = False) -> dict:
    """Synchronous conversion (no translation). Never raises.
    plain=True is the fallback form: no premium emoji, no button colours/icons."""
    return _finalize_payload(_convert_payload(method, payload, premium, plain))


async def _translate_payload(method: str, p: dict, lang: str) -> dict:
    """Translate the text and the button labels of an already converted payload."""
    try:
        from services import i18n
        if not lang or lang == i18n.SOURCE_LANG:
            return p
        p = dict(p)
        texts: list[str] = []
        slots: list = []
        tf = _TEXT_FIELDS.get(method)
        if tf and isinstance(p.get(tf[0]), str):
            pm = str(getattr(p.get("parse_mode"), "value", p.get("parse_mode")) or "")
            if pm.upper() == "HTML" or not p.get(tf[1]):
                texts.append(p[tf[0]]); slots.append(("field", tf[0]))
        elif method in _TRANSLATE_ONLY and isinstance(p.get(_TRANSLATE_ONLY[method]), str):
            texts.append(p[_TRANSLATE_ONLY[method]]); slots.append(("field", _TRANSLATE_ONLY[method]))
        rm = p.get("reply_markup")
        if method in _MARKUP_METHODS and isinstance(rm, dict) and "inline_keyboard" in rm:
            for r, row in enumerate(rm["inline_keyboard"]):
                for c, b in enumerate(row):
                    if isinstance(b, dict) and isinstance(b.get("text"), str) and b["text"].strip():
                        texts.append(b["text"]); slots.append(("btn", r, c))
        if not texts:
            return p
        out = await i18n.translate_many(texts, lang)
        if any(s[0] == "btn" for s in slots):
            rows = [list(row) for row in rm["inline_keyboard"]]
            p["reply_markup"] = dict(rm, inline_keyboard=rows)
        for slot, new in zip(slots, out):
            if slot[0] == "field":
                p[slot[1]] = new
            else:
                _, r, c = slot
                p["reply_markup"]["inline_keyboard"][r][c] = dict(p["reply_markup"]["inline_keyboard"][r][c], text=new[:64] or "…")
        return p
    except Exception as e:  # pragma: no cover
        logger.warning(f"translate_payload failed ({method}): {e}")
        return p


async def atransform_payload(method: str, payload: dict, premium: bool, plain: bool = False, lang: str | None = None) -> dict:
    """Full pipeline for one raw Bot API call: repair -> emoji/buttons -> translate -> finalize."""
    p = _convert_payload(method, payload, premium, plain)
    if lang:
        p = await _translate_payload(method, p, lang)
    return _finalize_payload(p)


def bare_payload(method: str, payload: dict) -> dict:
    """Last resort: no parse mode, no tags, no premium, no button styling. Never raises."""
    try:
        p = transform_payload(method, payload, False, plain=True)
        tf = _TEXT_FIELDS.get(method)
        if tf and isinstance(p.get(tf[0]), str):
            p[tf[0]] = plain_text(p[tf[0]])
            p.pop("parse_mode", None)
            p.pop(tf[1], None)
        return p
    except Exception:  # pragma: no cover
        return payload


def _is_parse_error(description: str) -> bool:
    d = (description or "").lower()
    return "parse" in d or "entit" in d


async def _lang_for(chat_id) -> str:
    """Reader's language: private chat id == user id; callbacks fall back to the current update's user."""
    try:
        from services import i18n
        uid = chat_id if isinstance(chat_id, int) else i18n.current_user_id.get()
        if uid is None and isinstance(chat_id, str) and chat_id.lstrip("-").isdigit():
            uid = int(chat_id)
        return await i18n.get_user_lang(uid) if uid else i18n.DEFAULT_LANG
    except Exception:
        return "en"


# ── httpx hook ────────────────────────────────────────────────────────────────

def install_httpx_layer() -> None:
    import httpx
    if getattr(httpx.AsyncClient.post, "_ui_layer", False):
        return
    orig_post = httpx.AsyncClient.post

    async def post(self, url, *args, **kwargs):
        payload = kwargs.get("json")
        method = None
        lang = None
        first_kwargs = kwargs
        try:
            su = str(url)
            if isinstance(payload, dict) and "api.telegram.org/bot" in su:
                method = su.split("?")[0].rsplit("/", 1)[-1]
                if method in _TEXT_FIELDS or method in _MARKUP_METHODS or method in _TRANSLATE_ONLY:
                    premium = await is_bot_premium()
                    lang = await _lang_for(payload.get("chat_id"))
                    first_kwargs = dict(kwargs, json=await atransform_payload(method, payload, premium, False, lang))
                else:
                    method = None
        except Exception as e:  # pragma: no cover
            logger.warning(f"httpx ui layer: {e}")
            first_kwargs, method = kwargs, None

        resp = await orig_post(self, url, *args, **first_kwargs)
        if method and resp.status_code == 400:
            try:
                desc = resp.json().get("description", "")
            except Exception:
                desc = ""
            if _worth_retry(desc):
                logger.warning(f"Telegram refused the new UI ({desc}) - retrying in plain form")
                plain = await atransform_payload(method, payload, False, True, lang)
                resp = await orig_post(self, url, *args, **dict(kwargs, json=plain))
                if resp.status_code == 400:
                    try:
                        desc2 = resp.json().get("description", "")
                    except Exception:
                        desc2 = ""
                    if _is_parse_error(desc2):
                        logger.warning(f"Still unparsable ({desc2}) - sending without formatting")
                        resp = await orig_post(self, url, *args, **dict(kwargs, json=bare_payload(method, plain)))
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


def _markup_dict(rm):
    if rm is None:
        return None
    if isinstance(rm, dict):
        return rm if "inline_keyboard" in rm else None
    if hasattr(rm, "inline_keyboard") and hasattr(rm, "model_dump"):
        return rm.model_dump(exclude_none=True)
    return None


def _view_of(bot, method, name: str) -> dict:
    """The parts of an aiogram method the UI layer works on, as a payload-like dict."""
    view: dict = {}
    tf = _TEXT_FIELDS.get(name)
    if tf:
        text = getattr(method, tf[0], None)
        if isinstance(text, str):
            view[tf[0]] = text
            view["parse_mode"] = _effective_parse_mode(bot, method)
            ents = getattr(method, tf[1], None)
            if ents:
                view[tf[1]] = ents
    elif name in _TRANSLATE_ONLY:
        text = getattr(method, _TRANSLATE_ONLY[name], None)
        if isinstance(text, str):
            view[_TRANSLATE_ONLY[name]] = text
    md = _markup_dict(getattr(method, "reply_markup", None))
    if md is not None:
        view["reply_markup"] = md
    return view


async def _prepare_method(bot, method, premium: bool, plain: bool, lang: str | None, bare: bool = False):
    """Return the method to send (a copy when something changed)."""
    name = _AIO_NAMES.get(type(method).__name__)
    if not name:
        return method
    view = _view_of(bot, method, name)
    if not view:
        return method
    if bare:
        out = bare_payload(name, view)
    else:
        out = await atransform_payload(name, view, premium, plain, lang)
    update = {}
    tf = _TEXT_FIELDS.get(name)
    keys = [tf[0], tf[1]] if tf else []
    if name in _TRANSLATE_ONLY:
        keys.append(_TRANSLATE_ONLY[name])
    for k in keys:
        if k in view or k in out:
            if out.get(k) != view.get(k):
                update[k] = out.get(k)
    if bare and tf and tf[0] in view:
        update["parse_mode"] = None
        update[tf[1]] = None
    if "reply_markup" in view and out.get("reply_markup") != view["reply_markup"]:
        update["reply_markup"] = out["reply_markup"]
    return method.model_copy(update=update) if update else method


def _convert_method(bot, method, premium: bool, plain: bool = False):
    """Synchronous conversion without translation (kept for tests / simple callers)."""
    name = _AIO_NAMES.get(type(method).__name__)
    if not name:
        return method
    view = _view_of(bot, method, name)
    if not view:
        return method
    out = transform_payload(name, view, premium, plain)
    update = {}
    tf = _TEXT_FIELDS.get(name)
    for k in ([tf[0], tf[1]] if tf else []):
        if (k in view or k in out) and out.get(k) != view.get(k):
            update[k] = out.get(k)
    if "reply_markup" in view and out.get("reply_markup") != view["reply_markup"]:
        update["reply_markup"] = out["reply_markup"]
    return method.model_copy(update=update) if update else method


def _bare_method(bot, method):
    """Last resort for aiogram calls: plain text, no parse mode, no styling."""
    name = _AIO_NAMES.get(type(method).__name__)
    view = _view_of(bot, method, name) if name else {}
    if not view:
        return method
    out = bare_payload(name, view)
    tf = _TEXT_FIELDS.get(name)
    update = {}
    if tf and tf[0] in out:
        update.update({tf[0]: out[tf[0]], "parse_mode": None, tf[1]: None})
    if "reply_markup" in out:
        update["reply_markup"] = out["reply_markup"]
    return method.model_copy(update=update) if update else method


def _chat_id_of(method):
    cid = getattr(method, "chat_id", None)
    return cid


async def aiogram_ui_middleware(make_request, bot, method):
    premium = False
    converted = method
    try:
        premium = await is_bot_premium()
        lang = await _lang_for(_chat_id_of(method))
        converted = await _prepare_method(bot, method, premium, False, lang)
    except Exception as e:  # pragma: no cover
        logger.warning(f"aiogram ui layer: {e}")
        lang, converted = None, method
    try:
        return await make_request(bot, converted)
    except Exception as e:
        if converted is not method and type(e).__name__ == "TelegramBadRequest" and _worth_retry(str(e)):
            logger.warning(f"Telegram refused the new UI ({e}) - retrying in plain form")
            try:
                return await make_request(bot, await _prepare_method(bot, method, False, True, lang))
            except Exception as e2:
                if type(e2).__name__ == "TelegramBadRequest" and _is_parse_error(str(e2)):
                    logger.warning(f"Still unparsable ({e2}) - sending without formatting")
                    return await make_request(bot, _bare_method(bot, method))
                raise
        raise


def install_aiogram_layer(bot) -> None:
    bot.session.middleware(aiogram_ui_middleware)


def make_lang_middleware():
    """Dispatcher outer middleware: remembers whose update is being handled, so replies that have no
    chat_id (callback answers / toasts) are translated for the right person."""
    from aiogram import BaseMiddleware
    from services import i18n

    class LangContextMiddleware(BaseMiddleware):
        async def __call__(self, handler, event, data):
            user = data.get("event_from_user")
            token = i18n.current_user_id.set(getattr(user, "id", None))
            try:
                return await handler(event, data)
            finally:
                i18n.current_user_id.reset(token)

    return LangContextMiddleware()
