"""Portals Partner API client (needs a partner key from the Portals mini app).

Auth: header `Authorization: partners <token>`.
Base: https://portal-market.com/partners

Endpoint shapes taken from https://docs.portals.tg/developers/api/ (fetched 2026-12-29).
Write access must be enabled in the mini app (takes 24h to activate).
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://portal-market.com/partners"


class PartnerError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class PortalsPartner:
    def __init__(self, token: str, timeout: float = 25.0, min_interval: float = 1.0):
        if not token:
            raise PartnerError("empty partner token")
        self._token = token.strip()
        self.timeout = timeout
        # Partner API plans: free 1 req/s, paid 5 or 20 req/s. Default = free plan (1 req/s).
        self.min_interval = max(0.0, float(min_interval))
        self._last_call = 0.0
        self._lock = threading.Lock()

    def _throttle(self) -> None:
        # thread-safe: calls are started at least min_interval apart (safe to list/offer in parallel)
        with self._lock:
            if self.min_interval > 0:
                left = self.min_interval - (time.monotonic() - self._last_call)
                if left > 0:
                    time.sleep(left)
            self._last_call = time.monotonic()

    def _req(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict | None:
        self._throttle()
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        # Cloudflare in front of portal-market.com rejects non-browser UAs (error 1010),
        # so use the same browser-like headers as the public client in portals.py.
        headers = {
            "Authorization": f"partners {self._token}",
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
            "origin": "https://portals.tg",
            "referer": "https://portals.tg/",
            "user-agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
        }
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                err = json.loads(raw)
            except ValueError:
                err = {}
            raise PartnerError(
                f"{exc.code} {method} {path}: {err.get('message') or raw[:200]}",
                exc.code,
                err.get("code"),
            ) from exc

    # --- read ------------------------------------------------------------
    def market_config(self) -> dict:
        return self._req("GET", "/market/config") or {}

    def wallet(self) -> dict:
        return self._req("GET", "/users/wallets") or {}

    def placed_offers(self, limit: int = 100, offset: int = 0) -> list[dict]:
        data = self._req("GET", "/offers/placed", params={"limit": limit, "offset": offset}) or {}
        return data.get("offers", [])

    def my_collection_offers(self, collection_id: str) -> dict:
        return self._req("GET", f"/collection-offers/{collection_id}/my") or {}

    def owned_nfts(self, limit: int = 50, offset: int = 0) -> dict:
        return self._req("GET", "/nfts/owned", params={"limit": limit, "offset": offset}) or {}

    # --- read-only market data (confirmed sales feed, collection bids) ----
    def market_actions(self, collection_id: str | None = None, limit: int = 20, offset: int = 0) -> dict:
        params: dict = {"limit": max(1, min(20, int(limit))), "offset": max(0, int(offset))}
        if collection_id:
            params["collection_id"] = collection_id
        return self._req("GET", "/market/actions/", params=params) or {}

    def market_actions_after(self, after: str, limit: int = 20) -> dict:
        return self._req(
            "GET", "/market/actions/after",
            params={"after": after, "limit": max(1, min(20, int(limit)))},
        ) or {}

    def collection_offers(self, collection_id: str, scope: str = "broad", limit: int = 50,
                          offset: int = 0) -> dict:
        """Active collection offers (bids) for a collection: scope 'broad' or 'trait'."""
        return self._req(
            "GET", f"/collection-offers/{collection_id}/all",
            params={"scope": scope, "limit": int(limit), "offset": int(offset)},
        ) or {}

    def accept_collection_offer(self, offer_id: str, amount: str, nft_ids: list[str]) -> dict:
        """Sell nft_ids into a collection offer; amount must match the current offer price."""
        return self._req(
            "POST", f"/collection-offers/{offer_id}/accept",
            {"amount": amount, "nft_ids": list(nft_ids)},
        ) or {}

    def collection_offers_best(self, items: list[dict]) -> list[dict]:
        """Best active collection offer for each gift (collection_id, model, backdrop[, symbol]).
        Read-only query (POST /collection-offers/best); returns aligned list with 'offer' or null."""
        data = self._req("POST", "/collection-offers/best", {"items": list(items)[:100]}) or {}
        if isinstance(data, dict):
            return data.get("items", []) or []
        return data or []

    # --- trading ---------------------------------------------------------
    def create_offer(self, nft_id: str, offer_price: str, expiration_days: int | None = 1) -> None:
        offer: dict = {"nft_id": nft_id, "offer_price": offer_price}
        if expiration_days:
            offer["expiration_days"] = expiration_days
        self._req("POST", "/offers/", {"offer": offer})

    def cancel_offer(self, offer_id: str) -> None:
        self._req("POST", f"/offers/{offer_id}/cancel")

    def create_collection_offer(
        self,
        collection_id: str,
        amount: str,
        max_nfts: int = 1,
        attributes: list[dict] | None = None,
        expiration_days: int | None = 1,
    ) -> dict:
        body: dict = {
            "collection_id": collection_id,
            "amount": amount,
            "max_nfts": max_nfts,
        }
        if attributes:
            body["attributes"] = attributes
        if expiration_days:
            body["expiration_days"] = expiration_days
        return self._req("POST", "/collection-offers/", body) or {}

    def cancel_collection_offer(self, offer_id: str) -> None:
        self._req("POST", "/collection-offers/cancel", {"id": offer_id})

    def buy_nfts(self, nft_details: list[dict]) -> dict:
        """nft_details: [{"id": "<nft_id>", "price": "9.2"}, ...] up to 50."""
        return self._req("POST", "/nfts", {"nft_details": nft_details}) or {}

    def list_nft(self, nft_id: str, price: str) -> None:
        self._req("POST", f"/nfts/{nft_id}/list", {"price": price})

    def unlist_nft(self, nft_id: str) -> None:
        self._req("POST", f"/nfts/{nft_id}/unlist")
