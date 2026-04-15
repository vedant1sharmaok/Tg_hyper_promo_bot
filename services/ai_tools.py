"""
AI Tools — OpenRouter backend.
Model and API key are stored in DB settings and editable via admin panel.
"""
import asyncio
import logging
import httpx
from database import get_setting

logger = logging.getLogger("services.ai_tools")

OPENROUTER_BASE = "https://openrouter.ai/api/v1"


async def _get_ai_config() -> dict:
    return {
        "api_key": await get_setting("openrouter_api_key", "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"),
        "model":   await get_setting("openrouter_model",   "meta-llama/llama-3.3-70b-instruct:free"),
    }


async def _chat(prompt: str) -> str:
    cfg = await _get_ai_config()
    if not cfg["api_key"]:
        raise ValueError("OpenRouter API key not configured. Set it in Admin Panel > Bot Settings.")

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type":  "application/json",
        "HTTP-Referer":  "https://t.me/mypromobot",
        "X-Title":       "TG Hyper Promo Bot",
    }
    payload = {
        "model":    cfg["model"],
        "messages": [{"role": "user", "content": prompt}],
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{OPENROUTER_BASE}/chat/completions", json=payload, headers=headers)
        data = resp.json()
        if "error" in data:
            raise ValueError(data["error"].get("message", str(data["error"])))
        return data["choices"][0]["message"]["content"].strip()


async def generate_promo(topic: str) -> str:
    return await _chat(f"Write a short and catchy promotional Telegram message about: {topic}")


async def translate_text(text: str, target_lang: str) -> str:
    return await _chat(f"Translate this to {target_lang}:\n\n{text}")


async def generate_variations(base_text: str) -> str:
    return await _chat(f"Give me 3 alternate versions of this promo message:\n\n{base_text}")


def basic_spam_score(text: str):
    spam_words = ["free", "win", "click", "guaranteed", "offer", "bonus", "act now"]
    found = [w for w in spam_words if w in text.lower()]
    return len(found), found
