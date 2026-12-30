"""Builds an offer plan from a scanner snapshot.

Item mode : for each pair opportunity, computes the max offer on the F1 lot
            that still nets `target` when relisted at resale (F2-0.01 or F1-0.01).
Collection mode: per-collection bid at floor*0.98 - offer_fee - target.
"""
from __future__ import annotations

import csv
import time
from pathlib import Path

from .portals import PortalsPublic


def item_plan(result: dict, target: float = 0.3, max_discount: float = 8.0) -> list[dict]:
    fee = float(result["summary"]["commission"])
    offer_fee = float(result["summary"]["offer_fee"])
    rows: list[dict] = []
    for o in result["opportunities"]:
        f1 = o["f1"]
        f2 = o["f2"]
        resale = (f2 - 0.01) if f2 else (f1 - 0.01)
        offer = resale * (1 - fee) - offer_fee - target
        discount = (1 - offer / f1) * 100 if f1 else 0
        direct = resale * (1 - fee) - f1
        if discount <= 0 or discount > max_discount:
            continue
        rows.append(
            {
                "collection": o["collection"],
                "model": o["model"],
                "backdrop": o["backdrop"],
                "nft_id": o["f1_nft_id"],
                "number": o["f1_number"],
                "listing_price": round(f1, 2),
                "resale_price": round(resale, 2),
                "offer_price": round(offer, 2),
                "discount_pct": round(discount, 2),
                "target_profit": round(target, 2),
                "direct_profit": round(direct, 2),
                "pair_depth": o["pair_depth"],
                "collection_turnover": o["collection_turnover"],
                "capital_locked": round(offer, 2),
            }
        )
    rows.sort(key=lambda r: (r["discount_pct"], -r["collection_turnover"]))
    return rows


def collection_plan(
    client: PortalsPublic, n_collections: int = 12, target: float = 0.3
) -> list[dict]:
    cfg = client.market_config()
    fee = float(cfg.get("commission", "0.02"))
    offer_fee = float(cfg.get("offer_fee", "0.01"))
    collections = client.collections(limit=100)
    collections.sort(key=lambda c: int(c.get("sales_24h_count") or 0), reverse=True)
    rows: list[dict] = []
    for col in collections[:n_collections]:
        floor = float(col.get("floor_price") or 0)
        if floor <= 0:
            continue
        offer = floor * (1 - fee) - offer_fee - target
        if offer <= 0:
            continue
        listed = int(col.get("listed_count") or 0)
        sales = int(col.get("sales_24h_count") or 0)
        rows.append(
            {
                "collection": col.get("name"),
                "collection_id": col.get("id"),
                "floor": floor,
                "offer_price": round(offer, 2),
                "discount_pct": round((1 - offer / floor) * 100, 2),
                "target_profit": target,
                "listed_count": listed,
                "sales_24h": sales,
                "turnover": round(sales / listed, 4) if listed else 0.0,
                "capital_for_one_gift": round(offer, 2),
            }
        )
    return rows


def write_csv(rows: list[dict], out_dir: str | Path, prefix: str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}.csv"
    if not rows:
        return path
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return path


def print_item_plan(rows: list[dict], limit: int = 20) -> None:
    print(f"offer candidates: {len(rows)}  (total capital if all placed: {sum(r['capital_locked'] for r in rows):.2f} GRAM)")
    print(f"{'collection':22} {'model':16} {'backdrop':14} {'nft_id':38} {'ask':>7} {'offer':>7} {'disc%':>6} {'resale':>7} {'turn':>5}")
    for r in rows[:limit]:
        print(
            f"{r['collection'][:22]:22} {r['model'][:16]:16} {r['backdrop'][:14]:14} {r['nft_id']:38} "
            f"{r['listing_price']:7.2f} {r['offer_price']:7.2f} {r['discount_pct']:6.2f} {r['resale_price']:7.2f} {r['collection_turnover']:5.2f}"
        )


def print_collection_plan(rows: list[dict]) -> None:
    print(f"{'collection':24} {'floor':>8} {'offer':>8} {'disc%':>6} {'listed':>7} {'sale24':>7} {'turn':>5} {'capital':>8}")
    for r in rows:
        print(
            f"{str(r['collection'])[:24]:24} {r['floor']:8.2f} {r['offer_price']:8.2f} {r['discount_pct']:6.2f} "
            f"{r['listed_count']:7d} {r['sales_24h']:7d} {r['turnover']:5.2f} {r['capital_for_one_gift']:8.2f}"
        )
