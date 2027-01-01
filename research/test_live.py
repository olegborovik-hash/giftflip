"""Unit checks for giftflip.live with fake partner/public clients (no network)."""
import json
import os
import time
from decimal import Decimal

from giftflip.live import manage_positions, run, run_offers

JOURNAL = "data/_test_live_journal.jsonl"
JOURNAL2 = "data/_test_live_journal2.jsonl"
for _j in (JOURNAL, JOURNAL2):
    try:
        os.remove(_j)
    except OSError:
        pass


class FakePublic:
    def __init__(self, items):
        self.items = items

    def nft(self, nft_id):
        return self.items[nft_id]


class FakePartner:
    def __init__(self):
        self.calls = []

    def buy_nfts(self, nft_details):
        self.calls.append(("buy", nft_details))
        return {"purchase_results": [{"id": d["id"], "status": "success"} for d in nft_details],
                "total_purchased": len(nft_details), "total_failed": 0, "total_spent": "0"}

    def list_nft(self, nft_id, price):
        self.calls.append(("list", nft_id, price))


pub = FakePublic({
    "n1": {"status": "listed", "price": "9.20"},
    "n2": {"status": "listed", "price": "9.40"},  # price above our max
    "n3": {"status": "listed", "price": "9.20"},
})
cands = [
    {"nft_id": "n1", "entry": 9.2, "exit_ask": 11.8, "collection": "C", "model": "M", "backdrop": "B"},
    {"nft_id": "n2", "entry": 9.2, "exit_ask": 11.8, "collection": "C", "model": "M", "backdrop": "B"},
    {"nft_id": "n3", "entry": 9.2, "exit_ask": 9.3, "collection": "C", "model": "M", "backdrop": "B"},
]

