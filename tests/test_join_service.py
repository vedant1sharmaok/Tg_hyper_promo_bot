import asyncio, pytest
import _stubs
_stubs.install_telethon()
import sys, types
db = types.ModuleType("database"); db.calls = []
async def _saa(o, p, a, r=None): db.calls.append((o, p, a, r))
db.set_account_active = _saa; sys.modules["database"] = db
from services import join_service as js
from utils.link_parser import extract_group_refs

def run(c): return asyncio.new_event_loop().run_until_complete(c)
def accs(*phones): return [{"phone": p, "owner_id": 7, "session_string": "s"} for p in phones]
REFS = extract_group_refs("@group_aaa, @group_bbb, @group_ccc, @group_ddd, @group_eee")

@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(js, "MIN_DELAY", 0); monkeypatch.setattr(js.asyncio, "sleep", lambda s: asyncio.sleep(0))
    db.calls.clear()

def patch(monkeypatch, bad=(), flood=(), network=()):
    async def connect(acc):
        p = acc["phone"]
        if p in bad: return None, "session expired", True
        if p in network: return None, "temporary connection problem", False
        class C:
            phone = p
            async def disconnect(self): pass
        return C(), "", False
    async def join_one(client, ref):
        if client.phone in flood: raise js.FloodWaitError(99999)
        return "joined", client.phone
    monkeypatch.setattr(js, "_connect", connect); monkeypatch.setattr(js, "join_one", join_one)

def test_dead_account_work_goes_to_others(monkeypatch):
    patch(monkeypatch, bad={"A"})
    res, out = run(js.join_groups(accs("A", "B"), REFS, delay=0))
    assert sorted(r.status for r in res) == ["joined"] * 5 and {r.account for r in res} == {"B"}
    assert (7, "A", False, "session expired") in db.calls            # definitive death is recorded

def test_network_problem_does_not_deactivate(monkeypatch):
    patch(monkeypatch, network={"A"})
    res, out = run(js.join_groups(accs("A", "B"), REFS, delay=0))
    assert all(r.status == "joined" for r in res) and not db.calls
    assert [o for o in out if o.phone == "A"][0].usable is False

def test_flood_limited_account_hands_back_group(monkeypatch):
    patch(monkeypatch, flood={"A"})
    res, _ = run(js.join_groups(accs("A", "B"), REFS, delay=0))
    assert len(res) == 5 and all(r.status == "joined" and r.account == "B" for r in res)

def test_everyone_dead_reports_every_group_once(monkeypatch):
    patch(monkeypatch, bad={"A", "B"})
    res, _ = run(js.join_groups(accs("A", "B"), REFS, delay=0))
    assert len(res) == 5 and all(r.status == "skipped" for r in res)

def test_mode_all_each_account_joins_everything(monkeypatch):
    patch(monkeypatch)
    res, _ = run(js.join_groups(accs("A", "B"), REFS, delay=0, mode="all"))
    assert len(res) == 10

def test_stop_reports_leftovers(monkeypatch):
    patch(monkeypatch)
    stop = asyncio.Event(); stop.set()
    res, _ = run(js.join_groups(accs("A"), REFS, delay=0, stop=stop))
    assert len(res) == 5 and all(r.status == "skipped" for r in res)

def test_unjoinable_refs_reported():
    refs = extract_group_refs("https://t.me/c/123456789/5 -1001234567890")
    res, out = run(js.join_groups(accs("A"), refs))
    assert {r.status for r in res} == {"unsupported"} and out == []
