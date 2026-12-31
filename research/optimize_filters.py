"""Offline filter optimizer: which signal quality filters make the strategy
positive under the realistic stress scenarios?

For each paper trade it builds features:
  margin_pct   = expected_net / entry * 100
  gap          = exit_ask / entry
  vwap_ratio   = exit_ask / vwap_24h (of the collection at the last snapshot)
  depth        = pair_depth (from the signal)
  exp          = expected_net (GRAM)

Then it evaluates per-trade EV under stress scenarios (stress._trade_ev) using
the current model calibration (lam * hazard_mult) and grid-searches filters.

Run:
  python research/optimize_filters.py --db data/giftflip_bot_night.db
"""
from __future__ import annotations

import argparse
import sqlite3
import statistics

from giftflip import stress

LAM_MULT = 1.6  # current Config.hazard_mult calibration


def load(db_path: str) -> list[dict]:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        trades = [dict(r) for r in con.execute("SELECT * FROM trades")]
        sigs = {r["id"]: dict(r) for r in con.execute("SELECT * FROM signals")}
        cols = {r["id"]: dict(r) for r in con.execute("SELECT id, vwap_24h FROM collections")}
    finally:
        con.close()
    out = []
    for t in trades:
        if not t.get("fee"):
            t["fee"] = 0.02
        if t.get("lam") is None:
            t["lam"] = 0.1
        sig = sigs.get(t.get("signal_id")) or {}
        entry = float(t["entry"] or 0)
        exit_ask = float(t["exit_ask"] or 0)
        vwap = (cols.get(t.get("collection_id")) or {}).get("vwap_24h")
        out.append({
            **t,
            "exp": float(t["expected_net"] or 0),
            "margin_pct": (float(t["expected_net"] or 0) / entry * 100.0) if entry else 0.0,
            "gap": (exit_ask / entry) if entry else 0.0,
            "vwap_ratio": (exit_ask / vwap) if (vwap and vwap > 0 and exit_ask) else None,
            "entry_vwap": (entry / vwap) if (vwap and vwap > 0 and entry) else None,
            "depth": int(sig.get("pair_depth") or 0),
            "discount_pct": float(sig.get("discount_pct") or 0),
            "source": sig.get("source") or "?",
            "lam_adj": float(t["lam"]) * LAM_MULT,
        })
    return out


def ev_call(t: dict, key: str) -> float:
    sc = next(s for s in stress.SCENARIOS if s["key"] == key)
    t2 = dict(t)
    t2["lam"] = t["lam_adj"]
    return stress._trade_ev(t2, sc)[0]


def eval_subset(rows: list[dict], keys=("base", "real", "fees", "bad")) -> dict:
    out = {"n": len(rows)}
    for k in keys:
        evs = [ev_call(t, k) for t in rows]
        out[k] = round(statistics.mean(evs), 3) if evs else None
        out[k + "_sum"] = round(sum(evs), 2) if evs else 0.0
        out[k + "_pos"] = round(sum(1 for e in evs if e > 0) / len(evs) * 100, 1) if evs else None
    return out


def simulate_50(rows: list[dict], keys=("base", "real", "fees")) -> dict:
    out = {}
    for k in keys:
        sc = next(s for s in stress.SCENARIOS if s["key"] == k)
        tr = []
        for t in rows:
            t2 = dict(t)
            t2["lam"] = t["lam_adj"]
            tr.append(t2)
        sim = stress.simulate(tr, sc, 50.0)
        out[k] = sim["pnl"]
    return out


def apply_filter(rows, *, min_exp=0.0, min_margin=0.0, max_vwap=99.0, max_gap=99.0, min_depth=0, max_depth=999,
                 max_entry_vwap=99.0):
    res = []
    for t in rows:
        if t["exp"] < min_exp:
            continue
        if t["margin_pct"] < min_margin:
            continue
        if t["vwap_ratio"] is not None and t["vwap_ratio"] > max_vwap:
            continue
        if t.get("entry_vwap") is not None and t["entry_vwap"] > max_entry_vwap:
            continue
        if t["gap"] > max_gap:
            continue
        if t["depth"] and (t["depth"] < min_depth or t["depth"] > max_depth):
            continue
        res.append(t)
    return res


