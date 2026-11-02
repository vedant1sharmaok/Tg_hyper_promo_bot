"""
utils/link_parser.py — pure-Python parsing of Telegram group / channel / post references.

No Telegram / Telethon imports here so it can be unit-tested on its own.

Supported group formats (all of these can be mixed in one message, separated by
commas, spaces, semicolons, new lines, bullets, numbering ...):

    @username                       username
    https://t.me/username           http://t.me/username      t.me/username
    telegram.me/username            telegram.dog/username     https://t.me/s/username
    https://t.me/username/123       (post link -> the channel/group username)
    https://t.me/+HASH              t.me/+HASH                +HASH
    https://t.me/joinchat/HASH      t.me/joinchat/HASH
    tg://join?invite=HASH           tg://resolve?domain=username
    https://telegram.me/joinchat/HASH

Private-channel post links (t.me/c/<id>/<msg>) and bare numeric ids cannot be
*joined* (no username / invite) and are reported as "unsupported" by the caller.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# usernames: 5-32 chars, letters/digits/underscore, must start with a letter.
# We accept 4+ to be lenient with a few legacy short usernames.
_USERNAME_RE = r"[A-Za-z][A-Za-z0-9_]{3,31}"
_HASH_RE     = r"[A-Za-z0-9_-]{8,}"

_HOSTS = r"(?<![A-Za-z0-9_.@-])(?:https?://)?(?:www\.)?(?:t|telegram)\.(?:me|dog)"

# Order matters: most specific first.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("invite",   re.compile(rf"tg://join\?invite=({_HASH_RE})", re.I)),
    ("username", re.compile(rf"tg://resolve\?domain=({_USERNAME_RE})", re.I)),
    ("invite",   re.compile(rf"{_HOSTS}/joinchat/({_HASH_RE})", re.I)),
    ("invite",   re.compile(rf"{_HOSTS}/\+({_HASH_RE})", re.I)),
    ("private_post", re.compile(rf"{_HOSTS}/c/(\d+)(?:/\d+)*", re.I)),
    ("username", re.compile(rf"{_HOSTS}/s/({_USERNAME_RE})", re.I)),
    ("username", re.compile(rf"{_HOSTS}/({_USERNAME_RE})(?![A-Za-z0-9_])", re.I)),
    ("username", re.compile(rf"(?<![A-Za-z0-9_/.])@({_USERNAME_RE})(?![A-Za-z0-9_])")),
]

# t.me/<reserved> are not groups
_RESERVED = {"joinchat", "addstickers", "addemoji", "share", "proxy", "socks",
             "login", "setlanguage", "bg", "iv", "c", "s", "addtheme", "boost"}


@dataclass(frozen=True)
class GroupRef:
    kind: str          # "username" | "invite" | "private_post" | "numeric" | "invalid"
    value: str         # username (no @) / invite hash / numeric id / raw text
    raw: str           # what the user typed
    bare: bool = False # True when it was a plain word with no @ / link (least certain match)

    @property
    def canonical(self) -> str:
        """Form that is stored on campaigns and understood by Telethon."""
        if self.kind == "username":
            return "@" + self.value
        if self.kind == "invite":
            return f"https://t.me/+{self.value}"
        return self.raw

    @property
    def joinable(self) -> bool:
        return self.kind in ("username", "invite")


def _clean(token: str) -> str:
    return token.strip().strip("•·-–—*>()[]{}<>\"'`,;|").strip()


def parse_group_ref(token: str) -> GroupRef:
    """Parse ONE reference. Returns GroupRef(kind='invalid') if unrecognised."""
    raw = token
    t0 = (token or "").strip()
    # bare numeric id (-100123..., 123456) — check BEFORE stripping bullets,
    # otherwise the leading "-" of a peer id would be removed.
    if re.fullmatch(r"-?\d{5,}", t0):
        return GroupRef("numeric", t0, raw)
    t = _clean(token or "")
    if not t:
        return GroupRef("invalid", "", raw)

    for kind, rx in _PATTERNS:
        m = rx.search(t)
        if m:
            val = m.group(1)
            if kind == "username":
                if val.lower() in _RESERVED:
                    continue
                return GroupRef("username", val, raw)
            return GroupRef(kind, val, raw)

    # bare "+HASH"
    m = re.fullmatch(rf"\+({_HASH_RE})", t)
    if m:
        return GroupRef("invite", m.group(1), raw)

    # bare username without @ (e.g. "mygroup")
    if re.fullmatch(_USERNAME_RE, t) and t.lower() not in _RESERVED:
        return GroupRef("username", t, raw, True)

    return GroupRef("invalid", t, raw)


_LIST_SEP   = re.compile(r"[,;|]")
_NUMBERING  = re.compile(r"\d{1,3}[.)\-:]")


def extract_group_refs(text: str, dedupe: bool = True) -> list[GroupRef]:
    """
    Pull every group reference out of free text (multi-line, comma separated,
    pasted lists, numbered lists ...). Invalid fragments are kept as
    kind='invalid' so the caller can tell the user which ones were skipped.

    Links, @usernames and +invite hashes are recognised anywhere. A *plain word*
    (no @, no link) is only accepted when it stands alone — on its own line or as one
    comma/semicolon separated item — so a sentence like "please join these: @a @b"
    doesn't turn "please", "join", "these" into username lookups.
    """
    if not text:
        return []
    out: list[GroupRef] = []
    seen: set[tuple[str, str]] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = _LIST_SEP.split(line) if _LIST_SEP.search(line) else [line]
        for part in parts:
            words = [w for w in part.split() if not _NUMBERING.fullmatch(w)]   # drop "1." / "2)" ...
            words = [w for w in words if _clean(w) or re.fullmatch(r"-?\d{5,}", w)]  # drop stray bullets
            if not words:
                continue
            for w in words:
                ref = parse_group_ref(w)
                if ref.kind == "username" and ref.bare and len(words) > 1:
                    ref = GroupRef("invalid", w, w)
                key = (ref.kind, ref.value.lower())
                if dedupe and ref.kind != "invalid":
                    if key in seen:
                        continue
                    seen.add(key)
                out.append(ref)
    return out


def normalize_group_list(text: str) -> tuple[list[str], list[str]]:
    """
    For campaign wizards: returns (canonical_groups, rejected_tokens).
    canonical forms are '@username' or 'https://t.me/+HASH'.
    """
    good, bad = [], []
    for ref in extract_group_refs(text):
        if ref.joinable:
            good.append(ref.canonical)
        elif ref.kind == "numeric":
            good.append(ref.value)         # joined-group peer ids are valid send targets
        else:
            bad.append(ref.raw)
    return good, bad


def group_key(value: str) -> str:
    """Comparison key so '@Foo', 'https://t.me/foo' and 'foo' all match."""
    ref = parse_group_ref(value)
    if ref.kind in ("username", "invite", "numeric"):
        return f"{ref.kind}:{ref.value.lower()}"
    return value.strip().lower()


# ── Post links (forward-post campaigns) ───────────────────────────────────────

@dataclass(frozen=True)
class PostRef:
    chat: str | int     # username (str) or -100<id> (int) for private channels
    msg_id: int
    private: bool       # True for t.me/c/<id>/<msg> links


_POST_PUBLIC  = re.compile(
    rf"{_HOSTS}/(?:s/)?({_USERNAME_RE})/(?:\d+/)?(\d+)(?:[/?#].*)?$", re.I)
_POST_PRIVATE = re.compile(
    rf"{_HOSTS}/c/(\d+)/(?:\d+/)?(\d+)(?:[/?#].*)?$", re.I)


def parse_post_link(text: str) -> PostRef | None:
    """
    https://t.me/channel/123          https://t.me/channel/123?single
    https://t.me/s/channel/123        https://t.me/channel/5/123 (topic/thread)
    https://t.me/c/1234567890/55      (private channel — account must be a member)
    """
    t = (text or "").strip()
    m = _POST_PRIVATE.search(t)
    if m:
        return PostRef(int(f"-100{m.group(1)}"), int(m.group(2)), True)
    m = _POST_PUBLIC.search(t)
    if m and m.group(1).lower() not in _RESERVED:
        return PostRef(m.group(1), int(m.group(2)), False)
    return None
