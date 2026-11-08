"""
utils/html_entities.py — Telegram-style HTML  ->  (plain text, entities).

Why: Auto DM is sent by a *user account* (Telethon). Premium / custom emoji only survive
when they reach Telegram as `MessageEntityCustomEmoji`; relying on a library's HTML parser
silently turns them into the plain fallback emoji on some versions. We therefore parse the
stored HTML ourselves and hand Telethon the entities explicitly.

Also provides `split_html()` to cut long HTML into chunks that fit a Telegram message
without breaking tags (used by the full campaign preview).
"""
from __future__ import annotations

import html as _html
import re
from html.parser import HTMLParser

_TYPE_BY_TAG = {
    "b": "bold", "strong": "bold",
    "i": "italic", "em": "italic",
    "u": "underline", "ins": "underline",
    "s": "strikethrough", "strike": "strikethrough", "del": "strikethrough",
    "code": "code", "pre": "pre",
    "tg-spoiler": "spoiler",
    "blockquote": "blockquote",
}


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.pos = 0                      # utf-16 offset
        self.stack: list[dict] = []
        self.entities: list[dict] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = dict(attrs)
        ent = None
        if tag in ("tg-emoji", "emoji"):                 # both tag spellings the bot has stored over time
            cid = a.get("emoji-id") or a.get("emoji_id") or a.get("id")
            if cid and str(cid).isdigit():
                ent = {"type": "custom_emoji", "custom_emoji_id": str(cid)}
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                ent = {"type": "text_link", "url": href}
        elif tag == "span" and "tg-spoiler" in (a.get("class") or ""):
            ent = {"type": "spoiler"}
        elif tag == "code" and self.stack and self.stack[-1]["tag"] == "pre":
            self.stack.append({"tag": tag, "ent": None, "start": self.pos})
            return
        elif tag in _TYPE_BY_TAG:
            ent = {"type": _TYPE_BY_TAG[tag]}
            if tag == "pre":
                ent["language"] = ""
        self.stack.append({"tag": tag, "ent": ent, "start": self.pos})

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                item = self.stack.pop(i)
                # tags opened after it and never closed are dropped (forgiving parser)
                del self.stack[i:]
                if item["ent"] and self.pos > item["start"]:
                    e = dict(item["ent"])
                    e["offset"] = item["start"]
                    e["length"] = self.pos - item["start"]
                    self.entities.append(e)
                return

    def handle_data(self, data):
        self.text.append(data)
        self.pos += _u16(data)

    def close(self):
        super().close()
        while self.stack:                           # close anything left open
            item = self.stack.pop()
            if item["ent"] and self.pos > item["start"]:
                e = dict(item["ent"])
                e["offset"] = item["start"]
                e["length"] = self.pos - item["start"]
                self.entities.append(e)


def html_to_entities(src: str) -> tuple[str, list[dict]]:
    """'<b>Hi</b> <tg-emoji emoji-id="1">🔥</tg-emoji>' -> ('Hi 🔥', [bold, custom_emoji])."""
    p = _Parser()
    p.feed(src or "")
    p.close()
    ents = sorted(p.entities, key=lambda e: (e["offset"], -e["length"]))
    return "".join(p.text), ents


def to_telethon_entities(entities: list[dict]) -> list:
    """Bot-API-style entity dicts -> Telethon MessageEntity objects (unknown types skipped)."""
    from telethon.tl import types as T
    out = []
    for e in entities:
        o, l, t = e["offset"], e["length"], e["type"]
        if t == "bold":            out.append(T.MessageEntityBold(o, l))
        elif t == "italic":        out.append(T.MessageEntityItalic(o, l))
        elif t == "underline":     out.append(T.MessageEntityUnderline(o, l))
        elif t == "strikethrough": out.append(T.MessageEntityStrike(o, l))
        elif t == "code":          out.append(T.MessageEntityCode(o, l))
        elif t == "pre":           out.append(T.MessageEntityPre(o, l, e.get("language", "")))
        elif t == "spoiler":       out.append(T.MessageEntitySpoiler(o, l))
        elif t == "blockquote":    out.append(T.MessageEntityBlockquote(o, l))
        elif t == "text_link":     out.append(T.MessageEntityTextUrl(o, l, e["url"]))
        elif t == "custom_emoji":  out.append(T.MessageEntityCustomEmoji(o, l, int(e["custom_emoji_id"])))
    return out


# ── splitting long HTML ───────────────────────────────────────────────────────

_TOKEN_RE = re.compile(r"(<[^>]*>)")
_VOID = {"br", "hr", "img"}


def split_html(text: str, limit: int = 3500) -> list[str]:
    """
    Cut HTML into chunks of at most `limit` characters (HTML length). Cuts happen at line
    breaks / spaces where possible; tags open at a cut are closed at the end of the chunk and
    re-opened at the start of the next one, so every chunk is valid on its own.
    """
    text = text or ""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    stack: list[tuple[str, str]] = []                 # (name, full open tag)
    cur = ""

    def closing() -> str:
        return "".join(f"</{n}>" for n, _ in reversed(stack))

    def reopen() -> str:
        return "".join(t for _, t in stack)

    def flush():
        nonlocal cur
        if cur.strip():
            chunks.append(cur + closing())
        cur = reopen()

    # break text into atoms: tags stay whole, plain text is cut at whitespace
    atoms: list[str] = []
    for tok in _TOKEN_RE.split(text):
        if not tok:
            continue
        if tok.startswith("<") and tok.endswith(">"):
            atoms.append(tok)
        else:
            atoms.extend(a for a in re.split(r"(\s+)", tok) if a)

    for atom in atoms:
        is_tag = atom.startswith("<") and atom.endswith(">")
        reserve = len(closing()) + 40
        if len(cur) + len(atom) + reserve > limit and cur.strip():
            flush()
        if is_tag:
            m = re.match(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)", atom)
            if m:
                name = m.group(2).lower()
                if m.group(1):
                    for i in range(len(stack) - 1, -1, -1):
                        if stack[i][0] == name:
                            del stack[i:]
                            break
                elif name not in _VOID and not atom.rstrip().endswith("/>"):
                    stack.append((name, atom))
        # a single oversized word: hard cut
        while not is_tag and len(atom) > limit - len(closing()) - 40:
            room = max(1, limit - len(closing()) - 40 - len(cur))
            cur += atom[:room]
            atom = atom[room:]
            flush()
        cur += atom
    if cur.strip():
        chunks.append(cur + closing())
    return chunks or [""]


def plain_len(html_text: str) -> int:
    """Visible length of HTML text (what Telegram counts against the 1024 caption / 4096 limits)."""
    t, _ = html_to_entities(html_text)
    return _u16(t)


class TelethonHtml:
    """
    Telethon `parse_mode` object that turns the stored campaign HTML into plain text + EXPLICIT
    entities. Custom (premium) emoji keep exactly the id the user put in; plain emoji stay plain -
    nothing is re-mapped to the bot's own emoji. `keep_custom=False` is the fallback for accounts /
    chats that refuse custom emoji (same text, the normal fallback emoji instead).
    """

    def __init__(self, keep_custom: bool = True):
        self.keep_custom = keep_custom

    def parse(self, text):
        plain, ents = html_to_entities(text or "")
        if not self.keep_custom:
            ents = [e for e in ents if e["type"] != "custom_emoji"]
        return plain, to_telethon_entities(ents)

    def unparse(self, text, entities):          # never used for sending
        return text


def has_custom_emoji(html_text: str) -> bool:
    return bool(re.search(r"<(?:tg-)?emoji\b", html_text or "", re.I))
