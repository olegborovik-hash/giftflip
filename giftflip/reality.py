"""Reality-check: did the simulated trades reflect real market behaviour?

Uses only the project's own DB (no network):
  * fate of the lots behind paper trades: did the lot disappear, when, with what status
    (unlisted = sold or delisted, withdrawn, giveaway_locked);
  * model P(sale in 1/6/24h) vs empirical disappearance share of the same lots;
  * mark-to-market reality: how many open positions are marked below target/entry;
  * exit_ask vs VWAP24 of real sales (are targets supported by real trades?);
  * closed trades: exit_price vs planned exit_ask (slippage in the simulation).

Run:  python -m giftflip.reality --db data/giftflip_bot_night.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
from collections import Counter
from pathlib import Path


def collect(db_path: str | Path) -> dict:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    now = time.time()
    try:
        trades = [dict(r) for r in con.execute("SELECT * FROM trades")]
        lots = {
            r["nft_id"]: dict(r)
            for r in con.execute("SELECT nft_id, first_seen_ts, last_seen_ts, gone_ts, last_status, price FROM lots")
        }
        cols = {r["id"]: dict(r) for r in con.execute("SELECT * FROM collections")}
        try:
            target_lots = {r["nft_id"]: dict(r) for r in con.execute("SELECT * FROM target_lots")}
        except sqlite3.OperationalError:
            target_lots = {}
    finally:
        con.close()

    # --- 1. fate of the lots behind trades ---------------------------------
    gone_delays = []          # hours from trade open to lot disappearance
    gone_statuses = Counter()
    gone_count = 0
    for t in trades:
        lot = lots.get(t["nft_id"])
        if not lot:
            continue
        gone = lot.get("gone_ts")
        if gone:
            gone_count += 1
            gone_delays.append(max(0.0, (gone - t["opened_ts"]) / 3600.0))
            gone_statuses[lot.get("last_status") or "?"] += 1

    def share_gone_within(hours: float) -> tuple[int, int, float | None]:
        """Among trades old enough (>= hours), share whose lot disappeared within `hours`."""
        eligible = [t for t in trades if now - t["opened_ts"] >= hours * 3600]
        hit = 0
        for t in eligible:
            lot = lots.get(t["nft_id"])
            if lot and lot.get("gone_ts") and (lot["gone_ts"] - t["opened_ts"]) <= hours * 3600:
                hit += 1
        return hit, len(eligible), (hit / len(eligible) if eligible else None)

    empirical = {}
    for h in (1, 6, 24):
        hit, n, share = share_gone_within(h)
        empirical[f"{h}h"] = {"gone": hit, "eligible": n, "share": share}

    # --- 1b. fate of the target F2 lot (exit_ask lot) ----------------------
    target_trades = [t for t in trades if t.get("target_nft_id")]
    tf_gone = 0
    tf_statuses: Counter = Counter()
    tf_delays: list[float] = []
    for t in target_trades:
        tl = target_lots.get(t["target_nft_id"])
        if tl and tl.get("gone_ts"):
            tf_gone += 1
            tf_statuses[tl.get("last_status") or "?"] += 1
            tf_delays.append(max(0.0, (tl["gone_ts"] - t["opened_ts"]) / 3600.0))
    target_fate = {
        "n": len(target_trades),
        "gone": tf_gone,
        "share": (tf_gone / len(target_trades)) if target_trades else None,
        "statuses": dict(tf_statuses),
        "median_delay_h": round(statistics.median(tf_delays), 2) if tf_delays else None,
    }

    def med(key: str):
        vals = [t[key] for t in trades if t.get(key) is not None]
        return statistics.median(vals) if vals else None

    model = {"p1h": med("prob_1h"), "p6h": med("prob_6h"), "p24h": med("prob_24h")}

    # --- 2. mark-to-market reality (open trades) ---------------------------
    open_trades = [t for t in trades if t["status"] == "open"]
    marked_down = [t for t in open_trades if (t.get("mark") or 0) < (t["exit_ask"] - 0.005)]
    in_minus = [t for t in open_trades if (t.get("mark") or 0) * (1 - t["fee"]) < t["entry"]]
    ratios = [(t.get("mark") or t["exit_ask"]) / t["exit_ask"] for t in open_trades if t["exit_ask"]]
    ages = [(now - t["opened_ts"]) / 3600.0 for t in open_trades]

    # --- 3. exit_ask vs VWAP24 real sales ----------------------------------
    vw_spikes = []
    above_vwap = above_vwap_12 = 0
    for t in open_trades:
        c = cols.get(t["collection_id"]) or {}
        vw = c.get("vwap_24h")
        if vw and vw > 0:
            r = t["exit_ask"] / vw
            vw_spikes.append(r)
            if r > 1.0:
                above_vwap += 1
            if r > 1.2:
                above_vwap_12 += 1

    # --- 4. closed trades: exit vs target ----------------------------------
    closed = [t for t in trades if t["status"] == "closed"]
    closed_slip = []
    for t in closed:
        if t.get("exit_price") and t.get("exit_ask"):
            closed_slip.append(t["exit_price"] / t["exit_ask"])
    pnls = [t["pnl"] for t in closed if t.get("pnl") is not None]

    return {
        "now": now,
        "trades": {
            "total": len(trades), "open": len(open_trades), "closed": len(closed),
            "closed_pnl_sum": round(sum(pnls), 2) if pnls else 0.0,
            "closed_pnl_avg": round(statistics.mean(pnls), 3) if pnls else None,
            "wins": sum(1 for x in pnls if x > 0),
        },
        "lots_fate": {
            "gone": gone_count, "share": (gone_count / len(trades)) if trades else None,
            "statuses": dict(gone_statuses),
            "median_delay_h": round(statistics.median(gone_delays), 2) if gone_delays else None,
            "p25_delay_h": round(sorted(gone_delays)[len(gone_delays) // 4], 2) if gone_delays else None,
            "p75_delay_h": round(sorted(gone_delays)[int(len(gone_delays) * 0.75)], 2) if gone_delays else None,
        },
        "model_vs_empirical": {"empirical": empirical, "model_median": model},
        "target_fate": target_fate,
        "open_marks": {
            "marked_down": len(marked_down), "in_minus": len(in_minus), "count": len(open_trades),
            "median_mark_ratio": round(statistics.median(ratios), 3) if ratios else None,
            "median_age_h": round(statistics.median(ages), 2) if ages else None,
            "max_age_h": round(max(ages), 2) if ages else None,
        },
        "exit_vs_vwap": {
            "n": len(vw_spikes),
            "median_ratio": round(statistics.median(vw_spikes), 2) if vw_spikes else None,
            "above_vwap": above_vwap, "above_vwap_12": above_vwap_12,
        },
        "closed_slippage": {
            "median_exit_to_target": round(statistics.median(closed_slip), 3) if closed_slip else None,
        },
    }


def format_reality(r: dict) -> str:
    t, lf, mm, om = r["trades"], r["lots_fate"], r["model_vs_empirical"], r["open_marks"]
    share_s = f"{lf['share']*100:.1f}%" if lf["share"] is not None else "—"
    lines = [
        "ПРОВЕРКА РЕАЛЬНОСТИ СДЕЛОК",
        f"сделок: {t['total']} (открыто {t['open']}, закрыто {t['closed']}), "
        f"сумма закрытых {t['closed_pnl_sum']:+.2f} GRAM, средняя {t['closed_pnl_avg']}",
        "",
        f"Судьба лотов-сигналов: исчезло {lf['gone']} из {t['total']} ({share_s}); "
        f"статусы: {lf['statuses']}",
        f"  медиана времени до исчезновения: {lf['median_delay_h']} ч "
        f"(p25 {lf['p25_delay_h']}, p75 {lf['p75_delay_h']})",
        "",
        "Модель vs факт (доля лотов, исчезнувших за срок; только «дозревшие» сделки):",
    ]
    for h in (1, 6, 24):
        e = mm["empirical"][f"{h}h"]
        m = mm["model_median"][f"p{h}h"]
        share = f"{e['share']*100:.1f}%" if e["share"] is not None else "—"
        ms = f"{m*100:.0f}%" if m is not None else "—"
        lines.append(f"  {h:>2}ч: факт {share} ({e['gone']}/{e['eligible']}) vs модель {ms}")
    lines += [
        "",
        f"Открытые позиции: mark ниже цели у {om['marked_down']} из {om['count']}, "
        f"в минусе (mark<entry) {om['in_minus']}; медиана mark/цель {om['median_mark_ratio']}; "
        f"возраст медиана {om['median_age_h']}ч, макс {om['max_age_h']}ч",
        f"Цель (exit_ask) vs VWAP24 реальных продаж: n={r['exit_vs_vwap']['n']}, "
        f"медиана отношения {r['exit_vs_vwap']['median_ratio']}; выше VWAP у {r['exit_vs_vwap']['above_vwap']}, "
        f"выше 1.2×VWAP у {r['exit_vs_vwap']['above_vwap_12']}",
        f"Закрытые: медиана exit_price/exit_ask = {r['closed_slippage']['median_exit_to_target']}",
    ]
    tf = r.get("target_fate") or {}
    if tf.get("n"):
        ts_share = f"{tf['share']*100:.1f}%" if tf.get("share") is not None else "—"
        lines.append(
            f"Цель F2 (target-лот, против которого продаём): n={tf['n']}, исчезло {tf['gone']} ({ts_share}); "
            f"статусы: {tf['statuses']}; медиана {tf.get('median_delay_h')} ч"
        )
    else:
        lines.append("Цель F2 (target-лот): пока нет данных — появится на новых сделках (target_nft_id)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.reality")
    ap.add_argument("--db", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    r = collect(args.db)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print(format_reality(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
