"""
services/i18n.py - production translation engine for the whole bot.

HOW IT WORKS
------------
Every message / button the bot sends passes through utils/tg_ui_layer.py. For a reader whose
language is not English that layer calls translate_many() here, so NO text, button, menu or
sub-menu can escape translation, and no handler needs to be edited.

  1. A text is cut into lines. Each line is analysed: emoji (normal AND premium <tg-emoji>),
     HTML tags, <code>/<pre> blocks, URLs, @mentions, /commands, numbers, HTML entities and
     brand names are PROTECTED - they never reach the translation provider and are put back
     byte-for-byte afterwards. Only the words in between are translated.
  2. The words become a "template" (numbers etc. replaced by tokens), so
        "⏳ Next account in 30s"  and  "⏳ Next account in 5s"
     share ONE cached translation.
  3. Cache: memory (LRU) -> MongoDB collection `i18n_cache` (persistent, survives deploys).
     Every translation is saved, so each text is translated only once, ever.
  4. Misses go to the provider chain (LLM -> Google Cloud API -> free Google endpoint) in
     batches, with retries, per-provider circuit breaker and token validation. A reply that
     lost a token is repaired piece by piece; if that fails too the English text is shown
     (never a broken message) and the translation finishes in the background for next time.
  5. warmup() pre-translates every static string of the bot after deployment, so users do not
     wait for the first translation (see locales/ui_strings.json, tools/extract_strings.py).

Configuration (all optional):
  I18N_LLM_API_KEY / I18N_LLM_BASE_URL / I18N_LLM_MODEL   OpenAI-compatible chat API (best quality;
        default base https://openrouter.ai/api/v1, default model openai/gpt-4o-mini).
        Also readable from bot settings i18n_llm_api_key / i18n_llm_base_url / i18n_llm_model.
  GOOGLE_TRANSLATE_API_KEY      official Google Cloud Translation v2 API.
  I18N_WARMUP=0                 disable the background warm-up (default on).
  I18N_WARMUP_LANGS=users|all|zh,ar,id   which languages to pre-translate (default: users + zh,ar,id).
  I18N_TIMEOUT=8                seconds a user may wait for a missing translation before English is shown.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import os
import re
import time
from collections import OrderedDict

from utils import raw_zone

logger = logging.getLogger("services.i18n")

# ── languages ─────────────────────────────────────────────────────────────────
# code -> (picker label, English name for the translator)
LANGUAGES: dict[str, tuple[str, str]] = {
    "en": ("🇬🇧 English", "English"),
    "zh": ("🇨🇳 中文", "Simplified Chinese"),
    "ar": ("🇸🇦 العربية", "Arabic"),
    "id": ("🇮🇩 Bahasa Indonesia", "Indonesian"),
    "ru": ("🇷🇺 Русский", "Russian"),
    "hi": ("🇮🇳 हिन्दी", "Hindi"),
    "es": ("🇪🇸 Español", "Spanish"),
    "fr": ("🇫🇷 Français", "French"),
    "de": ("🇩🇪 Deutsch", "German"),
    "pt": ("🇧🇷 Português", "Brazilian Portuguese"),
    "tr": ("🇹🇷 Türkçe", "Turkish"),
    "fa": ("🇮🇷 فارسی", "Persian"),
    "bn": ("🇧🇩 বাংলা", "Bengali"),
    "ur": ("🇵🇰 اردو", "Urdu"),
    "vi": ("🇻🇳 Tiếng Việt", "Vietnamese"),
}
LANG_LABELS = {c: v[0] for c, v in LANGUAGES.items()}
DEFAULT_LANG = "en"

# Telegram language_code -> our code (used to pre-select a language for new users)
_TG_CODE_MAP = {"zh-hans": "zh", "zh-hant": "zh", "zh-cn": "zh", "zh-tw": "zh", "zh-hk": "zh",
                "pt-br": "pt", "pt-pt": "pt", "in": "id"}


def lang_from_telegram(code: str | None) -> str:
    c = (code or "").lower().replace("_", "-")
    c = _TG_CODE_MAP.get(c, c.split("-")[0])
    return c if c in LANGUAGES else DEFAULT_LANG


# script check: skip lines that are already written in the target script
_SCRIPTS = {
    "ru": r"[\u0400-\u04ff]", "ar": r"[\u0600-\u06ff]", "fa": r"[\u0600-\u06ff]", "ur": r"[\u0600-\u06ff]",
    "hi": r"[\u0900-\u097f]", "bn": r"[\u0980-\u09ff]", "zh": r"[\u4e00-\u9fff]",
}

# the language the bot's own texts are written in
SOURCE_LANG = "en"

# ── per-update language context ───────────────────────────────────────────────
current_user_id: contextvars.ContextVar = contextvars.ContextVar("i18n_current_user", default=None)

_USER_TTL = 120.0
_user_lang: dict[int, tuple[str, float]] = {}


async def get_user_lang(user_id) -> str:
    """Language of a user (private chat id == user id). Groups / unknown -> English."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return DEFAULT_LANG
    if uid <= 0:
        return DEFAULT_LANG
    hit = _user_lang.get(uid)
    now = time.monotonic()
    if hit and now - hit[1] < _USER_TTL:
        return hit[0]
    lang = DEFAULT_LANG
    try:
        from database import users_col
        doc = await users_col.find_one({"telegram_id": uid}, {"language": 1})
        lang = (doc or {}).get("language") or DEFAULT_LANG
    except Exception as e:
        logger.debug(f"get_user_lang({uid}) failed: {e}")
    if lang not in LANGUAGES:
        lang = DEFAULT_LANG
    _user_lang[uid] = (lang, now)
    return lang


