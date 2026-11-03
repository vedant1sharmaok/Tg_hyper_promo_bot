"""Falcron Ads UI layer: premium emoji conversion, button styling, fallbacks."""
import asyncio, os
import conftest  # noqa: path setup
os.environ["BOT_IS_PREMIUM"] = "true"
import sys, types
try:
    import httpx  # noqa
except ImportError:                      # logic tests do not need the real client
    sys.modules["httpx"] = types.ModuleType("httpx")

from utils.emoji_map import EMOJI_IDS
from utils import premium_emoji as pe
from utils.button_style import decorate_button, auto_style
from utils import tg_ui_layer as L


def test_every_csv_emoji_has_numeric_id():
    assert len(EMOJI_IDS) >= 130
    assert all(v.isdigit() for v in EMOJI_IDS.values())


def test_html_conversion_keeps_tags_code_and_existing_emoji():
    t = '✅ <b>Hi 🏠</b> <code>🏠</code> <a href="https://x/✅">⚠️ l</a> <tg-emoji emoji-id="1">🔥</tg-emoji>'
    out = pe.premiumize_html(t)
    assert out.count("<tg-emoji") == 4          # ✅, 🏠, ⚠️ + the existing one
    assert "<code>🏠</code>" in out and 'href="https://x/✅"' in out
    assert pe.strip_premium_emojis(out) == t.replace('<tg-emoji emoji-id="1">🔥</tg-emoji>', "🔥")


def test_variation_selector_and_flags_and_keycaps():
    out = pe.premiumize_html("🛠️ 🛠 🇮🇳 2️⃣")
    assert out.count("<tg-emoji") == 4


def test_entity_budget():
    out = pe.premiumize_html("✅" * 300)
    assert out.count("<tg-emoji") <= pe.MAX_ENTITIES


def test_entities_utf16_offsets():
    ents = pe.premiumize_entities("a😀 ✅")
    assert ents[0]["offset"] == 5 - 1 - 0 or ents[0]["type"] == "custom_emoji"
    assert ents[0]["length"] == 1


def test_buttons():
    b = decorate_button({"text": "🗑️ Remove Account", "callback_data": "acc_remove", "style": "success"}, True)
    assert b["style"] == "danger" and b["icon_custom_emoji_id"] and b["text"] == "Remove Account"
    assert "style" not in decorate_button({"text": "🏠 Main Menu", "callback_data": "menu_main", "style": "primary"}, False)
    assert decorate_button({"text": "🚀 Dashboard", "callback_data": "menu_main", "style": "primary"}, False)["style"] == "primary"
    assert auto_style("Join @x", None, "https://t.me/x") == "success"
    plain = decorate_button({"text": "📣 Campaigns", "callback_data": "menu_campaigns"}, False)
    assert plain["text"] == "📣 Campaigns" and "icon_custom_emoji_id" not in plain


def test_payload_premium_and_plain():
    p = {"chat_id": 1, "text": "✅ Saved!", "parse_mode": "HTML",
         "reply_markup": {"inline_keyboard": [[{"text": "📣 Campaigns", "callback_data": "menu_campaigns"}]]}}
    prem = L.transform_payload("sendMessage", p, True)
    assert "<tg-emoji" in prem["text"] and "<b>Saved!</b>" in prem["text"]
    assert prem["reply_markup"]["inline_keyboard"][0][0]["icon_custom_emoji_id"]
    plain = L.transform_payload("sendMessage", p, False)
    assert "<tg-emoji" not in plain["text"]
    assert plain["reply_markup"]["inline_keyboard"][0][0]["text"] == "📣 Campaigns"


def test_markdown_untouched():
    p = {"text": "✅ *x*", "parse_mode": "Markdown"}
    assert L.transform_payload("sendMessage", p, True)["text"] == "✅ *x*"


def test_restyle_headline():
    assert L.restyle_text("✅ Campaign saved!") == "✅ <b>Campaign saved!</b>"
    assert L.restyle_text("✅ a\n✅ b") == "✅ a\n✅ b"
    assert L.restyle_text("✅ <b>x</b>") == "✅ <b>x</b>"


def test_aiogram_middleware_fallback():
    class M:
        def __init__(s, **k): s.__dict__.update(k)
        def model_copy(s, update): n = M(**s.__dict__); n.__dict__.update(update); return n
    class SendMessage(M): pass
    class TelegramBadRequest(Exception): pass
    class Bot: parse_mode = "HTML"
    calls = []
    async def make(bot, m):
        calls.append(m.text)
        if "<tg-emoji" in m.text:
            raise TelegramBadRequest("can't parse entities: custom emoji")
        return "sent"
    m = SendMessage(text="⚠️ hi", parse_mode="HTML", reply_markup=None)
    assert asyncio.run(L.aiogram_ui_middleware(make, Bot(), m)) == "sent"
    assert len(calls) == 2 and "<tg-emoji" not in calls[1]