# 1) dry-run: only the valid n1 is planned; no partner calls
res = run(cands, live=False, public=pub, journal_path=JOURNAL,
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
got = sorted((r["nft_id"], r["result"]) for r in res)
print("dry-run results:", got)
assert got == sorted([("n1", "planned"), ("n2", "skipped")])

# 2) live without confirm must raise
try:
    run(cands, live=True, confirm=False, token="x", public=pub)
    raise AssertionError("expected RuntimeError")
except RuntimeError as exc:
    print("live w/o confirm -> RuntimeError:", exc)

# 3) live with confirm (precheck on): buy + list, price caps respected
partner = FakePartner()
res = run(cands, live=True, confirm=True, partner=partner, public=pub, journal_path=JOURNAL,
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
got = sorted((r["nft_id"], r["result"]) for r in res)
print("live results:", got)
print("partner calls:", partner.calls)
assert got == sorted([("n1", "bought_listed"), ("n2", "skipped")])
assert partner.calls == [("buy", [{"id": "n1", "price": "9.20"}]), ("list", "n1", "11.80")]


# 4) fast mode (precheck off) + batched buy: n1 and n2 in ONE buy call, n2 failed
class FakePartner2:
    def __init__(self):
        self.calls = []

    def buy_nfts(self, nft_details):
        self.calls.append(("buy", nft_details))
        return {"purchase_results": [{"id": "n1", "status": "success"}, {"id": "n2", "status": "failed"}],
                "total_purchased": 1, "total_failed": 1, "total_spent": "9.2"}

    def list_nft(self, nft_id, price):
        self.calls.append(("list", nft_id, price))


p2 = FakePartner2()
res = run(cands, live=True, confirm=True, partner=p2, public=pub, precheck=False, journal_path=JOURNAL2,
          target=Decimal("1.0"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
assert p2.calls[0] == ("buy", [{"id": "n1", "price": "9.20"}, {"id": "n2", "price": "9.20"}]), p2.calls
assert p2.calls[1] == ("list", "n1", "11.80")
assert [r["result"] for r in res] == ["bought_listed", "buy_failed"], res
print("fast batch buy ok: one buy call for 2 lots, n2 failed")

# 4b) risk caps from the journal: JOURNAL2 already has active n1 in collection C
res = run(cands, live=False, public=pub, journal_path=JOURNAL2,
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=1)
assert res == [], f"max_positions=1 with 1 active should block new entries: {res}"
res = run(cands, live=False, public=pub, journal_path=JOURNAL2, max_per_collection=1,
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
assert res == [], f"max_per_collection=1 with 1 active in C should block C: {res}"
res = run(cands, live=False, public=pub, journal_path=JOURNAL2, max_per_collection=3,
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
assert sorted((r["nft_id"], r["result"]) for r in res) == sorted([("n1", "planned"), ("n2", "skipped")]), res
res = run(cands, live=False, public=pub, journal_path=JOURNAL2, daily_budget=Decimal("5"),
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
assert res == [], f"daily_budget=5 already spent 9.2 in 24h -> no entry: {res}"
print("live risk caps ok: positions, per-collection, daily budget")

# 5) offers: dry-run plans, live calls create_offer
offers = [
    {"nft_id": "a", "offer_price": Decimal("8.5"), "collection": "C"},
    {"nft_id": "b", "offer_price": Decimal("10.0"), "collection": "C", "expiration_days": 2},
]
r = run_offers(offers, live=False, journal_path=JOURNAL)
assert [x["result"] for x in r] == ["offer_planned", "offer_planned"]


class FakeOfferPartner:
    def __init__(self):
        self.calls = []

    def create_offer(self, nft_id, offer_price, expiration_days=1):
        self.calls.append((nft_id, offer_price, expiration_days))


fp = FakeOfferPartner()
r = run_offers(offers, live=True, confirm=True, partner=fp, journal_path=JOURNAL)
assert sorted(fp.calls) == sorted([("a", "8.50", 1), ("b", "10.00", 2)]), fp.calls
assert [x["result"] for x in r] == ["offer_placed", "offer_placed"]
try:
    run_offers(offers, live=True, confirm=False, token="x")
    raise AssertionError("expected RuntimeError")
except RuntimeError:
    pass
print("offers ok:", fp.calls)
# offers respect the budget: 30.01 fits in 50, next ones are skipped_budget
big_offers = [{"nft_id": "x1", "collection": "C", "offer_price": Decimal("30")},
              {"nft_id": "x2", "collection": "C", "offer_price": Decimal("30")},
              {"nft_id": "x3", "collection": "C", "offer_price": Decimal("30")}]
r = run_offers(big_offers, live=False, journal_path=JOURNAL, max_budget=Decimal("50"))
assert [x["result"] for x in r] == ["offer_planned", "skipped_budget", "skipped_budget"], r
print("offers budget ok: 30.01 fits 50 GRAM, rest skipped")

# 6) manage_positions: dry-run -> step 1 (-5%); live -> list_nft; next call -> step 2 (-10%); sold detection
mj = "data/_test_manage_journal.jsonl"
try:
    os.remove(mj)
except OSError:
    pass
old_ts = time.time() - 100 * 60
with open(mj, "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"ts": old_ts, "nft_id": "m1", "result": "bought_listed",
                         "exit_ask": "12.00", "list_price": "12.00"}) + "\n")


class FakeManagePublic:
    status = "listed"

    def nft(self, nid):
        return {"status": self.status, "price": "12.00"}


class FakeManagePartner:
    def __init__(self):
        self.calls = []

    def list_nft(self, nid, price):
        self.calls.append((nid, price))


mprec = manage_positions(FakeManagePublic(), now=time.time(), journal_path=mj)
assert mprec and mprec[0]["result"] == "would_step_down" and mprec[0]["new_price"] == "11.40", mprec
mp = FakeManagePartner()
mprec = manage_positions(FakeManagePublic(), mp, live=True, confirm=True, journal_path=mj, now=time.time())
assert mp.calls == [("m1", "11.40")] and mprec[0]["result"] == "step_down_done", (mp.calls, mprec)
mprec = manage_positions(FakeManagePublic(), mp, live=True, confirm=True, journal_path=mj, now=time.time())
assert mp.calls[-1] == ("m1", "10.80") and mprec[0].get("step") == 2, (mp.calls, mprec)
pub_sold = FakeManagePublic()
pub_sold.status = "unlisted"
mprec = manage_positions(pub_sold, now=time.time(), journal_path=mj)
assert mprec[0]["event"] == "sold_or_gone", mprec
print("manage step-down ok:", mp.calls)

# 7) risk rules: reserve %, daily loss stop, best broad collection bid, stop-loss listing
from giftflip.live import best_broad_bid

jres = "data/_test_live_reserve.jsonl"
jloss = "data/_test_live_loss.jsonl"
for f in (jres, jloss):
    try:
        os.remove(f)
    except OSError:
        pass
# reserve 90% of 100 GRAM -> spendable 10 -> n1 (9.2) fits; reserve 95% -> 5 -> nothing
r = run(cands[:1], live=False, public=pub, journal_path=jres, max_budget=Decimal("100"), reserve_pct=90.0)
assert [x["result"] for x in r] == ["planned"], r
r = run(cands[:1], live=False, public=pub, journal_path=jres, max_budget=Decimal("100"), reserve_pct=95.0)
assert r == [], r
# daily loss stop: realized -10 today on 100 budget -> -10% <= -5% -> no new buys
with open(jloss, "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"ts": time.time(), "kind": "sell", "pnl": "-10", "nft_id": "old"}) + "\n")
r = run(cands[:1], live=False, public=pub, journal_path=jloss, max_budget=Decimal("100"), daily_loss_stop_pct=5.0)
assert r == [], r
with open(jloss, encoding="utf-8") as fh:
    assert "daily_loss_stop" in fh.read()
print("risk rules ok: reserve 90/95% and daily loss stop -5%")


class FakeBidPartner:
    def collection_offers(self, collection_id, scope="broad", limit=20, offset=0):
        return {"offers": [
            {"id": "o1", "amount": "34.12", "available_nfts": 1, "status": "pending"},
            {"id": "o2", "amount": "40.00", "available_nfts": 0, "status": "pending"},
            {"id": "o3", "amount": "36.50", "available_nfts": 2, "status": "pending"},
        ]}


bb = best_broad_bid(FakeBidPartner(), "C")
assert bb["offer_id"] == "o3" and bb["amount"] == Decimal("36.50") and bb["net"] == Decimal("36.50") * Decimal("0.98"), bb
print("best broad bid ok:", bb)


class FakeSLPublic:
    def nft(self, nid):
        return {"status": "listed", "price": "11.00", "collection_id": "c1",
                "attributes": [{"type": "model", "value": "M"}, {"type": "backdrop", "value": "B"}]}

    def pair_listings(self, collection_id, model, backdrop, limit=10, offset=0):
        return {"results": [{"id": "other", "price": "10.00", "status": "listed"}]}


jsl = "data/_test_live_sl.jsonl"
try:
    os.remove(jsl)
except OSError:
    pass
with open(jsl, "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"ts": time.time(), "nft_id": "m1", "result": "bought_listed", "entry": "12.00",
                         "exit_ask": "12.00", "list_price": "12.00"}) + "\n")
sl = manage_positions(FakeSLPublic(), journal_path=jsl, now=time.time(), stop_loss_pct=10.0)
assert sl and sl[0]["event"] == "stop_loss" and sl[0]["result"] == "would_stop_loss" and sl[0]["new_price"] == "9.99", sl
print("stop-loss ok: floor 10.00 < entry 12.00*0.9 -> would_stop_loss at 9.99")

for f in (JOURNAL, JOURNAL2, mj, jres, jloss, jsl):
    try:
        os.remove(f)
    except OSError:
        pass
print("ALL LIVE TESTS OK")
