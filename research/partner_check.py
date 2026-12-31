"""Read-only check of the Portals Partner API key (GET endpoints only, no trades).

Usage:
  python research/partner_check.py

Token source: env PORTALS_PARTNER_TOKEN or .secrets/portals_partner_token.txt
(put the key from Portals mini app -> Partner API there yourself).

Prints: course, wallet balance, owned nfts, placed offers. Never prints the token.
Only GET endpoints are called, so it is safe for a read-only key (a new key can
only read until write access is enabled and 24 hours pass).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from giftflip.live import load_partner_token  # noqa: E402
from giftflip.portals import PortalsPublic  # noqa: E402
from giftflip.portals_partner import PartnerError, PortalsPartner  # noqa: E402


def _count_nfts(data) -> int | None:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("nfts", "items", "results", "owned_nfts"):
            val = data.get(key)
            if isinstance(val, list):
                return len(val)
    return None


def main() -> int:
    tok = load_partner_token()
    if not tok:
        print("NO PARTNER TOKEN.")
        print("Put the key from Portals mini app (Partner API page) into:")
        print("  .secrets/portals_partner_token.txt   (or env PORTALS_PARTNER_TOKEN)")
        print("The file is git-ignored; do NOT send the key in chat.")
        return 2

    print("token found: ...%s (len %d) — not printed in full" % (tok[-4:], len(tok)))
    try:
        cfg = PortalsPublic().market_config()
        print("course: 1 GRAM = $%s = %s RUB" % (cfg.get("usd_course"), cfg.get("rub_course")))
    except Exception as exc:  # noqa: BLE001
        print("public config failed:", exc)

    p = PortalsPartner(tok, min_interval=2.0)  # free plan is strict 1 req/s: 2 s avoids boundary 429
    checks = [
        ("wallet", lambda: p.wallet()),
        ("owned_nfts", lambda: p.owned_nfts(limit=50, offset=0)),
        ("placed_offers", lambda: {"offers": p.placed_offers(limit=100, offset=0)}),
    ]
    for name, fn in checks:
        try:
            try:
                data = fn()
            except PartnerError as exc:
                if exc.status != 429:
                    raise
                import time

                time.sleep(2.5)
                data = fn()
            if name == "placed_offers":
                print("placed_offers: %d" % len(data.get("offers") or []))
            elif name == "owned_nfts":
                cnt = _count_nfts(data)
                if cnt is not None:
                    print("owned_nfts: %d" % cnt)
                else:
                    print("owned_nfts: ok, keys=%s" % (list(data.keys())[:8] if isinstance(data, dict) else type(data).__name__))
            else:
                print("wallet:", json.dumps(data, ensure_ascii=False)[:500])
        except PartnerError as exc:
            print("%s -> PartnerError status=%s code=%s: %s" % (name, exc.status, exc.code, str(exc)[:200]))
            if exc.code == "PARTNER_FREE_PLAN_CONDITIONS":
                print("  hint: free plan needs account >7 days, a market/wallet action in 14 days, balance >= 10 GRAM")
            elif exc.code in ("PARTNER_READ_ONLY", "PARTNER_USER_BANNED"):
                print("  hint: write access is not active for this key (read-only until enabled + 24h)")
        except Exception as exc:  # noqa: BLE001
            print("%s -> %s: %s" % (name, type(exc).__name__, exc))

    print("NOTE: GET only; nothing was bought/sold/offered.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
