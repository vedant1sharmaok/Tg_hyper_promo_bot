"""Translation engine: protection of emoji / tags / code / numbers, cache, repair, failure fallback."""
import asyncio, os, sys, types
import conftest  # noqa: path setup
try:
    import httpx  # noqa
except ImportError:
    sys.modules.setdefault("httpx", types.ModuleType("httpx"))

from services import i18n
from utils import raw_zone


class Fake(i18n.Provider):
    """'Translates' by wrapping the words:  Hello -> «xx:Hello»  (tokens untouched)."""
    name = "fake"
    batch = 50
    def __init__(self, mangle=False, fail=False):
        super().__init__(); self.calls = []; self.mangle = mangle; self.fail = fail
    async def translate(self, items, lang):
        self.calls.append(list(items))
        if self.fail:
            return [None] * len(items)
        out = []
        for t in items:
            if self.mangle and "⟦" in t:
                out.append("lost tokens")                      # a provider that drops placeholders
            else:
                out.append(f"«{lang}:{t}»" if "⟦" not in t else t.replace(t.strip(), f"«{lang}:{t.strip()}»"))
        return out


def run(coro):
    return asyncio.run(coro)


def setup_fake(**kw):
    i18n._mem.clear(); i18n._inflight.clear()
    f = Fake(**kw); i18n.set_providers([f]); return f


def test_analyze_edges_and_tokens():
    s = i18n.analyze_line("<b>📣 Campaigns</b>")
    assert (s.prefix, s.template, s.suffix) == ("<b>📣 ", "Campaigns", "</b>")
    s = i18n.analyze_line("⏳ Next account in <b>30s</b>...")
    assert s.prefix == "⏳ " and s.template == "Next account in" and "30s" in s.suffix      # numbers at the edge stay outside
    s = i18n.analyze_line("Send <b>3</b> numbers now")
    assert s.template == "Send ⟦0⟧⟦1⟧⟦2⟧ numbers now" and s.tokens == ["<b>", "3", "</b>"]
    assert i18n.analyze_line("━━━━━━━━") is None and i18n.analyze_line("🏠") is None
    assert i18n.analyze_line("<code>/start</code>") is None


def test_same_template_for_different_numbers():
    a = i18n.analyze_line("Slots: 3/5"); b = i18n.analyze_line("Slots: 12/20")
    assert a.template == b.template == "Slots:" and a.suffix != b.suffix
    a = i18n.analyze_line("Wait 30s, then retry"); b = i18n.analyze_line("Wait 5s, then retry")
    assert a.template == b.template


def test_translate_keeps_emoji_tags_and_premium_emoji():
    f = setup_fake()
    src = '<b>📣 Campaigns</b>\n<tg-emoji emoji-id="123">🌟</tg-emoji> Welcome back, @bob! You have 3 slots.\n<code>/start 5</code>'
    out = run(i18n.translate_many([src], "es"))[0]
    lines = out.split("\n")
    assert lines[0] == "<b>📣 «es:Campaigns»</b>"
    assert '<tg-emoji emoji-id="123">🌟</tg-emoji>' in lines[1] and "@bob" in lines[1] and "3" in lines[1]
    assert lines[2] == "<code>/start 5</code>"                       # code untouched
    assert all("📣" not in c for call in f.calls for c in call)       # emoji never sent to the provider


def test_cache_hit_second_time():
    f = setup_fake()
    run(i18n.translate_many(["Hello there"], "fr"))
    n = len(f.calls)
    out = run(i18n.translate_many(["Hello there"], "fr"))[0]
    assert len(f.calls) == n and "fr:Hello there" in out


def test_english_and_unknown_language_unchanged():
    setup_fake()
    assert run(i18n.translate_many(["Hello"], "en")) == ["Hello"]
    assert run(i18n.translate_many(["Hello"], "xx")) == ["Hello"]


