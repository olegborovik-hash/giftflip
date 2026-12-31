"""User profiles and access control for the multi-user GiftFlip bot.

Non-custodial design: a profile stores only Telegram identity, role/status,
budget limit and an API-key hint. Funds never live in the bot: each user keeps
GRAMS on their own Portals account and (in multi-user mode) connects their own
Portals Partner API key (env / .secrets, never in git or in this DB).

Access model:
  * role:   owner | admin | user
  * status: active (allowed) | pending (waiting for owner approval) | blocked
  * currently the bot is in owner-only mode: everyone else is answered with a
    "closed access" reply and stored as `pending` so the owner can /allow them.

Owner bootstrap order:
  explicit owner_id -> env GIFTFLIP_OWNER_ID -> data/owner.json -> existing
  owner row -> single chat from data/bot_chats.json.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PROFILES_DB = DATA_DIR / "profiles.db"
OWNER_FILE = DATA_DIR / "owner.json"
CHATS_FILE = DATA_DIR / "bot_chats.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  telegram_id INTEGER PRIMARY KEY,
  username TEXT,
  first_name TEXT,
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'pending',
  budget REAL NOT NULL DEFAULT 0,
  api_key_hint TEXT,
  notes TEXT,
  created_ts REAL,
  last_seen_ts REAL
);
CREATE TABLE IF NOT EXISTS events (ts REAL, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY,
  created_ts REAL, created_by INTEGER, expires_ts REAL,
  max_uses INTEGER NOT NULL DEFAULT 1, used INTEGER NOT NULL DEFAULT 0, note TEXT
);
"""

STATUSES = ("active", "pending", "blocked")
ROLES = ("owner", "admin", "user")