def remember_user_lang(user_id: int, lang: str):
    _user_lang[int(user_id)] = (lang if lang in LANGUAGES else DEFAULT_LANG, time.monotonic())


async def set_user_lang(user_id: int, lang: str) -> bool:
    """Persist a language choice (field used by the whole bot: users.telegram_id)."""
    if lang not in LANGUAGES:
        return False
    try:
        from database import users_col
        await users_col.update_one({"telegram_id": int(user_id)}, {"$set": {"language": lang}}, upsert=True)
    except Exception as e:
        logger.error(f"set_user_lang failed: {e}")
        return False
    remember_user_lang(user_id, lang)
    return True


# ── protection / segmentation ─────────────────────────────────────────────────

_EMOJI = (
    r"(?:[\U0001F1E6-\U0001F1FF]{2}"
    r"|[0-9#*]\ufe0f?\u20e3"
    r"|[\U0001F300-\U0001FAFF\u2600-\u27bf\u2b00-\u2bff\u2300-\u23ff\u2190-\u21ff\u2934\u2935\u3030\u303d"
    r"\u3297\u3299\u00a9\u00ae\u203c\u2049\u2122\u2139\u24c2\u25aa\u25ab\u25b6\u25c0\u25fb-\u25fe]"
    r"[\ufe0f\U0001F3FB-\U0001F3FF]?(?:\u200d[\U0001F300-\U0001FAFF\u2600-\u27bf\u2640\u2642]\ufe0f?)*)"
)
GLOSSARY = ("Falcron Ads", "Falcron", "Telegram", "OTP", "2FA", "API", "SOS", "CSV", "JSON", "URL")

