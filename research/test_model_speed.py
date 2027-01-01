"""Offline test: model sale-speed filter (skip models whose lots linger).

Scenarios (fake client, one collection, two models with a pair gap each):
  1. slow model (lots live ~30h each -> est ~37h): filtered out, its signal is not created
  2. fast model (lots live 0.5h each -> est ~0.6h): signal created
  3. no model history: fall back to collection hazard (fast collection -> passes)
  4. max_model_hold_hours=0: filter disabled -> both signals created
"""
import os
import time

from giftflip.engine import Config, Engine

C1 = "c1"
ISO = "2026-12-31T00:00:00Z"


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


book = [
    item("F1", "Mfast", "B1", 10.0, 1), item("F2", "Mfast", "B1", 12.0, 2),
    item("S1", "Mslow", "B1", 10.5, 3), item("S2", "Mslow", "B1", 12.5, 4),
]


def make_engine(db, max_hold=12.0, seed=False):
    cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
                 capitals=(50.0,), metrics_every=1000, pairs_sample=2, pairs_pool=2, pair_ttl=1e9,
                 max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02,
                 fast_fill=False, fast_fill_compete=0.0, max_model_hold_hours=max_hold)
    e = Engine(db, cfg, client=FakeClient(book))
    if seed:
        now = time.time()

        def add(nid, model, first_seen, gone):
            e._con.execute(
                "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,symbol,number,price,"
                "first_seen_ts,last_seen_ts,listed_at_ts,floor_at_first,gone_ts,last_status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (nid, C1, "TestCol", model, "B", "Sym", 0, 10.0, first_seen, first_seen, first_seen,
                 10.0, gone, "unlisted"),
            )

        # slow: 3 lots * 30h lifetime -> est = 30 / (0.5*1.6) = 37.5h > 12h
        for i in range(3):
            add(f"slow{i}", "Mslow", now - 100 * 3600 - i, now - 70 * 3600 - i)
        # fast: 6 lots * 0.5h lifetime -> est = 0.5 / 0.8 = 0.625h <= 12h
        for i in range(6):
            add(f"fast{i}", "Mfast", now - 10 * 3600 - i * 60, now - 10 * 3600 - i * 60 + 1800)
        e._con.commit()
    return e


def fresh(name):
    db = f"data/_model_speed_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


# 1+2. slow model filtered, fast model passes
db = fresh("filtered")
e = make_engine(db, seed=True)
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["nft_id"] == "F1" and sigs[0]["model"] == "Mfast", sigs
assert sigs[0]["target_nft_id"] == "F2"
speed = e._model_speed(time.time())
assert 30 < speed[(C1, "Mslow")] < 45 and speed[(C1, "Mfast")] < 2, speed
print("filter ok: slow model skipped, fast model signalled; speeds", {k[1]: round(v, 2) for k, v in speed.items()})
e._con.close()

# 3. no model history -> collection hazard fallback (fast collection) -> both pass
db = fresh("fallback")
e = make_engine(db, seed=False)
e.poll_once()
sigs = sorted(dict(r)["nft_id"] for r in e._con.execute("SELECT * FROM signals"))
assert sigs == ["F1", "S1"], sigs
print("fallback ok: no model history -> collection hazard allows both:", sigs)
e._con.close()

# 4. filter disabled -> both pass even with slow history
db = fresh("off")
e = make_engine(db, max_hold=0.0, seed=True)
e.poll_once()
sigs = sorted(dict(r)["nft_id"] for r in e._con.execute("SELECT * FROM signals"))
assert sigs == ["F1", "S1"], sigs
print("off ok: max_model_hold_hours=0 disables the filter:", sigs)
e._con.close()

for n in ("filtered", "fallback", "off"):
    try:
        os.remove(f"data/_model_speed_{n}.db")
    except OSError:
        pass
print("MODEL SPEED TESTS OK")
