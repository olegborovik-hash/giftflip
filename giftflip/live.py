"""Live execution for the Portals Partner API (dry-run by default).

DEFAULT IS DRY-RUN: nothing is bought, listed or offered unless BOTH
  * partner token is present  (env PORTALS_PARTNER_TOKEN or .secrets/portals_partner_token.txt)
  * command line has --live AND --confirm
are given. Without them this module only checks the market and prints the plan.

Modes:
  * candidates (default): buy pair-gap lots with an explicit price cap, then list at target.
      --fast   skip the public pre-check in live mode: the buy call itself carries the price
               cap, so one network round-trip is saved per candidate;
      batch    live buys are sent as ONE POST /nfts call for all selected lots (up to 50);
  * --offers FILE: place individual offers (fast path: 1 request per offer; 0.01 GRAM fee,
      funds are frozen; seller accepts -> gift becomes yours);
  * --manage: step-down for positions listed by this bot: if a lot is still listed after
      30/90/180 min, lower the price by 5/10/15% (each step is a single list call); if the
      lot is no longer listed -> journal "sold_or_gone".

Speed notes: Partner API plans are limited by requests/second (free 1 rps, paid 5/20 rps).
PortalsPartner(min_interval=1/rps) throttles calls; pass --rps 5 or 20 for a paid plan.
Everything is appended to data/live_journal.jsonl (no secrets are written).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from .portals import PortalsPublic
from .portals_partner import PartnerError, PortalsPartner

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / ".secrets" / "portals_partner_token.txt"
DEFAULT_JOURNAL = ROOT / "data" / "live_journal.jsonl"
FEE = Decimal("0.02")
TICK = Decimal("0.01")
MIN_OFFER = Decimal("0.5")
MAX_OFFER = Decimal("100000")
STEP_STEPS = ((30.0, 0.05), (90.0, 0.10), (180.0, 0.15))  # (age minutes, price cut)


def load_partner_token() -> str | None:
    tok = os.environ.get("PORTALS_PARTNER_TOKEN")
    if tok:
        return tok.strip()
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text(encoding="utf-8").strip() or None
    return None


def load_candidates(path: str | Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data.get("opportunities") if isinstance(data, dict) else data
    out = []
    for r in rows or []:
        nft_id = r.get("nft_id") or r.get("f1_nft_id") or r.get("id")
        entry = r.get("entry", r.get("f1"))
        exit_ask = r.get("exit_ask", r.get("f2"))
        if not nft_id or entry is None or exit_ask is None:
            continue
        try:
            entry_d = Decimal(str(entry))
            exit_d = Decimal(str(exit_ask)) - TICK if r.get("f2") is not None else Decimal(str(exit_ask))
        except Exception:  # noqa: BLE001
            continue
        item = {
            "nft_id": nft_id,
            "entry": entry_d,
            "exit_ask": exit_d,
            "collection": r.get("collection", "?"),
            "model": r.get("model", "?"),
            "backdrop": r.get("backdrop", "?"),
        }
        if r.get("accept_offer_id"):
            item["accept_offer_id"] = str(r["accept_offer_id"])
        if r.get("collection_id"):
            item["collection_id"] = str(r["collection_id"])
        out.append(item)
    return out


def load_offers(path: str | Path) -> list[dict]:
    """Loads offers from JSON: list or {"offers": [...]}, each {nft_id, offer_price|price}."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data.get("offers") if isinstance(data, dict) else data
    out = []
    for r in rows or []:
        nft_id = r.get("nft_id") or r.get("id")
        price = r.get("offer_price", r.get("price"))
        if not nft_id or price is None:
            continue
        try:
            price_d = Decimal(str(price)).quantize(TICK, rounding=ROUND_DOWN)
        except Exception:  # noqa: BLE001
            continue
        if price_d < MIN_OFFER or price_d > MAX_OFFER:
            continue
        out.append({
            "nft_id": nft_id, "offer_price": price_d,
            "collection": r.get("collection", "?"),
            "expiration_days": int(r.get("expiration_days") or 1),
        })
    return out


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def evaluate(c: dict, target: Decimal, max_gap_ratio: Decimal) -> dict | None:
    entry, exit_ask = _d(c["entry"]), _d(c["exit_ask"])
    if entry <= 0 or exit_ask <= 0:
        return None
    expected = exit_ask * (Decimal(1) - FEE) - entry
    if expected < target:
        return None
    if exit_ask > entry * max_gap_ratio:
        return None
    return {**c, "entry": entry, "exit_ask": exit_ask, "expected_net": expected}


