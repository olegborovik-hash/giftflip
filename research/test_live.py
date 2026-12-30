"""Unit checks for giftflip.live with fake partner/public clients (no network)."""
from decimal import Decimal

from giftflip.live import run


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
res = run(cands, live=False, public=pub, journal_path="data/_test_live_journal.jsonl",
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
print("dry-run results:", [(r["nft_id"], r["result"]) for r in res])
assert [(r["nft_id"], r["result"]) for r in res] == [("n1", "planned"), ("n2", "skipped")]

# 2) live without confirm must raise
try:
    run(cands, live=True, confirm=False, token="x", public=pub)
    raise AssertionError("expected RuntimeError")
except RuntimeError as exc:
    print("live w/o confirm -> RuntimeError:", exc)

# 3) live with confirm: buy + list, price caps respected
partner = FakePartner()
res = run(cands, live=True, confirm=True, partner=partner, public=pub,
          journal_path="data/_test_live_journal.jsonl",
          target=Decimal("0.30"), max_gap_ratio=Decimal("1.5"), max_budget=Decimal("100"), max_positions=5)
print("live results:", [(r["nft_id"], r["result"]) for r in res])
print("partner calls:", partner.calls)
assert [(r["nft_id"], r["result"]) for r in res] == [("n1", "bought_listed"), ("n2", "skipped")]
assert partner.calls == [("buy", [{"id": "n1", "price": "9.20"}]), ("list", "n1", "11.80")]
print("ALL LIVE TESTS OK")
