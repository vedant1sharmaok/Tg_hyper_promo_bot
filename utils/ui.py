"""
Falcron Ads - design kit (the "new text style").

One place that defines how every screen looks, so texts stay consistent:

    <b>🚀 TITLE</b>                      header()
    <i>short subtitle</i>                subtitle()
    <blockquote>explanation</blockquote> quote()      (expandable=True for long text)
    ▸ Label: value                       kv()
    ━━━━━━━━━━━━━━━━                     DIV
    ✅ <b>Saved</b> - details            ok() / err() / warn() / info() / wait()
    ▰▰▰▰▱▱▱▱▱▱ 40%                       progress()
    🟢 ON / 🔴 OFF                       badge()

Write plain emoji in the text. They are turned into premium emoji at send time
(utils/tg_ui_layer.py) and fall back to normal emoji if premium is off.
All helpers expect already-HTML-safe input; use esc() for user-provided values.
"""
from __future__ import annotations

import html
import logging
import os

import httpx

from utils.styled_buttons import send_styled, SB_ROW

logger = logging.getLogger("utils.ui")

BRAND = "Falcron Ads"
DIV = "━━━━━━━━━━━━━━━━"
THIN = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"


def esc(v) -> str:
    return html.escape(str(v), quote=False)


def header(icon: str, title: str, subtitle: str | None = None) -> str:
    out = f"<b>{icon} {title}</b>"
    if subtitle:
        out += f"\n<i>{subtitle}</i>"
    return out


def subtitle(text: str) -> str:
    return f"<i>{text}</i>"


def quote(text: str, expandable: bool = False) -> str:
    # NOTE: the closing tag must be a bare </blockquote> (Telegram rejects </blockquote expandable>)
    open_tag = "<blockquote expandable>" if expandable else "<blockquote>"
    return f"{open_tag}{text}</blockquote>"


def kv(label: str, value, icon: str = "▸") -> str:
    return f"{icon} <b>{label}:</b> {value}"


def bullets(items, icon: str = "•") -> str:
    return "\n".join(f"{icon} {i}" for i in items)


def section(title: str, lines) -> str:
    body = lines if isinstance(lines, str) else "\n".join(lines)
    return f"<b>{title}</b>\n{body}"


def code(v) -> str:
    return f"<code>{esc(v)}</code>"


def ok(text: str, detail: str | None = None) -> str:
    return f"✅ <b>{text}</b>" + (f"\n{detail}" if detail else "")


def err(text: str, detail: str | None = None) -> str:
    return f"❌ <b>{text}</b>" + (f"\n{detail}" if detail else "")


def warn(text: str, detail: str | None = None) -> str:
    return f"⚠️ <b>{text}</b>" + (f" - <i>{detail}</i>" if detail else "")


def info(text: str, detail: str | None = None) -> str:
    return f"📋 <b>{text}</b>" + (f"\n{detail}" if detail else "")


def wait(text: str) -> str:
    return f"⏳ <i>{text}</i>"


def badge(on: bool, on_txt: str = "ON", off_txt: str = "OFF") -> str:
    return f"🟢 <b>{on_txt}</b>" if on else f"🔴 <b>{off_txt}</b>"


def progress(value: float, total: float, width: int = 10) -> str:
    if not total:
        return "▱" * width + " —"
    pct = max(0.0, min(1.0, value / total))
    filled = round(pct * width)
    return "▰" * filled + "▱" * (width - filled) + f" {int(pct * 100)}%"


def screen(icon: str, title: str, subtitle_text: str | None = None, body: str | None = None,
           footer: str | None = None) -> str:
    """Standard screen: header, optional subtitle, body, divider + footer."""
    parts = [header(icon, title, subtitle_text)]
    if body:
        parts.append(body)
    if footer:
        parts.append(f"{DIV}\n{footer}")
    return "\n\n".join(parts)


def trim_html(text: str, limit: int = 400) -> str:
    """Shorten HTML to ~limit characters without cutting a tag in half (open tags are closed by the
    send-time repair in utils/html_safe.py)."""
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if cut.rfind("<") > cut.rfind(">"):            # inside a tag -> drop the partial tag
        cut = cut[:cut.rfind("<")]
    return cut.rstrip() + "…"


def kb_to_rows(markup) -> list:
    """aiogram InlineKeyboardMarkup -> list of rows of button dicts."""
    rows = []
    for row in markup.inline_keyboard:
        rows.append([b.model_dump(exclude_none=True) for b in row])
    return rows


# ── show a screen: edit in place, fall back to caption edit, then re-send ─────

async def show_screen(call_or_msg, text: str, rows: list, fid: str | None = None, mtype: str | None = None):
    """
    Callback -> edit the message in place (text, then caption); if that is impossible
    delete it and send a fresh one. Plain message -> send a new one.
    Emoji/button styling is applied by utils/tg_ui_layer.py.
    """
    tok = os.getenv("BOT_TOKEN")
    is_cb = hasattr(call_or_msg, "message")
    msg = call_or_msg.message if is_cb else call_or_msg
    chat_id = msg.chat.id

    if tok and is_cb:
        base = f"https://api.telegram.org/bot{tok}"
        markup = {"inline_keyboard": [r if isinstance(r, list) else [r] for r in rows]}
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                if not fid:
                    r = await client.post(f"{base}/editMessageText", json={
                        "chat_id": chat_id, "message_id": msg.message_id, "text": text,
                        "parse_mode": "HTML", "reply_markup": markup, "disable_web_page_preview": True})
                    if r.json().get("ok"):
                        return
                r2 = await client.post(f"{base}/editMessageCaption", json={
                    "chat_id": chat_id, "message_id": msg.message_id, "caption": text,
                    "parse_mode": "HTML", "reply_markup": markup})
                if r2.json().get("ok"):
                    return
                if "not modified" in str(r2.json().get("description", "")).lower():
                    return
                try:
                    await client.post(f"{base}/deleteMessage",
                                      json={"chat_id": chat_id, "message_id": msg.message_id})
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"show_screen edit failed: {e}")

    await send_styled(
        chat_id=chat_id, text=text, rows=rows, bot_token=tok,
        photo_file_id=fid if mtype == "photo" else None,
        video_file_id=fid if mtype == "video" else None,
    )
