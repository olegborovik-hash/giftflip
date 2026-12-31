"""Live execution scaffold for Portals Partner API.

DEFAULT IS DRY-RUN: nothing is bought or listed unless BOTH
  * partner token is present  (env PORTALS_PARTNER_TOKEN or .secrets/portals_partner_token.txt)
  * command line has --live AND --confirm
are given. Without them this module only checks the market and prints the plan.

Safety limits (all configurable):
  * --max-budget   max total GRAM to spend on buys in one run (default 50)
  * --max-positions max concurrent buys (default 3)
  * --target       min expected net profit after 2% seller fee (default 1.0 GRAM; quality filter
                   from research/optimize_filters.py: EV real/fees positive on night + day DBs)
  * --max-gap-ratio exit_ask <= entry * ratio (default 1.5)
  * each buy is done via Partner API buy with explicit price limit (protects from price change)
  * after a successful buy the position is listed at exit_ask with 2% fee accounted
Everything is appended to data/live_journal.jsonl (no secrets are written).

Candidate source: a JSON file with a list or {"opportunities": [...]} (e.g. data/scan-*.json).
Each candidate needs: nft_id, entry (buy price), exit_ask (list price); optional collection/model/backdrop.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from .portals import PortalsPublic
from .portals_partner import PartnerError, PortalsPartner

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / ".secrets" / "portals_partner_token.txt"
DEFAULT_JOURNAL = ROOT / "data" / "live_journal.jsonl"
FEE = Decimal("0.02")
TICK = Decimal("0.01")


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
        out.append({
            "nft_id": nft_id,
            "entry": entry_d,
            "exit_ask": exit_d,
            "collection": r.get("collection", "?"),
            "model": r.get("model", "?"),
            "backdrop": r.get("backdrop", "?"),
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
) -> list[dict]:
    """Evaluate candidates and either print the plan (dry-run) or execute it (live)."""
    if live and not confirm:
        raise RuntimeError("live mode requires explicit confirm=True (--confirm)")
    if live and not (partner or token):
        raise RuntimeError("live mode requires partner token (PORTALS_PARTNER_TOKEN / .secrets file)")
    public = public or PortalsPublic()
    if live and partner is None:
        partner = PortalsPartner(token or "")

    spent = Decimal("0")
    positions = 0
    results: list[dict] = []
    for c in candidates:
        ev = evaluate(c, target, max_gap_ratio)
        if ev is None:
            continue
        if positions >= max_positions:
            break
        if spent + ev["entry"] > max_budget:
            continue
        ok, why = check_available(public, ev["nft_id"], ev["entry"])
        rec = {
            "nft_id": ev["nft_id"], "collection": ev["collection"], "model": ev["model"],
            "backdrop": ev["backdrop"], "entry": str(ev["entry"]), "exit_ask": str(ev["exit_ask"]),
            "expected_net": str(ev["expected_net"]), "mode": "live" if live else "dry_run",
            "available": ok, "availability": why,
        }
        if not ok:
            rec["result"] = "skipped"
            _journal(journal_path, rec)
            results.append(rec)
            continue
        if not live:
            rec["result"] = "planned"
            _journal(journal_path, rec)
            results.append(rec)
            continue

        # --- LIVE: buy with explicit price cap, then list ---
        try:
            resp = partner.buy_nfts([{"id": ev["nft_id"], "price": _fmt_money(ev["entry"])}])
        except PartnerError as exc:
            rec["result"] = f"buy_error: {exc}"
            _journal(journal_path, rec)
            results.append(rec)
            continue
        bought = False
        for pr in (resp or {}).get("purchase_results", []):
            if pr.get("id") == ev["nft_id"] and pr.get("status") == "success":
                bought = True
        rec["buy_response"] = {k: resp.get(k) for k in ("total_purchased", "total_failed", "total_spent") if isinstance(resp, dict)}
        if not bought:
            rec["result"] = "buy_failed"
            _journal(journal_path, rec)
            results.append(rec)
            continue
        spent += ev["entry"]
        positions += 1
        rec["result"] = "bought"
        if do_list:
            try:
                partner.list_nft(ev["nft_id"], price=_fmt_money(ev["exit_ask"]))
                rec["result"] = "bought_listed"
                rec["list_price"] = _fmt_money(ev["exit_ask"])
            except PartnerError as exc:
                rec["result"] = f"bought_list_error: {exc}"
        _journal(journal_path, rec)
        results.append(rec)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.live", description="Portals live execution (dry-run by default)")
    ap.add_argument("--candidates", required=True, help="scan JSON or list of {nft_id, entry, exit_ask}")
    ap.add_argument("--target", type=float, default=1.0)
    ap.add_argument("--max-gap-ratio", type=float, default=1.5)
    ap.add_argument("--max-budget", type=float, default=50.0, help="max GRAM to spend in this run")
    ap.add_argument("--max-positions", type=int, default=3)
    ap.add_argument("--live", action="store_true", help="actually buy/list (requires --confirm + token)")
    ap.add_argument("--confirm", action="store_true", help="explicit confirmation for live mode")
    ap.add_argument("--journal", default=str(DEFAULT_JOURNAL))
    args = ap.parse_args(argv)

    candidates = load_candidates(args.candidates)
    print(f"candidates loaded: {len(candidates)} | mode: {'LIVE' if args.live else 'DRY-RUN'}")
    for r in run(
        candidates,
        live=args.live,
        confirm=args.confirm,
        token=load_partner_token(),
        target=Decimal(str(args.target)),
        max_gap_ratio=Decimal(str(args.max_gap_ratio)),
        max_budget=Decimal(str(args.max_budget)),
        max_positions=args.max_positions,
        journal_path=Path(args.journal),
    ):
        print(f"  {r['result']:22} {r['nft_id']} {r['collection']} {r['model']}/{r['backdrop']} "
              f"entry {r['entry']} exit {r['exit_ask']} exp {r['expected_net']} ({r['availability']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
