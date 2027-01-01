"""Local web dashboard + JSON API for GiftFlip (stdlib only).

Run standalone:
  python -m giftflip.webapp --db data/giftflip_bot_night.db --port 8787
or it is started automatically by runner with --webapp-port.

Open http://127.0.0.1:8787/ in a browser. Can also be used as a Telegram Mini App
if served over HTTPS (set --webapp-public-url in runner / menu button).
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import reality as reality_mod
from . import stress as stress_mod

HERE = Path(__file__).resolve().parent
STATIC_FILE = HERE / "webapp" / "index.html"


def _hazard(con: sqlite3.Connection, cid: str, haircut: float = 0.5) -> float:
    rows = con.execute(
        "SELECT first_seen_ts, gone_ts, floor_at_first FROM lots WHERE collection_id=?", (cid,)
    ).fetchall()
    now = time.time()
    events = 0
    lot_hours = 0.0
    for r in rows:
        if not r["floor_at_first"]:
            continue
        end = r["gone_ts"] or now
        lot_hours += max(0.0, (end - r["first_seen_ts"]) / 3600.0)
        if r["gone_ts"]:
            events += 1
    if events >= 3 and lot_hours > 0.5:
        return max(0.01, (events / lot_hours) * haircut)
    col = con.execute("SELECT sales_24h, listed FROM collections WHERE id=?", (cid,)).fetchone()
    if col and col["listed"]:
        turnover = min(0.95, col["sales_24h"] / col["listed"])
        return max(0.01, -math.log(1 - turnover) / 24.0 * 3.0)
    return 0.05


def _users_info(db_path: str | Path) -> dict | None:
    """Read-only summary of data/profiles.db (owner, active/pending counts)."""
    p = Path(db_path).parent / "profiles.db"
    if not p.exists():
        return None
    try:
        con = sqlite3.connect(str(p), timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in con.execute("SELECT telegram_id, username, role, status, budget FROM users")]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return None
    owner = next((u for u in rows if u["role"] == "owner"), None)
    owner_name = None
    if owner:
        owner_name = ("@" + owner["username"]) if owner.get("username") else str(owner["telegram_id"])
    return {
        "total": len(rows),
        "active": sum(1 for u in rows if u["status"] == "active"),
        "pending": sum(1 for u in rows if u["status"] == "pending"),
        "owner": owner_name,
        "owner_budget": float(owner["budget"] or 0.0) if owner else 0.0,
    }


def _partner_key_present(db_path: str | Path) -> bool:
    """True if a Portals Partner key is present locally (file or env); key is never read."""
    import os

    if os.environ.get("PORTALS_PARTNER_TOKEN"):
        return True
    root = Path(db_path).resolve().parent.parent
    return (root / ".secrets" / "portals_partner_token.txt").exists()


def collect_state(db_path: str | Path) -> dict:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        q = lambda sql, p=(): [dict(r) for r in con.execute(sql, p)]  # noqa: E731
        one = lambda sql, p=(): con.execute(sql, p).fetchone()  # noqa: E731

        sig_by_status = {r["status"]: r["c"] for r in q("SELECT status, COUNT(*) c FROM signals GROUP BY status")}
        total_sig = sum(sig_by_status.values())
        filled = int(sig_by_status.get("filled", 0))
        missed = int(sig_by_status.get("missed", 0))
        fill_rate = (filled / (filled + missed) * 100) if (filled + missed) else None
        missed_reasons = {
            r["reason"] or "?": r["c"]
            for r in q("SELECT reason, COUNT(*) c FROM signals WHERE status='missed' GROUP BY reason")
        }
        trades = q("SELECT * FROM trades")
        open_trades = [t for t in trades if t["status"] == "open"]
        closed_trades = [t for t in trades if t["status"] == "closed"]
        pnls = [t["pnl"] for t in closed_trades if t["pnl"] is not None]
        realized = sum(pnls) if pnls else 0.0
        unrealized = sum((t["mark"] or t["entry"]) * (1 - t["fee"]) - t["entry"] for t in open_trades)
        exp_nets = [t["expected_net"] for t in trades]
        ev24 = [t["prob_24h"] * t["expected_net"] for t in trades]
        wins = sum(1 for x in pnls if x > 0)

        ports = []
        for r in q(
            "SELECT e.capital, e.equity, e.open_positions, e.ts, e.cash, e.positions_value FROM equity e "
            "JOIN (SELECT capital, MAX(ts) mts FROM equity GROUP BY capital) m "
            "ON e.capital=m.capital AND e.ts=m.mts ORDER BY e.capital"
        ):
            ports.append({
                "capital": r["capital"], "equity": r["equity"], "open_positions": r["open_positions"],
                "return_pct": (r["equity"] / r["capital"] - 1) * 100 if r["capital"] else None,
                "ts": r["ts"],
            })

        cols = []
        for c in q("SELECT * FROM collections ORDER BY sales_24h DESC"):
            cols.append({
                "id": c["id"], "name": c["name"], "floor": c["floor"], "vwap": c["vwap_24h"],
                "sales24": c["sales_24h"], "listed": c["listed"], "avg_sale_1h": c["avg_sale_1h"],
                "turnover": (c["sales_24h"] / c["listed"]) if c["listed"] else None,
                "hazard": round(_hazard(con, c["id"]), 4),
            })

        deep_open = sorted(open_trades, key=lambda t: -(t["expected_net"] or 0))[:30]
        lots = one("SELECT COUNT(*) c FROM lots")
        gone = one("SELECT COUNT(*) c FROM lots WHERE gone_ts IS NOT NULL")
        errs_total = one("SELECT COUNT(*) c FROM events WHERE kind='error'")
        errs_24h = one("SELECT COUNT(*) c FROM events WHERE kind='error' AND ts > ?", (time.time() - 86400.0,))
        warns_total = one("SELECT COUNT(*) c FROM events WHERE kind='warn'")
        last_err = one("SELECT ts, text FROM events WHERE kind='error' ORDER BY ts DESC LIMIT 1")
        last_poll = one("SELECT MAX(ts) m FROM equity")
        main_cap_row = one("SELECT MIN(capital) c FROM equity")
        eq_rows = q("SELECT ts, equity FROM equity WHERE capital=? ORDER BY ts", (main_cap_row["c"],)) \
            if main_cap_row and main_cap_row["c"] is not None else []
        equity_series = [{"ts": r["ts"], "equity": r["equity"]} for r in eq_rows[-600:]]
        try:
            stress_res = stress_mod.run_scenarios(db_path)
        except Exception:  # noqa: BLE001
            stress_res = None
        try:
            reality_res = reality_mod.collect(db_path)
        except Exception:  # noqa: BLE001
            reality_res = None
        meta_rows = {r["key"]: r["value"] for r in q("SELECT key, value FROM meta")}

        def _meta_num(key: str):
            try:
                return float(meta_rows[key]) if meta_rows.get(key) is not None else None
            except (TypeError, ValueError):
                return None

        gram_usd, gram_rub = _meta_num("gram_usd"), _meta_num("gram_rub")
        recent_closed = sorted(closed_trades, key=lambda t: t["exit_ts"] or 0, reverse=True)[:30]
        users_info = _users_info(db_path)
        try:
            last_poll_ts = float(meta_rows.get("last_poll_ts") or 0)
        except (TypeError, ValueError):
            last_poll_ts = 0.0
        opps = []
        try:
            for r in q(
                "SELECT s.id, s.ts, s.collection, s.model, s.backdrop, s.nft_id, s.entry AS sig_entry, "
                "s.exit_ask, s.expected_net AS sig_expected, s.source, s.status, s.discount_pct, "
                "l.price AS live_price, l.number AS number "
                "FROM signals s JOIN lots l ON l.nft_id = s.nft_id AND l.gone_ts IS NULL AND l.last_seen_ts = ? "
                "WHERE s.ts > ? AND s.status IN ('pending','filled') "
                "ORDER BY s.expected_net DESC LIMIT 12",
                (last_poll_ts, time.time() - 1800.0),
            ):
                price = float(r["live_price"] or r["sig_entry"] or 0)
                exp = float(r["exit_ask"] or 0) * 0.98 - price
                if exp < 1.0:
                    continue  # gone/thin deal (matches engine min_profit filter)
                opps.append({
                    **r, "price": price, "expected_now": exp,
                    "expected_usd": exp * gram_usd if gram_usd else None,
                    "age_min": round(max(0.0, (time.time() - (r["ts"] or time.time())) / 60.0), 1),
                })
            opps.sort(key=lambda x: -(x["expected_now"] or 0))
        except Exception:  # noqa: BLE001
            opps = []
        return {
            "equity_series": equity_series,
            "stress": stress_res,
            "reality": reality_res,
            "now": time.time(),
            "last_poll_ts": last_poll["m"] if last_poll else None,
            "rates": {"gram_usd": gram_usd, "gram_rub": gram_rub,
                      "updated_ts": _meta_num("rates_updated_ts")},
            "users": users_info,
            "live": {"key_present": _partner_key_present(db_path),
                     "budget": (users_info or {}).get("owner_budget") or 0.0},
            "opportunities": opps,
            "recent_closed": [{
                "id": t["id"], "collection": t["collection"], "model": t["model"], "backdrop": t["backdrop"],
                "entry": t["entry"], "exit_ask": t["exit_ask"], "exit_price": t["exit_price"], "pnl": t["pnl"],
                "opened_ts": t["opened_ts"], "exit_ts": t["exit_ts"],
                "hold_h": round(((t["exit_ts"] or t["opened_ts"]) - t["opened_ts"]) / 3600.0, 2)
                if t["opened_ts"] and t["exit_ts"] else None,
            } for t in recent_closed],
            "signals": {
                "total": total_sig, "by_status": sig_by_status, "filled": filled, "missed": missed,
                "fill_rate": fill_rate, "missed_reasons": missed_reasons,
            },
            "trades": {
                "total": len(trades), "open": len(open_trades), "closed": len(closed_trades),
                "realized": realized, "unrealized": unrealized,
                "win_rate": (wins / len(pnls) * 100) if pnls else None,
                "avg_expected": (sum(exp_nets) / len(exp_nets)) if exp_nets else None,
                "avg_ev24": (sum(ev24) / len(ev24)) if ev24 else None,
                "closed_avg": (sum(pnls) / len(pnls)) if pnls else None,
            },
            "portfolios": ports,
            "collections": cols,
            "open_trades": [{
                "id": t["id"], "collection": t["collection"], "model": t["model"], "backdrop": t["backdrop"],
                "entry": t["entry"], "exit_ask": t["exit_ask"], "expected_net": t["expected_net"],
                "mark": t["mark"], "prob_1h": t["prob_1h"], "prob_24h": t["prob_24h"],
                "opened_ts": t["opened_ts"],
                "age_h": round((time.time() - (t["opened_ts"] or time.time())) / 3600.0, 2),
            } for t in deep_open],
            "recent_signals": q(
                "SELECT id, ts, collection, model, backdrop, entry, exit_ask, expected_net, status, reason, source "
                "FROM signals ORDER BY id DESC LIMIT 25"
            ),
            "lots": {"tracked": lots["c"], "gone": gone["c"]},
            "errors": errs_total["c"],
            "errors_24h": errs_24h["c"],
            "warns": warns_total["c"],
            "last_error": ({"ts": last_err["ts"], "text": str(last_err["text"] or "")[:240]}
                           if last_err else None),
        }
    finally:
        con.close()


class _Handler(BaseHTTPRequestHandler):
    db_path: str = ""
    access_key: str | None = None

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _local_request(self) -> bool:
        """True when the request comes directly from this machine (Host: 127.0.0.1/localhost/::1)."""
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        else:
            host = host.split(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "::1")

    def do_GET(self) -> None:  # noqa: N802
        p = urlparse(self.path)
        if p.path in ("/", "/index.html"):
            try:
                html = STATIC_FILE.read_text(encoding="utf-8")
            except OSError:
                self._send(500, b"index.html missing", "text/plain; charset=utf-8")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if p.path == "/api/state":
            if self.access_key and not self._local_request():
                k = (parse_qs(p.query).get("k") or [""])[0]
                if k != self.access_key:
                    self._json({"error": "forbidden"}, 403)
                    return
            try:
                self._json(collect_state(self.db_path))
            except Exception as exc:  # noqa: BLE001
                self._json({"error": str(exc)}, 500)
            return
        self._json({"error": "not found"}, 404)

    def log_message(self, fmt, *args) -> None:  # noqa: A003
        pass


def start_webapp(db_path: str | Path, port: int = 8787, host: str = "127.0.0.1", access_key: str | None = None):
    """Starts the dashboard in a daemon thread and returns the server object."""
    handler = type("Handler", (_Handler,), {"db_path": str(db_path), "access_key": access_key})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, name="webapp", daemon=True)
    th.start()
    return srv


KEY_FILE = HERE.parent / "data" / "webapp_key.txt"


def load_access_key(path: str | Path | None = None) -> str | None:
    """Access key for non-local /api/state requests (data/webapp_key.txt, one line)."""
    p = Path(path) if path else KEY_FILE
    try:
        key = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.webapp")
    ap.add_argument("--db", default=str(HERE.parent / "data" / "giftflip_bot.db"))
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--key", default=None)
    args = ap.parse_args(argv)
    start_webapp(args.db, port=args.port, host=args.host, access_key=args.key or load_access_key())
    print(f"GiftFlip webapp: http://{args.host}:{args.port}/  (db: {args.db})")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
