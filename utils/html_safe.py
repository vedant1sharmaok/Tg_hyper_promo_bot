"""
Telegram-HTML safety net.

Telegram answers "400 can't parse entities" when a message has an unclosed / stray tag,
a closing tag with attributes (</blockquote expandable>), an unknown tag (<class 'x'> inside an
error text) or a raw "<" / "&".  sanitize_html() repairs such text so the message is still
delivered with its formatting; plain_text() is the last-resort "no formatting at all" form.

Only the tags Telegram supports are kept:
  b strong i em u ins s strike del a code pre tg-spoiler tg-emoji blockquote (expandable)
  span (only class="tg-spoiler")
"""
from __future__ import annotations

import html
import re

_TAG_RE = re.compile(r"<(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^<>]*?)?)\s*(/?)>")
_ENTITY_RE = re.compile(r"&(?:[a-zA-Z]{2,8}|#\d{1,6}|#x[0-9a-fA-F]{1,6});")

_ALLOWED = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre",
    "tg-spoiler", "tg-emoji", "blockquote", "span",
}
_VOID_ATTR_OK = {
    "a": ("href",),
    "tg-emoji": ("emoji-id",),
    "span": ("class",),
    "pre": (),
    "code": ("class",),
    "blockquote": ("expandable",),
}
_LEGACY_OPEN = re.compile(r"""<emoji\s+id=["']?(\d+)["']?\s*>""", re.I)   # old <emoji id=N> form
_ATTR_RE = re.compile(r"""([a-zA-Z-]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?""")


def _escape_text(s: str) -> str:
    """Escape raw < > & in plain text, keeping already-valid entities (&amp; &lt; ...)."""
    out, last = [], 0
    for m in _ENTITY_RE.finditer(s):
        out.append(html.escape(s[last:m.start()], quote=False))
        out.append(m.group(0))
        last = m.end()
    out.append(html.escape(s[last:], quote=False))
    return "".join(out)


def _clean_attrs(name: str, raw: str) -> str:
    allowed = _VOID_ATTR_OK.get(name, ())
    if not allowed or not raw.strip():
        return ""
    parts = []
    for am in _ATTR_RE.finditer(raw):
        key, val = am.group(1).lower(), am.group(2)
        if key not in allowed:
            continue
        if val is None:
            parts.append(key)
            continue
        val = val.strip("\"'")
        if name == "span" and val != "tg-spoiler":
            continue
        if name == "code" and not val.startswith("language-"):
            continue
        parts.append(f'{key}="{html.escape(val, quote=True) if key == "href" else val}"')
    return (" " + " ".join(parts)) if parts else ""


def sanitize_html(text: str) -> str:
    """Return text that Telegram's HTML parser accepts. Never raises."""
    if not text:
        return text
    try:
        text = _LEGACY_OPEN.sub(r'<tg-emoji emoji-id="\1">', text).replace("</emoji>", "</tg-emoji>")
        out: list[str] = []
        stack: list[str] = []
        pos = 0
        for m in _TAG_RE.finditer(text):
            out.append(_escape_text(text[pos:m.start()]))
            pos = m.end()
            closing, name, rawattrs, selfclose = m.group(1), m.group(2).lower(), m.group(3), m.group(4)
            if name not in _ALLOWED:
                out.append(_escape_text(m.group(0)))          # e.g. "<class 'x'>" shown as text
                continue
            if closing:
                if name in stack:
                    while stack:                                # close anything opened inside first
                        top = stack.pop()
                        out.append(f"</{top}>")
                        if top == name:
                            break
                # stray closing tag -> dropped
                continue
            if selfclose:
                continue
            attrs = _clean_attrs(name, rawattrs)
            if name == "a" and "href" not in attrs:
                continue                                       # link without href: keep the text only
            if name == "tg-emoji" and "emoji-id" not in attrs:
                continue
            if name == "span" and "tg-spoiler" not in attrs:
                continue
            stack.append(name)
            out.append(f"<{name}{attrs}>")
        out.append(_escape_text(text[pos:]))
        while stack:
            out.append(f"</{stack.pop()}>")
        return "".join(out)
    except Exception:  # pragma: no cover
        return plain_text(text)


_ANY_TAG_RE = re.compile(r"</?\s*[a-zA-Z][a-zA-Z0-9-]*(?:\s+[^<>]*?)?\s*/?>")


def plain_text(text: str) -> str:
    """Last resort: drop every tag and unescape entities (send with no parse_mode)."""
    if not text:
        return text
    return html.unescape(_ANY_TAG_RE.sub("", text))
