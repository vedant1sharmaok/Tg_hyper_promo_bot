"""Auto-DM delivery engine + HTML entity/splitting helpers (telethon & DB are faked)."""
import asyncio, sys, types, datetime
import pytest
import _stubs
_stubs.install_telethon()

# ── extend the shared stubs just enough for services.autodm ────────────────────
# (other test modules re-create the telethon stubs, so this is re-applied before every test)
class _Ev:  # events.NewMessage(...)
    class NewMessage:
        def __init__(self, **k): pass
class _Ent:
    def __init__(self, *a): self.a = a
_ENT_CLASSES = {f"MessageEntity{n}": type(f"MessageEntity{n}", (_Ent,), {})
                for n in ("Bold", "Italic", "Underline", "Strike", "Code", "Pre", "Spoiler", "Blockquote", "TextUrl", "CustomEmoji")}

def _apply_stubs():
    _stubs.install_telethon() if not hasattr(sys.modules.get("telethon"), "TelegramClient") else None
    tl = sys.modules["telethon"]; tl.events = _Ev
    tt = sys.modules["telethon.tl.types"]
    for k, v in _ENT_CLASSES.items(): setattr(tt, k, v)
    sys.modules["telethon.tl"].types = tt
    errs = sys.modules["telethon.errors"]
    for n in ("PeerFloodError", "SessionRevokedError", "UserDeactivatedError"):
        if not hasattr(errs, n): setattr(errs, n, type(n, (Exception,), {}))
_apply_stubs()

dbm = sys.modules.get("database") or types.ModuleType("database")
sys.modules["database"] = dbm

class FakeCol:
    def __init__(self): self.docs = []
    async def find_one(self, q, proj=None):
        return next((d for d in self.docs if all(d.get(k) == v for k, v in q.items())), None)
    async def update_one(self, q, upd, upsert=False):
        d = await self.find_one(q)
        if d is None and upsert:
            d = dict(q); d.update(upd.get("$setOnInsert", {})); self.docs.append(d)
            return types.SimpleNamespace(upserted_id=1)
        return types.SimpleNamespace(upserted_id=None)
    async def delete_one(self, q):
        d = await self.find_one(q)
        if d: self.docs.remove(d)
    async def create_index(self, *a, **k): pass
    def find(self, q): 
        col = self
        class C:
            async def to_list(self, n): return [d for d in col.docs if all(d.get(k) == v for k, v in q.items())]
        return C()

seen, autodm_c, accounts_c = FakeCol(), FakeCol(), FakeCol()
CFG = {"enabled": True, "message": '<b>Hi</b> <tg-emoji emoji-id="6314203594203602602">📊</tg-emoji>', "accounts": []}
async def _get_autodm(uid): return dict(CFG, owner_id=uid)
async def _limits(uid): return {"auto_dm": True}
ACTIVE_CALLS = []
async def _set_active(o, p, a, r=None): ACTIVE_CALLS.append((o, p, a))
dbm.accounts_col, dbm.autodm_col, dbm.autodm_seen_col = accounts_c, autodm_c, seen
dbm.get_autodm, dbm.get_user_limits, dbm.set_account_active = _get_autodm, _limits, _set_active
# the real rule helpers, straight from database.py
_src = open(__import__("pathlib").Path(__file__).resolve().parents[1] / "database.py", encoding="utf-8").read()
exec(_src[_src.index("# ── Auto-DM rules"):], dbm.__dict__)

from services import autodm as A
from utils import html_entities as H

def run(c): return asyncio.new_event_loop().run_until_complete(c)

class FakeClient:
    def __init__(self, fail_first=False, history_raises=False, history=None):
        self.sent, self.fail_first, self.history_raises, self.history = [], fail_first, history_raises, history or []
    async def get_messages(self, peer, limit, max_id):
        if self.history_raises: raise ValueError("Could not find the input entity")
        return self.history
    def action(self, peer, kind):
        class Cm:
            async def __aenter__(s): return s
            async def __aexit__(s, *a): return False
        return Cm()
    async def send_message(self, peer, text, formatting_entities=None, link_preview=False):
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("boom")
        self.sent.append((peer, text, formatting_entities))

