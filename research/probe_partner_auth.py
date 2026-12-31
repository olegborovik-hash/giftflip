"""Safe capability probe: which Partner API trading endpoints exist and require auth.

Sends unauthenticated requests ONLY (no token, no side effects): every call must
return 401/403 without a partner key. No purchases/offers are created.
"""
import json
import urllib.error
import urllib.request

HEADERS = {
    "accept": "application/json, text/plain, */*",
    "content-type": "application/json",
    "origin": "https://portals.tg",
    "referer": "https://portals.tg/",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}

URLS = [
    ("GET", "https://portal-market.com/partners/wallet", None),
    ("GET", "https://portal-market.com/partners/offers/placed", None),
    ("GET", "https://portal-market.com/partners/nfts/owned", None),
    ("POST", "https://portal-market.com/partners/offers/", {"offer": {"nft_id": "probe", "offer_price": "1"}}),
    ("POST", "https://portal-market.com/partners/collection-offers/",
     {"collection_id": "probe", "amount": "1", "max_nfts": 1}),
    ("POST", "https://portal-market.com/partners/nfts", {"nft_details": [{"id": "probe", "price": "1"}]}),
    ("POST", "https://portal-market.com/partners/nfts/probe/list", {"price": "1"}),
    ("POST", "https://portal-market.com/partners/nfts/probe/unlist", {}),
]

for method, url, body in URLS:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=HEADERS)
    path = url.split("/partners", 1)[1]
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print(f"{method:5} {path:34} -> {r.status} {r.read()[:120]!r}")
    except urllib.error.HTTPError as exc:
        print(f"{method:5} {path:34} -> {exc.code} {exc.read()[:160].decode('utf-8', 'replace')}")
    except Exception as exc:  # noqa: BLE001
        print(f"{method:5} {path:34} -> ERR {type(exc).__name__}: {exc}")
