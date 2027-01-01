"""Offline test: collection universe (core + high-ticket) and all-pairs rotation."""
import os
import time

from giftflip.engine import Config, Engine

C1 = "c1"
ISO = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())  # fresh listing (target age filter)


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
    def __init__(self, book, cols):
        self.book = book
        self.cols = cols

    def collections(self, limit=100):
        return self.cols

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
        return {"history": [{"avg_price": "9.0", "total_volume": "1000"}]}


def fresh(name):
    db = f"data/_universe_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


# 1. selection: core top by sales + high-ticket top by day_volume, respecting floor cap & liquidity
cols = [
    {"id": "cheap", "name": "Cheap", "floor_price": "8", "sales_24h_count": 500, "listed_count": 1000,
     "day_volume": "4000"},
    {"id": "cheap2", "name": "Cheap2", "floor_price": "9", "sales_24h_count": 400, "listed_count": 1000,
     "day_volume": "3500"},
    {"id": "high1", "name": "Toy Bear", "floor_price": "50", "sales_24h_count": 200, "listed_count": 800,
     "day_volume": "12000"},
    {"id": "high2", "name": "Trapped Heart", "floor_price": "35", "sales_24h_count": 200, "listed_count": 400,
     "day_volume": "7000"},
    {"id": "too_pricey", "name": "Whale", "floor_price": "500", "sales_24h_count": 400, "listed_count": 400,
     "day_volume": "99000"},
    {"id": "illiquid", "name": "Dust", "floor_price": "15", "sales_24h_count": 20, "listed_count": 500,
     "day_volume": "9000"},
]
cfg = Config(collections=1, high_ticket_slots=1, high_ticket_min_floor=12.0, max_collection_floor=80.0,
             min_sales_24h=150, min_turnover=0.10, metrics_every=1000)
db = fresh("select")
e = Engine(db, cfg, client=FakeClient([], cols))
sel = e._select_collections(cols)
assert [c["id"] for c in sel] == ["cheap", "high1"], [c["id"] for c in sel]
cfg2 = Config(collections=1, high_ticket_slots=2, high_ticket_min_floor=12.0, max_collection_floor=80.0,
              min_sales_24h=150, min_turnover=0.10, metrics_every=1000)
e2 = Engine(db, cfg2, client=FakeClient([], cols))
sel2 = e2._select_collections(cols)
assert [c["id"] for c in sel2] == ["cheap", "high1", "high2"], [c["id"] for c in sel2]
print("selection ok: core top sales + high-ticket top day_volume (floor cap & liquidity enforced)")
e2._con.close()
e._con.close()

# 2. all-pairs rotation: target pair's F2 is beyond the top-50 snapshot; it is found only
#    when the rotation reaches that pair (not stuck on the first 8 alphabetical pairs)
book = [item(f"A{i}", "A", "B", round(5.0 + i * 0.01, 2), i) for i in range(49)]
book.append(item("ZT1", "Z", "Z", 7.0, 100))   # F1 in top-50 (50th cheapest)
book.append(item("ZT2", "Z", "Z", 9.0, 101))   # F2 outside top-50 (51st), ratio <= 1.5
col = {"id": C1, "name": "TestCol", "floor_price": "5.0", "listed_count": 100, "sales_24h_count": 500,
       "day_volume": "5000"}
cfg3 = Config(collections=1, high_ticket_slots=0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
              capitals=(50.0,), metrics_every=1000, pairs_sample=2, core_pairs_sample=1, pairs_pool=8,
              pair_ttl=1e9, max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02,
              fast_fill=False, max_model_hold_hours=0.0, exit_reference="pair")
db = fresh("rotate")
e3 = Engine(db, cfg3, client=FakeClient(book, [col]))
e3.poll_once()  # start = 0 -> pair (A,B) only; target (Z,Z) not enriched yet
sigs = [dict(r) for r in e3._con.execute("SELECT * FROM signals")]
assert not any(s["nft_id"] == "ZT1" for s in sigs), sigs
e3.poll_once()  # start = 1 -> pair (Z,Z) fetched, F1=7.0 F2=9.0 -> gap signal
sigs = [dict(r) for r in e3._con.execute("SELECT * FROM signals WHERE nft_id='ZT1'")]
assert len(sigs) == 1 and sigs[0]["model"] == "Z" and abs(sigs[0]["expected_net"] - 1.81) < 0.02, sigs
print("rotation ok: pair beyond alphabetical prefix found on poll 2; exp", round(sigs[0]["expected_net"], 2))
e3._con.close()

for n in ("select", "rotate"):
    try:
        os.remove(f"data/_universe_{n}.db")
    except OSError:
        pass
print("UNIVERSE TESTS OK")
