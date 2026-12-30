"""Snapshot scanner for Portals order books.

For each of the top collections (by 24h sales count):
  - fetch the cheapest listings of the collection (the floor zone)
  - for a sample of distinct (model, backdrop) pairs from that zone, fetch
    the pair's own order book (up to 10 lots, price ascending)
  - compute for the pair:
      F1 = cheapest lot, F2 = second cheapest lot (if any)
      resale = (F2 - 0.01) if F2 else (F1 - 0.01)     # where you relist after buying F1
      direct_profit = resale * (1 - commission) - F1   # if you buy F1 at its ask
      offer_for_target = resale * (1 - commission) - offer_fee - target
      offer_discount_pct = (1 - offer_for_target / F1) * 100
"""
from __future__ import annotations

import json
import statistics
import time
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from .portals import PortalsPublic, parse_pair, parse_symbol

TICK = Decimal("0.01")


@dataclass
class PairOpportunity:
    collection: str
    collection_id: str
    model: str
    backdrop: str
    symbol: str
    f1: float
    f2: float | None
    f3: float | None
    pair_depth: int
    f1_nft_id: str
    f1_number: int | None
    direct_profit: float
    offer_for_target: float
    offer_discount_pct: float
    collection_floor: float
    collection_turnover: float


@dataclass
class CollectionReport:
    id: str
    name: str
    floor_price: float
    listed_count: int
    sales_24h_count: int
    day_volume: float
    turnover: float
    avg_sale_price_1h: float | None
    floor_zone_listings: int
    sampled_pairs: int
    pairs_with_f2: int
    direct_ge_target: int
    direct_positive: int
    offer_discount_le_5: int
    offer_discount_le_8: int
    offer_discount_le_10: int
    median_discount_pct: float | None
    median_pair_gap_pct: float | None


def _dec(value) -> Decimal:
    return Decimal(str(value))


def _listed(items: list[dict]) -> list[dict]:
    out = []
    for it in items:
        if it.get("status") not in (None, "listed"):
            continue
        try:
            p = _dec(it.get("price") or 0)
        except Exception:
            continue
        if p > 0:
            out.append(it)
    return out


