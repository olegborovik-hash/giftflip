"""Offline tests for giftflip.live_campaign (no network, no real POST)."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from giftflip.live_campaign import (  # noqa: E402
    CampaignConfig, FatalError, LiveCampaign, PartnerError, item_candidates, read_snapshot,
    trait_candidates, trait_candidates_competitive, trait_raw_candidates,
)


class FakePartner:
    def __init__(self, balance="67.67"):
        self.balance = Decimal(balance)
        self.frozen = Decimal("0")
        self.placed: list[dict] = []
        self.owned: dict[str, dict] = {}
        self.trait_offers: list[dict] = []
        self.actions: list[dict] = []
        self.calls: list[tuple] = []
        self.fail_read_only = False
        self.trait_disabled = False
        self._seq = 0

    def wallet(self):
        return {"balance": str(self.balance), "frozen_funds": str(self.frozen), "premarket_funds": "0"}

    def owned_nfts(self, limit=50, offset=0):
        return {"nfts": list(self.owned.values()), "total_count": len(self.owned)}

    def placed_offers(self, limit=100, offset=0):
        return list(self.placed)

    def my_collection_offers(self, collection_id):
        return {"offers": [o for o in self.trait_offers if o["collection_id"] == collection_id],
                "summary": {"free_balance": str(self.balance)}}

    def collection_offers_best(self, items):
        return [{"offer": None} for _ in items]

    def create_offer(self, nft_id, offer_price, expiration_days=None):
        self.calls.append(("create_offer", nft_id, offer_price, expiration_days))
        if self.fail_read_only:
            raise PartnerError("403 POST /offers/: write access is off (PARTNER_READ_ONLY)", 403, "PARTNER_READ_ONLY")
        price = Decimal(str(offer_price))
        self._seq += 1
        self.balance -= price + Decimal("0.01")
        self.frozen += price
        self.placed.append({"id": f"item-{self._seq}", "amount": str(price),
                            "nft": {"id": nft_id, "name": nft_id, "price": str(price)}})
        return None

    def cancel_offer(self, offer_id):
        self.calls.append(("cancel_offer", offer_id))
        for rec in list(self.placed):
            if rec["id"] == offer_id:
                self.placed.remove(rec)
                amt = Decimal(str(rec.get("amount") or 0))
                self.frozen -= amt
                self.balance += amt
                return None
        raise PartnerError("404 offer not found", 404)

    def create_collection_offer(self, collection_id, amount, max_nfts=1, attributes=None, expiration_days=1):
        self.calls.append(("create_collection_offer", collection_id, amount, max_nfts, attributes))
        if self.fail_read_only:
            raise PartnerError("403 POST /collection-offers/: write access is off (PARTNER_READ_ONLY)", 403, "PARTNER_READ_ONLY")
        if self.trait_disabled:
            raise PartnerError("403 trait offers are disabled", 403, None)
        price = Decimal(str(amount))
        self._seq += 1
        models = [a["value"] for a in (attributes or []) if a.get("type") == "model"]
        backdrops = [a["value"] for a in (attributes or []) if a.get("type") == "backdrop"]
        off = {
            "id": f"trait-{self._seq}", "collection_id": collection_id, "amount": str(price),
            "max_nfts": max_nfts, "current_nfts": 0, "status": "pending", "is_unsecured": True,
            "scope": {"models": models, "backdrops": backdrops, "symbols": []},
        }
        self.balance -= Decimal("0.01")
        self.trait_offers.append(off)
        return dict(off)

    def cancel_collection_offer(self, offer_id):
        self.calls.append(("cancel_collection_offer", offer_id))
        self.trait_offers = [o for o in self.trait_offers if o["id"] != offer_id]

    def list_nft(self, nft_id, price):
        self.calls.append(("list_nft", nft_id, price))
        if nft_id in self.owned:
            self.owned[nft_id] = {**self.owned[nft_id], "status": "listed", "price": price}

    def market_actions_after(self, after, limit=20):
        if self.actions:
            acts = self.actions
            self.actions = []
            return {"actions": acts, "next": "2027-01-02T00:00:00Z"}
        return {"actions": [], "next": after}


class FakePublic:
    def __init__(self, prices=None, statuses=None):
        self.prices = prices or {}
        self.statuses = statuses or {}

    def nft(self, nft_id):
        return {"id": nft_id, "status": self.statuses.get(nft_id, "listed"),
                "price": str(self.prices.get(nft_id, "8.30"))}


def make_snap(now: float) -> dict:
    lots = [
        # collection A: floor lot 8.30
        {"nft_id": "a1", "collection_id": "A", "collection": "Alpha", "model": "M1", "backdrop": "B1",
         "symbol": "S", "number": 11, "price": 8.30},
        {"nft_id": "a2", "collection_id": "A", "collection": "Alpha", "model": "M2", "backdrop": "B2",
         "symbol": "S", "number": 12, "price": 8.31},
        # collection B: trait floor 8.60 (two lots), collection floor 8.50
        {"nft_id": "b1", "collection_id": "B", "collection": "Beta", "model": "M3", "backdrop": "B3",
         "symbol": "S", "number": 21, "price": 8.60},
        {"nft_id": "b2", "collection_id": "B", "collection": "Beta", "model": "M3", "backdrop": "B3",
         "symbol": "S", "number": 22, "price": 8.70},
        {"nft_id": "b3", "collection_id": "B", "collection": "Beta", "model": "M4", "backdrop": "B4",
         "symbol": "S", "number": 23, "price": 8.50},
    ]
    cols = {
        "A": {"id": "A", "name": "Alpha", "floor": 8.30, "listed": 100, "sales_24h": 50},
        "B": {"id": "B", "name": "Beta", "floor": 8.50, "listed": 80, "sales_24h": 40},
    }
    return {"last_poll_ts": now, "collections": cols, "lots": lots}


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.now = [1_790_000_000.0]
        self.partner = FakePartner()
        self.public = FakePublic()
        self.notes: list[str] = []
        self.snap = make_snap(self.now[0])
        self.cfg = CampaignConfig(
            budget=Decimal("17"), until_ts=self.now[0] + 8 * 3600, not_before_ts=self.now[0] - 10,
            live=True, poll_interval=0.1, min_interval=0.0, notify_enabled=False,
            state_path=str(self.dir / "state.json"), journal_path=str(self.dir / "journal.jsonl"),
            step_steps=((10.0, 0.03), (3600.0, 0.06)),
        )
        self.camp = LiveCampaign(
            self.cfg, self.partner, public=self.public, snapshot_fn=lambda: self.snap,
            notify_fn=self.notes.append, clock=lambda: self.now[0], sleeper=lambda _s: None,
        )
        w = self.partner.wallet()
        self.camp._load_state(w)
        self.camp.state["started_logged"] = True

    def tearDown(self):
        self.tmp.cleanup()

    def test_candidates(self):
        snap = make_snap(self.now[0])
        items = item_candidates(snap)
        self.assertEqual(items[0]["nft_id"], "a1")
        self.assertEqual(str(items[0]["bid"]), "7.62")  # floor 8.30: 8.30*0.98 - 0.01 - 0.50
        self.assertEqual(str(items[0]["target"]), "8.29")
        traits = trait_candidates(snap)
        self.assertTrue(traits)
        t = traits[0]
        self.assertEqual(t["collection_id"], "B")
        self.assertEqual(str(t["bid"]), "7.13")  # 8.60*0.83 = 7.138 -> 7.13
        self.assertEqual(str(t["target"]), "8.59")
        # premium filter: a trait listing far above the collection floor is ignored
        bad = make_snap(self.now[0])
        bad["lots"].append({"nft_id": "b9", "collection_id": "B", "collection": "Beta", "model": "MX",
                            "backdrop": "BX", "symbol": "S", "number": 99, "price": 12.0})
        self.assertNotIn("trait:B:MX:BX", {c["key"] for c in trait_candidates(bad)})

    def test_competitive_trait_candidates(self):
        snap = make_snap(self.now[0])
        raw = trait_raw_candidates(snap, per_collection=6)
        key = "trait:B:M3:B3"
        cands = trait_candidates_competitive(raw, {key: Decimal("8.00")}, min_profit=0.20, snap=snap)
        b = next(c for c in cands if c["key"] == key)
        self.assertEqual(str(b["bid"]), "8.01")     # beats the best competing offer by 0.01
        self.assertEqual(str(b["target"]), "8.59")
        self.assertGreaterEqual(b["expected_net"], Decimal("0.20"))
        # too expensive competitor -> no profitable candidate
        cands2 = trait_candidates_competitive(raw, {key: Decimal("8.30")}, min_profit=0.20, snap=snap)
        self.assertFalse([c for c in cands2 if c["key"] == key])

    def test_place_accept_list_sell_finalize(self):
        self.camp._cycle()
        offers = self.camp.state["offers"]
        self.assertEqual({o["type"] for o in offers.values()}, {"item", "trait"})
        item_offer = next(o for o in offers.values() if o["type"] == "item")
        trait_offer = next(o for o in offers.values() if o["type"] == "trait")
        self.assertEqual(item_offer["nft_id"], "a1")
        self.assertEqual(item_offer["bid"], "7.62")
        self.assertEqual(trait_offer["bid"], "7.13")
        self.assertLessEqual(self.camp._committed_exposure(), Decimal("17"))
        self.assertEqual(len(self.partner.placed), 1)
        self.assertEqual(len(self.partner.trait_offers), 1)
        # verify next cycle marks offers verified
        self.now[0] += 25
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        self.assertTrue(all(o.get("verified") for o in offers.values()))
        # simulate trait acceptance
        off = self.partner.trait_offers[0]
        self.partner.trait_offers.remove(off)
        self.partner.balance -= Decimal("7.13")
        self.partner.owned["tn1"] = {
            "id": "tn1", "collection_id": "B", "name": "Beta", "external_collection_number": 777,
            "status": "unlisted", "price": None,
            "attributes": [{"type": "model", "value": "M3"}, {"type": "backdrop", "value": "B3"},
                           {"type": "symbol", "value": "S"}],
        }
        self.now[0] += 25
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        pos = self.camp.state["positions"]["tn1"]
        self.assertEqual(pos["status"], "listed")
        self.assertEqual(pos["listed_price"], "8.59")  # trait floor A 8.60 - 0.01
        self.assertEqual(self.partner.owned["tn1"]["status"], "listed")
        self.assertTrue(any("оффер принят" in n for n in self.notes))
        # simulate sale at listed price via confirmed purchase feed
        self.partner.owned.pop("tn1")
        self.partner.balance += Decimal("8.59")
        self.partner.actions.append({
            "type": "purchase", "amount": "8.59", "created_at": "2027-01-02T00:10:00Z",
            "nft": {"id": "tn1", "collection_id": "B", "name": "Beta", "external_collection_number": 777},
        })
        self.now[0] += 25
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        self.assertEqual(pos["status"], "sold")
        expected_pnl = Decimal("8.59") * Decimal("0.98") - Decimal("7.13") - Decimal("0.01")
        self.assertAlmostEqual(float(Decimal(pos["pnl"])), float(expected_pnl), places=3)
        self.assertTrue(any("продано" in n for n in self.notes))
        # finalize cancels remaining active item offer and writes report
        self.now[0] = self.cfg.until_ts + 1
        self.camp.finalize()
        self.assertEqual(self.partner.placed, [])
        self.assertEqual(self.partner.trait_offers, [])
        self.assertTrue(self.camp.state["finalized"])
        reps = list(self.dir.glob("live_report-*.json"))
        self.assertEqual(len(reps), 1)
        summary = json.loads(reps[0].read_text(encoding="utf-8"))
        self.assertEqual(summary["positions_sold"], 1)
        self.assertEqual(summary["offers_by_status"].get("cancelled"), 2)  # Alpha item + new Beta item after sale
        self.assertAlmostEqual(float(summary["realized_pnl"]), float(expected_pnl), places=2)

    def test_budget_cap_and_item_acceptance(self):
        self.camp._cycle()
        self.assertLessEqual(self.camp._committed_exposure(), Decimal("17"))
        item_offer = next(o for o in self.camp.state["offers"].values() if o["type"] == "item")
        nid = item_offer["nft_id"]
        # item offer accepted: frozen -> owned NFT
        rec = next(r for r in self.partner.placed if r["nft"]["id"] == nid)
        self.partner.placed.remove(rec)
        self.partner.frozen -= Decimal("7.62")
        self.partner.owned[nid] = {
            "id": nid, "collection_id": "A", "name": "Alpha", "external_collection_number": 11,
            "status": "unlisted", "price": None,
            "attributes": [{"type": "model", "value": "M1"}, {"type": "backdrop", "value": "B1"},
                           {"type": "symbol", "value": "S"}],
        }
        self.now[0] += 25
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        pos = self.camp.state["positions"][nid]
        self.assertEqual(pos["status"], "listed")
        self.assertEqual(pos["listed_price"], "8.29")
        self.assertEqual(item_offer["status"], "accepted")
        # exposure includes the open position (cost + fee) plus still active trait offer
        self.assertLessEqual(self.camp._committed_exposure(), Decimal("17"))

    def test_read_only_retry_and_trait_disabled(self):
        self.partner.fail_read_only = True
        self.camp._cycle()
        self.assertEqual(self.camp.state["offers"], {})
        self.assertGreater(self.camp.state["write_retry_after"], self.now[0])
        self.assertTrue(any("write" in n.lower() or "READ_ONLY" in n for n in self.notes))
        # unlock write, trait offers disabled -> falls back to item offer only
        self.partner.fail_read_only = False
        self.partner.trait_disabled = True
        self.now[0] += 61
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        offers = self.camp.state["offers"]
        self.assertEqual(len(offers), 1)
        self.assertEqual(next(iter(offers.values()))["type"], "item")
        self.assertTrue(self.camp.state["trait_disabled"])

    def test_kill_switch(self):
        self.camp.state["baseline_balance"] = "67.67"
        self.camp.state["baseline_total"] = "67.67"
        self.partner.balance = Decimal("45.00")  # below 67.67-17-1=49.67
        with self.assertRaises(FatalError):
            self.camp._cycle()

    def test_step_down(self):
        self.camp._cycle()
        trait_offer = next(o for o in self.camp.state["offers"].values() if o["type"] == "trait")
        off = self.partner.trait_offers[0]
        self.partner.trait_offers.remove(off)
        self.partner.owned["tn2"] = {
            "id": "tn2", "collection_id": "B", "name": "Beta", "external_collection_number": 778,
            "status": "unlisted", "price": None,
            "attributes": [{"type": "model", "value": "M3"}, {"type": "backdrop", "value": "B3"}],
        }
        self.now[0] += 25
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        pos = self.camp.state["positions"]["tn2"]
        self.assertEqual(pos["listed_price"], "8.59")
        self.now[0] += 11  # step_steps[0] = 10 seconds
        self.snap["last_poll_ts"] = self.now[0]
        self.camp._cycle()
        # 3% below 8.59 -> 8.33, above break-even for 7.13
        self.assertEqual(pos["listed_price"], "8.33")
        self.assertEqual(pos["step"], 1)

    def test_dry_run_does_not_post(self):
        self.cfg.live = False
        self.camp._cycle()
        self.assertEqual(self.partner.placed, [])
        self.assertEqual(self.partner.trait_offers, [])
        self.assertEqual(self.camp.state["offers"], {})
        text = (self.dir / "journal.jsonl").read_text(encoding="utf-8")
        self.assertIn("would_place", text)

    def test_read_snapshot(self):
        db = self.dir / "test.db"
        con = sqlite3.connect(db)
        con.executescript(
            "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
            "CREATE TABLE collections(id TEXT PRIMARY KEY, name TEXT, floor REAL, listed INTEGER, sales_24h INTEGER);"
            "CREATE TABLE lots(nft_id TEXT, collection_id TEXT, collection TEXT, model TEXT, backdrop TEXT,"
            " symbol TEXT, number INTEGER, price REAL, last_seen_ts REAL, gone_ts REAL);"
        )
        con.execute("INSERT INTO meta VALUES('last_poll_ts','1000')")
        con.execute("INSERT INTO collections VALUES('C','Col',8.0,10,5)")
        con.execute("INSERT INTO lots VALUES('n1','C','Col','M','B','S',1,8.0,1000,NULL)")
        con.execute("INSERT INTO lots VALUES('n2','C','Col','M','B','S',2,8.1,999,NULL)")
        con.commit()
        con.close()
        snap = read_snapshot(db)
        self.assertEqual(len(snap["lots"]), 1)
        self.assertEqual(snap["lots"][0]["nft_id"], "n1")
        self.assertEqual(snap["collections"]["C"]["floor"], 8.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