class FakeEvent:
    is_private, out = True, False
    chat_id = 555
    date = datetime.datetime(2026, 1, 1, 12, 0, 0)
    _n = 10
    def __init__(self, sender=555):
        FakeEvent._n += 1; self.id = FakeEvent._n; self.sender = sender
    async def get_sender(self): return types.SimpleNamespace(id=self.sender, bot=False, deleted=False)
    async def get_input_sender(self): return "PEER555"

@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    _apply_stubs()
    seen.docs.clear(); autodm_c.docs.clear(); ACTIVE_CALLS.clear()
    CFG.pop("rules", None); CFG["enabled"] = True
    async def nosleep(s): return None
    monkeypatch.setattr(A.asyncio, "sleep", nosleep)

def mgr(client):
    m = A.AutoDMManager(); m._clients[(1, "+1")] = client; return m

def test_first_message_gets_reply_with_premium_emoji_entity():
    c = FakeClient(); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert len(c.sent) == 1
    peer, text, ents = c.sent[0]
    assert peer == "PEER555" and text == "Hi 📊"
    kinds = [type(e).__name__ for e in ents]
    assert "MessageEntityCustomEmoji" in kinds and "MessageEntityBold" in kinds
    assert [e for e in ents if type(e).__name__ == "MessageEntityCustomEmoji"][0].a == (3, 2, 6314203594203602602)

def test_second_message_from_same_person_is_not_answered_again():
    c = FakeClient(); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999)); run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert len(c.sent) == 1

def test_history_lookup_failure_still_replies():
    c = FakeClient(history_raises=True); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert len(c.sent) == 1

def test_existing_conversation_is_not_a_new_chat():
    old = types.SimpleNamespace(out=False, action=None, date=FakeEvent.date - datetime.timedelta(days=3))
    c = FakeClient(history=[old]); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert c.sent == []

def test_failed_send_releases_claim_so_next_message_retries():
    c = FakeClient(fail_first=True); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))          # first send raises twice (entities, then plain)
    # fail_first only breaks the first call; the plain retry inside _send succeeds
    assert len(c.sent) == 1

def test_hard_failure_frees_the_chat():
    class Bad(FakeClient):
        async def send_message(self, *a, **k): raise RuntimeError("nope")
    c = Bad(); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert seen.docs == []                                  # claim released -> next message can retry

def test_inactive_flagged_account_is_started_and_healed(monkeypatch):
    accounts_c.docs[:] = [{"owner_id": 1, "phone": "+1", "session_string": "s", "active": False}]
    class FC(FakeClient):
        def __init__(self, *a, **k): super().__init__()
        async def connect(self): pass
        async def is_user_authorized(self): return True
        async def get_me(self): return types.SimpleNamespace(id=999)
        def add_event_handler(self, *a, **k): pass
        def is_connected(self): return True
    monkeypatch.setattr(A, "TelegramClient", FC)
    m = A.AutoDMManager(); run(m.refresh_user(1))
    assert m.listening_accounts(1) == ["+1"]
    assert (1, "+1", True) in ACTIVE_CALLS

def test_frozen_account_reports_reason():
    accounts_c.docs[:] = [{"owner_id": 1, "phone": "+2", "session_string": "s", "frozen": True}]
    m = A.AutoDMManager(); run(m.refresh_user(1))
    assert "frozen" in m.errors_for(1)["+2"]

# ── html entities / splitting ─────────────────────────────────────────────────
def test_split_html_keeps_everything_and_balances_tags():
    src = "<b>" + ("word " * 2000) + "</b>"
    parts = H.split_html(src, 1000)
    assert len(parts) > 5 and all(len(p) <= 1000 for p in parts)
    assert all(p.count("<b>") == p.count("</b>") for p in parts)
    joined = "".join(H.html_to_entities(p)[0] for p in parts)
    assert joined.replace(" ", "") == ("word " * 2000).replace(" ", "")      # nothing lost

def test_plain_len_counts_visible_text_only():
    assert H.plain_len('<b>ab</b><tg-emoji emoji-id="1">📊</tg-emoji>') == 4


# ── first / every message rules ───────────────────────────────────────────────
def rules(*rs):
    CFG["rules"] = [dict(r) for r in rs]

def texts(c): return [t for _, t, _ in c.sent]