_PROT = re.compile(
    "|".join([
        rf"(?P<ph>{raw_zone.PLACEHOLDER_PATTERN})",
        r"(?P<tge><tg-emoji\b[^>]*>.*?</tg-emoji>)",
        r"(?P<tag></?[a-zA-Z][^<>]*>)",
        r"(?P<url>(?:https?://|t\.me/|www\.)[^\s<>\"]+)",
        r"(?P<ment>(?<![\w@])@\w{2,})",
        r"(?P<cmd>(?<![\w/])/[a-z][a-z0-9_]{1,31}\b)",
        r"(?P<ent>&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);)",
        rf"(?P<emo>{_EMOJI}+)",
        r"(?P<num>(?<![\w])\d+(?:[.,:/]\d+)*(?:%|[smhd]\b|MB\b|KB\b|GB\b)?)",
        r"(?P<gl>\b(?:" + "|".join(re.escape(g) for g in sorted(GLOSSARY, key=len, reverse=True)) + r")\b)",
    ]),
    re.S,
)
_TOKEN_RE = re.compile(r"⟦\s*(\d+)\s*⟧")
_BLOCK_RE = re.compile(r"<(code|pre)\b[^>]*>.*?</\1>", re.S | re.I)


class Segment:
    """One analysed line: prefix + translate(template) + suffix."""
    __slots__ = ("prefix", "suffix", "template", "tokens")

    def __init__(self, prefix: str, template: str, suffix: str, tokens: list[str]):
        self.prefix, self.template, self.suffix, self.tokens = prefix, template, suffix, tokens


def analyze_line(line: str) -> Segment | None:
    """Split one line into (protected edges, translatable template). None = nothing to translate."""
    if not line or not any(ch.isalpha() for ch in line):
        return None
    pieces: list[tuple[str, str]] = []          # (kind, text)  kind: P protected / G glossary / S soft / T text
    pos = 0
    for m in _PROT.finditer(line):
        if m.start() > pos:
            txt = line[pos:m.start()]
            pieces.append(("T" if any(c.isalpha() for c in txt) else "S", txt))
        pieces.append(("G" if m.lastgroup == "gl" else "P", m.group(0)))
        pos = m.end()
    if pos < len(line):
        txt = line[pos:]
        pieces.append(("T" if any(c.isalpha() for c in txt) else "S", txt))
    idx = [i for i, (k, _) in enumerate(pieces) if k in ("T", "G")]
    if not any(pieces[i][0] == "T" for i in idx):
        return None                              # only glossary / symbols -> nothing to translate
    first, last = idx[0], idx[-1]
    prefix = "".join(t for _, t in pieces[:first])
    suffix = "".join(t for _, t in pieces[last + 1:])
    core = pieces[first:last + 1]
    # whitespace at the very edges of the core belongs to prefix / suffix
    lead = len(core[0][1]) - len(core[0][1].lstrip()) if core[0][0] == "T" else 0
    trail = len(core[-1][1]) - len(core[-1][1].rstrip()) if core[-1][0] == "T" else 0
    if lead:
        prefix += core[0][1][:lead]
        core[0] = (core[0][0], core[0][1][lead:])
    if trail:
        suffix = core[-1][1][len(core[-1][1]) - trail:] + suffix
        core[-1] = (core[-1][0], core[-1][1][:len(core[-1][1]) - trail])
    tokens: list[str] = []
    out: list[str] = []
    for kind, txt in core:
        if kind in ("P", "G"):
            out.append(f"⟦{len(tokens)}⟧")
            tokens.append(txt)
        else:
            out.append(txt)
    template = "".join(out)
    if not template.strip():
        return None
    return Segment(prefix, template, suffix, tokens)


def _restore_tokens(translated: str, tokens: list[str]) -> str:
    return _TOKEN_RE.sub(lambda m: tokens[int(m.group(1))] if int(m.group(1)) < len(tokens) else "", translated)


def _tokens_ok(translated: str, n: int) -> bool:
    found = sorted(int(x) for x in _TOKEN_RE.findall(translated))
    return found == list(range(n))


def _already_in_lang(template: str, lang: str) -> bool:
    pat = _SCRIPTS.get(lang)
    if not pat:
        return False
    letters = [c for c in template if c.isalpha()]
    if not letters:
        return True
    return sum(1 for c in letters if re.match(pat, c)) / len(letters) >= 0.4


# ── cache ─────────────────────────────────────────────────────────────────────

_MEM_MAX = 60000
_mem: "OrderedDict[str, str]" = OrderedDict()
stats = {"mem_hit": 0, "db_hit": 0, "translated": 0, "failed": 0, "skipped": 0}