def scan(
    client: PortalsPublic,
    n_collections: int = 12,
    pairs_per_collection: int = 10,
    floor_zone_pct: float = 1.5,
    target: float = 0.3,
) -> dict:
    cfg = client.market_config()
    commission = _dec(cfg.get("commission", "0.02"))
    offer_fee = _dec(cfg.get("offer_fee", "0.01"))
    target_d = _dec(target)

    collections = client.collections(limit=100)
    collections.sort(key=lambda c: int(c.get("sales_24h_count") or 0), reverse=True)
    selected = collections[:n_collections]

    reports: list[CollectionReport] = []
    opportunities: list[PairOpportunity] = []

    for idx, col in enumerate(selected, 1):
        resp = client.nfts_search(col["id"], limit=50, offset=0, sort="price_asc")
        items = _listed(resp.get("results", []))
        col_floor = _dec(col.get("floor_price") or (items[0]["price"] if items else 0))
        zone_limit = col_floor * (Decimal(1) + Decimal(str(floor_zone_pct)) / Decimal(100))

        floor_items = [it for it in items if _dec(it["price"]) <= zone_limit]
        by_pair: dict[tuple[str, str], dict] = {}
        for it in floor_items:
            key = parse_pair(it)
            if key not in by_pair or _dec(it["price"]) < _dec(by_pair[key]["price"]):
                by_pair[key] = it

        sample_pairs = sorted(by_pair.items(), key=lambda kv: _dec(kv[1]["price"]))[:pairs_per_collection]

        avg_1h = None
        try:
            m = client.metrics(col["id"], group_by="hour")
            hist = m.get("history") or []
            if hist:
                avg_1h = float(hist[-1].get("avg_price") or 0) or None
        except Exception:
            pass

        listed = int(col.get("listed_count") or 0)
        sales = int(col.get("sales_24h_count") or 0)
        turnover = round(sales / listed, 4) if listed else 0.0
        col_opps: list[PairOpportunity] = []

        for (model, backdrop), _floor_item in sample_pairs:
            book = client.pair_listings(col["id"], model, backdrop, limit=10)
            lots = _listed(book.get("results", []))
            if not lots:
                continue
            lots.sort(key=lambda x: _dec(x["price"]))
            prices = [_dec(x["price"]) for x in lots]
            f1 = prices[0]
            f2 = prices[1] if len(prices) > 1 else None
            f3 = prices[2] if len(prices) > 2 else None
            resale_base = (f2 - TICK) if f2 is not None else (f1 - TICK)
            direct_profit = resale_base * (Decimal(1) - commission) - f1
            offer_for_target = resale_base * (Decimal(1) - commission) - offer_fee - target_d
            discount_pct = (Decimal(1) - offer_for_target / f1) * Decimal(100)

            opp = PairOpportunity(
                collection=col.get("name", "?"),
                collection_id=col["id"],
                model=model,
                backdrop=backdrop,
                symbol=parse_symbol(lots[0]),
                f1=float(f1),
                f2=float(f2) if f2 is not None else None,
                f3=float(f3) if f3 is not None else None,
                pair_depth=len(prices),
                f1_nft_id=lots[0].get("id", ""),
                f1_number=lots[0].get("external_collection_number"),
                direct_profit=float(direct_profit),
                offer_for_target=float(offer_for_target),
                offer_discount_pct=float(discount_pct),
                collection_floor=float(col_floor),
                collection_turnover=turnover,
            )
            col_opps.append(opp)
            opportunities.append(opp)

        with_f2 = [o for o in col_opps if o.f2 is not None]
        gaps = sorted((o.f2 / o.f1 - 1) * 100 for o in with_f2 if o.f1 > 0)
        discounts = sorted(o.offer_discount_pct for o in col_opps)
        reports.append(
            CollectionReport(
                id=col["id"],
                name=col.get("name", "?"),
                floor_price=float(col_floor),
                listed_count=listed,
                sales_24h_count=sales,
                day_volume=float(col.get("day_volume") or 0),
                turnover=turnover,
                avg_sale_price_1h=avg_1h,
                floor_zone_listings=len(floor_items),
                sampled_pairs=len(col_opps),
                pairs_with_f2=len(with_f2),
                direct_ge_target=sum(1 for o in col_opps if o.direct_profit >= float(target_d)),
                direct_positive=sum(1 for o in col_opps if o.direct_profit > 0),
                offer_discount_le_5=sum(1 for d in discounts if 0 < d <= 5),
                offer_discount_le_8=sum(1 for d in discounts if 0 < d <= 8),
                offer_discount_le_10=sum(1 for d in discounts if 0 < d <= 10),
                median_discount_pct=statistics.median(discounts) if discounts else None,
                median_pair_gap_pct=statistics.median(gaps) if gaps else None,
            )
        )
        print(
            f"[{idx}/{len(selected)}] {col.get('name')}: floor={col_floor} zone={len(floor_items)} "
            f"pairs={len(col_opps)} direct>={target}={sum(1 for o in col_opps if o.direct_profit >= float(target_d))} "
            f"med_offer_disc={reports[-1].median_discount_pct and round(reports[-1].median_discount_pct, 2)}%",
            flush=True,
        )

    gaps_all = sorted((o.f2 / o.f1 - 1) * 100 for o in opportunities if o.f2 is not None and o.f1 > 0)
    disc_all = sorted(o.offer_discount_pct for o in opportunities)
    direct_all = [o.direct_profit for o in opportunities]

    def pct(vals: list[float], q: float) -> float | None:
        if not vals:
            return None
        return vals[min(len(vals) - 1, int(q * (len(vals) - 1)))]

    summary = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "collections_scanned": len(selected),
        "pairs_sampled": len(opportunities),
        "pairs_with_f2": sum(1 for o in opportunities if o.f2 is not None),
        "commission": float(commission),
        "offer_fee": float(offer_fee),
        "target": float(target_d),
        "pair_gap_pct_median": statistics.median(gaps_all) if gaps_all else None,
        "pair_gap_pct_p75": pct(gaps_all, 0.75),
        "pair_gap_pct_p90": pct(gaps_all, 0.90),
        "direct_ge_target": sum(1 for x in direct_all if x >= float(target_d)),
        "direct_ge_target_sane": sum(
            1
            for o in opportunities
            if o.direct_profit >= float(target_d) and o.f2 is not None and o.f2 <= o.f1 * 1.5
        ),
        "direct_positive": sum(1 for x in direct_all if x > 0),
        "offer_discount_median": statistics.median(disc_all) if disc_all else None,
        "offer_discount_p25": pct(disc_all, 0.25),
        "offer_discount_le_3": sum(1 for d in disc_all if 0 < d <= 3),
        "offer_discount_le_5": sum(1 for d in disc_all if 0 < d <= 5),
        "offer_discount_le_8": sum(1 for d in disc_all if 0 < d <= 8),
        "offer_discount_le_10": sum(1 for d in disc_all if 0 < d <= 10),
        "offer_above_listing": sum(1 for d in disc_all if d <= 0),
    }

    return {
        "summary": summary,
        "config": cfg,
        "collections": [asdict(r) for r in reports],
        "opportunities": [asdict(o) for o in opportunities],
    }


