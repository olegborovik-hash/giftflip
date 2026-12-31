"""Minimal public Portals API client (anonymous read access).

Endpoints used here work WITHOUT a token (checked live 2026-12-29):
  GET /collections
  GET /nfts/search
  GET /collections/models/backgrounds/floors
  GET /collections/{id}/metrics
  GET /market/config
  GET /market/volume

Trading (offers, listings) needs auth and is NOT implemented in this module.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://portal-market.com/api"
HEADERS = {
    "accept": "application/json, text/plain, */*",
    "origin": "https://portals.tg",
    "referer": "https://portals.tg/",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}


class PortalsError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class PortalsPublic:
    """Read-only client with per-path throttling (limits differ by endpoint)."""

    # delay=1.0 (1 req/s) is empirically FASTER than 0.55 (1.8 req/s): at 0.55 the API answers
    # with a 429 storm + retry sleeps (12 parallel searches: 42.9s vs 15.5s at 1.0).
    def __init__(self, delay: float = 1.0, timeout: float = 25.0):
        self.delay = delay
        self.timeout = timeout
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _throttle(self, path: str) -> None:
        # thread-safe: requests to the same path are started at least `delay` seconds apart,
        # while their responses are awaited concurrently (speeds up a 12-collection poll ~2x)
        with self._lock:
            last = self._last.get(path)
            if last is not None:
                left = self.delay - (time.monotonic() - last)
                if left > 0:
                    time.sleep(left)
            self._last[path] = time.monotonic()

    def _get(self, path: str, ordered: list[tuple[str, str]] | None = None) -> dict:
        query = urllib.parse.urlencode(ordered or [], quote_via=urllib.parse.quote)
        url = BASE + path + (f"?{query}" if query else "")
        last_err: Exception | None = None
        for attempt in range(5):
            self._throttle(path)
            req = urllib.request.Request(url, headers=HEADERS)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read()[:300].decode("utf-8", "replace")
                if exc.code == 429:
                    reset = exc.headers.get("x-ratelimit-reset")
                    try:
                        wait = float(reset) if reset else 0.0
                    except ValueError:
                        wait = 0.0
                    time.sleep(min(wait if wait > 0 else 2.0 * (attempt + 1), 15.0))
                    last_err = PortalsError(f"429 on {path}", 429)
                    continue
                if exc.code in (500, 502, 503, 504):
                    # transient Cloudflare/Portals 5xx: back off and retry (fewer engine errors)
                    last_err = PortalsError(f"{exc.code} on {path}: {body}", exc.code)
                    time.sleep(min(1.5 * (attempt + 1), 8.0))
                    continue
                raise PortalsError(f"{exc.code} on {path}: {body}", exc.code) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = exc
                time.sleep(1.5 * (attempt + 1))
        raise PortalsError(
            f"request failed after retries: {path}: {last_err}", getattr(last_err, "status", None)
        )

    # --- read endpoints ---------------------------------------------------
    def collections(self, limit: int = 100, offset: int = 0) -> list[dict]:
        data = self._get("/collections", [("limit", str(limit)), ("offset", str(offset))])
        return data.get("collections", [])

    def nfts_search(
        self,
        collection_id: str,
        limit: int = 50,
        offset: int = 0,
        sort: str = "price_asc",
    ) -> dict:
        # Parameter ORDER matters on this endpoint: sort must go first.
        ordered = [
            ("sort", sort),
            ("limit", str(limit)),
            ("offset", str(offset)),
            ("collection_id", collection_id),
        ]
        return self._get("/nfts/search", ordered)

    def search_by_ids(self, ids: list[str], limit: int | None = None) -> dict:
        if not ids:
            return {"results": []}
        n = limit if limit is not None else min(len(ids), 50)
        ordered = [("ids", ",".join(ids)), ("limit", str(n))]
        return self._get("/nfts/search", ordered)

    def pair_listings(
        self, collection_id: str, model: str, backdrop: str, limit: int = 10, offset: int = 0
    ) -> dict:
        ordered = [
            ("sort", "price_asc"),
            ("limit", str(limit)),
            ("offset", str(offset)),
            ("collection_id", collection_id),
            ("filter_by_models", model),
            ("filter_by_backdrops", backdrop),
        ]
        return self._get("/nfts/search", ordered)

    def model_background_floors(self, models: list[str]) -> dict:
        data = self._get(
            "/collections/models/backgrounds/floors",
            [("models", ",".join(models))],
        )
        return data.get("model_backgrounds", {})

    def metrics(self, collection_id: str, group_by: str = "hour") -> dict:
        return self._get(f"/collections/{collection_id}/metrics", [("group_by", group_by)])

    def market_config(self) -> dict:
        return self._get("/market/config")

    def market_volume(self) -> dict:
        return self._get("/market/volume")

    def nft(self, nft_id: str) -> dict:
        return self._get(f"/nfts/{nft_id}")


def parse_pair(item: dict) -> tuple[str, str]:
    """(model, backdrop) from the attributes array."""
    attrs = {a.get("type"): a.get("value") for a in item.get("attributes", [])}
    return str(attrs.get("model", "?")), str(attrs.get("backdrop", "?"))


def parse_symbol(item: dict) -> str:
    attrs = {a.get("type"): a.get("value") for a in item.get("attributes", [])}
    return str(attrs.get("symbol", "?"))


def fmt(x: float, digits: int = 2) -> str:
    return f"{x:.{digits}f}"
