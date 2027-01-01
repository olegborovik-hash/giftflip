"""Offline test: fast_fill — a fresh signal is re-checked and filled in the SAME poll.

Scenarios (FakeClient with nft()):
  1. still listed at entry -> filled immediately (1 trade, status filled, no wait for next poll)
  2. price went up -> missed(price_up), no trade
  3. lot gone -> missed(gone), no trade
  4. fast_fill=False -> signal stays pending until the next poll
"""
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
        self.nft_state = {}  # nft_id -> None (gone) | dict with price/status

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

    def nft(self, nft_id):
        st = self.nft_state.get(nft_id)
        if st is None:
            return {"id": nft_id, "status": "listed", "price": "10.0", "collection_id": C1}
        if st == "gone":
            return {"id": nft_id, "status": "unlisted", "price": "0", "collection_id": C1}
        return {"id": nft_id, "status": "listed", "price": str(st), "collection_id": C1}


def make_engine(db, book, fast_fill=True, compete=0.0):
    cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
                 capitals=(50.0,), metrics_every=1000, pairs_sample=1, pairs_pool=1, pair_ttl=1e9,
                 max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02,
                 fast_fill=fast_fill, fast_fill_max=3, fast_fill_compete=compete)
    fake = FakeClient(book)
    e = Engine(db, cfg, client=fake)
    return e, fake


def fresh_db(name):
    db = f"data/_fast_fill_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


book = [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2)]

# 1. still listed at entry -> filled in the same poll
db = fresh_db("fill")
e, fake = make_engine(db, book)
e.poll_once()
tr = [dict(r) for r in e._con.execute("SELECT * FROM trades")]
sig = dict(e._con.execute("SELECT * FROM signals").fetchone())
assert len(tr) == 1 and tr[0]["nft_id"] == "L1" and abs(tr[0]["entry"] - 10.0) < 1e-9
assert sig["status"] == "filled", sig["status"]
print("fast fill ok: signal filled in the same poll, trade entry 10.0")
e._con.close()

# 2. price went up -> missed(price_up), no trade
db = fresh_db("price_up")
e, fake = make_engine(db, book)
fake.nft_state["L1"] = 10.2
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
s = dict(e._con.execute("SELECT * FROM signals").fetchone())
assert s["status"] == "missed" and "price_up" in (s["reason"] or ""), s
print("price_up ok:", s["reason"])
e._con.close()

# 3. lot gone -> missed(gone)
db = fresh_db("gone")
e, fake = make_engine(db, book)
fake.nft_state["L1"] = "gone"
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
s = dict(e._con.execute("SELECT * FROM signals").fetchone())
assert s["status"] == "missed" and s["reason"] == "gone", s
print("gone ok:", s["reason"])
e._con.close()

# 4. fast_fill disabled -> stays pending after the first poll
db = fresh_db("off")
e, fake = make_engine(db, book, fast_fill=False)
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
s = dict(e._con.execute("SELECT * FROM signals").fetchone())
assert s["status"] == "pending"
print("fast_fill off ok: signal pending")
e._con.close()

# 5. competition: with fast_fill_compete=1.0 the lot is always snatched -> missed(competition)
db = fresh_db("compete")
e, fake = make_engine(db, book, fast_fill=True, compete=1.0)
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
s = dict(e._con.execute("SELECT * FROM signals").fetchone())
assert s["status"] == "missed" and s["reason"] == "competition", s
print("competition ok: missed(competition), no trade")
e._con.close()

# 6. the same lot can be bought only once: after a fill, a lower price must NOT open a second trade
db = fresh_db("dup")
e, fake = make_engine(db, book)
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1
fake.book = [item("L1", "M1", "B1", 9.6, 1), item("L2", "M1", "B1", 12.0, 2)]
fake.nft_state["L1"] = 9.6
e.poll_once()
assert e._con.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1, "same lot traded twice!"
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals ORDER BY id")]
assert len(sigs) == 1, sigs  # already traded lot must not be signalled again
assert e._signal_exists("L1", 9.6) is True
print("dup guard ok: already traded lot is not signalled/traded again")
e._con.close()

for n in ("fill", "price_up", "gone", "off", "compete", "dup"):
    try:
        os.remove(f"data/_fast_fill_{n}.db")
    except OSError:
        pass
print("FAST FILL TESTS OK")