def test_lost_tokens_are_repaired_or_english_kept():
    setup_fake(mangle=True)
    out = run(i18n.translate_many(["Send <b>3</b> numbers now"], "de"))[0]
    assert "<b>" in out and "</b>" in out and "3" in out            # structure survived either way


def test_provider_failure_returns_original():
    setup_fake(fail=True)
    assert run(i18n.translate_many(["⚠️ Something went wrong"], "ar", wait=1)) == ["⚠️ Something went wrong"]


def test_raw_zone_untouched_and_marked():
    setup_fake()
    user = "✅ my own ad text with <b>bold</b>"
    out = run(i18n.translate_many([f"Preview:\n{raw_zone.raw(user)}"], "id"))[0]
    assert raw_zone.OPEN + user + raw_zone.CLOSE in out
    assert "id:Preview" in out


def test_already_translated_line_skipped():
    f = setup_fake()
    out = run(i18n.translate_many(["Привет, мир"], "ru"))[0]
    assert out == "Привет, мир" and not f.calls


def test_language_registry_has_required_languages():
    for c in ("zh", "ar", "id", "ru", "fr", "de", "es", "hi", "pt", "tr", "fa", "bn", "ur", "vi", "en"):
        assert c in i18n.LANGUAGES
    assert i18n.lang_from_telegram("zh-hans") == "zh" and i18n.lang_from_telegram("pt-BR") == "pt"
    assert i18n.lang_from_telegram("xx") == "en" and i18n.lang_from_telegram(None) == "en"


# ── full outgoing pipeline ────────────────────────────────────────────────────
os.environ["BOT_IS_PREMIUM"] = "true"
from utils import tg_ui_layer as L


def test_pipeline_translates_text_and_buttons_keeps_premium_and_style():
    setup_fake()
    p = {"chat_id": 5, "text": "✅ Saved!\n📣 Campaigns", "parse_mode": "HTML",
         "reply_markup": {"inline_keyboard": [[{"text": "🗑️ Delete", "callback_data": "camp_delete:1"}],
                                              [{"text": "🏠 Main Menu", "callback_data": "menu_main"}]]}}
    out = run(L.atransform_payload("sendMessage", p, True, False, "es"))
    assert "es:" in out["text"] and "<tg-emoji" in out["text"]               # translated + premium emoji
    b = out["reply_markup"]["inline_keyboard"][0][0]
    assert b["style"] == "danger" and b["icon_custom_emoji_id"] and "es:Delete" in b["text"]   # colour from English label
    assert "style" not in out["reply_markup"]["inline_keyboard"][1][0]       # navigation stays neutral


def test_user_content_keeps_its_own_emoji_and_words():
    setup_fake()
    ad = "✅ Big sale 🔥 <tg-emoji emoji-id=\"999\">🌟</tg-emoji>"
    p = {"chat_id": 5, "text": "👁 <b>Preview</b>\n" + raw_zone.raw(ad), "parse_mode": "HTML"}
    out = run(L.atransform_payload("sendMessage", p, True, False, "ru"))["text"]
    assert ad in out                                  # not premium-converted, not translated
    assert raw_zone.OPEN not in out and raw_zone.CLOSE not in out
    assert "ru:Preview" in out
    # the same call without translation
    out2 = L.transform_payload("sendMessage", p, True)["text"]
    assert ad in out2 and out2.count("<tg-emoji") == 2   # preview icon (👁) converted + the ad's own tag


def test_callback_toast_is_translated():
    setup_fake()
    out = run(L.atransform_payload("answerCallbackQuery", {"text": "Saved"}, True, False, "fr"))
    assert out["text"].startswith("«fr:")


def test_english_users_are_untouched_by_translation():
    f = setup_fake()
    p = {"chat_id": 5, "text": "Hello", "parse_mode": "HTML"}
    assert run(L.atransform_payload("sendMessage", p, False, False, "en"))["text"] == "Hello" and not f.calls
