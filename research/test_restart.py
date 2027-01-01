"""Offline test: engine restart on the same DB keeps state, no duplicate signals/trades,
restores last_poll_ts as float, refreshes the GRAM/USD course and exposes opportunities."""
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
        return {"history": [{"avg_price": "10.0", "total_volume": "100"}]}

    def market_config(self):
        return {"usd_course": "0.5", "rub_course": "50.0"}


db = "data/_engine_restart_test.db"
try:
    os.remove(db)
except OSError:
    pass

book = [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2)]
cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
             capitals=(50.0,), metrics_every=1000, pairs_sample=1, pairs_pool=1, pair_ttl=1e9,
             max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02)

# run 1: signal only (pending), courses fetched
e1 = Engine(db, cfg, client=FakeClient(book))
e1.poll_once()
assert abs(e1.rates()["gram_usd"] - 0.5) < 1e-12 and abs(e1.rates()["gram_rub"] - 50.0) < 1e-12
sig = dict(e1._con.execute("SELECT * FROM signals").fetchone())
assert sig["nft_id"] == "L1" and sig["status"] == "pending"
e1._con.close()
time.sleep(1.1)

# run 2: restart on the same DB -> pending signal fills, no duplicate signal
e2 = Engine(db, cfg, client=FakeClient(book))
assert isinstance(e2.last_poll_ts, float), type(e2.last_poll_ts)
e2.poll_once()
tr = [dict(r) for r in e2._con.execute("SELECT * FROM trades")]
assert len(tr) == 1 and tr[0]["nft_id"] == "L1" and abs(tr[0]["entry"] - 10.0) < 1e-9
sigs = [dict(r) for r in e2._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["status"] == "filled", sigs
e2._con.close()
time.sleep(1.1)

# run 3: restart again -> still one signal, one trade; opportunities show the live lot
e3 = Engine(db, cfg, client=FakeClient(book))
e3.poll_once()
assert e3._con.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
assert e3._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1
opps = e3.opportunities()
assert len(opps) == 1 and opps[0]["nft_id"] == "L1", opps
assert abs(opps[0]["expected_now"] - (11.99 * 0.98 - 10.0)) < 0.01, opps[0]
assert abs(opps[0]["expected_usd"] - opps[0]["expected_now"] * 0.5) < 1e-9
print("restart ok: 1 signal/1 trade after 3 runs; opportunity %s exp %.2f G ($%.3f)"
      % (opps[0]["nft_id"], opps[0]["expected_now"], opps[0]["expected_usd"]))
e3._con.close()
os.remove(db)
print("RESTART TESTS OK")
