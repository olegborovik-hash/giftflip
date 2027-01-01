"""ASK_EXIT vs BID_EXIT comparison on current opportunities (READ-ONLY, no trades).

ASK_EXIT: sell at exit_ask (next ask F2 - 0.01) after P(sale within 12h) — expected = net * P12.
BID_EXIT: sell immediately into the best active BROAD collection bid (net of 2% fee) if it
exists. Bid may disappear before execution; check availability at execution time.

Usage:
  python research/bid_exit_scan.py --db data/giftflip_bot_day.db [--limit 15]
"""
from __future__ import annotations

import argparse
import math
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from giftflip.live import best_broad_bid, load_partner_token  # noqa: E402
from giftflip.portals import PortalsPublic  # noqa: E402
from giftflip.portals_partner import PortalsPartner  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.bid_exit_scan")
    ap.add_argument("--db", default="data/giftflip_bot_day.db")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--floor-boost", type=float, default=4.0)
    args = ap.parse_args(argv)
    token = load_partner_token()
    if not token:
        print("NO PARTNER TOKEN (.secrets/portals_partner_token.txt)")
        return 2
    con = sqlite3.connect(args.db, timeout=10)
    con.row_factory = sqlite3.Row
    meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
    try:
        last_poll = float(meta.get("last_poll_ts") or 0)
    except ValueError:
        last_poll = 0.0
    now = time.time()
    rows = [dict(r) for r in con.execute(
        "SELECT s.id, s.collection_id, s.collection, s.model, s.backdrop, s.nft_id, s.entry, s.exit_ask, "
        "s.expected_net, s.ts, l.price AS live_price, l.number "
        "FROM signals s JOIN lots l ON l.nft_id = s.nft_id AND l.gone_ts IS NULL AND l.last_seen_ts = ? "
        "WHERE s.ts > ? AND s.status IN ('pending','filled') ORDER BY s.ts DESC LIMIT 60",
        (last_poll, now - 1800.0),
    )]
    cols = {r["id"]: dict(r) for r in con.execute("SELECT id, sales_24h, listed FROM collections")}
    con.close()
    opps = []
    for r in rows:
        price = float(r["live_price"] or r["entry"] or 0)
        exit_ask = float(r["exit_ask"] or 0)
        ask_net = exit_ask * 0.98 - price
        if ask_net < 1.0:
            continue
        c = cols.get(r["collection_id"]) or {}
        listed = float(c.get("listed") or 0)
        sales24 = float(c.get("sales_24h") or 0)
        lam = (sales24 / 24.0) / listed * args.floor_boost if listed and sales24 else 0.0
        p12 = 1.0 - math.exp(-lam * 12.0) if lam > 0 else 0.0
        r.update({"price": price, "ask_net": ask_net, "p12": p12, "ask_expected": ask_net * p12})
        opps.append(r)
    opps.sort(key=lambda x: -x["ask_expected"])
    opps = opps[: args.limit]
    partner = PortalsPartner(token, min_interval=2.0)
    bid_cache: dict[str, dict | None] = {}
    print(f"ASK_EXIT vs BID_EXIT  (opportunities: {len(opps)}, db {args.db})")
    print(f"{'collection':16} {'#num':>8} {'entry':>7} {'ask':>7} {'ask_net':>7} {'P12':>5} {'ask_exp':>7} | {'bid':>7} {'bid_net':>7} {'BID_profit':>10} {'best':>8}")
    for o in opps:
        cid = o["collection_id"]
        if cid not in bid_cache:
            try:
                bid_cache[cid] = best_broad_bid(partner, cid)
            except Exception as exc:  # noqa: BLE001
                bid_cache[cid] = None
                print("  bid fetch failed:", o["collection"], str(exc)[:80])
        b = bid_cache[cid]
        bid_amt = float(b["net"]) if b else None  # net of fee
        bid_profit = (bid_amt - o["price"]) if bid_amt is not None else None
        best = "BID" if (bid_profit is not None and bid_profit >= o["ask_expected"]) else "ASK"
        print(f"{str(o['collection'])[:16]:16} {str(o['number']):>8} {o['price']:7.2f} {o['exit_ask']:7.2f} "
              f"{o['ask_net']:7.2f} {o['p12']*100:4.0f}% {o['ask_expected']:7.2f} | "
              f"{(b['amount'] if b else 0):7.2f} {(bid_amt or 0):7.2f} {(bid_profit if bid_profit is not None else 0):+10.2f} {best:>8}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
