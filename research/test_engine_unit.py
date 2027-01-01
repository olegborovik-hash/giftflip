"""Offline deterministic unit test for giftflip.engine (fake client, no network).

Scenario:
  poll 1: pair M1/B1 has F1=10.0 -> F2=12.0  => pair_gap signal for L1 (pending)
  poll 2: L1 still listed => filled at 10.0; new lots L5=8.5 (pair M1/B1) and L4=9.9 (pair M2/B2)
          appear => two below_prev_floor signals, one per lot (dedupe within poll)
  poll 3: L4 price drops to 9.7 => filled at 9.7 (better price); L5 gone => missed(gone)
  poll 4: trade #1 forced to close => closed with pnl; duplicate pending signal for L4 => missed(dup)
  portfolio_state(50) => 2 trades taken, equity > 50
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


db = "data/_engine_unit_test.db"
try:
    os.remove(db)
except OSError:
    pass

book = [item("L1", "M1", "B1", 10.0, 1), item("L2", "M1", "B1", 12.0, 2), item("L3", "M2", "B2", 10.5, 3)]
fake = FakeClient(book)
cfg = Config(collections=1, interval=1.0, min_profit=0.30, min_sales_24h=100, min_turnover=0.05,
             capitals=(50.0,), metrics_every=1000, pairs_sample=1, pairs_pool=1, pair_ttl=1e9,
             max_gap_ratio=1.5, max_exit_to_vwap=1.5, fee=0.02, exit_reference="pair")
e = Engine(db, cfg, client=fake)

# poll 1
e.poll_once()
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals")]
assert len(sigs) == 1 and sigs[0]["nft_id"] == "L1" and sigs[0]["source"] == "pair_gap"
assert sigs[0]["status"] == "pending" and abs(sigs[0]["expected_net"] - 1.7502) < 0.005
assert sigs[0]["target_nft_id"] == "L2", sigs[0]["target_nft_id"]  # F2 target lot recorded
print("poll1 ok:", sigs[0]["nft_id"], sigs[0]["source"], "exp", round(sigs[0]["expected_net"], 2))
time.sleep(1.1)  # resolver takes pending signals older than 1 second

# poll 2
fake.book = book + [item("L5", "M1", "B1", 8.5, 5), item("L4", "M2", "B2", 9.9, 4)]
e.poll_once()
tr = [dict(r) for r in e._con.execute("SELECT * FROM trades")]
assert len(tr) == 1 and tr[0]["nft_id"] == "L1" and abs(tr[0]["entry"] - 10.0) < 1e-9
assert abs(tr[0]["exit_ask"] - 11.99) < 1e-9
assert tr[0]["target_nft_id"] == "L2", tr[0]["target_nft_id"]
assert e._con.execute("SELECT COUNT(*) FROM target_lots").fetchone()[0] == 1  # F2 lot tracked
sigs = [dict(r) for r in e._con.execute("SELECT * FROM signals ORDER BY id")]
by = {}
for s in sigs:
    by.setdefault(s["nft_id"], []).append(s)
assert len(by["L5"]) == 1 and by["L5"][0]["status"] == "pending", [s["source"] for s in by["L5"]]
assert len(by["L4"]) == 1 and by["L4"][0]["status"] == "pending"
print("poll2 ok: L1 filled at 10.0; signals L4/L5 (dedupe ok)")
time.sleep(1.1)

# poll 3
fake.book = book + [item("L4", "M2", "B2", 9.7, 4)]
e.poll_once()
tr = [dict(r) for r in e._con.execute("SELECT * FROM trades ORDER BY id")]
assert len(tr) == 2 and tr[1]["nft_id"] == "L4" and abs(tr[1]["entry"] - 9.7) < 1e-9, tr
s5 = dict(e._con.execute("SELECT * FROM signals WHERE nft_id='L5'").fetchone())
assert s5["status"] == "missed" and s5["reason"] == "gone"
print("poll3 ok: L4 filled at 9.70 after price drop; L5 missed(gone)")
time.sleep(1.1)

# poll 4: force close trade 1, duplicate pending L4 -> missed dup
e._con.execute("UPDATE trades SET scheduled_exit_ts=? WHERE id=1", (time.time() - 5,))
e._con.commit()
e.poll_once()
t1 = dict(e._con.execute("SELECT * FROM trades WHERE id=1").fetchone())
assert t1["status"] == "closed" and abs(t1["exit_price"] - 11.99) < 1e-9
assert abs(t1["pnl"] - (11.99 * 0.98 - 10.0)) < 0.003
dups = [dict(r) for r in e._con.execute("SELECT * FROM signals WHERE nft_id='L4'")]
assert any(s["status"] == "missed" and s["reason"] == "dup" for s in dups), dups
ps = e.portfolio_state(50.0)
assert ps["trades_taken"] == 2 and abs(ps["equity"] - 52.33) < 0.02, ps
print("poll4 ok: trade1 closed pnl %.4f; dup guard ok; portfolio equity %.2f"
      % (t1["pnl"], ps["equity"]))
e._con.close()
os.remove(db)
print("ENGINE UNIT TESTS OK")