def cache_key(lang: str, template: str) -> str:
    return hashlib.sha1(f"{lang}\x1f{template}".encode("utf-8")).hexdigest()[:24]


def _mem_get(key: str):
    v = _mem.get(key)
    if v is not None:
        _mem.move_to_end(key)
    return v


def _mem_put(key: str, value: str):
    _mem[key] = value
    _mem.move_to_end(key)
    while len(_mem) > _MEM_MAX:
        _mem.popitem(last=False)


def _col():
    try:
        from database import db
        return db.i18n_cache
    except Exception:
        return None


async def ensure_indexes():
    col = _col()
    if col is None:
        return
    try:
        await col.create_index("lang")
    except Exception as e:
        logger.debug(f"i18n index: {e}")


async def _db_get_many(keys: list[str]) -> dict[str, str]:
    col = _col()
    out: dict[str, str] = {}
    if col is None or not keys:
        return out
    try:
        for i in range(0, len(keys), 500):
            async for doc in col.find({"_id": {"$in": keys[i:i + 500]}}, {"dst": 1}):
                out[doc["_id"]] = doc.get("dst", "")
    except Exception as e:
        logger.warning(f"i18n cache read failed: {e}")
    return out


async def _db_put_many(items: list[tuple[str, str, str, str]]):
    """items: (key, lang, src, dst)"""
    col = _col()
    if col is None or not items:
        return
    try:
        from pymongo import UpdateOne
        now = time.time()
        await col.bulk_write([
            UpdateOne({"_id": k}, {"$set": {"lang": lang, "src": src, "dst": dst, "ts": now}}, upsert=True)
            for k, lang, src, dst in items
        ], ordered=False)
    except Exception as e:
        logger.warning(f"i18n cache write failed: {e}")


# ── providers ─────────────────────────────────────────────────────────────────

class Provider:
    name = "base"
    batch = 1

    def __init__(self):
        self.blocked_until = 0.0
        self.fail_streak = 0

    def available(self) -> bool:
        return time.monotonic() >= self.blocked_until

    def trip(self, seconds: float):
        self.blocked_until = time.monotonic() + seconds
        logger.warning(f"i18n provider {self.name} paused for {int(seconds)}s")

    async def configured(self) -> bool:
        return True

    async def translate(self, items: list[str], lang: str) -> list[str | None]:   # pragma: no cover
        raise NotImplementedError