def test_first_only_rule_answers_once():
    rules({"id": "a", "mode": "first", "message": "FIRST", "accounts": []})
    c = FakeClient(); m = mgr(c)
    for _ in range(3): run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert texts(c) == ["FIRST"]

def test_every_only_rule_answers_each_message_including_the_first():
    rules({"id": "b", "mode": "every", "message": "EVERY", "accounts": []})
    c = FakeClient(); m = mgr(c)
    for _ in range(3): run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert texts(c) == ["EVERY"] * 3

def test_both_rules_first_contact_gets_first_then_every():
    rules({"id": "a", "mode": "first", "message": "FIRST", "accounts": []},
          {"id": "b", "mode": "every", "message": "EVERY", "accounts": []})
    c = FakeClient(); m = mgr(c)
    for _ in range(3): run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert texts(c) == ["FIRST", "EVERY", "EVERY"]

def test_every_reply_also_answers_old_conversations():
    rules({"id": "b", "mode": "every", "message": "EVERY", "accounts": []})
    old = types.SimpleNamespace(out=False, action=None, date=FakeEvent.date - datetime.timedelta(days=3))
    c = FakeClient(history=[old]); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert texts(c) == ["EVERY"]

def test_account_specific_rule_beats_all_accounts_rule():
    rules({"id": "a", "mode": "every", "message": "ALL", "accounts": []},
          {"id": "b", "mode": "every", "message": "ONLY+1", "accounts": ["+1"]})
    c1, c2 = FakeClient(), FakeClient()
    m = A.AutoDMManager(); m._clients[(1, "+1")] = c1; m._clients[(1, "+2")] = c2
    run(m._on_message(FakeEvent(), 1, "+1", 999)); run(m._on_message(FakeEvent(), 1, "+2", 998))
    assert texts(c1) == ["ONLY+1"] and texts(c2) == ["ALL"]

def test_selected_accounts_share_one_reply_and_others_stay_silent():
    rules({"id": "a", "mode": "every", "message": "SHARED", "accounts": ["+1", "+2"]})
    cs = {p: FakeClient() for p in ("+1", "+2", "+3")}
    m = A.AutoDMManager()
    for p, c in cs.items(): m._clients[(1, p)] = c
    for i, p in enumerate(cs): run(m._on_message(FakeEvent(), 1, p, 990 + i))
    assert texts(cs["+1"]) == ["SHARED"] and texts(cs["+2"]) == ["SHARED"] and cs["+3"].sent == []

def test_never_answers_own_other_account_loop_guard():
    rules({"id": "a", "mode": "every", "message": "X", "accounts": []})
    c = FakeClient(); m = mgr(c); m._my_ids[(1, "+2")] = 555      # sender 555 is our own second account
    run(m._on_message(FakeEvent(sender=555), 1, "+1", 999))
    assert c.sent == []

def test_every_mode_per_person_rate_limit():
    rules({"id": "a", "mode": "every", "message": "X", "accounts": []})
    c = FakeClient(); m = mgr(c)
    for _ in range(10): run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert len(c.sent) == A.EVERY_PER_PEER_PER_MIN

def test_legacy_single_message_settings_still_work_as_first_rule():
    CFG.pop("rules", None)                                          # old-style doc: message/accounts only
    assert [r["mode"] for r in dbm.autodm_rules(CFG)] == ["first"]
    c = FakeClient(); m = mgr(c)
    run(m._on_message(FakeEvent(), 1, "+1", 999))
    assert len(c.sent) == 1

def test_refresh_only_connects_accounts_covered_by_a_rule(monkeypatch):
    accounts_c.docs[:] = [{"owner_id": 1, "phone": p, "session_string": "s"} for p in ("+1", "+2")]
    rules({"id": "a", "mode": "every", "message": "X", "accounts": ["+2"]})
    class FC(FakeClient):
        def __init__(self, *a, **k): super().__init__()
        async def connect(self): pass
        async def is_user_authorized(self): return True
        async def get_me(self): return types.SimpleNamespace(id=999)
        def add_event_handler(self, *a, **k): pass
    monkeypatch.setattr(A, "TelegramClient", FC)
    m = A.AutoDMManager(); run(m.refresh_user(1))
    assert m.listening_accounts(1) == ["+2"]