def fmt_row(name: str, r: dict) -> str:
    def f(v):
        return "—" if v is None else f"{v:+.2f}"

    return (f"{name:34} n={r['n']:>4} ({r['n']/max(1, r['n_all'])*100 if 'n_all' in r else 0:5.1f}%) "
            f"EV base {f(r['base'])} real {f(r['real'])} fees {f(r['fees'])} bad {f(r['bad'])} "
            f"| real>0 {r['real_pos']}% | P50 base {r['sim'].get('base', 0):+.2f} real {r['sim'].get('real', 0):+.2f} fees {r['sim'].get('fees', 0):+.2f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    args = ap.parse_args(argv)
    rows = load(args.db)
    if not rows:
        print("no trades")
        return 0
    n_all = len(rows)
    print(f"DB: {args.db}  trades: {n_all}  (lam calibrated x{LAM_MULT})")
    print(f"features: margin% min {min(t['margin_pct'] for t in rows):.2f} med "
          f"{statistics.median(t['margin_pct'] for t in rows):.2f} max {max(t['margin_pct'] for t in rows):.2f}; "
          f"vwap_ratio med {statistics.median([t['vwap_ratio'] for t in rows if t['vwap_ratio'] is not None]):.2f}")
    print()

    def show(name: str, subset: list[dict]) -> None:
        r = eval_subset(subset)
        r["sim"] = simulate_50(subset) if subset else {}
        r["n_all"] = n_all
        print(fmt_row(name, r))

    show("ALL", rows)
    for me in (0.5, 0.7, 0.9, 1.1, 1.5, 2.0):
        show(f"exp >= {me}", apply_filter(rows, min_exp=me))
    for mm in (3, 4, 5, 6, 8):
        show(f"margin >= {mm}%", apply_filter(rows, min_margin=mm))
    for vw in (0.85, 0.95, 1.0, 1.05, 1.1, 1.2):
        show(f"vwap_ratio <= {vw}", apply_filter(rows, max_vwap=vw))
    evs = [t["entry_vwap"] for t in rows if t.get("entry_vwap") is not None]
    if evs:
        print(f"entry/vwap: med {statistics.median(evs):.2f} min {min(evs):.2f} max {max(evs):.2f}")
    for ev in (0.6, 0.7, 0.8, 0.9, 1.0):
        show(f"entry/vwap <= {ev}", apply_filter(rows, max_entry_vwap=ev))
    show("exp>=1.0 & entry/vwap<=0.8", apply_filter(rows, min_exp=1.0, max_entry_vwap=0.8))
    show("exp>=1.0 & entry/vwap<=0.9", apply_filter(rows, min_exp=1.0, max_entry_vwap=0.9))
    for d in (1, 2, 3, 4):
        show(f"depth >= {d}", apply_filter(rows, min_depth=d))
    show("depth <= 3", apply_filter(rows, max_depth=3))

    print("\n--- combined candidates ---")
    combos = [
        ("exp>=0.8", dict(min_exp=0.8)),
        ("exp>=0.9", dict(min_exp=0.9)),
        ("exp>=1.0", dict(min_exp=1.0)),
        ("exp>=0.9 & margin>=4%", dict(min_exp=0.9, min_margin=4)),
        ("exp>=0.9 & margin>=5%", dict(min_exp=0.9, min_margin=5)),
        ("exp>=0.9 & margin>=6%", dict(min_exp=0.9, min_margin=6)),
        ("exp>=1.0 & margin>=5%", dict(min_exp=1.0, min_margin=5)),
        ("exp>=0.9 & depth>=2", dict(min_exp=0.9, min_depth=2)),
        ("exp>=0.9 & vwap<=1.2", dict(min_exp=0.9, max_vwap=1.2)),
        ("margin>=7%", dict(min_margin=7)),
    ]
    for name, kw in combos:
        show(name, apply_filter(rows, **kw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