class Profiles:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = str(db_path or PROFILES_DB)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.db_path, timeout=10)
        self._con.row_factory = sqlite3.Row
        self._con.executescript(SCHEMA)
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    # --- reads -----------------------------------------------------------
    def get(self, telegram_id: int) -> dict | None:
        r = self._con.execute("SELECT * FROM users WHERE telegram_id=?", (int(telegram_id),)).fetchone()
        return dict(r) if r else None

    def list_users(self) -> list[dict]:
        rows = self._con.execute(
            "SELECT * FROM users ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END, "
            "CASE status WHEN 'active' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, created_ts"
        ).fetchall()
        return [dict(r) for r in rows]

    def is_allowed(self, telegram_id: int) -> bool:
        u = self.get(telegram_id)
        return bool(u and u["status"] == "active" and u["role"] in ROLES)

    def is_owner(self, telegram_id: int) -> bool:
        u = self.get(telegram_id)
        return bool(u and u["role"] == "owner" and u["status"] == "active")

    def count(self, status: str | None = None) -> int:
        if status:
            return int(self._con.execute("SELECT COUNT(*) FROM users WHERE status=?", (status,)).fetchone()[0])
        return int(self._con.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def stats(self) -> dict:
        users = self.list_users()
        owner = next((u for u in users if u["role"] == "owner"), None)
        return {
            "total": len(users),
            "active": sum(1 for u in users if u["status"] == "active"),
            "pending": sum(1 for u in users if u["status"] == "pending"),
            "owner": ("@" + owner["username"]) if (owner and owner.get("username")) else (
                str(owner["telegram_id"]) if owner else None),
            "owner_id": owner["telegram_id"] if owner else None,
        }

    # --- registration / access ------------------------------------------
    def get_or_register(self, telegram_id: int, username: str = "", first_name: str = "") -> tuple[dict, bool]:
        """Returns (profile, is_new). New non-owner users start as pending."""
        uid = int(telegram_id)
        now = time.time()
        row = self.get(uid)
        if row is None:
            self._con.execute(
                "INSERT INTO users(telegram_id, username, first_name, role, status, budget, created_ts, last_seen_ts) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (uid, (username or "").lstrip("@") or None, first_name or None, "user", "pending", 0.0, now, now),
            )
            self._con.commit()
            return self.get(uid), True
        self._con.execute(
            "UPDATE users SET username=COALESCE(?, username), first_name=COALESCE(?, first_name), last_seen_ts=? "
            "WHERE telegram_id=?",
            ((username or "").lstrip("@") or None, first_name or None, now, uid),
        )
        self._con.commit()
        return self.get(uid), False

    def ensure_owner(self, owner_id: int | None = None, username: str = "", first_name: str = "") -> int:
        """Makes sure an owner profile exists; returns the owner telegram id."""
        oid: int | None = int(owner_id) if owner_id else None
        if not oid:
            env = os.environ.get("GIFTFLIP_OWNER_ID")
            if env and env.strip().isdigit():
                oid = int(env.strip())
        if not oid:
            try:
                oid = int(json.loads(OWNER_FILE.read_text(encoding="utf-8")).get("owner_id") or 0) or None
            except Exception:  # noqa: BLE001
                oid = None
        if not oid:
            row = self._con.execute("SELECT telegram_id FROM users WHERE role='owner' LIMIT 1").fetchone()
            if row:
                oid = int(row["telegram_id"])
        if not oid:
            try:
                chats = [int(c) for c in json.loads(CHATS_FILE.read_text(encoding="utf-8"))]
                if len(chats) == 1:
                    oid = chats[0]
            except Exception:  # noqa: BLE001
                oid = None
        if not oid:
            raise RuntimeError("owner_id is not configured (pass --owner-id or set GIFTFLIP_OWNER_ID)")

        now = time.time()
        self._con.execute("UPDATE users SET role='user' WHERE role='owner' AND telegram_id<>?", (oid,))
        row = self.get(oid)
        if row is None:
            self._con.execute(
                "INSERT INTO users(telegram_id, username, first_name, role, status, budget, created_ts, last_seen_ts) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (oid, (username or "").lstrip("@") or None, first_name or None, "owner", "active", 50.0, now, now),
            )
        else:
            self._con.execute(
                "UPDATE users SET role='owner', status='active', username=COALESCE(?, username), "
                "first_name=COALESCE(?, first_name), last_seen_ts=? WHERE telegram_id=?",
                ((username or "").lstrip("@") or None, first_name or None, now, oid),
            )
        self._con.commit()
        try:
            OWNER_FILE.parent.mkdir(parents=True, exist_ok=True)
            OWNER_FILE.write_text(json.dumps({"owner_id": oid}), encoding="utf-8")
        except OSError:
            pass
        return oid

    # --- invite codes (owner opens access for other people) --------------
    def _new_code(self) -> str:
        import secrets

        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        while True:
            code = "GF-" + "".join(secrets.choice(alphabet) for _ in range(6))
            if not self._con.execute("SELECT 1 FROM invites WHERE code=?", (code,)).fetchone():
                return code

    def get_invite(self, code: str) -> dict | None:
        code = (code or "").strip().upper()
        r = self._con.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
        return dict(r) if r else None

    def create_invite(self, created_by: int, max_uses: int = 0, ttl_hours: float = 720.0, note: str = "") -> dict:
        """Creates an invite code. Defaults: valid 30 days (720 h), unlimited uses (max_uses=0)."""
        code = self._new_code()
        now = time.time()
        expires = now + max(0.1, float(ttl_hours)) * 3600.0
        self._con.execute(
            "INSERT INTO invites(code, created_ts, created_by, expires_ts, max_uses, used, note) VALUES(?,?,?,?,?,0,?)",
            (code, now, int(created_by), expires, max(0, int(max_uses)), note or None),
        )
        self._con.commit()
        self.log_event("invite", f"created {code} uses={'inf' if int(max_uses) <= 0 else max_uses} ttl={ttl_hours}h")
        return self.get_invite(code)

    def list_invites(self, active_only: bool = False) -> list[dict]:
        rows = [dict(r) for r in self._con.execute("SELECT * FROM invites ORDER BY created_ts DESC LIMIT 50")]
        now = time.time()
        for r in rows:
            unlimited = int(r["max_uses"] or 0) <= 0
            r["unlimited"] = unlimited
            r["valid"] = bool((unlimited or r["used"] < r["max_uses"]) and r["expires_ts"] > now)
            r["left_h"] = max(0.0, round((r["expires_ts"] - now) / 3600.0, 1))
            r["left_d"] = max(0.0, round((r["expires_ts"] - now) / 86400.0, 1))
        if active_only:
            rows = [r for r in rows if r["valid"]]
        return rows

    def revoke_invite(self, code: str) -> bool:
        code = (code or "").strip().upper()
        cur = self._con.execute(
            "UPDATE invites SET expires_ts=? WHERE code=? AND expires_ts > ?",
            (time.time() - 1, code, time.time()),
        )
        self._con.commit()
        if cur.rowcount:
            self.log_event("invite", f"revoked {code}")
        return bool(cur.rowcount)

    def redeem_invite(self, code: str, telegram_id: int, username: str = "", first_name: str = "") -> tuple[bool, str]:
        """Activates the user if the invite code is valid. Returns (ok, human message)."""
        code = (code or "").strip().upper()
        inv = self.get_invite(code)
        if not inv:
            return False, "код не найден"
        now = time.time()
        if inv["expires_ts"] <= now:
            return False, "код истёк"
        if int(inv["max_uses"] or 0) > 0 and inv["used"] >= inv["max_uses"]:
            return False, "код уже использован"
        row = self.get(telegram_id)
        if row is None:
            self._con.execute(
                "INSERT INTO users(telegram_id, username, first_name, role, status, budget, created_ts, last_seen_ts) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (int(telegram_id), (username or "").lstrip("@") or None, first_name or None,
                 "user", "active", 0.0, now, now),
            )
        else:
            self._con.execute(
                "UPDATE users SET status='active', "
                "role=CASE WHEN role='owner' THEN 'owner' ELSE 'user' END, "
                "username=COALESCE(?, username), first_name=COALESCE(?, first_name), last_seen_ts=? "
                "WHERE telegram_id=?",
                ((username or "").lstrip("@") or None, first_name or None, now, int(telegram_id)),
            )
        self._con.execute("UPDATE invites SET used=used+1 WHERE code=?", (code,))
        self._con.commit()
        self.log_event("invite", f"{telegram_id} activated via {code}")
        return True, f"доступ открыт по коду {code}"

    # --- owner actions ---------------------------------------------------
    def set_status(self, telegram_id: int, status: str) -> bool:
        if status not in STATUSES:
            raise ValueError(f"bad status: {status}")
        cur = self._con.execute("UPDATE users SET status=? WHERE telegram_id=?", (status, int(telegram_id)))
        self._con.commit()
        if cur.rowcount:
            self.log_event("access", f"{telegram_id} -> {status}")
        return bool(cur.rowcount)

    def set_role(self, telegram_id: int, role: str) -> bool:
        if role not in ROLES:
            raise ValueError(f"bad role: {role}")
        if role == "owner":
            raise ValueError("only one owner: use ensure_owner()")
        cur = self._con.execute("UPDATE users SET role=? WHERE telegram_id=?", (role, int(telegram_id)))
        self._con.commit()
        return bool(cur.rowcount)

    def set_budget(self, telegram_id: int, budget: float) -> bool:
        cur = self._con.execute("UPDATE users SET budget=? WHERE telegram_id=?", (float(budget), int(telegram_id)))
        self._con.commit()
        return bool(cur.rowcount)

    def set_api_key_hint(self, telegram_id: int, hint: str) -> bool:
        cur = self._con.execute("UPDATE users SET api_key_hint=? WHERE telegram_id=?", (hint[-4:] if hint else None,
                                                                                   int(telegram_id)))
        self._con.commit()
        return bool(cur.rowcount)

    # --- events ----------------------------------------------------------
    def log_event(self, kind: str, text: str) -> None:
        self._con.execute("INSERT INTO events(ts,kind,text) VALUES(?,?,?)", (time.time(), kind, text[:300]))
        self._con.commit()

    def recent_events(self, limit: int = 20) -> list[dict]:
        rows = self._con.execute("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]
