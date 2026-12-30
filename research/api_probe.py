"""Live probe of all documented APIs. Writes a report to docs/verification/api_probe_<date>.txt."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from curl_cffi import requests as creq

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "verification"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT = OUT_DIR / f"api_probe_{time.strftime('%Y%m%d-%H%M%S')}.txt"
lines: list[str] = []


def log(s: str) -> None:
    print(s)
    lines.append(s)


def probe(name: str, method: str, url: str, headers: dict | None = None, body=None, timeout: int = 20):
    try:
        r = creq.request(method, url, headers=headers or {}, json=body, impersonate="chrome", timeout=timeout)
        ct = (r.headers.get("content-type") or "")[:45]
        text = r.text or ""
        snippet = text[:160].replace("\n", " ")
        log(f"[{name}] {r.status_code} | {ct} | {len(text)}b | {snippet}")
        return r
    except Exception as exc:  # noqa: BLE001
        log(f"[{name}] ERROR {type(exc).__name__}: {str(exc)[:140]}")
        return None


P_HDR = {
    "accept": "application/json, text/plain, */*",
    "origin": "https://portals.tg",
    "referer": "https://portals.tg/",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}
P = "https://portal-market.com/api"

log("=" * 100)
log(f"API PROBE  {time.strftime('%Y-%m-%d %H:%M:%S')}")
log("=" * 100)
log("\n### PORTALS public API (portal-market.com/api)")

r = probe("portals.config", "GET", f"{P}/market/config", P_HDR)
r = probe("portals.volume", "GET", f"{P}/market/volume", P_HDR)
r = probe("portals.collections", "GET", f"{P}/collections?limit=3", P_HDR)
col_id = None
if r is not None and r.status_code == 200:
    try:
        col_id = r.json()["collections"][0]["id"]
    except Exception:  # noqa: BLE001
        pass
r = probe("portals.collection", "GET", f"{P}/collections/{col_id}", P_HDR) if col_id else None
r = probe("portals.metrics", "GET", f"{P}/collections/{col_id}/metrics?group_by=hour", P_HDR) if col_id else None
r = probe("portals.floors", "GET", f"{P}/collections/floors", P_HDR)
r = probe("portals.model_bg_floors", "GET", f"{P}/collections/models/backgrounds/floors?models=Ghost%20Rider,Ice%20Queen", P_HDR)
r = probe("portals.search", "GET", f"{P}/nfts/search?sort=price_asc&limit=2&offset=0&collection_id={col_id}", P_HDR) if col_id else None
nft_id = None
if r is not None and r.status_code == 200:
    try:
        nft_id = r.json()["results"][0]["id"]
    except Exception:  # noqa: BLE001
        pass
r = probe("portals.nft", "GET", f"{P}/nfts/{nft_id}", P_HDR) if nft_id else None
if nft_id:
    r = probe("portals.search_by_ids", "GET", f"{P}/nfts/search?ids={nft_id}&limit=1", P_HDR)
    r2 = probe("portals.offers_nft(noauth)", "GET", f"{P}/offers/nft/{nft_id}", P_HDR)
r = probe("portals.collection_offers_top(noauth)", "GET", f"{P}/collection-offers/{col_id}/top", P_HDR) if col_id else None
r = probe("portals.market_actions(noauth)", "GET", f"{P}/market/actions?limit=2", P_HDR)
r = probe("portals.leaderboard(noauth)", "GET", f"{P}/users/event/leaderboard", P_HDR)
r = probe("portals.nfts_stats", "GET", f"{P}/nfts/stats", P_HDR)
r = probe("portals.filters", "GET", f"{P}/collections/filters?collection_id={col_id}", P_HDR) if col_id else None

log("\n### PORTALS Partner API / docs")
r = probe("portals.partner_config(noauth)", "GET", "https://portal-market.com/partners/market/config", P_HDR)
r = probe("portals.openapi_api", "GET", "https://portal-market.com/api/partners.en.json", P_HDR)
r = probe("portals.openapi_docs", "GET", "https://docs.portals.tg/developers/api/partners.en.json", {})
r = probe("portals.llms_txt", "GET", "https://docs.portals.tg/llms.txt", {})
r = probe("portals.llms_full", "GET", "https://docs.portals.tg/llms-full.txt", {})
r = probe("portals.docs_api", "GET", "https://docs.portals.tg/developers/api/", {})
r = probe("portals.app_spa", "GET", "https://app.portals.tg/", {})
r = probe("portals.site", "GET", "https://portals.tg/", {})

log("\n### MRKT")
MRKT_HDR = {
    "accept": "application/json, text/plain, */*",
    "content-type": "application/json",
    "origin": "https://cdn.tgmrkt.io",
    "referer": "https://cdn.tgmrkt.io/",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}
probe("mrkt.feed(noauth)", "POST", "https://api.tgmrkt.io/api/v1/feed", MRKT_HDR, {"count": 20, "cursor": ""})
probe("mrkt.auth(noinitdata)", "POST", "https://api.tgmrkt.io/api/v1/auth", MRKT_HDR, {"data": "", "appId": None})
probe("mrkt.cdn", "GET", "https://cdn.tgmrkt.io/", {})
probe("mrkt.land", "GET", "https://mrkt.land/", {})
probe("mrkt.faq", "GET", "https://faq.mrkt.land/", {})
probe("mrkt.telegram_bot_page", "GET", "https://t.me/mrkt", {})

log("\n### TONNEL")
TONNEL_HDR = {
    "accept": "*/*",
    "content-type": "application/json",
    "origin": "https://market.tonnel.network",
    "referer": "https://market.tonnel.network/",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}
probe("tonnel.pageGifts", "POST", "https://gifts2.tonnel.network/api/pageGifts", TONNEL_HDR,
      {"page": 1, "limit": 5, "sort": json.dumps({"price": 1}),
       "filter": json.dumps({"asset": "TON", "price": {"$exists": True}}), "price_range": None, "user_auth": ""})
probe("tonnel.market", "GET", "https://market.tonnel.network/", {})
probe("tonnel.site", "GET", "https://tonnel.network/", {})

log("\n### GETGEMS / FRAGMENT")
probe("getgems.site", "GET", "https://getgems.io/", {})
probe("getgems.api_root", "GET", "https://api.getgems.io/", {})
probe("getgems.api_public", "GET", "https://api.getgems.io/public/api/", {})
probe("fragment.site", "GET", "https://fragment.com/", {})
probe("fragment.gifts", "GET", "https://fragment.com/gifts", {})

log("\n### TELEGRAM BOT API")
tok_file = ROOT / ".secrets" / "giftflip_bot_token.txt"
token = tok_file.read_text(encoding="utf-8").strip() if tok_file.exists() else ""
if token:
    r = probe("tg.getMe", "GET", f"https://api.telegram.org/bot{token}/getMe", {})
    if r is not None and r.status_code == 200:
        try:
            res = r.json()["result"]
            log(f"    -> bot: @{res.get('username')} id={res.get('id')}")
        except Exception:  # noqa: BLE001
            pass
else:
    log("[tg.getMe] token file missing")

log("\n### THIRD-PARTY")
probe("giftsniper.site", "GET", "https://giftsniper.com", {})
probe("habr.article", "GET", "https://habr.com/ru/articles/1086736/", {})
probe("kaggle.dataset_api", "HEAD", "https://www.kaggle.com/api/v1/datasets/download/ufosog/telegram-gifts-prices-and-confirmed-sales", {})

OUT.write_text("\n".join(lines), encoding="utf-8")
print("\nsaved:", OUT)