def save(result: dict, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    path = out / f"scan-{stamp}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def print_report(result: dict, top: int = 15) -> None:
    s = result["summary"]
    print()
    print("=" * 100)
    print("PORTALS SNAPSHOT SCAN")
    print(
        f"time (UTC): {s['timestamp']}  collections: {s['collections_scanned']}  "
        f"pairs: {s['pairs_sampled']} (with F2: {s['pairs_with_f2']})"
    )
    print(f"commission: {s['commission']:.0%}  offer fee: {s['offer_fee']} GRAM  target: +{s['target']} GRAM")
    print("-" * 100)
    print(
        f"pair gap F2/F1 %: median={_r(s['pair_gap_pct_median'])} p75={_r(s['pair_gap_pct_p75'])} p90={_r(s['pair_gap_pct_p90'])}"
    )
    print(
        f"direct flips net>=target: {s['direct_ge_target']} (of them sane, F2<=1.5*F1: {s['direct_ge_target_sane']}) "
        f"| net>0: {s['direct_positive']}"
    )
    print(
        f"offer needed discount %: p25={_r(s['offer_discount_p25'])} median={_r(s['offer_discount_median'])} | "
        f"<=3%: {s['offer_discount_le_3']} <=5%: {s['offer_discount_le_5']} <=8%: {s['offer_discount_le_8']} "
        f"<=10%: {s['offer_discount_le_10']} | offer above ask: {s['offer_above_listing']}"
    )
    print()
    print(
        f"{'collection':22} {'floor':>7} {'listed':>7} {'sale24':>6} {'turn':>5} {'zone':>5} "
        f"{'pairs':>5} {'wF2':>4} {'dir+':>4} {'<=5%':>4} {'<=8%':>4} {'medDisc':>7} {'avgSale1h':>9}"
    )
    for c in sorted(result["collections"], key=lambda x: x["sales_24h_count"], reverse=True):
        print(
            f"{c['name'][:22]:22} {c['floor_price']:7.2f} {c['listed_count']:7d} {c['sales_24h_count']:6d} "
            f"{c['turnover']:5.2f} {c['floor_zone_listings']:5d} {c['sampled_pairs']:5d} {c['pairs_with_f2']:4d} "
            f"{c['direct_ge_target']:4d} {c['offer_discount_le_5']:4d} {c['offer_discount_le_8']:4d} "
            f"{_r(c['median_discount_pct']):>7} {(c['avg_sale_price_1h'] or 0):9.2f}"
        )
    print()
    opps = sorted(result["opportunities"], key=lambda o: o["direct_profit"], reverse=True)
    print(f"TOP {top} PAIRS BY DIRECT PROFIT (buy F1 -> relist at resale, commission 2%)")
    print(
        f"{'collection':20} {'model':16} {'backdrop':14} {'F1':>8} {'F2':>8} {'F3':>8} "
        f"{'direct+':>7} {'offer':>7} {'disc%':>6} {'depth':>5} {'turn':>5}"
    )
    for o in opps[:top]:
        print(
            f"{o['collection'][:20]:20} {o['model'][:16]:16} {o['backdrop'][:14]:14} {o['f1']:8.2f} "
            f"{(o['f2'] or 0):8.2f} {(o['f3'] or 0):8.2f} {o['direct_profit']:7.2f} "
            f"{o['offer_for_target']:7.2f} {o['offer_discount_pct']:6.1f} {o['pair_depth']:5d} {o['collection_turnover']:5.2f}"
        )
    print()
    best_offer = sorted(result["opportunities"], key=lambda o: o["offer_discount_pct"])[:top]
    print(f"TOP {top} PAIRS BY EASIEST OFFER (smallest discount needed for +target)")
    print(
        f"{'collection':20} {'model':16} {'backdrop':14} {'F1':>8} {'F2':>8} "
        f"{'offer':>7} {'disc%':>6} {'direct+':>7} {'depth':>5} {'turn':>5}"
    )
    for o in best_offer:
        print(
            f"{o['collection'][:20]:20} {o['model'][:16]:16} {o['backdrop'][:14]:14} {o['f1']:8.2f} "
            f"{(o['f2'] or 0):8.2f} {o['offer_for_target']:7.2f} {o['offer_discount_pct']:6.1f} "
            f"{o['direct_profit']:7.2f} {o['pair_depth']:5d} {o['collection_turnover']:5.2f}"
        )
    print("=" * 100)


def _r(v) -> str:
    return "-" if v is None else f"{v:.2f}"
