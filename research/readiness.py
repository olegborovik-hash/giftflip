"""Live readiness gate: is there enough paper evidence to allow REAL purchases?

Criteria (defaults, --min-trades / --min-days / --max-error-rate configurable):
  * paper trades >= 200
  * observation period >= 7 days
  * realized PnL > 0
  * EV after ALL fees (stress scenario 'fees': fee 3% + withdrawal 0.6) > 0 and realistic 'real' > 0
  * engine error rate < 1% of polls
  * total result INCLUDING stuck/unrealized open positions > 0
Also prints: losing trades, worst trade, average exit time per collection, open cost / mark / unrealized.

Usage:
  python research/readiness.py --db data/giftflip_bot_day.db [--min-days 7] [--min-trades 200]
Exit code 0 = READY, 1 = NOT READY.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from giftflip import stress  # noqa: E402
from giftflip.engine import Config, Engine  # noqa: E402


def evaluate(db_path: str, min_trades: int = 200, min_days: float = 7.0,
             max_error_rate: float = 0.01, capital: float | None = None) -> dict:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        caps = [float(r[0]) for r in con.execute("SELECT DISTINCT capital FROM equity ORDER BY capital")]
        if capital is None:
            capital = min(caps) if caps else 86.0
        trades = [dict(r) for r in con.execute("SELECT * FROM trades ORDER BY id")]
        closed = [t for t in trades if t["status"] == "closed"]
        opened = [t for t in trades if t["status"] == "open"]
        pnls = [t["pnl"] or 0.0 for t in closed]
        realized = sum(pnls)
        losing = [p for p in pnls if p < 0]
        meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
        first_ts = con.execute("SELECT MIN(ts) FROM signals").fetchone()[0]
        try:
            last_poll = float(meta.get("last_poll_ts") or 0)
        except ValueError:
            last_poll = 0.0
        if not last_poll:
            last_poll = float(con.execute("SELECT MAX(ts) FROM equity").fetchone()[0] or time.time())
        days = ((last_poll - first_ts) / 86400.0) if first_ts else 0.0
        try:
            polls = int(meta.get("poll_count") or 0)
        except ValueError:
            polls = 0
        if polls <= 0:
            polls = int(con.execute("SELECT COUNT(DISTINCT ts) FROM equity").fetchone()[0] or 0)
        errors = int(con.execute("SELECT COUNT(*) FROM events WHERE kind='error'").fetchone()[0] or 0)
        error_rate = (errors / polls) if polls else 0.0
        # stuck / open positions of the REALISTIC capital portfolio (cash + position limits),
        # not the raw unlimited trade list (many raw trades are impossible with the bankroll)
        pf = None
        tmp = f"data/_readiness_{os.getpid()}.db"
        try:
            shutil.copyfile(db_path, tmp)
            eng = Engine(tmp, Config(capitals=(float(capital),), sales_sync=False, dynamic_competition=False))
            pf = eng.portfolio_state(float(capital))
            eng._con.close()
        except Exception as exc:  # noqa: BLE001
            pf = {"error": str(exc)}
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if pf and "equity" in pf:
            open_positions_pf = int(pf.get("open_positions") or 0)
            open_unrealized = float(pf.get("unrealized_pnl") or 0.0)
            open_mark_value = float(pf.get("positions_value") or 0.0)
            open_cost = open_mark_value - open_unrealized
            total_incl_open = float(pf.get("realized_pnl") or 0.0) + open_unrealized
            realized_pf = float(pf.get("realized_pnl") or 0.0)
        else:
            open_positions_pf = 0
            open_cost = open_mark_value = open_unrealized = total_incl_open = realized_pf = 0.0
        # average exit time per collection (closed trades, hours)
        per_col: dict[str, list[float]] = {}
        for t in closed:
            if t.get("opened_ts") and t.get("exit_ts"):
                per_col.setdefault(t.get("collection") or "?", []).append((t["exit_ts"] - t["opened_ts"]) / 3600.0)
        avg_exit_h = {c: round(sum(v) / len(v), 2) for c, v in sorted(per_col.items()) if v}
        # confirmed sales stats (if sales feed ran)
        sale_stats = {}
        since = meta.get("sales_since")
        try:
            since_f = float(since) if since else 0.0
        except ValueError:
            since_f = 0.0
        if since_f > 0:
            for k, h in (("30m", 0.5), ("1h", 1.0), ("3h", 3.0), ("6h", 6.0), ("12h", 12.0)):
                row = con.execute(
                    "SELECT COUNT(*) c, COALESCE(SUM(CASE WHEN EXISTS("
                    " SELECT 1 FROM sales x WHERE x.nft_id = s.nft_id AND x.ts > s.ts AND x.ts <= s.ts + ?"
                    ") THEN 1 ELSE 0 END),0) sold FROM signals s WHERE s.ts >= ? AND s.ts <= ?",
                    (h * 3600.0, since_f, last_poll - h * 3600.0),
                ).fetchone()
                n, sold = int(row["c"] or 0), int(row["sold"] or 0)
                sale_stats[k] = {"eligible": n, "sold": sold, "prob": (sold / n) if n else None}
    finally:
        con.close()
    try:
        st = stress.run_scenarios(db_path)
        ev = {s["key"]: s.get("avg_ev") for s in st.get("scenarios", [])}
    except Exception as exc:  # noqa: BLE001
        ev = {"error": str(exc)}
    checks = {
        f"paper trades >= {min_trades}": len(trades) >= min_trades,
        f"observation >= {min_days:g} days": days >= min_days,
        "realized PnL > 0": realized > 0,
        "EV after all fees (stress 'fees') > 0": (ev.get("fees") or 0) > 0,
        "EV realistic (stress 'real') > 0": (ev.get("real") or 0) > 0,
        f"engine error rate < {max_error_rate*100:.0f}%": error_rate < max_error_rate,
        "total incl. stuck open positions > 0": total_incl_open > 0,
    }
    return {
        "db": str(db_path), "trades": len(trades), "closed": len(closed), "open": len(opened),
        "signals": None, "days": round(days, 2), "polls": polls, "errors": errors,
        "error_rate": round(error_rate * 100, 3), "realized": round(realized, 2),
        "capital": capital, "portfolio": pf,
        "portfolio_realized": round(realized_pf, 2), "portfolio_open": open_positions_pf,
        "losing_trades": len(losing), "worst_trade": round(min(pnls), 2) if pnls else None,
        "avg_closed": round(realized / len(closed), 3) if closed else None,
        "open_cost": round(open_cost, 2), "open_mark_value": round(open_mark_value, 2),
        "open_unrealized": round(open_unrealized, 2), "total_incl_open": round(total_incl_open, 2),
        "avg_exit_h": avg_exit_h, "ev": ev, "sale_stats": sale_stats,
        "checks": checks, "ready": all(checks.values()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.readiness")
    ap.add_argument("--db", default="data/giftflip_bot_day.db")
    ap.add_argument("--min-trades", type=int, default=200)
    ap.add_argument("--min-days", type=float, default=7.0)
    ap.add_argument("--max-error-rate", type=float, default=0.01)
    ap.add_argument("--capital", type=float, default=0.0, help="portfolio capital for stuck/open estimate (0 = min in DB)")
    args = ap.parse_args(argv)
    r = evaluate(args.db, args.min_trades, args.min_days, args.max_error_rate,
                 capital=args.capital or None)
    print(f"LIVE READINESS GATE — {r['db']}")
    print(f"  trades {r['trades']} (closed {r['closed']}, open raw {r['open']}) · period {r['days']} дн · polls {r['polls']}")
    print(f"  raw closed realized {r['realized']:+.2f} GRAM · avg {r['avg_closed']} · losing {r['losing_trades']} · worst {r['worst_trade']}")
    print(f"  portfolio {r['capital']:g} GRAM: realized {r['portfolio_realized']:+.2f} · open {r['portfolio_open']} · cost {r['open_cost']:.2f} · mark {r['open_mark_value']:.2f} · unrealized {r['open_unrealized']:+.2f} · total incl open {r['total_incl_open']:+.2f}")
    print(f"  errors {r['errors']} ({r['error_rate']}% of polls)")
    print(f"  stress EV: {r['ev']}")
    if r["sale_stats"]:
        print("  confirmed sales of signals:", {k: (v["sold"], v["eligible"], None if v["prob"] is None else round(v["prob"] * 100, 1)) for k, v in r["sale_stats"].items()})
    if r["avg_exit_h"]:
        print("  avg exit hours by collection:", r["avg_exit_h"])
    print("  CHECKS:")
    for name, ok in r["checks"].items():
        print(f"    [{'PASS' if ok else 'FAIL'}] {name}")
    print("RESULT:", "READY" if r["ready"] else "NOT READY")
    return 0 if r["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
