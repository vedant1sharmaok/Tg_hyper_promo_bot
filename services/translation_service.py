"""
Translation helpers used by the AI tools and the admin "translate a campaign text" tool.

The real work is done by services/i18n.py (token protection, cache, provider chain). This module
keeps the old public names so existing imports keep working.
Premium emoji (<tg-emoji>), tags, links, @mentions and numbers are never sent to a provider.
"""
import logging

from services import i18n

logger = logging.getLogger("services.translation")

SUPPORTED_LANGUAGES: dict[str, str] = dict(i18n.LANG_LABELS)


async def translate_text(text: str, target_lang: str, source_lang: str = "auto") -> str:
    """Translate free-form text. Raises if nothing could be translated."""
    if not text or not text.strip():
        return text
    code = (target_lang or "").strip().lower()
    if code not in i18n.LANGUAGES:                       # allow names like "Spanish"
        by_name = {v[1].lower(): c for c, v in i18n.LANGUAGES.items()}
        code = by_name.get(code, by_name.get(code.split()[0], code)) if code else code
    if code not in i18n.LANGUAGES:
        raise ValueError(f"Unsupported language: {target_lang}")
    out = await i18n.translate_free(text, code)
    if out == text and code != "en" and any(c.isalpha() for c in text):
        raise RuntimeError("translation service is busy, please try again in a minute")
    return out


async def translate_to_all_languages(text: str, languages: list[str] | None = None,
                                     source_lang: str = "auto") -> dict[str, str]:
    """{lang: translated text}; a language that fails keeps the original text."""
    targets = languages or [c for c in i18n.LANGUAGES if c != i18n.SOURCE_LANG]
    results: dict[str, str] = {}
    for lang in targets:
        try:
            results[lang] = await translate_text(text, lang, source_lang)
        except Exception as e:
            logger.warning(f"Translation to {lang} failed: {e}")
            results[lang] = text
    return results