class LLMProvider(Provider):
    """Any OpenAI-compatible chat API (OpenRouter by default). Best quality, batched."""
    name = "llm"
    batch = 40

    async def _cfg(self):
        key = os.getenv("I18N_LLM_API_KEY", "")
        base = os.getenv("I18N_LLM_BASE_URL", "")
        model = os.getenv("I18N_LLM_MODEL", "")
        try:
            from database import get_setting
            key = key or await get_setting("i18n_llm_api_key", "") or ""
            base = base or await get_setting("i18n_llm_base_url", "") or ""
            model = model or await get_setting("i18n_llm_model", "") or ""
        except Exception:
            pass
        return key, (base or "https://openrouter.ai/api/v1").rstrip("/"), (model or "openai/gpt-4o-mini")

    async def configured(self) -> bool:
        return bool((await self._cfg())[0])

    async def translate(self, items, lang):
        import httpx
        key, base, model = await self._cfg()
        if not key:
            return [None] * len(items)
        name = LANGUAGES.get(lang, (lang, lang))[1]
        system = (
            f"You are the localization engine of a Telegram bot named Falcron Ads. Translate each UI string "
            f"from English into {name}.\n"
            "Rules:\n"
            "1. Reply with JSON only: {\"translations\": [..]} - exactly as many strings as given, same order.\n"
            "2. Placeholders like ⟦0⟧ ⟦1⟧ stand for emoji, tags, numbers or names. Keep every placeholder exactly "
            "as written, exactly once, in the natural position for the target language.\n"
            "3. Never translate: Falcron Ads, Telegram, OTP, 2FA, API, SOS, CSV, JSON, URL, @usernames, commands.\n"
            "4. Short, clear, friendly and professional - these are buttons, menus and instructions. Keep the "
            "capitalisation style and punctuation of the original.\n"
            f"5. If a string is already in {name}, return it unchanged. No explanations, no extra text."
        )
        body = {"model": model, "temperature": 0.2,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": json.dumps(items, ensure_ascii=False)}]}
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                   "HTTP-Referer": "https://t.me/falcronads", "X-Title": "Falcron Ads"}
        async with httpx.AsyncClient(timeout=45) as client:
            r = await client.post(f"{base}/chat/completions", json=body, headers=headers)
        if r.status_code == 429 or r.status_code >= 500:
            self.trip(60 if r.status_code == 429 else 20)
            return [None] * len(items)
        if r.status_code in (401, 402, 403):
            logger.warning(f"i18n LLM provider rejected the request (HTTP {r.status_code}) - check I18N_LLM_API_KEY")
            self.trip(600)
            return [None] * len(items)
        data = r.json()
        content = data["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
        parsed = json.loads(content)
        arr = parsed["translations"] if isinstance(parsed, dict) else parsed
        if not isinstance(arr, list) or len(arr) != len(items):
            return [None] * len(items)
        return [str(x) if isinstance(x, str) and x.strip() else None for x in arr]


class GoogleCloudProvider(Provider):
    """Official Google Cloud Translation v2 (needs GOOGLE_TRANSLATE_API_KEY)."""
    name = "google_cloud"
    batch = 25

    async def configured(self) -> bool:
        return bool(os.getenv("GOOGLE_TRANSLATE_API_KEY"))

    async def translate(self, items, lang):
        import httpx
        key = os.getenv("GOOGLE_TRANSLATE_API_KEY", "")
        if not key:
            return [None] * len(items)
        target = {"zh": "zh-CN", "he": "iw"}.get(lang, lang)
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post("https://translation.googleapis.com/language/translate/v2",
                                  params={"key": key},
                                  json={"q": items, "source": SOURCE_LANG, "target": target, "format": "text"})
        if r.status_code == 429 or r.status_code >= 500:
            self.trip(60)
            return [None] * len(items)
        if r.status_code != 200:
            logger.warning(f"google cloud translate HTTP {r.status_code}: {r.text[:120]}")
            self.trip(300 if r.status_code in (400, 401, 403) else 30)
            return [None] * len(items)
        arr = r.json()["data"]["translations"]
        import html as _html
        return [_html.unescape(x.get("translatedText", "")) or None for x in arr]


class GoogleFreeProvider(Provider):
    """Unofficial web endpoint - no key, but rate limited (HTTP 429 from some hosts)."""
    name = "google_free"
    batch = 8

    def __init__(self):
        super().__init__()
        self._sem = asyncio.Semaphore(3)

    async def _one(self, client, text: str, lang: str):
        target = {"zh": "zh-CN"}.get(lang, lang)
        for attempt in range(3):
            try:
                async with self._sem:
                    r = await client.get("https://translate.googleapis.com/translate_a/single",
                                         params={"client": "gtx", "sl": SOURCE_LANG, "tl": target, "dt": "t", "q": text})
                if r.status_code == 429:
                    self.trip(90)
                    return None
                r.raise_for_status()
                data = r.json()
                return "".join(p[0] for p in data[0] if p and p[0]) or None
            except Exception as e:
                if attempt == 2:
                    logger.debug(f"google_free failed: {e}")
                    return None
                await asyncio.sleep(0.6 * (attempt + 1))
        return None

    async def translate(self, items, lang):
        import httpx
        async with httpx.AsyncClient(timeout=12) as client:
            res = await asyncio.gather(*[self._one(client, t, lang) for t in items])
        return list(res)


_providers: list[Provider] = [LLMProvider(), GoogleCloudProvider(), GoogleFreeProvider()]


def set_providers(providers: list[Provider]):
    """Used by tests / custom deployments."""
    global _providers
    _providers = providers


async def _provider_translate(templates: list[str], lang: str) -> dict[str, str]:
    """Translate unique templates through the provider chain; returns {template: translation}."""
    result: dict[str, str] = {}
    todo = list(templates)
    for prov in _providers:
        if not todo:
            break
        if not prov.available() or not await prov.configured():
            continue
        for i in range(0, len(todo), prov.batch):
            chunk = todo[i:i + prov.batch]
            if not prov.available():
                break
            try:
                outs = await prov.translate(chunk, lang)
            except Exception as e:
                prov.fail_streak += 1
                logger.warning(f"i18n provider {prov.name} error: {e}")
                if prov.fail_streak >= 3:
                    prov.trip(120)
                    prov.fail_streak = 0
                continue
            prov.fail_streak = 0
            for tpl, out in zip(chunk, outs):
                if not out:
                    continue
                ntok = len(_TOKEN_RE.findall(tpl))
                if _tokens_ok(out, ntok):
                    result[tpl] = _TOKEN_RE.sub(lambda m: f"⟦{int(m.group(1))}⟧", out)
                else:
                    fixed = await _repair(prov, tpl, lang)
                    if fixed:
                        result[tpl] = fixed
        todo = [t for t in todo if t not in result]
    return result


async def _repair(prov: Provider, template: str, lang: str) -> str | None:
    """The provider lost / mangled a token: translate the text pieces between tokens separately."""
    parts = _TOKEN_RE.split(template)            # text, idx, text, idx, ... text
    texts = parts[0::2]
    idxs = parts[1::2]
    need = [(i, t) for i, t in enumerate(texts) if any(c.isalpha() for c in t)]
    try:
        outs = await prov.translate([t.strip() for _, t in need], lang) if need else []
    except Exception:
        return None
    if need and (len(outs) != len(need) or any(not o for o in outs)):
        return None
    rebuilt = list(texts)
    for (i, t), o in zip(need, outs):
        lead = t[:len(t) - len(t.lstrip())]
        trail = t[len(t.rstrip()):]
        rebuilt[i] = lead + o + trail
    out = rebuilt[0]
    for n, tail in zip(idxs, rebuilt[1:]):
        out += f"⟦{int(n)}⟧" + tail
    return out


# ── public translation API ────────────────────────────────────────────────────

_inflight: dict[str, asyncio.Future] = {}
_bg_tasks: set = set()
TIMEOUT = float(os.getenv("I18N_TIMEOUT", "8"))


async def _resolve(templates: list[str], lang: str, wait: float, save: bool = True) -> dict[str, str]:
    """templates -> {template: translated}. Missing ones are translated (waiting at most `wait`s)."""
    found: dict[str, str] = {}
    keys = {t: cache_key(lang, t) for t in templates}
    need_db: list[str] = []
    for t, k in keys.items():
        v = _mem_get(k)
        if v is not None:
            found[t] = v
            stats["mem_hit"] += 1
        else:
            need_db.append(t)
    if need_db:
        rows = await _db_get_many([keys[t] for t in need_db])
        for t in need_db:
            v = rows.get(keys[t])
            if v:
                found[t] = v
                _mem_put(keys[t], v)
                stats["db_hit"] += 1
    missing = [t for t in templates if t not in found]
    if not missing:
        return found

    # share work between concurrent requests for the same (lang, template)
    waiting: dict[str, asyncio.Future] = {}
    mine: list[str] = []
    loop = asyncio.get_running_loop()
    for t in missing:
        k = keys[t]
        if k in _inflight:
            waiting[t] = _inflight[k]
        else:
            fut = loop.create_future()
            _inflight[k] = fut
            waiting[t] = fut
            mine.append(t)

    async def _work():
        try:
            done = await _provider_translate(mine, lang) if mine else {}
            if save and done:
                await _db_put_many([(keys[t], lang, t, v) for t, v in done.items()])
            for t in mine:
                v = done.get(t)
                if v:
                    _mem_put(keys[t], v)
                    stats["translated"] += 1
                else:
                    stats["failed"] += 1
                f = _inflight.pop(keys[t], None)
                if f and not f.done():
                    f.set_result(v)
        except Exception as e:                                   # pragma: no cover
            logger.error(f"i18n work failed: {e}", exc_info=True)
            for t in mine:
                f = _inflight.pop(keys[t], None)
                if f and not f.done():
                    f.set_result(None)

    if mine:
        task = asyncio.ensure_future(_work())
        _bg_tasks.add(task)                      # keep a reference: the loop only holds tasks weakly
        task.add_done_callback(_bg_tasks.discard)
    futs = list(waiting.values())
    try:
        await asyncio.wait_for(asyncio.shield(asyncio.gather(*futs, return_exceptions=True)), timeout=wait)
    except asyncio.TimeoutError:
        logger.info(f"i18n: {len(missing)} text(s) for '{lang}' still translating - showing English now, "
                    f"translation continues in background")
    for t, f in waiting.items():
        if f.done() and not f.cancelled():
            try:
                v = f.result()
            except Exception:
                v = None
            if v:
                found[t] = v
    return found


def _split_blocks(text: str) -> tuple[str, list[tuple[str, bool]]]:
    """Pull raw zones and multi-line <code>/<pre> blocks out of the text; they are kept verbatim.
    Returns (text with one-line placeholders, [(content, is_raw_zone)])."""
    text, raws = raw_zone.extract(text)
    zones: list[tuple[str, bool]] = [(z, True) for z in raws]

    def _sub(m):
        zones.append((m.group(0), False))
        return f"{raw_zone._PH_OPEN}{len(zones) - 1}{raw_zone._PH_CLOSE}"
    return _BLOCK_RE.sub(_sub, text), zones


def _put_back(text: str, zones: list[tuple[str, bool]]) -> str:
    def _sub(m):
        i = int(m.group(1))
        if i >= len(zones):
            return ""
        content, is_raw = zones[i]
        return f"{raw_zone.OPEN}{content}{raw_zone.CLOSE}" if is_raw else content
    return raw_zone._PH_RE.sub(_sub, text)


async def translate_many(texts: list[str], lang: str, wait: float | None = None, save: bool = True) -> list[str]:
    """
    Translate several HTML/plain texts at once (one cache lookup + one provider round-trip).
    Never raises; on any problem the original text is returned.
    """
    if not texts or lang == SOURCE_LANG or lang not in LANGUAGES:
        return list(texts)
    try:
        prepared = []                                   # per text: (lines, segments, zones)
        templates: list[str] = []
        for text in texts:
            if not text or not any(c.isalpha() for c in text):
                prepared.append(None)
                continue
            body, zones = _split_blocks(text)
            lines = body.split("\n")
            segs = []
            for ln in lines:
                seg = analyze_line(ln)
                if seg and _already_in_lang(seg.template, lang):
                    stats["skipped"] += 1
                    seg = None
                segs.append(seg)
                if seg:
                    templates.append(seg.template)
            prepared.append((lines, segs, zones))
        uniq = list(dict.fromkeys(templates))
        table = await _resolve(uniq, lang, TIMEOUT if wait is None else wait, save=save) if uniq else {}
        out: list[str] = []
        for text, prep in zip(texts, prepared):
            if prep is None:
                out.append(text)
                continue
            lines, segs, zones = prep
            new_lines = []
            for ln, seg in zip(lines, segs):
                if not seg or seg.template not in table:
                    new_lines.append(ln)
                    continue
                new_lines.append(seg.prefix + _restore_tokens(table[seg.template], seg.tokens) + seg.suffix)
            # code blocks come back verbatim; raw zones come back wrapped in their markers for the layer
            out.append(_put_back("\n".join(new_lines), zones))
        return out
    except Exception as e:
        logger.error(f"translate_many failed: {e}", exc_info=True)
        return list(texts)


async def translate_html(text: str, lang: str) -> str:
    return (await translate_many([text], lang))[0]


async def translate_free(text: str, lang: str) -> str:
    """Free-form user text (AI tools / admin translation): no cache pollution, longer wait."""
    return (await translate_many([text], lang, wait=30, save=False))[0]


# ── warm-up (pre-translate every static string after a deploy) ────────────────

warmup_state = {"running": False, "lang": "", "done": 0, "total": 0, "started": 0.0, "last_error": ""}
STRINGS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales", "ui_strings.json")


def load_static_templates() -> list[str]:
    try:
        with open(STRINGS_FILE, "r", encoding="utf-8") as f:
            lines = json.load(f)
    except Exception as e:
        logger.warning(f"i18n warm-up: cannot read {STRINGS_FILE}: {e}")
        return []
    tpls: list[str] = []
    for ln in lines:
        seg = analyze_line(ln)
        if seg:
            tpls.append(seg.template)
    return list(dict.fromkeys(tpls))


async def _warm_langs() -> list[str]:
    mode = os.getenv("I18N_WARMUP_LANGS", "users").strip().lower()
    if mode == "all":
        return [c for c in LANGUAGES if c != SOURCE_LANG]
    explicit = [c.strip() for c in mode.split(",") if c.strip() in LANGUAGES and c.strip() != SOURCE_LANG]
    if explicit and mode != "users":
        return explicit
    langs = ["zh", "ar", "id"]
    try:
        from database import users_col
        async for d in users_col.aggregate([{"$group": {"_id": "$language", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}]):
            c = d.get("_id")
            if c in LANGUAGES and c != SOURCE_LANG and c not in langs:
                langs.append(c)
    except Exception:
        pass
    return langs


async def warmup(langs: list[str] | None = None, delay: float = 0.4):
    """Translate every static template that is not cached yet. Safe to run repeatedly."""
    if warmup_state["running"]:
        return
    warmup_state.update(running=True, done=0, total=0, started=time.time(), last_error="")
    try:
        tpls = load_static_templates()
        langs = langs or await _warm_langs()
        warmup_state["total"] = len(tpls) * len(langs)
        for lang in langs:
            warmup_state["lang"] = lang
            keys = {t: cache_key(lang, t) for t in tpls}
            have = await _db_get_many(list(keys.values()))
            todo = [t for t in tpls if keys[t] not in have and not _already_in_lang(t, lang)]
            warmup_state["done"] += len(tpls) - len(todo)
            for t in tpls:
                if keys[t] in have:
                    _mem_put(keys[t], have[keys[t]])
            stalled = 0
            for i in range(0, len(todo), 40):
                chunk = todo[i:i + 40]
                res = await _resolve(chunk, lang, wait=120)
                got = sum(1 for t in chunk if t in res)
                warmup_state["done"] += got
                if got == 0:
                    stalled += 1
                    warmup_state["last_error"] = f"no provider answered for '{lang}'"
                    if stalled >= 3:
                        logger.warning(f"i18n warm-up: giving up on '{lang}' for now (providers unavailable)")
                        break
                    await asyncio.sleep(30)
                else:
                    stalled = 0
                await asyncio.sleep(delay)
        logger.info(f"i18n warm-up finished: {warmup_state['done']}/{warmup_state['total']}")
    except Exception as e:
        warmup_state["last_error"] = str(e)
        logger.error(f"i18n warm-up failed: {e}", exc_info=True)
    finally:
        warmup_state["running"] = False


async def coverage() -> dict[str, tuple[int, int]]:
    """{lang: (cached, total)} for the static strings - used by /i18n_status."""
    tpls = load_static_templates()
    out = {}
    for lang in LANGUAGES:
        if lang == SOURCE_LANG:
            continue
        rows = await _db_get_many([cache_key(lang, t) for t in tpls])
        out[lang] = (len(rows), len(tpls))
    return out