def _fmt_money(d: Decimal) -> str:
    return str(d.quantize(TICK, rounding=ROUND_DOWN))


def _journal(path, rec: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **rec}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def _read_journal(path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def check_available(public: PortalsPublic, nft_id: str, max_price: Decimal) -> tuple[bool, str]:
    """Re-check via public API right before buying: still listed and price <= max_price."""
    try:
        it = public.nft(nft_id)
    except Exception as exc:  # noqa: BLE001
        return False, f"public_api_error: {exc}"
    if it.get("status") not in (None, "listed"):
        return False, f"status={it.get('status')}"
    try:
        price = Decimal(str(it.get("price")))
    except Exception:  # noqa: BLE001
        return False, "no_price"
    if price > max_price:
        return False, f"price_changed {price}>{max_price}"
    return True, f"listed at {price}"


def _partner(token: str | None, partner: PortalsPartner | None, rps: float) -> PortalsPartner:
    if partner is not None:
        return partner
    interval = (1.0 / rps) if rps and rps > 0 else 0.0
    return PortalsPartner(token or "", min_interval=interval)


def run(
    candidates: list[dict],
    *,
    live: bool = False,
    confirm: bool = False,
    token: str | None = None,
    public: PortalsPublic | None = None,
    partner: PortalsPartner | None = None,
    target: Decimal = Decimal("1.0"),
    max_gap_ratio: Decimal = Decimal("1.5"),
    max_budget: Decimal = Decimal("50"),
    max_positions: int = 3,
    journal_path: Path = DEFAULT_JOURNAL,
    do_list: bool = True,
    precheck: bool = True,
    rps: float = 1.0,
    max_per_collection: int = 2,
    daily_budget: Decimal | None = None,
    reserve_pct: float = 0.0,
    daily_loss_stop_pct: float = 0.0,
    max_api_errors: int = 3,
) -> list[dict]:
    """Evaluate candidates and either print the plan (dry-run) or execute it (live).

    Live buys are batched: all selected lots go in ONE partner.buy_nfts call with price caps.
    With precheck=False the public pre-check is skipped in live mode (saves a round-trip;
    the price cap in the buy request protects against price changes).
    """
    if live and not confirm:
        raise RuntimeError("live mode requires explicit confirm=True (--confirm)")
    if live and not (partner or token):
        raise RuntimeError("live mode requires partner token (PORTALS_PARTNER_TOKEN / .secrets file)")
    public = public or PortalsPublic()
    if live and partner is None:
        partner = _partner(token, None, rps)

    # ---- risk state from the journal: active positions, per-collection cap, daily spend ----
    state = _active_listings(Path(journal_path))
    active = [s for s in state.values() if s.get("active")]
    existing_positions = len(active)
    per_col_existing: dict[str, int] = {}
    for s in active:
        c = s.get("collection") or "?"
        per_col_existing[c] = per_col_existing.get(c, 0) + 1
    day_start = time.time() - 86400
    used_today = Decimal("0")
    for rec in _read_journal(journal_path):
        if rec.get("result") in ("bought", "bought_listed") and _parse_ts(rec.get("ts")) >= day_start:
            try:
                used_today += Decimal(str(rec.get("entry") or 0))
            except Exception:  # noqa: BLE001
                pass
    slots = max(0, max_positions - existing_positions)
    balance = None
    if live and partner is not None:
        try:
            w = partner.wallet()
            if isinstance(w, dict) and w.get("balance") is not None:
                balance = Decimal(str(w["balance"]))
        except Exception:  # noqa: BLE001
            balance = None
    if daily_loss_stop_pct > 0:
        loss_today = Decimal("0")
        for rec in _read_journal(journal_path):
            if _parse_ts(rec.get("ts")) >= day_start and rec.get("pnl") is not None:
                try:
                    loss_today += Decimal(str(rec["pnl"]))
                except Exception:  # noqa: BLE001
                    pass
        capital_ref = balance if balance is not None else max_budget
        if loss_today <= -(capital_ref * Decimal(str(daily_loss_stop_pct)) / Decimal("100")):
            _journal(journal_path, {"kind": "risk", "event": "daily_loss_stop",
                                    "pnl_today": str(loss_today), "mode": "live" if live else "dry_run"})
            return []
    daily_cap = max_budget if daily_budget is None else daily_budget
    spendable = max_budget
    if reserve_pct > 0:
        capital_ref = balance if balance is not None else max_budget
        spendable = max(Decimal("0"), capital_ref - capital_ref * Decimal(str(reserve_pct)) / Decimal("100"))
    budget_left = max(Decimal("0"), min(max_budget, spendable, daily_cap - used_today))

    # ---- select candidates (budget + positions + per-collection cap + optional pre-check) ----
    selected: list[dict] = []
    results: list[dict] = []
    selected_col: dict[str, int] = {}
    spent_planned = Decimal("0")
    for c in candidates:
        ev = evaluate(c, target, max_gap_ratio)
        if ev is None:
            continue
        if len(selected) >= slots:
            break
        if per_col_existing.get(ev["collection"], 0) + selected_col.get(ev["collection"], 0) >= max_per_collection:
            continue
        if spent_planned + ev["entry"] > budget_left:
            continue
        rec = {
            "nft_id": ev["nft_id"], "collection": ev["collection"], "model": ev["model"],
            "backdrop": ev["backdrop"], "entry": str(ev["entry"]), "exit_ask": str(ev["exit_ask"]),
            "expected_net": str(ev["expected_net"]), "mode": "live" if live else "dry_run",
        }
        if precheck:
            ok, why = check_available(public, ev["nft_id"], ev["entry"])
            rec["available"] = ok
            rec["availability"] = why
            if not ok:
                rec["result"] = "skipped"
                _journal(journal_path, rec)
                results.append(rec)
                continue
        else:
            rec["available"] = None
            rec["availability"] = "fast: price cap in buy request"
        rec["_ev"] = ev
        selected.append(rec)
        selected_col[ev["collection"]] = selected_col.get(ev["collection"], 0) + 1
        spent_planned += ev["entry"]

    if not live:
        for rec in selected:
            ev = rec.pop("_ev")
            rec["result"] = "planned"
            _journal(journal_path, rec)
            results.append(rec)
        return results

    if not selected:
        return results

    # ---- LIVE: one batched buy with price caps, then list each bought lot ----
    nft_details = [{"id": rec["_ev"]["nft_id"], "price": _fmt_money(rec["_ev"]["entry"])} for rec in selected]
    try:
        resp = partner.buy_nfts(nft_details)
    except PartnerError as exc:
        for rec in selected:
            ev = rec.pop("_ev")
            rec["result"] = f"buy_error: {exc}"
            _journal(journal_path, rec)
            results.append(rec)
        return results

    by_id: dict[str, dict] = {}
    for pr in (resp or {}).get("purchase_results", []):
        if pr.get("id"):
            by_id[pr["id"]] = pr
    totals = {k: resp.get(k) for k in ("total_purchased", "total_failed", "total_spent") if isinstance(resp, dict)}
    bought: list[tuple[dict, dict]] = []
    for rec in selected:
        ev = rec.pop("_ev")
        pr = by_id.get(ev["nft_id"], {})
        ok = pr.get("status") == "success"
        rec["buy_response"] = totals
        if not ok:
            rec["result"] = "buy_failed"
            _journal(journal_path, rec)
            results.append(rec)
            continue
        rec["result"] = "bought"
        results.append(rec)  # placeholder: final result is set after listing
        bought.append((rec, ev))
    if do_list and bought:
        # list bought lots in parallel; the partner client throttles starts by min_interval (1/rps)
        halt = {"flag": False, "errors": 0}

        def _auth_error(msg: str) -> bool:
            return any(x in msg for x in ("401", "403", "READ_ONLY", "BANNED", "FREE_PLAN", "INVALID_KEY"))

        def _list_one(pair):
            rec, ev = pair
            if halt["flag"]:
                return rec, "halted_api_errors", None
            try:
                if ev.get("accept_offer_id"):
                    # crossed book: instantly sell into the matched collection offer
                    partner.accept_collection_offer(ev["accept_offer_id"], _fmt_money(ev["exit_ask"]), [ev["nft_id"]])
                    return rec, "bought_accepted", _fmt_money(ev["exit_ask"])
                partner.list_nft(ev["nft_id"], price=_fmt_money(ev["exit_ask"]))
                return rec, "bought_listed", _fmt_money(ev["exit_ask"])
            except PartnerError as exc:
                msg = str(exc)
                halt["errors"] += 1
                if _auth_error(msg) or halt["errors"] >= max(1, max_api_errors):
                    halt["flag"] = True
                return rec, f"bought_list_error: {exc}", None

        with ThreadPoolExecutor(max_workers=min(5, len(bought)), thread_name_prefix="gf-list") as ex:
            for rec, result, list_price in ex.map(_list_one, bought):
                rec["result"] = result
                if list_price:
                    rec["list_price"] = list_price
        if halt["flag"]:
            _journal(journal_path, {"kind": "risk", "event": "halted_api_errors",
                                    "errors": halt["errors"], "mode": "live" if live else "dry_run"})
    for rec, _ev in bought:
        _journal(journal_path, rec)
    return results


def run_offers(
    offers: list[dict],
    *,
    live: bool = False,
    confirm: bool = False,
    token: str | None = None,
    partner: PortalsPartner | None = None,
    journal_path: Path = DEFAULT_JOURNAL,
    rps: float = 1.0,
    max_offers: int = 20,
    max_budget: Decimal = Decimal("50"),
    reserve_pct: float = 0.0,
    max_api_errors: int = 3,
) -> list[dict]:
    """Places individual offers (one request each: Partner API has no bulk single-offer call).

    Dry-run journals 'offer_planned'; live calls partner.create_offer(nft_id, price, days).
    Each offer freezes its price + 0.01 GRAM fee on the balance until cancelled/accepted.
    """
    if live and not confirm:
        raise RuntimeError("live mode requires explicit confirm=True (--confirm)")
    if live and not (partner or token):
        raise RuntimeError("live mode requires partner token (PORTALS_PARTNER_TOKEN / .secrets file)")
    if live and partner is None:
        partner = _partner(token, None, rps)
    balance = None
    if live and partner is not None:
        try:
            w = partner.wallet()
            if isinstance(w, dict) and w.get("balance") is not None:
                balance = Decimal(str(w["balance"]))
        except Exception:  # noqa: BLE001
            balance = None
    capital = balance if balance is not None else max_budget
    spendable = capital
    if reserve_pct > 0:
        spendable = max(Decimal("0"), capital - capital * Decimal(str(reserve_pct)) / Decimal("100"))
    budget_left = max(Decimal("0"), min(max_budget, spendable))
    targets: list[dict] = []
    skipped: list[dict] = []
    for o in offers[:max_offers]:
        price = _d(o["offer_price"])
        cost = price + Decimal("0.01")  # offer price frozen + 0.01 GRAM fee
        rec0 = {
            "kind": "offer", "nft_id": o["nft_id"], "collection": o.get("collection", "?"),
            "offer_price": _fmt_money(price), "mode": "live" if live else "dry_run",
        }
        if cost > budget_left:
            rec0["result"] = "skipped_budget"
            skipped.append(rec0)
            continue
        budget_left -= cost
        targets.append(o)
    halt = {"flag": False, "errors": 0}

    def _auth_error(msg: str) -> bool:
        return any(x in msg for x in ("401", "403", "READ_ONLY", "BANNED", "FREE_PLAN", "INVALID_KEY"))

    def _place(o):
        rec = {
            "kind": "offer", "nft_id": o["nft_id"], "collection": o.get("collection", "?"),
            "offer_price": _fmt_money(_d(o["offer_price"])), "mode": "live" if live else "dry_run",
        }
        if not live:
            rec["result"] = "offer_planned"
            return rec
        if halt["flag"]:
            rec["result"] = "halted_api_errors"
            return rec
        try:
            partner.create_offer(o["nft_id"], _fmt_money(_d(o["offer_price"])), int(o.get("expiration_days") or 1))
            rec["result"] = "offer_placed"
        except PartnerError as exc:
            msg = str(exc)
            halt["errors"] += 1
            if _auth_error(msg) or halt["errors"] >= max(1, max_api_errors):
                halt["flag"] = True
            rec["result"] = f"offer_error: {exc}"
        return rec

    if not live:
        out = [_place(o) for o in targets]
    else:
        # starts are staggered by the partner client throttle (1/rps free; parallel on 5/20 rps plans)
        with ThreadPoolExecutor(max_workers=min(5, max(1, len(targets))), thread_name_prefix="gf-offer") as ex:
            out = list(ex.map(_place, targets))
    for rec in out + skipped:
        _journal(journal_path, rec)
    return out + skipped


def best_broad_bid(partner, collection_id: str, fee: Decimal = Decimal("0.02")) -> dict | None:
    """Highest active BROAD collection bid available now; net = amount * (1 - fee).
    Used to compare BID_EXIT (instant sale into a bid) with ASK_EXIT (wait for a buyer)."""
    data = partner.collection_offers(collection_id, scope="broad", limit=20) or {}
    best = None
    for o in data.get("offers") or []:
        if o.get("status") not in (None, "pending"):
            continue
        try:
            if int(o.get("available_nfts") or 0) <= 0:
                continue
            amt = Decimal(str(o.get("amount") or 0))
        except Exception:  # noqa: BLE001
            continue
        if amt <= 0:
            continue
        net = amt * (Decimal(1) - fee)
        if best is None or amt > best["amount"]:
            best = {"offer_id": o.get("id"), "amount": amt, "net": net}
    return best


def _active_listings(journal_path: Path) -> dict[str, dict]:
    """Latest state of positions listed by this bot: nft_id -> {exit_ask, last_price, listed_ts}."""
    state: dict[str, dict] = {}
    for rec in _read_journal(journal_path):
        if rec.get("kind") == "offer":
            continue
        nid = rec.get("nft_id")
        if not nid:
            continue
        if rec.get("result") == "bought_listed":
            state[nid] = {
                "nft_id": nid, "exit_ask": Decimal(str(rec.get("exit_ask"))),
                "entry": Decimal(str(rec.get("entry"))) if rec.get("entry") is not None else None,
                "last_price": Decimal(str(rec.get("list_price") or rec.get("exit_ask"))),
                "listed_ts": _parse_ts(rec.get("ts")), "collection": rec.get("collection") or "?",
                "steps_done": 0, "active": True,
            }
        elif nid in state and rec.get("event") == "step_down":
            state[nid]["last_price"] = Decimal(str(rec.get("new_price")))
            state[nid]["steps_done"] = int(rec.get("step", state[nid]["steps_done"]))
        elif nid in state and rec.get("event") in ("sold_or_gone",):
            state[nid]["active"] = False
    return state


def _parse_ts(ts) -> float:
    if isinstance(ts, (int, float)):
        return float(ts)
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return time.time()


def manage_positions(
    public: PortalsPublic,
    partner: PortalsPartner | None = None,
    *,
    journal_path: Path = DEFAULT_JOURNAL,
    live: bool = False,
    confirm: bool = False,
    token: str | None = None,
    now: float | None = None,
    steps: tuple[tuple[float, float], ...] = STEP_STEPS,
    stop_loss_pct: float = 0.0,
) -> list[dict]:
    """Step-down management for lots listed by this bot (uses only journal + public API in dry-run).

    Steps: after `age` minutes with no sale, lower the price by `cut` (5% / 10% / 15%).
    Note: assumes POST /nfts/{id}/list updates the listing price of an owned lot (docs);
    verify on the first live pilot. Dry-run prints the plan without any partner calls.
    """
    if live and not confirm:
        raise RuntimeError("live mode requires explicit confirm=True (--confirm)")
    if live and not (partner or token):
        raise RuntimeError("live mode requires partner token (PORTALS_PARTNER_TOKEN / .secrets file)")
    if live and partner is None:
        partner = _partner(token, None, 1.0)
    now = now if now is not None else time.time()
    state = _active_listings(Path(journal_path))
    out: list[dict] = []
    for nid, st in state.items():
        if not st.get("active"):
            continue
        try:
            it = public.nft(nid)
        except Exception as exc:  # noqa: BLE001
            out.append({"nft_id": nid, "result": f"public_error: {exc}"})
            continue
        if it.get("status") not in (None, "listed", "owned"):
            rec = {"kind": "manage", "nft_id": nid, "event": "sold_or_gone",
                   "status": str(it.get("status")), "mode": "live" if live else "dry_run"}
            if live:
                _journal(journal_path, rec)
            out.append(rec)
            continue
        age_min = (now - st["listed_ts"]) / 60.0
        # stop-loss: if the pair floor fell more than stop_loss_pct below entry, try to exit at
        # the current floor (cannot guarantee a fill: NFT may keep falling or have no buyers)
        stop_pct = Decimal(str(stop_loss_pct or 0))
        if stop_pct > 0 and st.get("entry"):
            floor_now = None
            try:
                full = public.nft(nid)
                cid = full.get("collection_id")
                if cid and hasattr(public, "pair_listings"):
                    from .portals import parse_pair
                    m, b = parse_pair(full)
                    resp = public.pair_listings(cid, m, b, limit=10)
                    asks = [
                        Decimal(str(x.get("price"))) for x in resp.get("results", [])
                        if x.get("status") in (None, "listed") and x.get("id") != nid
                        and Decimal(str(x.get("price") or 0)) > 0
                    ]
                    if asks:
                        floor_now = min(asks)
            except Exception:  # noqa: BLE001
                floor_now = None
            entry = Decimal(str(st["entry"]))
            if floor_now is not None and floor_now < entry * (Decimal(1) - stop_pct / Decimal("100")):
                new_price = max(TICK, (floor_now - TICK).quantize(TICK, rounding=ROUND_DOWN))
                rec = {"kind": "manage", "nft_id": nid, "event": "stop_loss", "age_min": round(age_min, 1),
                       "entry": _fmt_money(entry), "floor": _fmt_money(floor_now),
                       "new_price": _fmt_money(new_price), "mode": "live" if live else "dry_run"}
                if not live:
                    rec["result"] = "would_stop_loss"
                    out.append(rec)
                    continue
                try:
                    partner.list_nft(nid, price=_fmt_money(new_price))
                    rec["result"] = "stop_loss_listed"
                except PartnerError as exc:
                    rec["result"] = f"stop_loss_error: {exc}"
                _journal(journal_path, rec)
                out.append(rec)
                continue
        # next step not yet applied
        nxt = None
        for idx, (mins, cut) in enumerate(steps):
            if idx < st["steps_done"]:
                continue
            if age_min >= mins:
                nxt = (idx, mins, cut)
            break
        if nxt is None:
            out.append({"nft_id": nid, "result": "hold", "age_min": round(age_min, 1),
                        "price": _fmt_money(st["last_price"])})
            continue
        idx, mins, cut = nxt
        new_price = (st["exit_ask"] * (Decimal(1) - Decimal(str(cut)))).quantize(TICK, rounding=ROUND_DOWN)
        rec = {"kind": "manage", "nft_id": nid, "event": "step_down", "step": idx + 1, "cut": cut,
               "age_min": round(age_min, 1), "new_price": _fmt_money(new_price),
               "mode": "live" if live else "dry_run"}
        if not live:
            rec["result"] = "would_step_down"
            out.append(rec)
            continue
        try:
            partner.list_nft(nid, price=_fmt_money(new_price))
            rec["result"] = "step_down_done"
        except PartnerError as exc:
            rec["result"] = f"step_down_error: {exc}"
        _journal(journal_path, rec)
        out.append(rec)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.live", description="Portals live execution (dry-run by default)")
    ap.add_argument("--candidates", help="scan JSON or list of {nft_id, entry, exit_ask}")
    ap.add_argument("--offers", help="JSON with offers: {nft_id, offer_price}")
    ap.add_argument("--manage", action="store_true", help="step-down management for listed positions")
    ap.add_argument("--target", type=float, default=1.0)
    ap.add_argument("--max-gap-ratio", type=float, default=1.5)
    ap.add_argument("--max-budget", type=float, default=50.0, help="max GRAM to spend in this run")
    ap.add_argument("--max-positions", type=int, default=3, help="max concurrent positions incl. existing from journal")
    ap.add_argument("--max-per-collection", type=int, default=2)
    ap.add_argument("--daily-budget", type=float, default=0.0, help="max GRAM spent per 24h (0 = same as max-budget)")
    ap.add_argument("--reserve-pct", type=float, default=25.0, help="free GRAM reserve kept untouched, %% of capital")
    ap.add_argument("--daily-loss-stop", type=float, default=5.0, help="stop buying if realized PnL today <= -X%% of capital")
    ap.add_argument("--stop-loss-pct", type=float, default=10.0, help="--manage: if pair floor drops X%% below entry, list at floor")
    ap.add_argument("--max-api-errors", type=int, default=3, help="halt execution after N partner API errors")
    ap.add_argument("--fast", action="store_true", help="skip public pre-check in live mode (price cap in buy)")
    ap.add_argument("--rps", type=float, default=1.0, help="partner API requests/sec (free=1, paid=5/20)")
    ap.add_argument("--live", action="store_true", help="actually buy/list/offer (requires --confirm + token)")
    ap.add_argument("--confirm", action="store_true", help="explicit confirmation for live mode")
    ap.add_argument("--journal", default=str(DEFAULT_JOURNAL))
    args = ap.parse_args(argv)
    token = load_partner_token()

    if args.manage:
        recs = manage_positions(PortalsPublic(), journal_path=Path(args.journal), live=args.live,
                                confirm=args.confirm, token=token, stop_loss_pct=args.stop_loss_pct)
        for r in recs:
            print("  ", r)
        return 0
    if args.offers:
        offers = load_offers(args.offers)
        print(f"offers loaded: {len(offers)} | mode: {'LIVE' if args.live else 'DRY-RUN'}")
        for r in run_offers(offers, live=args.live, confirm=args.confirm, token=token, rps=args.rps,
                            journal_path=Path(args.journal), max_budget=Decimal(str(args.max_budget)),
                            reserve_pct=args.reserve_pct, max_api_errors=args.max_api_errors):
            print(f"  {r['result']:28} {r['nft_id']} {r['collection']} offer {r['offer_price']} GRAM")
        return 0
    if not args.candidates:
        ap.error("one of --candidates / --offers / --manage is required")
    candidates = load_candidates(args.candidates)
    print(f"candidates loaded: {len(candidates)} | mode: {'LIVE' if args.live else 'DRY-RUN'}"
          + (" | fast (no pre-check)" if args.fast else ""))
    for r in run(
        candidates,
        live=args.live,
        confirm=args.confirm,
        token=token,
        target=Decimal(str(args.target)),
        max_gap_ratio=Decimal(str(args.max_gap_ratio)),
        max_budget=Decimal(str(args.max_budget)),
        max_positions=args.max_positions,
        journal_path=Path(args.journal),
        precheck=not args.fast,
        rps=args.rps,
        max_per_collection=args.max_per_collection,
        daily_budget=Decimal(str(args.daily_budget)) if args.daily_budget else None,
        reserve_pct=args.reserve_pct,
        daily_loss_stop_pct=args.daily_loss_stop,
        max_api_errors=args.max_api_errors,
    ):
        print(f"  {r['result']:22} {r['nft_id']} {r['collection']} {r['model']}/{r['backdrop']} "
              f"entry {r['entry']} exit {r['exit_ask']} exp {r['expected_net']} ({r['availability']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
