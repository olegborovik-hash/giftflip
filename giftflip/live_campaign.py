"""Controlled live campaign on the Portals Partner API (offers + resale, strict GRAM budget).

The campaign is designed for a small supervised pilot:
  * total exposure (active offers + open positions, incl. 0.01 offer fees) never exceeds --budget;
  * offers are below market: item offers at floor*(1-fee)-0.01-target, trait collection offers at
    15% margin below the cheapest matching (model, backdrop) listing, capped at 88% of it;
  * accepted offers are listed for resale at trait/collection floor minus 0.01 and stepped down
    if they do not sell;
  * write is default-off: --live --confirm are required for any POST; DRY-RUN only prints plans;
  * kill-switches: auth/permission errors, loss of more than --max-loss-gram on marked equity,
    unexplained free-balance drop, API outage for several cycles;
  * at --until all active offers are cancelled, unlisted positions are listed, a report is saved
    and a Telegram message is sent (when a bot token + chat are configured).

State:  data/live_campaign.json   Journal: data/live_journal.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from .portals import PortalsPublic
from .portals_partner import PartnerError, PortalsPartner

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / ".secrets" / "portals_partner_token.txt"
STATE_FILE = ROOT / "data" / "live_campaign.json"
JOURNAL_FILE = ROOT / "data" / "live_journal.jsonl"
CHATS_FILE = ROOT / "data" / "bot_chats.json"
BOT_TOKEN_FILE = ROOT / ".secrets" / "giftflip_bot_token.txt"

FEE = Decimal("0.02")
TICK = Decimal("0.01")
OFFER_FEE = Decimal("0.01")

FATAL_CODES = {
    "PARTNER_INVALID_KEY", "PARTNER_KEY_DISABLED", "PARTNER_USER_BANNED",
    "PARTNER_SUBSCRIPTION_REQUIRED", "PARTNER_SUBSCRIPTION_EXPIRED", "PARTNER_FREE_PLAN_CONDITIONS",
}
TRANSIENT_STATUS = {429, 500, 502, 503, 504}


class FatalError(RuntimeError):
    """Auth/permission error or kill-switch: stop the campaign immediately."""


class TransientError(RuntimeError):
    """Network/5xx error that exhausted retries for this cycle."""


def q2(value) -> Decimal:
    return Decimal(str(value)).quantize(TICK, rounding=ROUND_DOWN)


def _d(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def _fmt(value) -> str:
    return str(q2(value))


def _iso_ts(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return None


def _iso_now(offset: float = 0.0) -> str:
    return datetime.fromtimestamp(time.time() + offset, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_local_dt(value: str | None) -> float | None:
    """Parses 'YYYY-MM-DDTHH:MM' (or with seconds) as local time."""
    if not value:
        return None
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(s, fmt).timestamp()
            except ValueError:
                continue
    raise SystemExit(f"bad datetime: {value!r} (use YYYY-MM-DDTHH:MM)")


def load_partner_token() -> str:
    tok = os.environ.get("PORTALS_PARTNER_TOKEN")
    if tok:
        return tok.strip()
    if TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    raise SystemExit("partner token not found (.secrets/portals_partner_token.txt)")


def read_snapshot(db_path: str | Path) -> dict:
    """Reads the latest paper-engine snapshot from SQLite without writing to it."""
    p = Path(db_path).resolve()
    con = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
        try:
            last_poll = float(meta.get("last_poll_ts") or 0)
        except (TypeError, ValueError):
            last_poll = 0.0
        cols: dict[str, dict] = {}
        for r in con.execute("SELECT id, name, floor, listed, sales_24h FROM collections"):
            cols[str(r["id"])] = {
                "id": str(r["id"]), "name": r["name"] or "", "floor": float(r["floor"] or 0),
                "listed": float(r["listed"] or 0), "sales_24h": float(r["sales_24h"] or 0),
            }
        lots: list[dict] = []
        if last_poll:
            for r in con.execute(
                "SELECT nft_id, collection_id, collection, model, backdrop, symbol, number, price "
                "FROM lots WHERE last_seen_ts=? AND gone_ts IS NULL", (last_poll,),
            ):
                lots.append({
                    "nft_id": str(r["nft_id"]), "collection_id": str(r["collection_id"]),
                    "collection": r["collection"] or "", "model": r["model"] or "?",
                    "backdrop": r["backdrop"] or "?", "symbol": r["symbol"] or "?",
                    "number": r["number"], "price": float(r["price"] or 0),
                })
        return {
            "last_poll_ts": last_poll, "poll_count": meta.get("poll_count"),
            "collections": cols, "lots": lots,
        }
    finally:
        con.close()


def sale_prob_12h(col: dict) -> float:
    """Same confirmed-sales model as engine.sale_probabilities (collection level)."""
    sales24 = float(col.get("sales_24h") or 0)
    listed = float(col.get("listed") or 0)
    if sales24 <= 0 or listed <= 0:
        return 0.0
    lam = (sales24 / 24.0) / listed * 4.0
    return 1.0 - math.exp(-lam * 12.0)


def item_candidates(snap: dict, target: float = 0.5, max_discount: float = 25.0) -> list[dict]:
    """Item offers on floor lots: bid = floor*(1-fee)-fee- target, resale at floor."""
    cols = snap.get("collections") or {}
    seen: set[str] = set()
    out: list[dict] = []
    for lot in sorted(snap.get("lots") or [], key=lambda x: x["price"]):
        cid = lot["collection_id"]
        if cid in seen:
            continue
        seen.add(cid)
        col = cols.get(cid) or {}
        ask = float(lot["price"] or 0)
        floor = float(col.get("floor") or ask)
        if ask <= 0 or floor <= 0:
            continue
        bid = math.floor((floor * (1 - float(FEE)) - float(OFFER_FEE) - target) * 100.0 + 1e-9) / 100.0
        if bid <= 0 or bid >= ask:
            continue
        disc = (1 - bid / ask) * 100.0
        if disc > max_discount:
            continue
        net = floor * (1 - float(FEE)) - bid - float(OFFER_FEE)
        if net < target:
            continue
        prob = sale_prob_12h(col)
        out.append({
            "type": "item", "key": "item:" + lot["nft_id"], "nft_id": lot["nft_id"],
            "collection_id": cid, "collection": lot["collection"] or col.get("name") or "?",
            "model": lot["model"], "backdrop": lot["backdrop"], "number": lot.get("number"),
            "ask": ask, "floor": floor, "bid": _d(bid), "target": q2(floor - float(TICK)),
            "expected_net": _d(net), "discount_pct": disc, "prob_12h": prob,
            "realizable_profit": net * prob,
        })
    out.sort(key=lambda x: (-x["realizable_profit"], x["discount_pct"]))
    return out


def trait_candidates(snap: dict, margin: float = 0.15, min_margin: float = 0.10,
                     max_premium: float = 1.08) -> list[dict]:
    """Trait-aware collection offers on exact (model, backdrop) trait floors."""
    cols = snap.get("collections") or {}
    by_col: dict[str, dict[tuple[str, str], list[dict]]] = {}
    for lot in snap.get("lots") or []:
        if float(lot["price"] or 0) <= 0:
            continue
        by_col.setdefault(lot["collection_id"], {}).setdefault(
            (lot["model"], lot["backdrop"]), []).append(lot)
    out: list[dict] = []
    for cid, traits in by_col.items():
        col = cols.get(cid) or {}
        floor = float(col.get("floor") or 0)
        for (model, backdrop), lots in traits.items():
            lots_sorted = sorted(lots, key=lambda x: x["price"])
            a = float(lots_sorted[0]["price"])
            if a <= 0 or floor <= 0:
                continue
            if a > floor * max_premium:
                continue  # trait listing far above collection floor -> unreliable anchor
            cap = math.floor(a * 0.88 * 100.0 + 1e-9) / 100.0
            if cap < 0.5:
                continue
            bid = math.floor(a * (1 - float(FEE) - margin) * 100.0 + 1e-9) / 100.0
            bid = max(0.5, min(bid, cap))
            if bid >= a or bid > cap:
                continue
            m = (a * (1 - float(FEE)) - bid) / a
            if m < min_margin:
                continue
            net = a * (1 - float(FEE)) - bid - float(OFFER_FEE)
            if net < 0.5:
                continue
            prob = sale_prob_12h(col)
            sample = lots_sorted[0]
            out.append({
                "type": "trait", "key": f"trait:{cid}:{model}:{backdrop}", "nft_id": None,
                "collection_id": cid, "collection": sample["collection"] or col.get("name") or "?",
                "model": model, "backdrop": backdrop, "number": sample.get("number"),
                "A": a, "lots": len(lots), "floor": floor, "bid": _d(bid),
                "target": q2(a - float(TICK)), "margin": m, "expected_net": _d(net),
                "prob_12h": prob,
                "realizable_profit": net * prob,
                "score": net * max(0.01, prob),
            })
    out.sort(key=lambda x: (-x["score"], -float(x["expected_net"]), -x["A"]))
    return out


def trait_raw_candidates(snap: dict, max_premium: float = 1.08, per_collection: int = 6) -> list[dict]:
    """Trait floors grouped by collection (best premium first) for the competitor lookup."""
    cols = snap.get("collections") or {}
    by_col: dict[str, dict[tuple[str, str], list[dict]]] = {}
    for lot in snap.get("lots") or []:
        if float(lot["price"] or 0) <= 0:
            continue
        by_col.setdefault(lot["collection_id"], {}).setdefault(
            (lot["model"], lot["backdrop"]), []).append(lot)
    out: list[dict] = []
    for cid, traits in by_col.items():
        col = cols.get(cid) or {}
        floor = float(col.get("floor") or 0)
        if floor <= 0:
            continue
        rows = []
        for (model, backdrop), lots in traits.items():
            lots_sorted = sorted(lots, key=lambda x: x["price"])
            a = float(lots_sorted[0]["price"])
            if a <= 0 or a > floor * max_premium:
                continue
            sample = lots_sorted[0]
            rows.append({
                "type": "trait", "key": f"trait:{cid}:{model}:{backdrop}", "nft_id": None,
                "collection_id": cid, "collection": sample["collection"] or col.get("name") or "?",
                "model": model, "backdrop": backdrop, "number": sample.get("number"),
                "A": a, "lots": len(lots), "floor": floor, "premium": a / floor,
                "target": q2(_d(a) - TICK),
            })
        rows.sort(key=lambda x: (-x["premium"], -x["A"]))
        out.extend(rows[:per_collection])
    out.sort(key=lambda x: (-x["premium"], -x["A"]))
    return out


def trait_candidates_competitive(raw: list[dict], best_map: dict, min_profit=0.25,
                                 margin_fallback: float = 0.15, snap: dict | None = None) -> list[dict]:
    """Trait collection offers that beat the best competing offer for the same gift by 0.01 GRAM
    while still netting >= min_profit at the trait floor. Falls back to the old 15%-margin bid
    when no competing offer exists."""
    min_profit_d = _d(min_profit)
    cols = (snap or {}).get("collections") or {}
    out: list[dict] = []
    for r in raw:
        a = _d(r["A"])
        target = _d(r["target"])
        comp = best_map.get(r["key"])
        max_bid = q2(target * (Decimal(1) - FEE) - OFFER_FEE - min_profit_d)
        if max_bid < Decimal("0.5"):
            continue
        if comp is not None and comp > 0:
            bid = q2(comp + TICK)
        else:
            bid = min(q2(a * (Decimal(1) - FEE - Decimal(str(margin_fallback)))),
                      q2(a * Decimal("0.88")))
        if bid < Decimal("0.5") or bid > max_bid or bid >= target:
            continue
        net = target * (Decimal(1) - FEE) - bid - OFFER_FEE
        if net < min_profit_d:
            continue
        margin = (a * (Decimal(1) - FEE) - bid) / a if a else 0.0
        prob = sale_prob_12h(cols.get(r["collection_id"]) or {})
        out.append({
            **r, "bid": bid, "margin": margin, "expected_net": net,
            "competitor": str(comp) if comp is not None else None,
            "prob_12h": prob, "realizable_profit": float(net) * prob,
            "score": float(net) * max(0.01, prob),
        })
    out.sort(key=lambda x: (-float(x["expected_net"]), -x["premium"], -x["A"]))
    return out


def _attrs_map(nft: dict) -> dict:
    attrs = nft.get("attributes") or []
    if isinstance(attrs, str):
        try:
            attrs = json.loads(attrs)
        except Exception:  # noqa: BLE001
            attrs = []
    return {a.get("type"): a.get("value") for a in attrs if isinstance(a, dict)}


@dataclass
class CampaignConfig:
    budget: Decimal = Decimal("17")
    until_ts: float = 0.0
    not_before_ts: float = 0.0
    poll_interval: float = 20.0
    min_interval: float = 1.1
    item_target: Decimal = Decimal("0.5")
    trait_margin: float = 0.15
    trait_min_margin: float = 0.10
    trait_max_premium: float = 1.08
    min_trait_profit: Decimal = Decimal("0.20")
    max_active_offers: int = 3
    max_per_collection: int = 1
    max_open_positions: int = 3
    max_new_per_cycle: int = 2
    max_loss_gram: Decimal = Decimal("5.0")
    max_snapshot_age: float = 180.0
    stop_placing_before_end: float = 1800.0
    write_grace_sec: float = 3600.0
    live: bool = False
    cycles: int = 0
    db_path: str = str(ROOT / "data" / "giftflip_bot_day.db")
    state_path: str = str(STATE_FILE)
    journal_path: str = str(JOURNAL_FILE)
    notify_enabled: bool = True
    # (age_sec, price_cut) applied to the initial target price
    step_steps: tuple[tuple[float, float], ...] = (
        (20 * 60.0, 0.03), (60 * 60.0, 0.06), (120 * 60.0, 0.10), (240 * 60.0, 0.15),
    )


class LiveCampaign:
    def __init__(self, cfg: CampaignConfig, partner, public=None, snapshot_fn=None,
                 notify_fn=None, clock=time.time, sleeper=time.sleep):
        self.cfg = cfg
        self.partner = partner
        self.public = public
        self.snapshot_fn = snapshot_fn or (lambda: read_snapshot(self.cfg.db_path))
        self.notify_fn = notify_fn if notify_fn is not None else (make_notifier() if cfg.notify_enabled else (lambda _t: None))
        self.clock = clock
        self._sleep = sleeper
        self.state_path = Path(cfg.state_path)
        self.journal_path = Path(cfg.journal_path)
        self.state: dict = {}
        self._snap: dict | None = None
        self._snap_ts = 0.0
        self._warned: set[str] = set()

    # ---- state / io ---------------------------------------------------------
    def _load_state(self, wallet: dict) -> None:
        if self.state_path.exists():
            try:
                self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                self.state = {}
        if not self.state:
            self.state = {
                "version": 1, "started_ts": self.clock(), "until_ts": self.cfg.until_ts,
                "budget": str(self.cfg.budget),
                "baseline_total": str(_d(wallet.get("balance")) + _d(wallet.get("frozen_funds"))),
                "baseline_balance": str(_d(wallet.get("balance"))),
                "offers": {}, "positions": {}, "sales_cursor": None,
                "halted": False, "halt_reason": None, "finalized": False,
                "trait_disabled": False, "dead_keys": [], "ignored_owned": [],
                "write_retry_after": 0.0, "paused_until": 0.0,
            }
        for k in ("offers", "positions"):
            self.state.setdefault(k, {})

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        tmp.replace(self.state_path)

    def _journal(self, rec: dict, echo: bool = True) -> None:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), **rec}
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        with self.journal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if echo:
            print(self._fmt_journal(rec), flush=True)

    @staticmethod
    def _fmt_journal(rec: dict) -> str:
        ev = rec.get("event") or rec.get("kind") or "event"
        parts = [f"{time.strftime('%H:%M:%S', time.localtime())} {ev}"]
        for k in ("collection", "number", "model", "backdrop", "bid", "target", "price", "pnl", "reason", "result"):
            if rec.get(k) not in (None, ""):
                parts.append(f"{k}={rec[k]}")
        return " ".join(str(x) for x in parts)

    def notify(self, text: str) -> None:
        try:
            self.notify_fn(text)
        except Exception as exc:  # noqa: BLE001
            print("notify failed:", exc, flush=True)

    # ---- api helpers --------------------------------------------------------
    @staticmethod
    def _is_read_only(exc: PartnerError) -> bool:
        code = (exc.code or "").upper()
        msg = str(exc).upper()
        return exc.status == 403 and (code == "PARTNER_READ_ONLY" or "PARTNER_READ_ONLY" in msg or "READ_ONLY" in msg)

    @classmethod
    def _is_fatal(cls, exc: PartnerError) -> bool:
        code = (exc.code or "").upper()
        if code in FATAL_CODES or exc.status == 401:
            return True
        if exc.status == 403:
            return not cls._is_read_only(exc)
        return False

    def _call(self, fn, *args, retries: int = 2, **kwargs):
        last: Exception | None = None
        for i in range(retries + 1):
            try:
                return fn(*args, **kwargs)
            except PartnerError as exc:
                if self._is_fatal(exc):
                    raise FatalError(str(exc)) from exc
                last = exc
                if exc.status in TRANSIENT_STATUS and i < retries:
                    # 429 = shared free-plan 1 rps key (paper runner + live campaign); back off longer
                    self._sleep((4.0 if exc.status == 429 else 2.0) * (i + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last = exc
                if i < retries:
                    self._sleep(2.0 * (i + 1))
                    continue
                raise TransientError(str(exc)) from exc
        raise TransientError(str(last))

    def _snapshot(self, now: float) -> dict | None:
        if self._snap is None or now - self._snap_ts > 10.0:
            try:
                self._snap = self.snapshot_fn()
                self._snap_ts = now
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "snapshot_error", "reason": str(exc)}, echo=False)
                self._snap = None
        return self._snap

    # ---- accounting ---------------------------------------------------------
    def _committed_exposure(self) -> Decimal:
        total = Decimal("0")
        for o in self.state["offers"].values():
            if o.get("status") == "active":
                total += _d(o.get("cost") or (_d(o.get("bid")) + OFFER_FEE))
        for p in self.state["positions"].values():
            if p.get("status") not in ("sold", "closed_unconfirmed"):
                total += _d(p.get("cost")) + _d(p.get("offer_fee") or OFFER_FEE)
        return total

    def _open_positions(self) -> list[dict]:
        return [p for p in self.state["positions"].values()
                if p.get("status") not in ("sold", "closed_unconfirmed")]

    def _active_offers(self) -> list[dict]:
        return [o for o in self.state["offers"].values() if o.get("status") == "active"]

    def _warn_once(self, key: str, text: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self._journal({"event": "warn", "reason": text})

    # ---- market sync --------------------------------------------------------
    def _sync_sales(self, now: float) -> None:
        cursor = self.state.get("sales_cursor") or _iso_now(-60.0)
        try:
            resp = self._call(self.partner.market_actions_after, cursor, limit=20, retries=2) or {}
        except PartnerError as exc:
            if exc.status == 422:
                self.state["sales_cursor"] = _iso_now(-300.0)
                return
            if self._is_fatal(exc):
                raise FatalError(str(exc)) from exc
            self._journal({"event": "sales_sync_error", "reason": str(exc)}, echo=False)
            return
        except FatalError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._journal({"event": "sales_sync_error", "reason": str(exc)}, echo=False)
            return
        for a in resp.get("actions") or []:
            if a.get("type") != "purchase":
                continue
            nft = a.get("nft") or {}
            nid = str(nft.get("id") or "")
            pos = self.state["positions"].get(nid)
            if not pos or pos.get("status") in ("sold", "closed_unconfirmed"):
                continue
            if pos.get("listed_ts") is None:
                continue
            ts = _iso_ts(a.get("created_at")) or now
            if ts < float(pos["listed_ts"]) - 5.0:
                continue
            try:
                amount = _d(a.get("amount") or nft.get("price") or 0)
            except Exception:  # noqa: BLE001
                amount = Decimal("0")
            listed_price = _d(pos.get("listed_price") or 0)
            if amount <= 0:
                amount = listed_price
            if listed_price > 0 and amount < listed_price - Decimal("0.05"):
                continue  # this is not a sale at our listing price (e.g. offer acceptance)
            cost = _d(pos.get("cost"))
            pnl = amount * (Decimal(1) - FEE) - cost - _d(pos.get("offer_fee") or OFFER_FEE)
            pos.update({"status": "sold", "sold_ts": now, "resolved_ts": now,
                        "exit_price": str(amount), "pnl": str(pnl.quantize(Decimal("0.0001")))})
            self._journal({"event": "position_sold", "nft_id": nid, "collection": pos.get("collection"),
                           "number": pos.get("number"), "price": str(amount), "pnl": str(pnl.quantize(TICK))})
            self.notify(f"LIVE продано: {pos.get('collection')} #{pos.get('number')} за {amount} GRAM, "
                        f"PnL {pnl.quantize(TICK):+} GRAM")
        nxt = resp.get("next")
        if nxt:
            self.state["sales_cursor"] = str(nxt)

    def _exit_target(self, pos: dict, nid: str, now: float) -> Decimal:
        snap = self._snapshot(now) or {}
        cid = pos.get("collection_id")
        cols = snap.get("collections") or {}
        col = cols.get(cid) or {}
        floor = _d(col.get("floor") or 0)
        anchor = floor
        if pos.get("source_type") == "trait":
            same = [l["price"] for l in snap.get("lots") or []
                    if l.get("collection_id") == cid and l.get("model") == pos.get("model")
                    and l.get("backdrop") == pos.get("backdrop") and l.get("nft_id") != nid and l.get("price", 0) > 0]
            if same:
                anchor = _d(min(same))
        if anchor <= 0:
            return _d(pos.get("target") or (_d(pos.get("cost")) + Decimal("1")))
        target = q2(anchor - TICK)
        orig = pos.get("target")
        if orig not in (None, ""):
            target = min(target, _d(orig))
        return max(TICK, target)

    def _list_position(self, pos: dict, nid: str, now: float, price: Decimal | None = None) -> bool:
        price = q2(price if price is not None else pos["target"])
        if price < TICK:
            price = TICK
        self._call(self.partner.list_nft, nid, _fmt(price), retries=1)
        pos.update({"status": "listed", "listed_price": str(price), "listed_ts": now, "missing_since": None})
        self._journal({"event": "position_listed", "nft_id": nid, "collection": pos.get("collection"),
                       "number": pos.get("number"), "price": str(price), "cost": pos.get("cost")})
        return True

    def _handle_owned(self, owned: dict, now: float) -> None:
        for nid, nft in owned.items():
            if nid in self.state["positions"]:
                continue
            attrs = _attrs_map(nft)
            cid = str(nft.get("collection_id") or "")
            model = str(attrs.get("model") or "?")
            backdrop = str(attrs.get("backdrop") or "?")
            symbol = str(attrs.get("symbol") or "?")
            match = None
            for o in self.state["offers"].values():
                if o.get("accepted_nft"):
                    continue
                if o.get("status") not in ("active", "accepted"):
                    continue
                if o.get("type") == "item" and o.get("status") == "active" and o.get("nft_id") == nid:
                    match = o
                    break
                if (o.get("type") == "trait" and o.get("collection_id") == cid
                        and o.get("model") == model and o.get("backdrop") == backdrop):
                    match = o
                    break
            if match is None:
                if nid not in self.state.setdefault("ignored_owned", []):
                    self.state["ignored_owned"].append(nid)
                    self._journal({"event": "unexpected_owned", "nft_id": nid,
                                   "collection": nft.get("name"), "number": nft.get("external_collection_number")})
                    self.notify(f"LIVE внимание: появился NFT не из наших офферов: {nft.get('name')} "
                                f"#{nft.get('external_collection_number')} — не трогаю")
                continue
            match.update({"status": "accepted", "resolved_ts": now, "accepted_nft": nid})
            bid = _d(match.get("bid"))
            pos = {
                "nft_id": nid, "source_key": match["key"], "source_type": match.get("type"),
                "collection": match.get("collection") or nft.get("name") or "?",
                "collection_id": cid or match.get("collection_id") or "",
                "model": model, "backdrop": backdrop, "symbol": symbol,
                "number": nft.get("external_collection_number") or match.get("number"),
                "cost": str(bid), "offer_fee": str(OFFER_FEE),
                "target": str(match.get("target") or q2(bid + Decimal("0.5"))),
                "accepted_ts": now, "listed_ts": None, "listed_price": None,
                "step": 0, "status": "unlisted",
            }
            self.state["positions"][nid] = pos
            self._journal({"event": "offer_accepted", "offer_key": match["key"], "nft_id": nid,
                           "collection": pos["collection"], "number": pos["number"],
                           "model": model, "backdrop": backdrop, "cost": str(bid)})
            pos["target"] = str(self._exit_target(pos, nid, now))
            try:
                self._list_position(pos, nid, now)
                exp = (_d(pos["listed_price"]) * (Decimal(1) - FEE) - bid - OFFER_FEE)
                self.notify(f"LIVE оффер принят: {pos['collection']} {model}/{backdrop} #{pos['number']} "
                            f"за {bid} GRAM -> выставлен на {pos['listed_price']} GRAM (ожид. {exp.quantize(TICK):+})")
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, FatalError):
                    raise
                self._journal({"event": "list_error", "nft_id": nid, "reason": str(exc)})
                self.notify(f"LIVE ошибка листинга {pos['collection']} #{pos['number']}: {exc} — повторю")

    def _reconcile_item_offers(self, owned: dict, now: float) -> None:
        active = [o for o in self._active_offers() if o.get("type") == "item"]
        if not active:
            return
        placed: list[dict] = []
        try:
            placed = self._call(self.partner.placed_offers, limit=100, retries=1) or []
        except FatalError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._journal({"event": "placed_offers_error", "reason": str(exc)}, echo=False)
            return
        by_nft: dict[str, dict] = {}
        for rec in placed:
            nft = rec.get("nft") or {}
            nid = str(nft.get("id") or rec.get("nft_id") or "")
            if nid:
                by_nft[nid] = rec
        for o in active:
            nid = o.get("nft_id")
            if o.get("status") != "active":
                continue
            rec = by_nft.get(nid)
            if rec is not None:
                o["offer_id"] = str(rec.get("id") or o.get("offer_id") or "")
                o["verified"] = True
                o["last_seen_ts"] = now
                o["miss_count"] = 0
                continue
            if nid in owned:
                continue  # accepted; _handle_owned already processed it
            age = now - float(o.get("created_ts") or now)
            if not o.get("verified") and age < 45.0:
                continue
            o["miss_count"] = int(o.get("miss_count") or 0) + 1
            if o["miss_count"] < 2:
                continue
            o.update({"status": "closed_unfilled", "resolved_ts": now})
            # Floor lots often get withdrawn/sold before the seller sees a lowball item offer.
            # Throttle this collection for a while and prefer trait offers, to avoid fee churn.
            closes = [float(t) for t in (self.state.get("item_closed_ts") or []) if now - float(t) < 3600]
            closes.append(now)
            self.state["item_closed_ts"] = closes[-10:]
            if o.get("collection_id"):
                self.state.setdefault("collection_item_block", {})[str(o["collection_id"])] = now + 14400.0
            self._journal({"event": "offer_closed_unfilled", "offer_key": o["key"],
                           "collection": o.get("collection"), "number": o.get("number"), "reason": "not in placed offers"})
            self.notify(f"LIVE оффер снят/отклонён: {o.get('collection')} #{o.get('number')} "
                        f"({o.get('bid')} GRAM)")

    def _reconcile_trait_offers(self, owned: dict, now: float) -> None:
        active = [o for o in self._active_offers() if o.get("type") == "trait"]
        if not active:
            return
        groups: dict[str, list[dict]] = {}
        for o in active:
            groups.setdefault(str(o.get("collection_id")), []).append(o)
        # Poll one collection per cycle to lower Partner API load; acceptances are detected
        # through owned_nfts every cycle anyway.
        cids = sorted(groups)
        if len(cids) > 1:
            rnd = int(self.state.get("trait_reconcile_round") or 0)
            pick = cids[rnd % len(cids)]
            self.state["trait_reconcile_round"] = rnd + 1
            work = {pick: groups[pick]}
        else:
            work = groups
        for cid, offers in work.items():
            try:
                data = self._call(self.partner.my_collection_offers, cid, retries=2) or {}
            except FatalError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "my_collection_offers_error", "collection_id": cid, "reason": str(exc)}, echo=False)
                continue
            mine = {str(x.get("id")): x for x in data.get("offers") or [] if x.get("id")}
            for o in offers:
                if o.get("status") != "active":
                    continue
                item = mine.get(str(o.get("offer_id"))) if o.get("offer_id") else None
                if item is None:
                    for cand in mine.values():
                        sc = cand.get("scope") or {}
                        models = sc.get("models") or []
                        backdrops = sc.get("backdrops") or []
                        if (o.get("model") in models and o.get("backdrop") in backdrops
                                and _d(cand.get("amount")) == _d(o.get("bid"))):
                            item = cand
                            break
                if item is not None:
                    o["offer_id"] = str(item.get("id") or o.get("offer_id") or "")
                    o["verified"] = True
                    o["last_seen_ts"] = now
                    o["miss_count"] = 0
                    st = str(item.get("status") or "pending")
                    if st == "completed" or int(item.get("current_nfts") or 0) >= int(item.get("max_nfts") or 1):
                        # seller accepted: NFT should show up in owned_nfts; wait for it
                        o["status"] = "accepted"
                        o["server_completed"] = True
                        o["resolved_ts"] = now
                    continue
                # not in pending list: accepted or canceled/expired; wait for owned list
                age = now - float(o.get("created_ts") or now)
                if not o.get("verified") and age < 45.0:
                    continue
                o["miss_count"] = int(o.get("miss_count") or 0) + 1
                if o["miss_count"] < 2:
                    continue
                o.update({"status": "closed_unfilled", "resolved_ts": now})
                self._journal({"event": "offer_closed_unfilled", "offer_key": o["key"],
                               "collection": o.get("collection"), "model": o.get("model"),
                               "backdrop": o.get("backdrop"), "reason": "not in my collection offers"})
                self.notify(f"LIVE trait-оффер снят/отклонён: {o.get('collection')} "
                            f"{o.get('model')}/{o.get('backdrop')} ({o.get('bid')} GRAM)")

    def _manage_positions(self, owned: dict, now: float) -> None:
        for nid, pos in self.state["positions"].items():
            st = pos.get("status")
            if st in ("sold", "closed_unconfirmed"):
                continue
            if nid in owned:
                it = owned[nid]
                status_field = str(it.get("status") or "").lower()
                if st == "missing":
                    pos["status"] = "listed" if status_field == "listed" else "unlisted"
                    pos["missing_since"] = None
                just_listed = (pos.get("listed_ts") is not None and now - float(pos["listed_ts"]) < 60.0)
                if pos["status"] == "unlisted" or (status_field == "unlisted" and not just_listed):
                    try:
                        self._list_position(pos, nid, now)
                    except Exception as exc:  # noqa: BLE001
                        if isinstance(exc, FatalError):
                            raise
                        self._journal({"event": "list_retry_error", "nft_id": nid, "reason": str(exc)}, echo=False)
                    continue
                # listed: step-down by age (but never below break-even)
                if not pos.get("listed_ts"):
                    continue
                age = now - float(pos["listed_ts"])
                idx = int(pos.get("step") or 0)
                if idx < len(self.cfg.step_steps):
                    mins, cut = self.cfg.step_steps[idx]
                    if age >= mins:
                        base = _d(pos.get("target"))
                        new_price = q2(base * (Decimal(1) - Decimal(str(cut))))
                        breakeven = q2((_d(pos.get("cost")) + OFFER_FEE) / (Decimal(1) - FEE) + Decimal("0.01"))
                        if new_price < breakeven:
                            new_price = breakeven
                        if new_price < _d(pos.get("listed_price")) - Decimal("0.005"):
                            try:
                                self._call(self.partner.list_nft, nid, _fmt(new_price), retries=1)
                                pos["listed_price"] = str(new_price)
                                pos["step"] = idx + 1
                                pos["last_relabel_ts"] = now
                                self._journal({"event": "step_down", "nft_id": nid, "collection": pos.get("collection"),
                                               "number": pos.get("number"), "price": str(new_price), "age_min": round(age / 60, 1)})
                            except Exception as exc:  # noqa: BLE001
                                if isinstance(exc, FatalError):
                                    raise
                                self._journal({"event": "step_down_error", "nft_id": nid, "reason": str(exc)}, echo=False)
                        else:
                            pos["step"] = idx + 1
            else:
                if st == "listed":
                    pos["status"] = "missing"
                    pos["missing_since"] = now
                    self._journal({"event": "position_missing", "nft_id": nid, "collection": pos.get("collection"),
                                   "number": pos.get("number")})
                elif st == "missing":
                    since = float(pos.get("missing_since") or now)
                    if now - since > 300.0:
                        pos["status"] = "closed_unconfirmed"
                        pos["resolved_ts"] = now
                        self._journal({"event": "position_closed_unconfirmed", "nft_id": nid,
                                       "collection": pos.get("collection"), "number": pos.get("number")})
                        self.notify(f"LIVE: {pos.get('collection')} #{pos.get('number')} пропал из владения, "
                                    f"продажа не подтверждена фидом")

    # ---- placement ----------------------------------------------------------
    def _pick_candidate(self, cands: list[dict], used_cols: set[str], remaining: Decimal,
                        free_balance: Decimal) -> dict | None:
        dead = set(self.state.get("dead_keys") or [])
        for c in cands:
            if c["collection_id"] in used_cols:
                continue
            if c["key"] in self.state["offers"] or c["key"] in dead:
                continue
            cost = _d(c["bid"]) + OFFER_FEE
            if cost > remaining or cost > free_balance:
                continue
            return c
        return None

    def _place_item(self, c: dict, now: float) -> dict:
        """Creates an item offer; tolerant to ambiguous network errors (checks placed offers)."""
        nid = c["nft_id"]
        bid = _fmt(c["bid"])
        last: Exception | None = None
        for attempt in range(2):
            try:
                self.partner.create_offer(nid, bid, 1)
                return {"ok": True, "offer_id": None, "verified": False}
            except PartnerError as exc:
                if self._is_fatal(exc):
                    raise FatalError(str(exc)) from exc
                if self._is_read_only(exc):
                    return {"ok": False, "read_only": True, "reason": str(exc)}
                last = exc
                # ambiguous: maybe the offer was created; look it up
                try:
                    placed = self.partner.placed_offers(limit=100) or []
                    for rec in placed:
                        if str((rec.get("nft") or {}).get("id") or "") == nid:
                            return {"ok": True, "offer_id": str(rec.get("id") or ""), "verified": True}
                except Exception:  # noqa: BLE001
                    pass
                if exc.status in TRANSIENT_STATUS and attempt == 0:
                    self._sleep(2.0)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last = exc
                try:
                    placed = self.partner.placed_offers(limit=100) or []
                    for rec in placed:
                        if str((rec.get("nft") or {}).get("id") or "") == nid:
                            return {"ok": True, "offer_id": str(rec.get("id") or ""), "verified": True}
                except Exception:  # noqa: BLE001
                    pass
                if attempt == 0:
                    self._sleep(2.0)
                    continue
        raise TransientError(str(last))

    def _find_my_trait(self, cid: str, model: str, backdrop: str, bid: Decimal) -> dict | None:
        try:
            data = self.partner.my_collection_offers(cid) or {}
        except Exception:  # noqa: BLE001
            return None
        for cand in data.get("offers") or []:
            sc = cand.get("scope") or {}
            if (model in (sc.get("models") or []) and backdrop in (sc.get("backdrops") or [])
                    and _d(cand.get("amount")) == bid):
                return cand
        return None

    def _place_trait(self, c: dict) -> dict:
        cid = c["collection_id"]
        bid = _d(c["bid"])
        attrs = [{"type": "model", "value": c["model"]}, {"type": "backdrop", "value": c["backdrop"]}]
        last: Exception | None = None
        for attempt in range(2):
            try:
                resp = self.partner.create_collection_offer(
                    cid, _fmt(bid), max_nfts=1, attributes=attrs, expiration_days=1) or {}
                return {"ok": True, "offer_id": str(resp.get("id") or ""), "verified": True,
                        "is_unsecured": resp.get("is_unsecured")}
            except PartnerError as exc:
                code = (exc.code or "").upper()
                msg = str(exc).lower()
                if code in FATAL_CODES or exc.status == 401:
                    raise FatalError(str(exc)) from exc
                if self._is_read_only(exc):
                    return {"ok": False, "read_only": True, "reason": str(exc)}
                # trait offers may be disabled globally (403 without a fatal code)
                if exc.status == 403 and ("trait" in msg or "attribute" in msg
                                          or code in ("TRAIT_OFFERS_DISABLED", "FEATURE_DISABLED")):
                    return {"ok": False, "trait_disabled": True, "reason": str(exc)}
                if exc.status == 403:
                    raise FatalError(str(exc)) from exc
                last = exc
                existing = self._find_my_trait(cid, c["model"], c["backdrop"], bid)
                if existing:
                    return {"ok": True, "offer_id": str(existing.get("id") or ""), "verified": True,
                            "is_unsecured": existing.get("is_unsecured")}
                if exc.status in TRANSIENT_STATUS and attempt == 0:
                    self._sleep(2.0)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last = exc
                existing = self._find_my_trait(cid, c["model"], c["backdrop"], bid)
                if existing:
                    return {"ok": True, "offer_id": str(existing.get("id") or ""), "verified": True,
                            "is_unsecured": existing.get("is_unsecured")}
                if attempt == 0:
                    self._sleep(2.0)
                    continue
        raise TransientError(str(last))

    def _register_offer(self, c: dict, res: dict, now: float, balance: Decimal) -> None:
        key = c["key"]
        self.state["offers"][key] = {
            "key": key, "type": c["type"], "status": "active",
            "collection": c["collection"], "collection_id": c["collection_id"],
            "model": c["model"], "backdrop": c["backdrop"],
            "nft_id": c.get("nft_id"), "number": c.get("number"),
            "bid": str(c["bid"]), "target": str(c["target"]),
            "cost": str(_d(c["bid"]) + OFFER_FEE),
            "offer_id": res.get("offer_id"), "verified": bool(res.get("verified")),
            "is_unsecured": res.get("is_unsecured"),
            "created_ts": now, "resolved_ts": None, "miss_count": 0,
            "expected_net": str(c["expected_net"]),
            "discount_pct": round(c.get("discount_pct") or 0.0, 2),
            "expiration_days": 1,
        }
        self._journal({"event": "offer_placed", "offer_type": c["type"], "offer_key": key,
                       "collection": c["collection"], "number": c.get("number"),
                       "model": c["model"], "backdrop": c["backdrop"], "bid": str(c["bid"]),
                       "target": str(c["target"]), "expected_net": str(c["expected_net"]),
                       "offer_id": res.get("offer_id"), "is_unsecured": res.get("is_unsecured")})
        if c["type"] == "trait":
            msg = (f"LIVE trait-оффер: {c['collection']} {c['model']}/{c['backdrop']} "
                   f"бид {c['bid']} GRAM (цель {c['target']}, ожид. +{c['expected_net']} GRAM)")
        else:
            msg = (f"LIVE item-оффер: {c['collection']} #{c.get('number')} {c['model']}/{c['backdrop']} "
                   f"бид {c['bid']} GRAM при аске {c['ask']:.2f} (цель {c['target']}, ожид. +{c['expected_net']} GRAM)")
        self.notify(msg)

    def _maybe_place(self, owned: dict, now: float) -> None:
        s = self.state
        if now < self.cfg.not_before_ts:
            return
        if float(s.get("write_retry_after") or 0) > now or float(s.get("paused_until") or 0) > now:
            return
        if now > float(s.get("until_ts") or self.cfg.until_ts) - self.cfg.stop_placing_before_end:
            return
        if len(self._active_offers()) >= self.cfg.max_active_offers:
            return
        if len(self._open_positions()) >= self.cfg.max_open_positions:
            return
        snap = self._snapshot(now)
        if not snap or not snap.get("last_poll_ts"):
            self._warn_once("no_snapshot", "нет снапшота дня — новые офферы не ставлю")
            return
        age = now - float(snap["last_poll_ts"])
        if age > self.cfg.max_snapshot_age:
            self._warn_once("stale_snapshot", f"снапшот устарел ({age:.0f}с) — новые офферы не ставлю")
            return
        self._warned.discard("stale_snapshot")
        if self.cfg.budget - self._committed_exposure() < Decimal("3.0"):
            return
        items = item_candidates(snap, target=float(self.cfg.item_target))
        blocks = s.get("collection_item_block") or {}
        items = [c for c in items if float(blocks.get(c["collection_id"], 0) or 0) <= now]
        recent_item_closes = [float(t) for t in (s.get("item_closed_ts") or []) if now - float(t) < 12 * 3600]
        if recent_item_closes and not s.get("trait_disabled"):
            items = []  # floor lots vanish too fast; focus on competitive trait offers
        traits: list[dict] = []
        if not s.get("trait_disabled"):
            if not self.cfg.live:
                traits = trait_candidates(snap, margin=self.cfg.trait_margin,
                                          min_margin=self.cfg.trait_min_margin,
                                          max_premium=self.cfg.trait_max_premium)
            else:
                raw = trait_raw_candidates(snap, max_premium=self.cfg.trait_max_premium)
                if raw:
                    req_items = [{"collection_id": r["collection_id"], "model": r["model"],
                                  "backdrop": r["backdrop"]} for r in raw[:100]]
                    try:
                        best_items = self._call(self.partner.collection_offers_best, req_items, retries=2) or []
                    except FatalError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self._journal({"event": "best_offers_error", "reason": str(exc)}, echo=False)
                        best_items = []
                    best_map: dict[str, Decimal] = {}
                    if isinstance(best_items, list):
                        for r, res in zip(raw, best_items):
                            offer = (res or {}).get("offer") if isinstance(res, dict) else None
                            if offer and offer.get("amount") is not None:
                                best_map[r["key"]] = _d(offer["amount"])
                    traits = trait_candidates_competitive(
                        raw, best_map, min_profit=self.cfg.min_trait_profit, snap=snap)
        wallet = s.get("last_wallet") or {}
        free_balance = _d(wallet.get("balance") or 0)
        if not self.cfg.live:
            # dry-run: show plans only
            active = self._active_offers()
            n_item = sum(1 for o in active if o.get("type") == "item")
            n_trait = sum(1 for o in active if o.get("type") == "trait")
            used_cols = {o.get("collection_id") for o in active} | {p.get("collection_id") for p in self._open_positions()}
            remaining = self.cfg.budget - self._committed_exposure()
            plan = []
            if n_item == 0:
                c = self._pick_candidate(items, used_cols, remaining, free_balance)
                if c:
                    plan.append(c)
                    used_cols.add(c["collection_id"])
                    remaining -= _d(c["bid"]) + OFFER_FEE
            if n_trait == 0 and not s.get("trait_disabled"):
                c = self._pick_candidate(traits, used_cols, remaining, free_balance)
                if c:
                    plan.append(c)
            for c in plan:
                self._journal({"event": "would_place", "offer_type": c["type"], "collection": c["collection"],
                               "model": c["model"], "backdrop": c["backdrop"], "bid": str(c["bid"]),
                               "target": str(c["target"]), "expected_net": str(c["expected_net"]),
                               "nft_id": c.get("nft_id"), "number": c.get("number")})
            return

        placed_any = False
        for _ in range(self.cfg.max_new_per_cycle):
            active = self._active_offers()
            if len(active) >= self.cfg.max_active_offers:
                break
            if len(self._open_positions()) >= self.cfg.max_open_positions:
                break
            remaining = self.cfg.budget - self._committed_exposure()
            if remaining < _d("0.55"):
                break
            n_item = sum(1 for o in active if o.get("type") == "item")
            n_trait = sum(1 for o in active if o.get("type") == "trait")
            # strict rule: one active thing per collection at a time
            used_cols = {o.get("collection_id") for o in active} | {p.get("collection_id") for p in self._open_positions()}
            cand = None
            recent_close = [float(t) for t in (s.get("item_closed_ts") or []) if now - float(t) < 900]
            prefer_trait = bool(recent_close)
            order: list[str] = []
            if prefer_trait:
                if not s.get("trait_disabled") and traits:
                    order.append("trait")
                if items:
                    order.append("item")
            else:
                if items:
                    order.append("item")
                if not s.get("trait_disabled") and traits:
                    order.append("trait")
            for typ in order:
                cand = self._pick_candidate(items if typ == "item" else traits, used_cols, remaining, free_balance)
                if cand:
                    break
            if cand is None:
                break
            # re-validate item listing on public API right before offering
            if cand["type"] == "item":
                try:
                    if self.public is not None:
                        it = self.public.nft(cand["nft_id"])
                        price_now = _d(it.get("price") or 0)
                        if str(it.get("status") or "").lower() != "listed" or price_now <= _d(cand["bid"]):
                            self._journal({"event": "skip_item", "nft_id": cand["nft_id"],
                                           "reason": f"public status={it.get('status')} price={price_now}"})
                            self.state.setdefault("dead_keys", []).append(cand["key"])
                            continue
                except Exception as exc:  # noqa: BLE001
                    self._journal({"event": "precheck_error", "nft_id": cand["nft_id"], "reason": str(exc)}, echo=False)
                    break
            try:
                if cand["type"] == "item":
                    res = self._place_item(cand, now)
                else:
                    res = self._place_trait(cand)
            except FatalError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "place_error", "offer_type": cand["type"], "collection": cand["collection"],
                               "model": cand["model"], "backdrop": cand["backdrop"], "reason": str(exc)})
                self.notify(f"LIVE ошибка выставления оффера {cand['collection']}: {exc}")
                if cand["key"] not in (self.state.get("dead_keys") or []):
                    self.state.setdefault("dead_keys", []).append(cand["key"])
                continue
            if res.get("read_only"):
                s["write_retry_after"] = now + 60.0
                self._journal({"event": "write_locked", "reason": res.get("reason")})
                if "write_locked_notified" not in self._warned:
                    self._warned.add("write_locked_notified")
                    self.notify("LIVE: write-доступ ещё не активен (PARTNER_READ_ONLY), жду и пробую снова")
                if now > self.cfg.not_before_ts + self.cfg.write_grace_sec:
                    raise FatalError(f"write access still locked: {res.get('reason')}")
                break
            if res.get("trait_disabled"):
                s["trait_disabled"] = True
                self._journal({"event": "trait_disabled", "reason": res.get("reason")})
                self.notify("LIVE: trait collection offers недоступны (403) — перехожу на item-офферы")
                continue
            if not res.get("ok"):
                self.state.setdefault("dead_keys", []).append(cand["key"])
                continue
            self._register_offer(cand, res, now, free_balance)
            self._save()
            placed_any = True
            if placed_any:
                # refresh free balance locally for this cycle
                if cand["type"] == "item":
                    free_balance = max(Decimal("0"), free_balance - (_d(cand["bid"]) + OFFER_FEE))
                else:
                    free_balance = max(Decimal("0"), free_balance - OFFER_FEE)
        if placed_any:
            self._save()

    # ---- cycle / run --------------------------------------------------------
    def _cycle(self) -> None:
        now = self.clock()
        s = self.state
        wallet = self._call(self.partner.wallet, retries=2) or {}
        bal = _d(wallet.get("balance"))
        frozen = _d(wallet.get("frozen_funds"))
        s["last_wallet"] = {"ts": now, "balance": str(bal), "frozen": str(frozen)}
        owned_resp = self._call(self.partner.owned_nfts, limit=100, retries=2) or {}
        owned = {str(x.get("id")): x for x in owned_resp.get("nfts") or [] if x.get("id")}
        self._sync_sales(now)
        self._handle_owned(owned, now)
        self._reconcile_item_offers(owned, now)
        self._reconcile_trait_offers(owned, now)
        self._manage_positions(owned, now)
        # kill-switch on marked equity (wallet + open positions at cost); evaluated after new
        # owned NFTs are registered, so an accepted offer does not look like a loss
        marked = bal + frozen + sum((_d(p.get("cost")) for p in self._open_positions()), Decimal("0"))
        base_total = _d(s.get("baseline_total"))
        if base_total > 0 and base_total - marked > self.cfg.max_loss_gram:
            raise FatalError(f"kill-switch: equity {marked} vs baseline {base_total}, "
                             f"loss > {self.cfg.max_loss_gram} GRAM")
        base_balance = _d(s.get("baseline_balance"))
        if base_balance > 0 and bal < base_balance - self.cfg.budget - Decimal("1.0"):
            raise FatalError(f"kill-switch: free balance {bal} below allowed floor "
                             f"{base_balance - self.cfg.budget - Decimal('1.0')}")
        self._maybe_place(owned, now)
        s["last_cycle_ts"] = now
        self._save()

    def run(self) -> int:
        wallet = self._call(self.partner.wallet, retries=2) or {}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._load_state(wallet)
        s = self.state
        if not s.get("started_logged"):
            s["started_logged"] = True
            s["mode"] = "LIVE" if self.cfg.live else "DRY-RUN"
            self._journal({"event": "campaign_start", "budget": str(self.cfg.budget),
                           "until": s.get("until_ts"), "not_before": self.cfg.not_before_ts,
                           "baseline_total": s.get("baseline_total"), "live": self.cfg.live,
                           "mode": "LIVE" if self.cfg.live else "DRY-RUN"})
            self.notify(f"LIVE кампания запущена: бюджет {self.cfg.budget} GRAM, "
                        f"баланс {wallet.get('balance')} GRAM, режим {'LIVE' if self.cfg.live else 'DRY-RUN'}")
            self._save()
        cycles = 0
        err_streak = 0
        while True:
            now = self.clock()
            if s.get("until_ts") and now >= float(s["until_ts"]):
                break
            if s.get("halted") or s.get("finalized"):
                break
            try:
                self._cycle()
                err_streak = 0
                s["paused_until"] = 0.0
            except FatalError as exc:
                s["halted"] = True
                s["halt_reason"] = str(exc)
                self._journal({"event": "halt", "reason": str(exc)})
                self.notify(f"LIVE STOP: {exc}")
                break
            except Exception as exc:  # noqa: BLE001
                err_streak += 1
                s["error_streak"] = err_streak
                self._journal({"event": "cycle_error", "reason": str(exc), "streak": err_streak})
                if err_streak == 1:
                    self.notify(f"LIVE ошибка цикла: {exc} (повторяю)")
                if err_streak >= 5:
                    s["halted"] = True
                    s["halt_reason"] = f"API/ошибки подряд {err_streak}: {exc}"
                    self._journal({"event": "halt", "reason": s["halt_reason"]})
                    self.notify(f"LIVE STOP: {s['halt_reason']}")
                    break
                pause = 60.0 if err_streak >= 2 else 0.0
                s["paused_until"] = now + pause
                self._save()
                self._sleep(pause if pause else min(15.0, max(1.0, self.cfg.poll_interval)))
                continue
            cycles += 1
            if self.cfg.cycles and cycles >= self.cfg.cycles:
                break
            self._save()
            # sleep toward until but re-check periodically
            remaining = float(s.get("until_ts") or 0) - self.clock()
            if remaining > 0:
                self._sleep(min(self.cfg.poll_interval, max(0.5, remaining)))
        if self.cfg.cycles and not self.cfg.live:
            return 0
        self.finalize()
        return 1 if s.get("halted") else 0

    def _cancel_active_offers(self, now: float) -> None:
        active = self._active_offers()
        if not active:
            return
        # item offers: need server ids from placed offers
        placed_map: dict[str, str] = {}
        item_active = [o for o in active if o.get("type") == "item"]
        if item_active:
            try:
                placed = self._call(self.partner.placed_offers, limit=100, retries=1) or []
                for rec in placed:
                    nid = str((rec.get("nft") or {}).get("id") or "")
                    if nid and rec.get("id"):
                        placed_map[nid] = str(rec["id"])
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "cancel_lookup_error", "reason": str(exc)})
        for o in active:
            if o.get("status") != "active":
                continue
            try:
                if o.get("type") == "item":
                    oid = placed_map.get(o.get("nft_id")) or o.get("offer_id")
                    if oid:
                        self._call(self.partner.cancel_offer, oid, retries=1)
                    o.update({"status": "cancelled", "resolved_ts": now})
                    self._journal({"event": "offer_cancelled", "offer_type": "item", "collection": o.get("collection"),
                                   "number": o.get("number"), "bid": o.get("bid")})
                else:
                    oid = o.get("offer_id")
                    if not oid:
                        found = self._find_my_trait(o["collection_id"], o["model"], o["backdrop"], _d(o["bid"]))
                        if found:
                            oid = str(found.get("id") or "")
                    if oid:
                        self._call(self.partner.cancel_collection_offer, oid, retries=1)
                    o.update({"status": "cancelled", "resolved_ts": now})
                    self._journal({"event": "offer_cancelled", "offer_type": "trait", "collection": o.get("collection"),
                                   "model": o.get("model"), "backdrop": o.get("backdrop"), "bid": o.get("bid")})
            except FatalError as exc:
                self._journal({"event": "cancel_error", "offer_key": o.get("key"), "reason": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "cancel_error", "offer_key": o.get("key"), "reason": str(exc)})

    def _summary(self, now: float, final_wallet: dict | None = None) -> dict:
        s = self.state
        offers = list(s["offers"].values())
        positions = list(s["positions"].values())
        sold = [p for p in positions if p.get("status") == "sold"]
        open_pos = [p for p in positions if p.get("status") not in ("sold", "closed_unconfirmed")]
        realized = sum((_d(p.get("pnl")) for p in sold), Decimal("0"))
        fees = sum((OFFER_FEE for _ in offers), Decimal("0")) + sum(
            (_d(p.get("exit_price") or 0) * FEE for p in sold), Decimal("0"))
        w = final_wallet or {}
        bal = _d(w.get("balance") or (s.get("last_wallet") or {}).get("balance") or 0)
        frozen = _d(w.get("frozen_funds") or (s.get("last_wallet") or {}).get("frozen") or 0)
        marked = bal + frozen + sum((_d(p.get("cost")) for p in open_pos), Decimal("0"))
        return {
            "campaign_started_ts": s.get("started_ts"), "finished_ts": now,
            "mode": "LIVE" if self.cfg.live else "DRY-RUN",
            "halted": bool(s.get("halted")), "halt_reason": s.get("halt_reason"),
            "budget": str(self.cfg.budget),
            "baseline_total": s.get("baseline_total"),
            "final_balance": str(bal), "final_frozen": str(frozen),
            "marked_equity": str(marked),
            "equity_delta": str((marked - _d(s.get("baseline_total"))).quantize(TICK)) if s.get("baseline_total") else None,
            "offers_total": len(offers),
            "offers_by_status": {st: sum(1 for o in offers if o.get("status") == st)
                                 for st in sorted({o.get("status") for o in offers})},
            "offers_accepted": sum(1 for o in offers if o.get("status") == "accepted" or o.get("key") in {p.get("source_key") for p in positions}),
            "positions_sold": len(sold), "positions_open": len(open_pos),
            "realized_pnl": str(realized.quantize(TICK)),
            "fees_paid_est": str(fees.quantize(TICK)),
            "sold": [{"nft_id": p.get("nft_id"), "collection": p.get("collection"), "number": p.get("number"),
                      "cost": p.get("cost"), "exit": p.get("exit_price"), "pnl": p.get("pnl")} for p in sold],
            "open_positions": [{"nft_id": p.get("nft_id"), "collection": p.get("collection"),
                                "number": p.get("number"), "cost": p.get("cost"),
                                "listed_price": p.get("listed_price"), "status": p.get("status")} for p in open_pos],
            "active_offers": [{"key": o.get("key"), "type": o.get("type"), "collection": o.get("collection"),
                               "bid": o.get("bid"), "offer_id": o.get("offer_id")}
                              for o in offers if o.get("status") == "active"],
        }

    def finalize(self) -> None:
        s = self.state
        if s.get("finalized"):
            return
        now = self.clock()
        if self.cfg.live:
            self._cancel_active_offers(now)
            # make sure every open owned position is listed
            try:
                owned_resp = self._call(self.partner.owned_nfts, limit=100, retries=1) or {}
                owned = {str(x.get("id")): x for x in owned_resp.get("nfts") or [] if x.get("id")}
                for nid, pos in s["positions"].items():
                    if pos.get("status") in ("sold", "closed_unconfirmed"):
                        continue
                    if nid not in owned:
                        continue
                    if pos.get("status") == "unlisted" or str(owned[nid].get("status") or "").lower() == "unlisted":
                        try:
                            self._list_position(pos, nid, now)
                        except Exception as exc:  # noqa: BLE001
                            self._journal({"event": "finalize_list_error", "nft_id": nid, "reason": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._journal({"event": "finalize_owned_error", "reason": str(exc)})
        final_wallet = {}
        try:
            final_wallet = self._call(self.partner.wallet, retries=1) or {}
        except Exception as exc:  # noqa: BLE001
            self._journal({"event": "finalize_wallet_error", "reason": str(exc)})
        summary = self._summary(now, final_wallet)
        out_dir = self.state_path.parent
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        (out_dir / f"live_report-{stamp}.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        lines = [
            "LIVE CAMPAIGN REPORT",
            f"mode: {summary['mode']}  halted: {summary['halted']} {summary['halt_reason'] or ''}",
            f"budget: {summary['budget']} GRAM  baseline: {summary['baseline_total']}  "
            f"final balance: {summary['final_balance']}  frozen: {summary['final_frozen']}",
            f"marked equity: {summary['marked_equity']}  delta: {summary['equity_delta']}",
            f"offers: {summary['offers_total']} {summary['offers_by_status']}",
            f"accepted: {summary['offers_accepted']}  sold: {summary['positions_sold']}  "
            f"open positions: {summary['positions_open']}",
            f"realized PnL: {summary['realized_pnl']} GRAM  fees est: {summary['fees_paid_est']} GRAM",
            "active offers at end: " + (", ".join(
                f"{o['type']} {o['collection']} {o['bid']}" for o in summary["active_offers"]) or "none"),
            "open positions: " + (", ".join(
                f"{p['collection']} #{p['number']} cost {p['cost']} listed {p['listed_price']} ({p['status']})"
                for p in summary["open_positions"]) or "none"),
        ]
        text = "\n".join(lines)
        (out_dir / f"live_report-{stamp}.txt").write_text(text + "\n", encoding="utf-8")
        self._journal({"event": "campaign_final", "summary": summary})
        self.notify("LIVE финал: " + " | ".join(lines[1:7]))
        s["finalized"] = True
        s["finished_ts"] = now
        self._save()
        print(text)


# ---- notifications ----------------------------------------------------------
def make_notifier(enabled: bool = True):
    bot_token = ""
    try:
        if BOT_TOKEN_FILE.exists():
            bot_token = BOT_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        bot_token = ""
    chat_ids: list[int] = []
    try:
        raw = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
        chat_ids = [int(x) for x in raw] if isinstance(raw, list) else []
    except Exception:  # noqa: BLE001
        chat_ids = []

    def _send(text: str) -> None:
        if not enabled or not bot_token or not chat_ids:
            return
        body = json.dumps({"chat_id": chat_ids[0], "text": text[:3900],
                           "disable_web_page_preview": True}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/sendMessage", data=body,
            headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
        except Exception as exc:  # noqa: BLE001
            print("telegram notify failed:", exc, flush=True)

    return _send


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.live_campaign",
                                 description="Controlled Portals live offers campaign (dry-run by default)")
    ap.add_argument("--budget", type=float, default=17.0, help="max total exposure in GRAM")
    ap.add_argument("--until", default="", help="stop time local, e.g. 2027-01-02T10:00")
    ap.add_argument("--not-before", default="", help="do not place offers before this local time")
    ap.add_argument("--poll", type=float, default=20.0)
    ap.add_argument("--rps", type=float, default=1.0, help="Partner API requests/sec (free=1)")
    ap.add_argument("--db", default=str(ROOT / "data" / "giftflip_bot_day.db"))
    ap.add_argument("--state", default=str(STATE_FILE))
    ap.add_argument("--journal", default=str(JOURNAL_FILE))
    ap.add_argument("--max-loss-gram", type=float, default=5.0)
    ap.add_argument("--max-active-offers", type=int, default=3)
    ap.add_argument("--cycles", type=int, default=0, help="stop after N cycles (testing)")
    ap.add_argument("--live", action="store_true", help="send POST requests (needs --confirm)")
    ap.add_argument("--confirm", action="store_true", help="explicit confirmation for live mode")
    ap.add_argument("--no-notify", action="store_true")
    args = ap.parse_args(argv)
    if args.live and not args.confirm:
        ap.error("--live requires --confirm")
    now = time.time()
    until_ts = parse_local_dt(args.until) if args.until else now + 8 * 3600
    not_before_ts = parse_local_dt(args.not_before) if args.not_before else now
    cfg = CampaignConfig(
        budget=Decimal(str(args.budget)), until_ts=until_ts, not_before_ts=not_before_ts,
        poll_interval=args.poll, min_interval=max(0.2, 1.0 / max(0.1, args.rps)),
        max_active_offers=args.max_active_offers, max_loss_gram=Decimal(str(args.max_loss_gram)),
        live=bool(args.live), cycles=args.cycles, db_path=args.db, state_path=args.state,
        journal_path=args.journal, notify_enabled=not args.no_notify,
    )
    token = load_partner_token()
    partner = PortalsPartner(token, timeout=25.0, min_interval=cfg.min_interval)
    public = PortalsPublic()
    camp = LiveCampaign(cfg, partner, public=public)
    return camp.run()


if __name__ == "__main__":
    raise SystemExit(main())
