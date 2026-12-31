"""Reality-based calibration of the exit-speed model lambda (offline, no network).

For every paper trade we know:
  * model lambda (trades.lam) and model P(h): prob_1h/6h/24h/72h;
  * fate of the underlying lot in `lots`: gone_ts and last_status.

Empirical "gone within h" = share of eligible trades (age >= h) whose lot
disappeared within h hours after the trade opened.
"unlisted" is treated as a sale proxy; withdrawn/giveaway_locked are not sales.

For each horizon h the script prints:
  * gone share and unlisted-only share;
  * implied exponential hazard lambda_emp = -ln(1 - share) / h;
  * median model lambda and median model P(h);
  * ratio lambda_emp / lambda_model.

Usage:
  python research/calibrate_lambda.py --db data/giftflip_bot_night.db [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import time

HORIZONS = (1, 6, 24, 72)
SALE_STATUS = "unlisted"


def _lam(share: float | None, h: float) -> float | None:
    if share is None or share >= 1.0:
        return None
    if share <= 0:
        return 0.0
    return -math.log(1.0 - share) / h


def calibrate(db_path: str) -> dict:
    con = sqlite3.connect(str(db_path), timeout=10)
    con.row_factory = sqlite3.Row
    now = time.time()
    try:
        trades = [dict(r) for r in con.execute("SELECT * FROM trades")]
        lots = {
            r["nft_id"]: dict(r)
            for r in con.execute("SELECT nft_id, gone_ts, last_status FROM lots")
        }
    finally:
        con.close()

    # status mix among all lots gone within trades (overall)
    status_all: dict[str, int] = {}
    gone_total = 0
    for t in trades:
        lot = lots.get(t["nft_id"])
        if lot and lot.get("gone_ts"):
            gone_total += 1
            st = lot.get("last_status") or "?"
            status_all[st] = status_all.get(st, 0) + 1
    unlisted_share_of_gone = (
        status_all.get(SALE_STATUS, 0) / gone_total if gone_total else None
    )

    out: dict = {
        "trades": len(trades),
        "gone_total": gone_total,
        "statuses_of_gone": status_all,
        "unlisted_share_of_gone": round(unlisted_share_of_gone, 4) if unlisted_share_of_gone is not None else None,
        "horizons": {},
    }

    for h in HORIZONS:
        eligible = [t for t in trades if now - t["opened_ts"] >= h * 3600]
        n = len(eligible)
        gone = 0
        unlisted = 0
        gone_status: dict[str, int] = {}
        for t in eligible:
            lot = lots.get(t["nft_id"])
            if not lot or not lot.get("gone_ts"):
                continue
            dt = (lot["gone_ts"] - t["opened_ts"]) / 3600.0
            if 0.0 <= dt <= h:
                gone += 1
                st = lot.get("last_status") or "?"
                gone_status[st] = gone_status.get(st, 0) + 1
                if st == SALE_STATUS:
                    unlisted += 1
        share_gone = (gone / n) if n else None
        share_unl = (unlisted / n) if n else None
        lam_gone = _lam(share_gone, h)
        lam_unl = _lam(share_unl, h)
        model_p = [t.get(f"prob_{h}h") for t in eligible if t.get(f"prob_{h}h") is not None]
        model_lam = [t["lam"] for t in eligible if t.get("lam") is not None]
        med_lam = statistics.median(model_lam) if model_lam else None
        med_p = statistics.median(model_p) if model_p else None
        row = {
            "eligible": n,
            "gone": gone,
            "unlisted": unlisted,
            "share_gone": round(share_gone, 4) if share_gone is not None else None,
            "share_unlisted": round(share_unl, 4) if share_unl is not None else None,
            "gone_statuses": gone_status,
            "lambda_emp_gone": round(lam_gone, 4) if lam_gone is not None else None,
            "lambda_emp_unlisted": round(lam_unl, 4) if lam_unl is not None else None,
            "model_lambda_median": round(med_lam, 4) if med_lam is not None else None,
            "model_p_median": round(med_p, 4) if med_p is not None else None,
            "ratio_gone_to_model": round(lam_gone / med_lam, 2) if (lam_gone and med_lam) else None,
            "ratio_unlisted_to_model": round(lam_unl / med_lam, 2) if (lam_unl and med_lam) else None,
        }
        out["horizons"][f"{h}h"] = row

    # suggested multiplier: average of unlisted/model ratios at 1h and 6h
    ratios = []
    for h in ("1h", "6h"):
        r = out["horizons"][h]["ratio_unlisted_to_model"]
        if r:
            ratios.append(r)
    out["suggested_lambda_multiplier"] = round(sum(ratios) / len(ratios), 2) if ratios else None
    return out


def format_calibration(c: dict) -> str:
    lines = [
        "КАЛИБРОВКА λ (скорость выхода) ПО РЕАЛЬНОЙ СУДЬБЕ ЛОТОВ",
        f"сделок: {c['trades']} · лотов исчезло: {c['gone_total']} · статусы: {c['statuses_of_gone']}",
        f"доля unlisted среди исчезнувших: {c['unlisted_share_of_gone']}",
        "",
        f"{'гор':>4} {'дозр':>5} {'gone':>5} {'unl':>5} {'факт_g':>7} {'факт_u':>7} "
        f"{'λ_факт_g':>9} {'λ_факт_u':>9} {'λ_мод':>6} {'P_мод':>6} {'×g':>5} {'×u':>5}",
    ]
    for h in HORIZONS:
        r = c["horizons"][f"{h}h"]

        def f(v, d=2):
            return "—" if v is None else f"{v:.{d}f}"

        def pct(v):
            return "—" if v is None else f"{v*100:.1f}%"

        lines.append(
            f"{h:>3}ч {r['eligible']:>5} {r['gone']:>5} {r['unlisted']:>5} {pct(r['share_gone']):>7} "
            f"{pct(r['share_unlisted']):>7} {f(r['lambda_emp_gone']):>9} {f(r['lambda_emp_unlisted']):>9} "
            f"{f(r['model_lambda_median']):>6} {pct(r['model_p_median']):>6} "
            f"{f(r['ratio_gone_to_model']):>5} {f(r['ratio_unlisted_to_model']):>5}"
        )
    lines.append("")
    lines.append(f"рекомендуемый множитель к λ модели (unlisted-прокси, 1ч+6ч): ×{c['suggested_lambda_multiplier']}")
    lines.append("λ_факт = -ln(1 - доля) / h; unlisted = прокси продажи; withdrawn/giveaway_locked не продажи.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="calibrate_lambda")
    ap.add_argument("--db", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    c = calibrate(args.db)
    if args.json:
        print(json.dumps(c, ensure_ascii=False, indent=1))
    else:
        print(format_calibration(c))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
