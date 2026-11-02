import asyncio, json, os, sys, time, types, zipfile, datetime
import pytest

# bson shim only when pymongo isn't installed (real json_util is used otherwise)
try:
    import bson  # noqa
except ImportError:
    b = types.ModuleType("bson"); ju = types.ModuleType("bson.json_util")
    ju.CANONICAL_JSON_OPTIONS = None
    ju.dumps = lambda o, json_options=None, **kw: json.dumps(o, default=str, **kw)
    b.json_util = ju; sys.modules["bson"] = b; sys.modules["bson.json_util"] = ju

from services import db_backup as bk, log_maintenance as lm

def run(c): return asyncio.new_event_loop().run_until_complete(c)

class Cur:
    def __init__(self, docs): self.docs = docs
    def __aiter__(self):
        async def g():
            for d in self.docs: yield dict(d)
        return g()
class Col:
    def __init__(self, docs): self.docs = docs
    def find(self, q): return Cur(self.docs)
class DB:
    name = "tgPromoDB"
    def __init__(self, cols): self.cols = cols
    async def list_collection_names(self): return list(self.cols) + ["system.views"]
    def __getitem__(self, n): return Col(self.cols[n])

def test_dump_includes_every_collection_splits_and_redacts(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "PART_RAW_BYTES", 2000)
    db = DB({"users": [{"_id": i, "name": "x" * 50} for i in range(200)],
             "accounts": [{"_id": 1, "session_string": "SECRET"}], "autodm_seen": []})
    counts = run(bk._dump_db(db, "db1", str(tmp_path), include_sessions=False))
    assert counts == {"accounts": 1, "autodm_seen": 0, "users": 200}        # system.* skipped, nothing hand-picked
    files = sorted(os.listdir(tmp_path / "db1"))
    assert "users.json" in files and "users.part2.json" in files            # big collection was split
    lines = sum(len(open(tmp_path / "db1" / f).read().splitlines()) for f in files if f.startswith("users"))
    assert lines == 200
    assert "SECRET" not in open(tmp_path / "db1" / "accounts.json").read()
    counts = run(bk._dump_db(db, "db2", str(tmp_path), include_sessions=True))
    assert "SECRET" in open(tmp_path / "db2" / "accounts.json").read()

def test_zip_rolls_into_parts_with_manifest(tmp_path, monkeypatch):
    src, out = tmp_path / "src" / "db1", tmp_path / "out"
    src.mkdir(parents=True); out.mkdir()
    for i in range(6):
        (src / f"c{i}.json").write_bytes(os.urandom(40_000))                # incompressible
    monkeypatch.setattr(bk, "ZIP_ROLL_BYTES", 100_000)
    zips = bk._zip_parts(str(tmp_path / "src"), str(out), "T", {"ok": 1})
    assert len(zips) >= 2 and all(f"of{len(zips)}.zip" in z for z in zips)
    names = [n for z in zips for n in zipfile.ZipFile(z).namelist()]
    assert "MANIFEST.json" in zipfile.ZipFile(zips[0]).namelist() and "RESTORE.txt" in names
    assert sorted(n for n in names if n.endswith(".json") and n != "MANIFEST.json") == [f"db1/c{i}.json" for i in range(6)]

def cfg(**kw):
    base = dict(channel="@c", enabled=True, interval_hours=24, include_sessions=True,
                last_ok_at=None, last_try_at=None, last_status="", last_size=0); base.update(kw); return base
def test_due_logic():
    now = datetime.datetime(2026, 11, 1, 12)
    H = datetime.timedelta
    assert bk.is_due(cfg(), now)                                              # never ran
    assert not bk.is_due(cfg(channel=""), now) and not bk.is_due(cfg(enabled=False), now)
    assert not bk.is_due(cfg(last_ok_at=now - H(hours=3)), now)
    assert bk.is_due(cfg(last_ok_at=now - H(hours=24)), now)
    assert not bk.is_due(cfg(last_ok_at=now - H(hours=30), last_try_at=now - H(minutes=10)), now)  # recent failure -> backoff
    assert bk.is_due(cfg(last_ok_at=now - H(hours=30), last_try_at=now - H(hours=2)), now)

def test_chat_id_forms():
    assert bk._chat_id("-1001234") == -1001234 and bk._chat_id("name") == "@name" and bk._chat_id("@name") == "@name"

def age(p, days): t = time.time() - days * 86400; os.utime(p, (t, t))
def test_log_cleanup_age_cap_and_active_trim(tmp_path):
    (tmp_path / "bot.log.2026-09-01").write_text("old"); age(tmp_path / "bot.log.2026-09-01", 45)
    (tmp_path / "bot.log.2026-10-30").write_text("recent"); age(tmp_path / "bot.log.2026-10-30", 2)
    (tmp_path / "other.log").write_text("x"); age(tmp_path / "other.log", 40)
    (tmp_path / "notes.txt").write_text("keep"); age(tmp_path / "notes.txt", 400)
    (tmp_path / "bot.log").write_bytes(b"line\n" * 8_000_000)                 # 40 MB live file, always "fresh"
    r = lm.clean_local_logs(30, 200, str(tmp_path))
    left = set(os.listdir(tmp_path))
    assert "bot.log.2026-09-01" not in left and "other.log" not in left
    assert {"bot.log.2026-10-30", "notes.txt", "bot.log"} <= left             # recent + non-log files untouched
    size = os.path.getsize(tmp_path / "bot.log")
    assert size <= lm.ACTIVE_KEEP_BYTES and r["trimmed_active_bytes"] > 30_000_000
    assert open(tmp_path / "bot.log", "rb").read().startswith(b"line\n")      # clean line boundary

def test_size_cap_drops_oldest_first(tmp_path):
    for i, d in enumerate((5, 4, 3)):
        p = tmp_path / f"bot.log.{i}"; p.write_bytes(b"x" * 900_000); age(p, d)
    lm.clean_local_logs(30, 2, str(tmp_path))                                  # cap 2 MB, 2.7 MB present
    assert sorted(os.listdir(tmp_path)) == ["bot.log.1", "bot.log.2"]

def test_tail_reads_only_end(tmp_path):
    p = tmp_path / "f.log"; p.write_text("A" * 100000 + "END")
    t = lm.tail_file(str(p), 100); assert t.endswith("END") and len(t) == 100
