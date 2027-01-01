"""Offline test: confirmed-sales probabilities (30m/1h/3h/6h/12h), liquidity gate,
competition estimate and confirmed-sale ingestion (NOT disappearance based)."""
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
    def __init__(self, book, sales24=500, listed=100):
        self.book = book
        self.sales24 = sales24
        self.listed = listed

    def collections(self, limit=100):
        return [{"id": C1, "name": "TestCol", "floor_price": "10.0", "listed_count": self.listed,
                 "sales_24h_count": self.sales24, "day_volume": 5000}]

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
    item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2),
    item("L3", "M2", "B2", 10.0, 3), item("L4", "M2", "B2", 12.0, 4),
]


def fresh(name):
    db = f"data/_model_speed_{name}.db"
    try:
        os.remove(db)
    except OSError:
        pass
    return db


def make_engine(db, client):
    cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
                 capitals=(50.0,), metrics_every=1000, pairs_sample=2, pairs_pool=2, pair_ttl=1e9,
                 max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02,
                 fast_fill=False, fast_fill_compete=0.0, max_model_hold_hours=0.0,
                 min_sale_prob_12h=0.25, floor_sale_boost=4.0, sale_model_min_sales=3,
                 sales_sync=False, dynamic_competition=False, exit_reference="pair")
    return Engine(db, cfg, client=client)


# 1. slow collection (confirmed sales 100 / 5000 listed) -> P12 < 25% -> signals filtered out
db = fresh("slow")
e = make_engine(db, FakeClient(book, sales24=150, listed=1500))
sp_slow = None
e.poll_once()
sp_slow = e.sale_probabilities(C1, None, time.time())
assert sp_slow["prob_12h"] < 0.25 and sp_slow["source"] == "collection_sales", sp_slow
assert e._con.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 0
print("slow collection ok: P12 = %.1f%% -> no signals" % (sp_slow["prob_12h"] * 100))
e._con.close()

# 2. fast collection (500 sales / 100 listed) -> signals pass; probabilities ordered
db = fresh("fast")
e = make_engine(db, FakeClient(book, sales24=500, listed=100))
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 2, sigs
sp = e.sale_probabilities(C1, "M1", time.time())
for k in ("prob_30m", "prob_1h", "prob_3h", "prob_6h", "prob_12h"):
    assert k in sp
assert sp["prob_30m"] < sp["prob_1h"] < sp["prob_3h"] < sp["prob_6h"] < sp["prob_12h"], sp
print("fast collection ok: 2 signals; P12 = %.0f%%" % (sp["prob_12h"] * 100))

# 3. model-level confirmed sales override the collection hazard when >= 3 sales/day
now = time.time()
for i in range(3):
    e._con.execute(
        "INSERT INTO sales(ts,created_at,nft_id,collection_id,collection,model,backdrop,symbol,number,price) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (now - 1000 - i, f"t{i}", f"s{i}", C1, "TestCol", "M1", "B1", "Sym", i, 11.0),
    )
e._con.commit()
sp_m1 = e.sale_probabilities(C1, "M1", now)
sp_m2 = e.sale_probabilities(C1, "M2", now)
assert sp_m1["source"] == "model_sales" and sp_m1["prob_12h"] < 0.25, sp_m1
assert sp_m2["source"] == "collection_sales" and sp_m2["prob_12h"] > 0.9, sp_m2
print("model sales override ok: M1 P12 %.1f%% (model) vs M2 %.0f%% (collection)" % (
    sp_m1["prob_12h"] * 100, sp_m2["prob_12h"] * 100))
e._con.close()

# 4. confirmed purchase ingestion -> sales row + competitor_bought + confirmed_sale_stats
db = fresh("comp")
e = make_engine(db, FakeClient(book, sales24=500, listed=100))
e.poll_once()
sig = dict(e._con.execute("SELECT * FROM signals ORDER BY id LIMIT 1").fetchone())
now = time.time()
purchase = {
    "type": "purchase", "amount": "10.5", "created_at": "2027-01-01T10:00:00Z",
    "nft": {"id": sig["nft_id"], "collection_id": C1, "name": "TestCol", "price": "10.5",
            "external_collection_number": 1,
            "attributes": [{"type": "model", "value": "M1"}, {"type": "backdrop", "value": "B1"},
                           {"type": "symbol", "value": "Sym"}]},
}
# use a purchase time right after the signal so it counts as confirmed sale of the signal
purchase["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(sig["ts"] + 60))
added = e._ingest_sale_actions([purchase, {"type": "listing", "amount": "9"}], now)
assert added == 1
row = e._con.execute("SELECT * FROM sales WHERE nft_id=?", (sig["nft_id"],)).fetchone()
assert row and row["price"] == 10.5 and row["model"] == "M1", dict(row) if row else None
cb = e._con.execute("SELECT competitor_bought FROM signals WHERE id=?", (sig["id"],)).fetchone()[0]
assert cb == 1, cb
# competition estimate: needs >= 30 matured signals since sales_since
e.cfg.dynamic_competition = True
e._set_meta("sales_since", repr(now - 7200))
e._con.execute("UPDATE signals SET ts=? WHERE id=?", (now - 3600, sig["id"]))
e._con.execute("UPDATE sales SET ts=?", (now - 3540.0,))
cols = ("ts,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,expected_net,discount_pct,"
        "pair_depth,turnover,sales_24h,source,status,competitor_bought")
for i in range(39):
    e._con.execute(
        f"INSERT INTO signals({cols}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (now - 3600, C1, "TestCol", "M9", "B9", f"x{i}", 10.0, 12.0, 1.5, 15.0, 2, 0.5, 500, "pair_gap",
         "filled", 1 if i < 7 else 0),
    )
e._con.commit()
ce = e.competition_estimate(now)
assert ce["source"] == "observed" and ce["eligible"] == 40 and ce["sold"] == 8 and abs(ce["rate"] - 0.2) < 1e-9, ce
st = e.confirmed_sale_stats(now)
assert st["available"] and st["1h"]["eligible"] >= 1 and st["1h"]["sold"] >= 1, st
print("purchase ingestion ok: sales row, competitor_bought, competition", ce, "sale_stats 1h", st["1h"])
e._con.close()

for n in ("slow", "fast", "comp"):
    try:
        os.remove(f"data/_model_speed_{n}.db")
    except OSError:
        pass
print("CONFIRMED SALES TESTS OK")
