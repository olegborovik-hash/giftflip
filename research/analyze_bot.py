"""Final analysis of the GiftFlip paper-trading DB (read-only)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
from collections import defaultdict
from pathlib import Path

CAPITALS = (100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=r"data/giftflip_bot.db")
    ap.add_argument("--out", default=r"data/analysis.txt")
    args = ap.parse_args()

    con = sqlite3.connect(args.db, timeout=30)
    con.row_factory = sqlite3.Row

    def q(sql, params=()):
        return [dict(r) for r in con.execute(sql, params)]

    started = q("SELECT MIN(ts) AS t FROM equity")[0]["t"] or time.time()
    now = q("SELECT MAX(ts) AS t FROM equity")[0]["t"] or time.time()
    hours = max((now - started) / 3600.0, 0.0001)

    lines: list[str] = []
    def out(s=""):
        lines.append(s)
        print(s)

    out(f"GIFTFLIP FINAL ANALYSIS  period: {time.strftime('%Y-%m-%d %H:%M', time.localtime(started))} — "
        f"{time.strftime('%H:%M', time.localtime(now))}  ({hours*60:.0f} min, {hours:.2f} h)")

    # --- signals
    sigs = q("SELECT * FROM signals")
    by_status = defaultdict(int)
    by_source = defaultdict(int)
    for s in sigs:
        by_status[s["status"]] += 1
        by_source[s["source"]] += 1
    out(f"\nSIGNALS: total {len(sigs)}  by status {dict(by_status)}  by source {dict(by_source)}")
    missed = [s for s in sigs if s["status"] == "missed"]
    if missed:
        reasons = defaultdict(int)
        for s in missed:
            reasons[(s["reason"] or "?").split()[0]] += 1
        out(f"  missed reasons: {dict(reasons)}")
    if sigs:
        out(f"  signals/hour: {len(sigs)/hours:.1f}; filled/hour: {by_status['filled']/hours:.1f}; "
            f"missed share: {len(missed)/len(sigs):.1%}")
        disc = statistics.median(s["discount_pct"] for s in sigs)
        exp = statistics.median(s["expected_net"] for s in sigs)
        out(f"  median discount_pct: {disc:.2f}%  median expected_net: {exp:.2f} GRAM")

    # --- trades
    trades = q("SELECT * FROM trades ORDER BY id")
    closed = [t for t in trades if t["status"] == "closed"]
    opened = [t for t in trades if t["status"] == "open"]
    out(f"\nPAPER TRADES: {len(trades)} (filled signals), open {len(opened)}, closed {len(closed)}")
    if trades:
        out(f"  avg entry: {statistics.mean(t['entry'] for t in trades):.2f}  "
            f"avg exit_ask: {statistics.mean(t['exit_ask'] for t in trades):.2f}  "
            f"avg expected net: {statistics.mean(t['expected_net'] for t in trades):.3f} GRAM")
        out(f"  max expected net: {max(t['expected_net'] for t in trades):.2f}  "
            f"median expected: {statistics.median(t['expected_net'] for t in trades):.2f}")
        probs = [t["prob_24h"] for t in trades]
        out(f"  model P(1h) median {statistics.median(t['prob_1h'] for t in trades):.0%}, "
            f"P(6h) {statistics.median(t['prob_6h'] for t in trades):.0%}, "
            f"P(24h) {statistics.median(probs):.0%}, P(72h) {statistics.median(t['prob_72h'] for t in trades):.0%}")
    if closed:
        pnls = [t["pnl"] for t in closed]
        wins = sum(1 for p in pnls if p > 0)
        hold = [(t["exit_ts"] - t["opened_ts"]) / 3600 for t in closed]
        out(f"  CLOSED: {len(closed)}  avg pnl {statistics.mean(pnls):+.3f} GRAM  "
            f"median {statistics.median(pnls):+.3f}  win rate {wins/len(closed):.1%}  "
            f"sum {sum(pnls):+.2f} GRAM  median hold {statistics.median(hold):.2f}h")
    if opened:
        marks = [(t["mark"] or t["entry"]) * (1 - t["fee"]) - t["entry"] for t in opened]
        out(f"  OPEN: {len(opened)}  marked pnl sum {sum(marks):+.2f}, avg {statistics.mean(marks):+.3f} GRAM")

    # --- equity / drawdown per capital
    caps_db = [r[0] for r in con.execute("SELECT DISTINCT capital FROM equity ORDER BY capital")]
    out("\nPORTFOLIOS (equity snapshots from DB):")
    out(f"{'capital':>9} {'equity':>9} {'pnl':>8} {'ret%':>7} {'maxDD':>8} {'maxDD%':>7} {'taken':>6}")
    for cap in caps_db:
        eq = q("SELECT ts, equity FROM equity WHERE capital=? ORDER BY ts", (cap,))
        if not eq:
            continue
        start = eq[0]["equity"]
        peak = start
        maxdd = 0.0
        for r in eq:
            peak = max(peak, r["equity"])
            maxdd = max(maxdd, peak - r["equity"])
        last = eq[-1]["equity"]
        out(f"{cap:9.0f} {last:9.2f} {last-start:+8.2f} {(last/start-1)*100:+7.2f} {maxdd:8.2f} {maxdd/start*100:7.2f} "
            f"{sum(1 for t in trades if t['entry'] <= cap):6d}")

    # --- extrapolation
    out("\nEXTRAPOLATION (naive linear, same signal/fill rate; NOT a profit guarantee):")
    filled_h = by_status["filled"] / hours
    if trades:
        avg_net = statistics.mean(t["expected_net"] for t in trades)
        avg_entry = statistics.mean(t["entry"] for t in trades)
        out(f"  filled signals/hour: {filled_h:.2f}; avg expected net {avg_net:.3f} GRAM -> "
            f"unlimited capital: {filled_h*24:5.1f} trades/day = {filled_h*24*avg_net:6.2f} GRAM/day; "
            f"week {filled_h*24*avg_net*7:6.2f} GRAM")
        for cap in caps_db:
            eq = q("SELECT ts, equity FROM equity WHERE capital=? ORDER BY ts", (cap,))
            if not eq:
                continue
            start, last = eq[0]["equity"], eq[-1]["equity"]
            pnl = last - start
            per_day = pnl / hours * 24
            out(f"  {cap:7.0f} GRAM bucket: test PnL {pnl:+.2f} GRAM ({hours*60:.0f} min) -> "
                f"linear day {per_day:+.2f}, week {per_day*7:+.2f} GRAM | avg entry {avg_entry:.2f}")

    # --- per collection
    out("\nPER COLLECTION (signals/trades):")
    bycol = defaultdict(lambda: {"signals": 0, "filled": 0, "missed": 0, "pnl": 0.0, "closed": 0, "exp": 0.0})
    for s in sigs:
        d = bycol[s["collection"]]
        d["signals"] += 1
        if s["status"] == "filled":
            d["filled"] += 1
        elif s["status"] == "missed":
            d["missed"] += 1
    for t in trades:
        d = bycol[t["collection"]]
        d["exp"] += t["expected_net"]
        if t["status"] == "closed":
            d["closed"] += 1
            d["pnl"] += t["pnl"]
    for name, d in sorted(bycol.items(), key=lambda kv: -kv[1]["signals"])[:20]:
        out(f"  {name[:24]:24} sig {d['signals']:3d} filled {d['filled']:3d} missed {d['missed']:3d} "
            f"avgExp {(d['exp']/d['filled'] if d['filled'] else 0):5.2f} closed {d['closed']:2d} pnl {d['pnl']:+6.2f}")

    # --- hazards
    out("\nCOLLECTION SNAPSHOT (last poll):")
    for c in q("SELECT * FROM collections ORDER BY sales_24h DESC"):
        out(f"  {c['name'][:24]:24} floor {c['floor']:8.2f} listed {c['listed']:6d} sales24 {c['sales_24h']:5d} "
            f"turnover {(c['sales_24h']/c['listed'] if c['listed'] else 0):.2f} avg1h {c['avg_sale_1h'] or 0:.2f}")

    Path(args.out).write_text("\n".join(lines), encoding="utf-8")
    print("\nsaved", args.out)

    # json summary for reuse
    js = {
        "hours": hours, "signals": len(sigs), "signals_by_status": dict(by_status),
        "trades": len(trades), "closed": len(closed), "open": len(opened),
        "avg_expected_net": statistics.mean(t["expected_net"] for t in trades) if trades else None,
        "avg_closed_pnl": statistics.mean(t["pnl"] for t in closed) if closed else None,
        "win_rate": (sum(1 for t in closed if t["pnl"] > 0) / len(closed)) if closed else None,
    }
    Path(args.out.replace(".txt", ".json")).write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
