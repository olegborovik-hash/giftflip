"""Offline tests for giftflip.profiles (owner-only access + multi-profile storage)."""
import json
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
p.close()

for f in (tmp, owner_file, chats_file):
    try:
        f.unlink()
    except OSError:
        pass
print("PROFILES TESTS OK")
