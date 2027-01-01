"""Offline tests for merged tactics in giftflip: crossed book, mispriced flips, trait collection offers."""
import os
import time

from giftflip.engine import Config, Engine

C1 = "c1"
ISO = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def item(nid, model, backdrop, price, num):
    return {
        "id": nid, "status": "listed", "price": str(price), "collection_id": C1,
        "external_collection_number": num,
        "attributes": [{"type": "model", "value": model}, {"type": "backdrop", "value": backdrop},
                       {"type": "symbol", "value": "Sym"}],
        "listed_at": ISO,
    }


def pair(x):
    a = {t["type"]: t["value"] for t in x["attributes"]}
    return a["model"], a["backdrop"]


class FakeClient:
    def __init__(self, book, avg="20.0"):
        self.book = book
        self.avg = avg

    def collections(self, limit=100):
        return [{"id": C1, "name": "TestCol", "floor_price": "10.0", "listed_count": 100,
                 "sales_24h_count": 500, "day_volume": 5000}]

    def nfts_search(self, collection_id, limit=50, offset=0, sort="price_asc"):
        items = sorted(self.book, key=lambda x: float(x["price"]))
        return {"results": items[offset:offset + limit]}

    def pair_listings(self, collection_id, model, backdrop, limit=10, offset=0):
        items = [x for x in self.book if pair(x) == (model, backdrop)]
        items.sort(key=lambda x: float(x["price"]))
        return {"results": items[:limit]}

    def search_by_ids(self, ids, limit=None):
        want = set(ids)
        return {"results": [x for x in self.book if x["id"] in want]}

    def metrics(self, collection_id, group_by="hour"):
        return {"history": [{"avg_price": self.avg, "total_volume": "1000"}]}

    def nft(self, nid):
        it = next((x for x in self.book if x["id"] == nid), None)
        if not it:
            return {"id": nid, "status": "unlisted", "price": "0", "collection_id": C1}
        return {"id": nid, "status": "listed", "price": it["price"], "collection_id": C1,
                "attributes": it["attributes"]}


class FakePartner:
    """Sync read-only partner client: GET /collection-offers/{cid}/all."""

    def __init__(self, offers):
        self.offers = offers

    def collection_offers(self, collection_id, scope="broad", limit=100, offset=0):
        return {"offers": [o for o in self.offers if o.get("_scope", "broad") == scope]}


def fresh(name):
    db = f"data/_merged_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


def cfg(**over):
    base = dict(collections=1, interval=1.0, min_profit=1.0, min_sales_24h=100, min_turnover=0.05,
                capitals=(50.0,), metrics_every=1000, pairs_sample=0, pair_ttl=1e9,
                max_gap_ratio=1.5, max_exit_to_vwap=1.05, fee=0.02, fast_fill=True, fast_fill_max=3,
                fast_fill_compete=0.0, sales_sync=False, dynamic_competition=False,
                exit_reference="collection", min_floor_gap=100.0, min_sale_prob_12h=0.0,
                mispriced_flips_enabled=False, crossed_book_enabled=False, paper_offers=False)
    base.update(over)
    return Config(**base)


# 1. crossed book: listing 10.0 below collection offer 15.0 -> buy + instant sell, closed trade
db = fresh("crossed")
e = Engine(db, cfg(crossed_book_enabled=True), client=FakeClient([item("L1", "M1", "B1", 10.0, 1),
                                                                    item("L2", "M1", "B1", 12.0, 2)]))
e._sales_client = FakePartner([{"id": "OFR1", "amount": "15.00", "available_nfts": 1, "status": "pending",
                                "scope": {"models": ["M1"], "backdrops": ["B1"], "symbols": []}}])
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["source"] == "crossed_book" and sigs[0]["status"] == "filled", sigs
tr = [dict(r) for r in e._con.execute("SELECT * FROM trades")]
assert len(tr) == 1 and tr[0]["status"] == "closed" and tr[0]["exit_price"] == 15.0, tr
assert abs(tr[0]["pnl"] - (15.0 * 0.98 - 10.0 - 0.01)) < 1e-6, tr[0]["pnl"]
assert e._con.execute("SELECT COUNT(*) FROM trades WHERE status='open'").fetchone()[0] == 0
print("crossed book ok: 10.0 buy -> 15.0 offer, instant closed pnl", round(tr[0]["pnl"], 2))
e._con.close()

# 2. mispriced flip: 10.0 vs comparable 18/19/20 -> fair 19, discount > 25%, target 17.91
db = fresh("mispriced")
book = [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 18.0, 2),
        item("L3", "M1", "B1", 19.0, 3), item("L4", "M1", "B1", 20.0, 4)]
e = Engine(db, cfg(mispriced_flips_enabled=True, min_floor_gap=100.0), client=FakeClient(book, avg="20.0"))
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
ms = [s for s in sigs if s["source"] == "mispriced_flip"]
assert len(ms) == 1 and ms[0]["nft_id"] == "L1" and ms[0]["status"] == "filled", sigs
assert abs(ms[0]["exit_ask"] - 17.91) < 0.02, ms[0]
assert ms[0]["expected_net"] > 7.0, ms[0]["expected_net"]
tr = [dict(r) for r in e._con.execute("SELECT * FROM trades")]
assert len(tr) == 1 and tr[0]["nft_id"] == "L1" and tr[0]["status"] == "open", tr
print("mispriced flip ok: entry 10.0 -> target", ms[0]["exit_ask"], "exp", round(ms[0]["expected_net"], 2))
e._con.close()

# 3. trait-aware collection offer plan: A=10 -> bid 8.30, margin 15%, never above 0.88*A
db = fresh("trait")
e = Engine(db, cfg(min_floor_gap=100.0), client=FakeClient(book, avg="20.0"))
e.poll_once()
plans = e.collection_offer_candidates(limit=5)
assert len(plans) == 1, plans
p = plans[0]
assert p["model"] == "M1" and p["backdrop"] == "B1" and abs(p["A"] - 10.0) < 1e-9, p
assert abs(p["bid"] - 8.30) < 1e-9, p["bid"]
assert p["bid"] <= 0.88 * p["A"] and p["bid"] >= 0.5, p
assert p["margin"] >= 0.10, p["margin"]
print("trait collection offer ok: A", p["A"], "bid", p["bid"], "margin", round(p["margin"], 3))
e._con.close()

for n in ("crossed", "mispriced", "trait"):
    try:
        os.remove(f"data/_merged_{n}.db")
    except OSError:
        pass
print("MERGED TACTICS TESTS OK")
