"""
Item 10: Auto-translation service using Google Translate (unofficial web endpoint).
No API key required. Uses the same endpoint the Google Translate web UI uses.
Premium emojis are extracted before translation and re-inserted afterward so
they are never sent through Google's servers and never converted to plain text.
"""
import asyncio
import re
import logging
import httpx

logger = logging.getLogger("services.translation")

# Languages available in the bot language picker
SUPPORTED_LANGUAGES: dict[str, str] = {
    "en": "🇬🇧 English",
    "ru": "🇷🇺 Русский",
    "ar": "🇸🇦 العربية",
    "fr": "🇫🇷 Français",
    "de": "🇩🇪 Deutsch",
    "es": "🇪🇸 Español",
    "hi": "🇮🇳 हिन्दी",
    "pt": "🇧🇷 Português",
    "tr": "🇹🇷 Türkçe",
    "id": "🇮🇩 Bahasa Indonesia",
    "fa": "🇮🇷 فارسی",
    "bn": "🇧🇩 বাংলা",
    "ur": "🇵🇰 اردو",
    "vi": "🇻🇳 Tiếng Việt",
    "zh": "🇨🇳 中文",
}

# Regex to match Telegram custom emoji tags:  <tg-emoji emoji-id="NNNNN">...</tg-emoji>
# or the MTProto representation used by Telethon in markdown: 👾[NNN]
_PREM_EMOJI_RE = re.compile(
    r'(<tg-emoji[^>]*>.*?</tg-emoji>)',
    re.DOTALL | re.IGNORECASE
)


def _extract_premium_emojis(text: str) -> tuple[str, dict]:
    """
    Replace premium emoji tags with numeric placeholders so they survive translation.
    Returns: (placeholder_text, {placeholder: original_tag})
    """
    mapping: dict[str, str] = {}
    counter = [0]

    def replace(m):
        placeholder = f"__PE{counter[0]}__"
        mapping[placeholder] = m.group(0)
        counter[0] += 1
        return placeholder

    cleaned = _PREM_EMOJI_RE.sub(replace, text)
    return cleaned, mapping


def _restore_premium_emojis(text: str, mapping: dict) -> str:
    for placeholder, original in mapping.items():
        text = text.replace(placeholder, original)
    return text


async def translate_text(text: str, target_lang: str, source_lang: str = "auto") -> str:
    """
    Translate text using Google Translate's public endpoint.
    Premium emoji tags are preserved exactly — not sent to Google.
    """
    if not text or not text.strip():
        return text

    placeholder_text, emoji_map = _extract_premium_emojis(text)

    # Google Translate unofficial single-request endpoint
    url    = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl":     source_lang,
        "tl":     target_lang,
        "dt":     "t",
        "q":      placeholder_text,
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()

        # Response structure: [[["translated", "original", ...], ...], ...]
        translated_parts = data[0]
        translated_text  = "".join(
            part[0] for part in translated_parts if part and part[0]
        )
    except Exception as e:
        logger.error(f"translate_text error ({target_lang}): {e}")
        raise

    return _restore_premium_emojis(translated_text, emoji_map)


async def translate_to_all_languages(
    text: str,
    languages: list[str] | None = None,
    source_lang: str = "auto",
) -> dict[str, str]:
    """
    Translate text into all (or selected) supported languages.
    Returns {lang_code: translated_text}.
    """
    targets = languages or list(SUPPORTED_LANGUAGES.keys())
    results: dict[str, str] = {}
    for lang in targets:
        try:
            results[lang] = await translate_text(text, lang, source_lang)
        except Exception as e:
            logger.warning(f"Translation to {lang} failed: {e}")
            results[lang] = text  # fallback: original text
        await asyncio.sleep(0.3)  # polite rate-limiting
    return results
