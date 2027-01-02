"""Stress / worst-case scenario analysis for the paper-trading DB.

Takes the paper trades of a run (entry, exit_ask, λ) and re-prices them under
pessimistic assumptions:

  slip         — buy fills worse: entry_adj = entry * (1 + slip)
  exit_cut     — sell fills worse than target: exit = exit_ask * (1 - exit_cut)
  lam_k        — sale speed multiplier (competition / illiquidity slows sales)
  horizon_h    — how many hours we wait for a sale
  stuck_cut    — if the lot did not sell in time: forced liquidation at
                 exit_ask * (1 - stuck_cut)
  fee          — optional seller fee override (e.g. 3% in the "higher costs" scenario)
  withdraw_fee — optional GRAM charge on a stuck lot (withdrawal 0.6 GRAM)

  p_sold     = 1 - exp(-λ * lam_k * horizon_h)
  value_sold = exit_ask*(1-exit_cut)*(1-fee) - entry_adj
  value_stuck= exit_ask*(1-stuck_cut)*(1-fee) - entry_adj - withdraw_fee
  EV         = p_sold*value_sold + (1-p_sold)*value_stuck
  hold_h     = min(horizon_h, 1/(λ*lam_k))  — capital is locked that long

Capital buckets are simulated sequentially with the cash constraint, exactly
like engine.portfolio_state, but with the stressed EV and hold times.

Run:
  python -m giftflip.stress --db data/giftflip_bot_v2.db
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import time
from pathlib import Path

DEFAULT_CAPITALS = (50.0, 100.0, 250.0, 500.0)

SCENARIOS = [
    {"key": "base", "name": "Базовый (как в модели)", "slip": 0.0, "exit_cut": 0.0, "lam_k": 1.0,
     "horizon_h": 72.0, "stuck_cut": 0.10},
    {"key": "real", "name": "Реалистичный", "slip": 0.01, "exit_cut": 0.10, "lam_k": 0.5,
     "horizon_h": 24.0, "stuck_cut": 0.25},
    # same market as "real", but seller fee 3% and +0.6 GRAM withdrawal on a stuck lot
    {"key": "fees", "name": "Выше издержки (fee3%+вывод)", "slip": 0.01, "exit_cut": 0.10, "lam_k": 0.5,
     "horizon_h": 24.0, "stuck_cut": 0.25, "fee": 0.03, "withdraw_fee": 0.6},
    {"key": "bad", "name": "Плохой (уёбищный)", "slip": 0.02, "exit_cut": 0.25, "lam_k": 0.25,
     "horizon_h": 48.0, "stuck_cut": 0.40},
    {"key": "hell", "name": "Катастрофа: флор рухнул", "slip": 0.03, "exit_cut": 0.45, "lam_k": 0.10,
     "horizon_h": 72.0, "stuck_cut": 0.60},
]


def _load_trades(db_path: str | Path) -> list[dict]:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM trades ORDER BY opened_ts, id")]
    finally:
        con.close()
    for t in rows:
        if not t.get("fee"):
            t["fee"] = 0.02
        if t.get("lam") is None:
            t["lam"] = 0.1
    return rows


def _trade_ev(t: dict, sc: dict) -> tuple[float, float, float]:
    """Returns (ev, hold_hours, p_sold) for one trade under scenario."""
    slip = max(0.0, sc["slip"])
    lam = max(0.0, float(t.get("lam") or 0.0)) * max(0.0, sc["lam_k"])
    horizon = max(0.0, sc["horizon_h"])
    fee = float(sc.get("fee") or t.get("fee") or 0.02)
    withdraw_fee = float(sc.get("withdraw_fee") or 0.0)
    entry_adj = float(t["entry"]) * (1 + slip)
    exit_ask = float(t["exit_ask"])
    p_sold = (1 - math.exp(-lam * horizon)) if lam > 0 else 0.0
    value_sold = exit_ask * (1 - sc["exit_cut"]) * (1 - fee) - entry_adj
    value_stuck = exit_ask * (1 - sc["stuck_cut"]) * (1 - fee) - entry_adj - withdraw_fee
    ev = p_sold * value_sold + (1 - p_sold) * value_stuck
    hold_h = min(horizon, 1.0 / lam) if lam > 0 else horizon
    return ev, hold_h, p_sold


def simulate(trades: list[dict], sc: dict, capital: float) -> dict:
    cash = capital
    positions: list[tuple[float, float]] = []  # (release_ts, credit)
    taken = 0
    total_ev = 0.0
    evs: list[float] = []
    for t in trades:
        opened = float(t.get("opened_ts") or 0.0)
        # release matured positions
        keep = []
        for rel, credit in positions:
            if rel <= opened:
                cash += credit
            else:
                keep.append((rel, credit))
        positions = keep
        ev, hold_h, _p = _trade_ev(t, sc)
        entry_adj = float(t["entry"]) * (1 + sc["slip"])
        if cash + 1e-9 < entry_adj:
            continue
        cash -= entry_adj
        positions.append((opened + hold_h * 3600.0, entry_adj + ev))
        taken += 1
        total_ev += ev
        evs.append(ev)
    # liquidate at EV credit at the end of the run
    for _rel, credit in positions:
        cash += credit
    pnl = cash - capital
    return {
        "capital": capital,
        "taken": taken,
        "pnl": round(pnl, 2),
        "return_pct": round(pnl / capital * 100.0, 2) if capital else 0.0,
        "avg_ev": round(statistics.mean(evs), 3) if evs else None,
    }


def run_scenarios(db_path: str | Path, capitals: tuple[float, ...] = DEFAULT_CAPITALS) -> dict:
    trades = _load_trades(db_path)
    out = {"db": str(db_path), "ts": time.time(), "trades": len(trades), "scenarios": []}
    for sc in SCENARIOS:
        evs = [_trade_ev(t, sc)[0] for t in trades]
        row = {
            **sc,
            "unlimited_ev": round(sum(evs), 2) if evs else 0.0,
            "avg_ev": round(statistics.mean(evs), 3) if evs else None,
            "median_ev": round(statistics.median(evs), 3) if evs else None,
            "worst_trade": round(min(evs), 2) if evs else None,
            "by_capital": [simulate(trades, sc, cap) for cap in capitals],
        }
        out["scenarios"].append(row)
    return out


def format_stress(res: dict) -> str:
    """Plain text table (used by CLI; the bot adds its own HTML wrapper)."""
    lines = [
        "СТРЕСС-ТЕСТ: ХУДШИЕ СЦЕНАРИИ",
        f"сделок в базе: {res['trades']} · капиталы: "
        + "/".join(f"{c:.0f}" for c in [p["capital"] for p in res["scenarios"][0]["by_capital"]]),
        "",
        f"{'сценарий':28} {'сдвиг':>6} {'срез':>6} {'λ×':>5} {'гор':>5} {'EV/сд':>7} "
        + " ".join(f"{'P'+str(int(p['capital'])):>10}" for p in res["scenarios"][0]["by_capital"]),
    ]
    for sc in res["scenarios"]:
        cells = " ".join(
            f"{p['pnl']:>+10.2f}" for p in sc["by_capital"]
        )
        avg_s = f"{sc['avg_ev']:>+7.2f}" if sc.get("avg_ev") is not None else f"{'n/a':>7}"
        lines.append(
            f"{sc['name'][:28]:28} {sc['slip']*100:>5.0f}% {sc['exit_cut']*100:>5.0f}% {sc['lam_k']:>5.2f} "
            f"{sc['horizon_h']:>4.0f}ч {avg_s} {cells}"
        )
    lines.append("")
    lines.append("P<капитал> — EV итогового PnL портфеля с учётом заморозки капитала, GRAM.")
    lines.append("Реалистичный: сдвиг входа +1%, продажа на 10% ниже цели, скорость продаж ×0.5, горизонт 24ч.")
    lines.append("Выше издержки: как реалистичный, но комиссия продавца 3% и при зависании лота −0.6 GRAM (вывод).")
    lines.append("Плохой: +2%, −25%, ×0.25, 48ч. Катастрофа: +3%, −45%, ×0.1, 72ч; незакрытые лоты −40/60%.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.stress")
    ap.add_argument("--db", required=True)
    ap.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = ap.parse_args(argv)
    res = run_scenarios(args.db)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(format_stress(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
