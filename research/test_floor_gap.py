"""Offline test: realistic collection exit (no profit above cheaper substitutes).

Rule (Config.exit_reference='collection'): target = (cheapest OTHER lot in the collection) - 0.01.
If there is a cheaper substitute before F2, the old pair-gap profit is rejected (Myth Mask case).
"""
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
    def __init__(self, book):
        self.book = book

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
        return {"history": [{"avg_price": "13.0", "total_volume": "1000"}]}


def engine_for(db, book):
    cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
                 capitals=(50.0,), metrics_every=1000, pairs_sample=1, pairs_pool=1, pair_ttl=1e9,
                 max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02,
                 fast_fill=False, sales_sync=False, dynamic_competition=False,
                 exit_reference="collection")
    return Engine(db, cfg, client=FakeClient(book))


def fresh(name):
    db = f"data/_floor_gap_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


# 1. no cheaper substitute: pair 10/12 -> target 11.99, signal ok
db = fresh("clean")
e = engine_for(db, [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2)])
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["nft_id"] == "L1" and sigs[0]["exit_ask"] == 11.99, sigs
print("clean floor gap ok: 10.0 -> 11.99, target is the cheapest other lot - 0.01")
e._con.close()

# 2. Myth Mask-like case: F2=12 exists, but a cheaper mask (10.2) is listed before it -> NO signal
db = fresh("blocked")
e = engine_for(db, [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2),
                    item("L3", "M2", "B2", 10.2, 3)])
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert sigs == [], f"cheaper substitute must block the fake F2 target: {sigs}"
print("cheaper substitute ok: F2=12 ignored because another lot is listed at 10.2")
e._con.close()

# 2b. offers plan: floor lot -> offer slightly below floor, +target on resale at floor
db = fresh("offers")
e = engine_for(db, [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2)])
e.poll_once()
cands = e.offer_candidates(limit=5, target=0.5)
assert len(cands) == 1, cands
oc = cands[0]
assert oc["nft_id"] == "L1" and oc["ask"] == 10.0 and abs(oc["offer_price"] - 9.29) < 1e-9, oc
assert abs(oc["expected_net"] - 0.5) < 1e-6 and oc["discount_pct"] > 5, oc
print("offers ok: ask 10.0 -> offer 9.29 (-7.1%), resale at floor nets +0.50 GRAM")
# paper offer acceptance: confirmed purchase at/below our offer -> accepted +0.50 GRAM
_now = time.time()
_action = {
    "type": "purchase", "amount": "9.29",
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_now + 60)),
    "nft": {"id": "L1", "collection_id": C1, "name": "TestCol", "price": "9.29",
            "attributes": [{"type": "model", "value": "M1"}, {"type": "backdrop", "value": "B1"},
                           {"type": "symbol", "value": "Sym"}]},
}
e._ingest_sale_actions([_action], _now)
po = [dict(r) for r in e._con.execute("SELECT * FROM paper_offers")]
assert len(po) == 1 and po[0]["status"] == "accepted" and abs(po[0]["pnl"] - 0.5) < 0.02, po
st = e.stats()["paper_offers"]
assert st["accepted"] == 1 and st["pending"] == 0 and abs(st["pnl"] - 0.5) < 0.02, st
print("paper offer accepted ok: pnl", round(po[0]["pnl"], 2), "stats", st)
e._con.close()

# 3. unique cheap outlier below the next lot: 9.0 -> 12.0-0.01 = 11.99, +2.75 GROSS
db = fresh("outlier")
e = engine_for(db, [item("L1", "M1", "B1", 9.0, 1), item("L2", "M1", "B1", 12.0, 2),
                    item("L3", "M2", "B2", 13.0, 3)])
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["nft_id"] == "L1" and sigs[0]["exit_ask"] == 11.99, sigs
assert abs(sigs[0]["expected_net"] - (11.99 * 0.98 - 9.0)) < 0.01
print("underpriced outlier ok: 9.0 -> 11.99, exp", round(sigs[0]["expected_net"], 2))
e._con.close()

for n in ("clean", "blocked", "outlier", "offers"):
    try:
        os.remove(f"data/_floor_gap_{n}.db")
    except OSError:
        pass
print("FLOOR GAP TESTS OK")
