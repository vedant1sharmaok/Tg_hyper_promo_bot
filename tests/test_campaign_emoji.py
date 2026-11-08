"""Campaign text must reach the groups exactly as the user wrote it (their own premium emoji ids)."""
import sys, types, pathlib
import pytest
import _stubs
_stubs.install_telethon()
from utils import html_entities as H


class _E:
    def __init__(self, *a): self.a = a

@pytest.fixture(autouse=True)
def tl_types():
    tt = sys.modules["telethon.tl.types"]
    for n in ("Bold", "Italic", "Underline", "Strike", "Code", "Pre", "Spoiler", "Blockquote", "TextUrl", "CustomEmoji"):
        setattr(tt, f"MessageEntity{n}", type(f"MessageEntity{n}", (_E,), {}))
    sys.modules["telethon.tl"].types = tt

USER_TEXT = 'Hot deal <tg-emoji emoji-id="777">🔥</tg-emoji> plain 🔥 and ✅ <b>bold</b>'

def test_users_custom_emoji_keeps_its_own_id_and_plain_emoji_stay_plain():
    text, ents = H.TelethonHtml(True).parse(USER_TEXT)
    custom = [e for e in ents if type(e).__name__ == "MessageEntityCustomEmoji"]
    assert text == "Hot deal 🔥 plain 🔥 and ✅ bold"
    assert len(custom) == 1 and custom[0].a[2] == 777          # only the user's own emoji, with the user's id
    # the bot's emoji style (utils.emoji_map) is never applied to the plain 🔥 / ✅
    from utils.emoji_map import EMOJI_IDS
    assert str(custom[0].a[2]) not in EMOJI_IDS.values()

def test_fallback_mode_drops_only_custom_emoji():
    text, ents = H.TelethonHtml(False).parse(USER_TEXT)
    kinds = [type(e).__name__ for e in ents]
    assert "MessageEntityCustomEmoji" not in kinds and "MessageEntityBold" in kinds and "🔥" in text

def test_old_emoji_tag_spelling_is_understood():
    _, ents = H.html_to_entities('<emoji id=555>🔥</emoji>')
    assert ents[0]["type"] == "custom_emoji" and ents[0]["custom_emoji_id"] == "555"
    assert H.has_custom_emoji('<emoji id="5">x</emoji>') and not H.has_custom_emoji("plain 🔥")

def test_dispatcher_no_longer_runs_campaign_text_through_the_bot_emoji_converter():
    src = (pathlib.Path(__file__).resolve().parents[1] / "services" / "dispatcher.py").read_text(encoding="utf-8")
    assert "_safe_text" not in src and "parse_mode='html'," not in src
    assert src.count("parse_mode=_PM") >= 3

def test_post_link_public_and_private():
    src = (pathlib.Path(__file__).resolve().parents[1] / "services" / "post_fetcher.py").read_text(encoding="utf-8")
    i = src.index("def post_link"); j = src.index("async def fetch_post")
    ns = {}; exec(src[i:j], ns)
    assert ns["post_link"]("mychannel", 12) == "https://t.me/mychannel/12"
    assert ns["post_link"](-1001234567890, 5) == "https://t.me/c/1234567890/5"
    assert ns["post_link"]("-1001234567890", 5) == "https://t.me/c/1234567890/5"