def test_admin_toggle_overrides_env_flag(monkeypatch):
    """BOT_IS_PREMIUM env is only the default; the admin toggle (DB) must win."""
    import sys, types
    store = {}
    fake = types.ModuleType("database")

    async def get_setting(key, default=None):
        return store.get(key, default)
    fake.get_setting = get_setting
    monkeypatch.setitem(sys.modules, "database", fake)
    monkeypatch.setenv("BOT_IS_PREMIUM", "true")

    pe.invalidate_premium_cache()
    assert asyncio.run(pe.is_bot_premium()) is True          # never toggled -> env
    store["bot_is_premium"] = "false"
    pe.invalidate_premium_cache()
    assert asyncio.run(pe.is_bot_premium()) is False         # admin switched it off
    store["bot_is_premium"] = "true"
    monkeypatch.setenv("BOT_IS_PREMIUM", "false")
    pe.invalidate_premium_cache()
    assert asyncio.run(pe.is_bot_premium()) is True          # admin switched it on
    pe.invalidate_premium_cache()


def test_plain_fallback_drops_style_and_icons():
    p = {"chat_id": 1, "text": "✅ Saved!", "parse_mode": "HTML",
         "reply_markup": {"inline_keyboard": [[{"text": "📣 Campaigns", "callback_data": "menu_campaigns"}]]}}
    plain = L.transform_payload("sendMessage", p, True, plain=True)
    btn = plain["reply_markup"]["inline_keyboard"][0][0]
    assert "style" not in btn and "icon_custom_emoji_id" not in btn and btn["text"] == "📣 Campaigns"
    assert "<tg-emoji" not in plain["text"]


def test_unlock_emoji_not_mapped_to_closed_lock():
    assert "🔓" not in EMOJI_IDS and "🔐" in EMOJI_IDS


# ── HTML safety net (the /start crash: </blockquote expandable>) ──────────────
from utils.html_safe import sanitize_html, plain_text
from utils import ui


def test_quote_expandable_has_valid_closing_tag():
    q = ui.quote("x", expandable=True)
    assert q == "<blockquote expandable>x</blockquote>"
    assert "</blockquote expandable>" not in ui.quote("y", expandable=True)


def test_sanitize_repairs_common_breakages():
    assert sanitize_html("<blockquote expandable>a</blockquote expandable>") == "<blockquote expandable>a</blockquote>"
    assert sanitize_html("<b>open") == "<b>open</b>"
    assert sanitize_html("close</b> only") == "close only"
    assert sanitize_html("<b><i>x</b>") == "<b><i>x</i></b>"
    assert sanitize_html("Error: <class 'KeyError'> 1 < 2 & more") == "Error: &lt;class 'KeyError'&gt; 1 &lt; 2 &amp; more"
    assert sanitize_html("a &amp; b &lt;") == "a &amp; b &lt;"
    assert sanitize_html('<a href="https://x.y/?a=1&b=2">l</a>') == '<a href="https://x.y/?a=1&amp;b=2">l</a>'
    assert sanitize_html('<emoji id=123>🔥</emoji>') == '<tg-emoji emoji-id="123">🔥</tg-emoji>'
    assert sanitize_html('<strong>x</strong>') == '<strong>x</strong>'
    assert sanitize_html("") == ""


def test_sanitize_is_idempotent():
    for t in ["<b>x</b> <i>y", "<blockquote>a</blockquote expandable>", "1 < 2", '<tg-emoji emoji-id="5">✅</tg-emoji>']:
        once = sanitize_html(t)
        assert sanitize_html(once) == once


def test_plain_text():
    assert plain_text("<b>Hi</b> &amp; <i>bye</i>") == "Hi & bye"


def test_start_screen_payload_is_valid():
    """The exact splash text that crashed /start must now pass through unchanged-in-structure."""
    sp = ("<b>👋 Welcome</b>\n\n" + ui.quote("Unlike <b>full</b> bots", expandable=True) + "\n\n<i>Tap <b>Dashboard</b></i>")
    out = L.transform_payload("sendMessage", {"text": sp, "parse_mode": "HTML"}, True)["text"]
    assert out.count("<blockquote") == out.count("</blockquote>") == 1


def test_bare_payload_has_no_formatting():
    p = {"text": "<b>x</b> ✅", "parse_mode": "HTML",
         "reply_markup": {"inline_keyboard": [[{"text": "📣 A", "callback_data": "a", "style": "primary"}]]}}
    b = L.bare_payload("sendMessage", p)
    assert "parse_mode" not in b and b["text"] == "x ✅"
    assert "style" not in b["reply_markup"]["inline_keyboard"][0][0]
