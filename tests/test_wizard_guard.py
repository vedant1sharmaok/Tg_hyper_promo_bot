import asyncio, pytest
import _stubs
if not _stubs.install_aiogram():
    pytest.skip("real aiogram installed — guard tests use duck-typed fakes", allow_module_level=True)
from aiogram.types import Message, CallbackQuery
from utils import wizard_guard as wg

class FakeState:
    def __init__(self, s): self.s = s
    async def get_state(self): return self.s
    async def clear(self): self.s = None
    async def set(self, s): self.s = s

class Bot:
    def __init__(self): self.sent = []
    async def send_message(self, chat_id, text, **kw): self.sent.append(text)

class Chat: id = 1
class User: id = 1

class Msg(Message):
    _n = 0
    def __init__(self, text=None, photo=False):
        Msg._n += 1
        self.text, self.message_id, self.chat, self.from_user, self.photo = text, Msg._n, Chat(), User(), photo
        self.answers = []; self.bot = None
    async def answer(self, t, **kw): self.answers.append(t)

class Cb(CallbackQuery):
    def __init__(self, data):
        self.data, self.from_user, self.message, self.alerts = data, User(), None, []
    async def answer(self, t=None, **kw): self.alerts.append(t)

@pytest.fixture(autouse=True)
def clean():
    wg.reset_user(1); wg._seen_set.clear(); wg._seen_msgs.clear(); wg._locks.clear()
    yield
    wg.disarm(1)

def run(coro): return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)

def call(state, event, handler, bot=None):
    data = {"state": state, "event_from_user": User(), "bot": bot or Bot()}
    return wg.WizardGuardMiddleware()(handler, event, data)

def test_timeout_clears_state_and_notifies(monkeypatch):
    monkeypatch.setattr(wg, "WIZARD_TIMEOUT", 0.2)
    async def go():
        st, bot = FakeState("MultiCampaignWizard:name"), Bot()
        async def h(ev, d): return "ok"
        await call(st, Msg("hello"), h, bot)             # activity arms the 0.2 s timer
        assert st.s == "MultiCampaignWizard:name"
        await asyncio.sleep(0.5)
        assert st.s is None and any("timed out" in t for t in bot.sent)
    run(go())

def test_activity_rearms_timer(monkeypatch):
    monkeypatch.setattr(wg, "WIZARD_TIMEOUT", 0.4)
    async def go():
        st, bot = FakeState("CampaignWizard:text"), Bot()
        async def h(ev, d): return "ok"
        for i in range(3):
            await call(st, Msg(f"msg {i}"), h, bot); await asyncio.sleep(0.25)
        assert st.s is not None                           # 0.75 s total > 0.4 s but never idle that long
        await asyncio.sleep(0.6); assert st.s is None
    run(go())

def test_duplicate_text_ignored_but_different_passes():
    async def go():
        st, hits = FakeState("CampaignWizard:text"), []
        async def h(ev, d): hits.append(ev.text)
        await call(st, Msg("same"), h); await call(st, Msg("same"), h); await call(st, Msg("other"), h)
        assert hits == ["same", "other"]
    run(go())

def test_double_tap_callback_runs_once():
    async def go():
        st, hits = FakeState("CampaignWizard:accounts"), []
        async def h(ev, d):
            hits.append(1); await asyncio.sleep(0.05); await st.set("CampaignWizard:delay_groups")
        await asyncio.gather(call(st, Cb("acc_confirm"), h), call(st, Cb("acc_confirm"), h))
        assert hits == [1]
    run(go())

def test_flood_dropped():
    async def go():
        st, hits = FakeState("CampaignWizard:text"), []
        async def h(ev, d): hits.append(ev.text)
        for i in range(20): await call(st, Msg(f"t{i}"), h)
        assert len(hits) == wg.FLOOD_MAX
    run(go())

def test_media_on_text_step_rejected_but_ok_on_media_step():
    async def go():
        hits = []
        async def h(ev, d): hits.append(1)
        m = Msg(None, photo=True)
        await call(FakeState("CampaignWizard:text"), m, h)
        assert not hits and m.answers
        await call(FakeState("MultiCampaignWizard:msg_media"), Msg(None, photo=True), h)
        assert hits == [1]
    run(go())

def test_non_wizard_state_untouched():
    async def go():
        hits = []
        async def h(ev, d): hits.append(1)
        for _ in range(30): await call(FakeState("LoginState:waiting_for_otp"), Cb("otp_1"), h)
        assert len(hits) == 30
    run(go())


# ── attempt limit + timeout for ANY waiting step ──────────────────────────────
class DataState(FakeState):
    def __init__(self, s, data=None): super().__init__(s); self.d = data or {}
    async def get_data(self): return dict(self.d)
    async def update_data(self, **kw): self.d.update(kw)

def test_attempt_limit_cancels_endless_rejections():
    async def go():
        st, bot = DataState("EditIntervalState:waiting_values", {"_edit_cid": "x"}), Bot()
        async def h(ev, d): await ev.answer("⚠️ Send exactly 3 numbers")      # rejects, no progress
        msgs = [Msg(f"Hi {i}") for i in range(wg.MAX_ATTEMPTS)]
        for m in msgs:
            await call(st, m, h, bot)
        assert st.s is None and any("Too many invalid attempts" in t for t in bot.sent)
        assert any("attempt(s) left" in a for m in msgs for a in m.answers)      # warned before the cut-off
    run(go())

def test_progress_resets_attempts():
    async def go():
        st, bot = DataState("AdminStates:waiting_value"), Bot()
        n = {"i": 0}
        async def h(ev, d):
            n["i"] += 1
            if n["i"] % 3 == 0: st.d["value"] = n["i"]          # every 3rd input is accepted (data changes)
        for i in range(12): await call(st, Msg(f"x{i}"), h, bot)
        assert st.s is not None
    run(go())

def test_any_state_times_out(monkeypatch):
    monkeypatch.setattr(wg, "WIZARD_TIMEOUT", 0.2)
    async def go():
        st, bot = DataState("AIStates:waiting_for_topic"), Bot()
        async def h(ev, d): return "ok"
        await call(st, Msg("hello"), h, bot)
        await asyncio.sleep(0.5)
        assert st.s is None and any("timed out" in t for t in bot.sent)
    run(go())
