"""Offline tests for giftflip.profiles (owner-only access + multi-profile storage + invites)."""
import json
import time
from pathlib import Path

from giftflip import profiles as profiles_mod
from giftflip.profiles import Profiles

tmp = Path("data/_profiles_test.db")
owner_file = Path("data/_owner_test.json")
chats_file = Path("data/_chats_test.json")
for f in (tmp, owner_file, chats_file):
    try:
        f.unlink()
    except OSError:
        pass

# redirect module-level files so the real data/ is not touched
profiles_mod.OWNER_FILE = owner_file
profiles_mod.CHATS_FILE = chats_file
chats_file.write_text(json.dumps([111]), encoding="utf-8")

p = Profiles(tmp)

# 1. owner bootstrap from the single-chat fallback
oid = p.ensure_owner()
assert oid == 111, oid
owner = p.get(111)
assert owner["role"] == "owner" and owner["status"] == "active" and owner["budget"] == 50.0
assert p.is_allowed(111) and p.is_owner(111)
assert json.loads(owner_file.read_text(encoding="utf-8"))["owner_id"] == 111
print("owner bootstrap ok:", oid, owner["role"], owner["status"])

# 2. unknown user registers as pending and is NOT allowed
u, is_new = p.get_or_register(222, "@vasya", "Vasya")
assert is_new and u["role"] == "user" and u["status"] == "pending"
assert not p.is_allowed(222) and not p.is_owner(222)
u2, is_new2 = p.get_or_register(222, "vasya", "Vasya")
assert not is_new2 and u2["username"] == "vasya" and u2["status"] == "pending"
assert not p.is_allowed(333)
print("pending registration ok")

# 3. allow / deny
assert p.set_status(222, "active") and p.is_allowed(222)
assert p.set_status(222, "blocked") and not p.is_allowed(222)
try:
    p.set_status(222, "weird")
    raise AssertionError("bad status must raise")
except ValueError:
    pass
assert p.set_status(222, "active")
print("allow/deny ok")

# 4. budget, api key hint, stats, list order
assert p.set_budget(222, 15.5) and p.get(222)["budget"] == 15.5
assert p.set_api_key_hint(222, "abc12345XYZ") and p.get(222)["api_key_hint"] == "5XYZ"
st = p.stats()
assert st["total"] == 2 and st["active"] == 2 and st["pending"] == 0 and st["owner"] == "111", st
users = p.list_users()
assert users[0]["telegram_id"] == 111 and users[0]["role"] == "owner"
assert users[1]["telegram_id"] == 222 and users[1]["role"] == "user"
print("budget/hint/stats ok:", st)

# 5. explicit owner switch: old owner is demoted (no longer owner), new owner active
oid2 = p.ensure_owner(444, "boss", "Boss")
assert oid2 == 444 and p.is_owner(444) and not p.is_owner(111)
assert p.get(111)["role"] == "user" and p.is_allowed(444)
print("owner switch ok:", oid2)

# 6. events
p.log_event("access", "test")
assert any(e["kind"] == "access" for e in p.recent_events(5))

# 7. invite codes: default = 30 days, unlimited uses; create -> redeem -> active; revoke, expiry, unknown
inv = p.create_invite(444)
assert inv["code"].startswith("GF-") and len(inv["code"]) == 9, inv
assert inv["max_uses"] == 0 and abs(inv["expires_ts"] - (time.time() + 30 * 86400)) < 120, inv
for uid in (555, 556, 557):
    ok, why = p.redeem_invite(inv["code"], uid, f"u{uid}", "New")
    assert ok and p.is_allowed(uid) and p.get(uid)["role"] == "user" and p.get(uid)["status"] == "active", (uid, ok, why)
assert p.get_invite(inv["code"])["used"] == 3
assert any(i["code"] == inv["code"] and i.get("unlimited") for i in p.list_invites())
# limited invite still works if explicitly asked (max_uses>0)
lim = p.create_invite(444, max_uses=1, ttl_hours=1.0)
ok, _ = p.redeem_invite(lim["code"].lower(), 558)
assert ok
ok2, why2 = p.redeem_invite(lim["code"], 559)
assert not ok2 and "использован" in why2, why2
assert not p.is_allowed(559)
# revoke / expiry / unknown
inv2 = p.create_invite(444)
assert p.revoke_invite(inv2["code"])
ok3, why3 = p.redeem_invite(inv2["code"], 560)
assert not ok3 and "истёк" in why3, why3
inv3 = p.create_invite(444)
p._con.execute("UPDATE invites SET expires_ts=? WHERE code=?", (time.time() - 10, inv3["code"]))
p._con.commit()
ok4, why4 = p.redeem_invite(inv3["code"], 560)
assert not ok4 and "истёк" in why4, why4
ok5, why5 = p.redeem_invite("GF-NOPE00", 560)
assert not ok5 and "не найден" in why5, why5
print("invites ok:", inv["code"], "/ 30d unlimited (3 users); limited/revoke/expiry/unknown enforced")
p.close()

for f in (tmp, owner_file, chats_file):
    try:
        f.unlink()
    except OSError:
        pass
print("PROFILES TESTS OK")
