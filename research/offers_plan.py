"""Build data/offers_plan.json for `python -m giftflip.live --offers ...` (READ-ONLY on the DB).

Offer = floor*(1 - fee) - 0.01 - target (one floor lot per selected collection).
If the seller accepts, reselling at the current floor nets `target` GRAM after 2% fee + 0.01 fee.
Dry-run by default when passed to live.py; live placement requires --live --confirm + write access.

Usage: python research/offers_plan.py --db data/giftflip_bot_day.db --out data/offers_plan.json --target 0.5
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.offers_plan")
    ap.add_argument("--db", default="data/giftflip_bot_day.db")
    ap.add_argument("--out", default="data/offers_plan.json")
    ap.add_argument("--target", type=float, default=0.5)
    ap.add_argument("--max-discount", type=float, default=25.0)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--expiration-days", type=int, default=1)
    ap.add_argument("--fee", type=float, default=0.02)
    ap.add_argument("--offer-fee", type=float, default=0.01)
    args = ap.parse_args(argv)
    con = sqlite3.connect(args.db, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
        try:
            last_poll = float(meta.get("last_poll_ts") or 0)
        except ValueError:
            last_poll = 0.0
        rows = con.execute(
            "SELECT l.nft_id, l.collection, l.model, l.backdrop, l.number, l.price, c.floor "
            "FROM lots l JOIN collections c ON c.id=l.collection_id "
            "WHERE l.last_seen_ts=? AND l.gone_ts IS NULL ORDER BY l.price ASC", (last_poll,)
        ).fetchall()
    finally:
        con.close()
    seen: set[str] = set()
    out = []
    for r in rows:
        col = r["collection"]
        if col in seen:
            continue
        seen.add(col)
        ask = float(r["price"] or 0)
        floor = float(r["floor"] or ask)
        if ask <= 0 or floor <= 0:
            continue
        offer = math.floor((floor * (1 - args.fee) - args.offer_fee - args.target) * 100.0 + 1e-9) / 100.0
        if offer <= 0 or offer >= ask:
            continue
        disc = (1 - offer / ask) * 100.0
        if disc > args.max_discount:
            continue
        out.append({
            "nft_id": r["nft_id"], "collection": col, "model": r["model"], "backdrop": r["backdrop"],
            "number": r["number"], "ask": ask, "offer_price": f"{offer:.2f}", "discount_pct": round(disc, 2),
            "expiration_days": args.expiration_days,
        })
        if len(out) >= args.limit:
            break
    Path(args.out).write_text(json.dumps({"offers": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"offers plan: {len(out)} -> {args.out} (target +{args.target} GRAM, max disc {args.max_discount}%)")
    for o in out:
        print(f"  {o['collection']:16} #{o['number']:<8} ask {o['ask']:.2f} offer {o['offer_price']} (-{o['discount_pct']}%)")
    return 0 if out else 1


if __name__ == "__main__":
    raise SystemExit(main())
