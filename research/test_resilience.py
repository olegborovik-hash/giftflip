"""Offline tests: retries for transient Portals 5xx + error/warn classification."""
import io
import json
import os
import time
import urllib.error
from unittest import mock

from giftflip.engine import Config, Engine
from giftflip.portals import PortalsError, PortalsPublic

# 1. _get retries 502/503 and succeeds on the 3rd attempt (sleep is mocked -> test is instant)
state = {"n": 0}


class FakeResp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps({"ok": True}).encode()


def fake_urlopen(req, timeout=25):
    state["n"] += 1
    if state["n"] == 1:
        raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"bad gateway"))
    if state["n"] == 2:
        raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b"unavailable"))
    return FakeResp()


p = PortalsPublic()
with mock.patch("giftflip.portals.urllib.request.urlopen", side_effect=fake_urlopen), \
        mock.patch("giftflip.portals.time.sleep", lambda s: None):
    data = p._get("/market/config")
assert data == {"ok": True} and state["n"] == 3, (data, state)
print("retry 5xx ok: 502, 503 retried -> success on attempt 3")

# 2. all 5 attempts fail -> PortalsError with status 502, no silent success
state2 = {"n": 0}


def always_502(req, timeout=25):
    state2["n"] += 1
    raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"bad gateway"))


with mock.patch("giftflip.portals.urllib.request.urlopen", side_effect=always_502), \
        mock.patch("giftflip.portals.time.sleep", lambda s: None):
    try:
        p._get("/market/config")
        raise AssertionError("expected PortalsError")
    except PortalsError as exc:
        assert exc.status == 502, exc
assert state2["n"] == 5, state2
print("retry exhausted ok: 5 attempts -> PortalsError 502")

# 3. 404 is NOT retried (instant PortalsError)
state3 = {"n": 0}


def not_found(req, timeout=25):
    state3["n"] += 1
    raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"not found"))


with mock.patch("giftflip.portals.urllib.request.urlopen", side_effect=not_found), \
        mock.patch("giftflip.portals.time.sleep", lambda s: None):
    try:
        p._get("/nope")
        raise AssertionError("expected PortalsError")
    except PortalsError as exc:
        assert exc.status == 404, exc
assert state3["n"] == 1, state3
print("404 not retried ok: 1 attempt -> PortalsError 404")

# 4. engine classifies upstream PortalsError as warn; unexpected errors stay error
db = "data/_resilience_test.db"
try:
    os.remove(db)
except OSError:
    pass
e = Engine(db, Config(collections=1))
e._record_poll_failure(PortalsError("502 on /collections"))
kinds = [r[0] for r in e._con.execute("SELECT kind FROM events ORDER BY rowid")]
assert kinds == ["warn"], kinds
e._record_poll_failure(RuntimeError("boom"))
kinds = [r[0] for r in e._con.execute("SELECT kind FROM events ORDER BY rowid")]
assert kinds == ["warn", "error"], kinds
errs = e._con.execute("SELECT COUNT(*) FROM events WHERE kind='error'").fetchone()[0]
assert errs == 1
print("classification ok: upstream PortalsError -> warn, RuntimeError -> error")
e._con.close()
os.remove(db)

# 5. migration: old upstream PortalsError rows are reclassified error -> warn on Engine init
db2 = "data/_resilience_migr.db"
try:
    os.remove(db2)
except OSError:
    pass
e = Engine(db2, Config(collections=1))
now = time.time()
e._con.execute("INSERT INTO events(ts,kind,text) VALUES(?,?,?)",
               (now - 3600, "error", "PortalsError: 502 on /collections: x"))
e._con.execute("INSERT INTO events(ts,kind,text) VALUES(?,?,?)", (now - 3500, "error", "RuntimeError: boom"))
e._con.execute("INSERT INTO events(ts,kind,text) VALUES(?,?,?)",
               (now - 20 * 86400, "warn", "very old warn"))
e._con.commit()
e._con.close()
e2 = Engine(db2, Config(collections=1))
rows = [(r[0], r[1]) for r in e2._con.execute("SELECT kind, text FROM events ORDER BY ts")]
assert len(rows) == 2, rows  # 20-day-old event rotated out on init
assert rows[0][0] == "warn" and "reclassified" in rows[0][1], rows
assert rows[1][0] == "error", rows
assert e2._con.execute("SELECT COUNT(*) FROM events WHERE kind='error'").fetchone()[0] == 1
print("migration ok: upstream PortalsError -> warn, real error kept, old events rotated")
e2._con.close()
os.remove(db2)
print("RESILIENCE TESTS OK")
