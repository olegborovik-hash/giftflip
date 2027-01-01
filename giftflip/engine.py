"""Paper-trading engine for Portals gift flips.

What it does (NO real purchases / sales / transfers):
  * polls the cheapest listings of top Portals collections;
  * detects signals: a lot priced below the previous pair floor
    (collection + model + backdrop) or a pair whose F1 -> F2 gap covers fees;
  * on the next poll checks whether the lot is still available (competition);
    if yes -> opens a paper trade, if not -> marks the signal as missed;
  * simulates the exit: T_sell ~ Exp(lambda), where lambda is estimated from
    observed disappearance of floor-zone lots (or collection turnover fallback);
  * marks open positions to market (current pair floor - 0.01);
  * keeps equity / drawdown for several capital buckets.

All fees come from Portals /market/config: seller commission 2%, buyer fee 0,
offer fee 0.01 GRAM, withdrawal 0.6 GRAM (not used: relisting is on Portals).
"""
from __future__ import annotations

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import random
import sqlite3
import statistics
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .portals import PortalsError, PortalsPublic, parse_pair, parse_symbol

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS collections (
  id TEXT PRIMARY KEY, name TEXT, floor REAL, listed INTEGER, sales_24h INTEGER,
  day_volume REAL, avg_sale_1h REAL, vwap_24h REAL, updated_ts REAL
);
CREATE TABLE IF NOT EXISTS lots (
  nft_id TEXT PRIMARY KEY,
  collection_id TEXT, collection TEXT, model TEXT, backdrop TEXT, symbol TEXT, number INTEGER,
  price REAL, first_seen_ts REAL, last_seen_ts REAL, listed_at_ts REAL,
  floor_at_first REAL, gone_ts REAL, last_status TEXT
);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, collection_id TEXT, collection TEXT, model TEXT, backdrop TEXT, nft_id TEXT,
  entry REAL, exit_ask REAL, expected_net REAL, discount_pct REAL,
  pair_depth INTEGER, turnover REAL, sales_24h INTEGER, source TEXT,
  status TEXT DEFAULT 'pending', resolved_ts REAL, reason TEXT, target_nft_id TEXT
);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_id INTEGER, collection_id TEXT, collection TEXT, model TEXT, backdrop TEXT, nft_id TEXT,
  entry REAL, exit_ask REAL, expected_net REAL, fee REAL,
  opened_ts REAL, scheduled_exit_ts REAL, exit_ts REAL, exit_price REAL, pnl REAL,
  status TEXT DEFAULT 'open', mark REAL, mark_ts REAL, lam REAL,
  prob_1h REAL, prob_6h REAL, prob_24h REAL, prob_72h REAL, target_nft_id TEXT
);
CREATE TABLE IF NOT EXISTS equity (
  ts REAL, capital REAL, cash REAL, positions_value REAL, equity REAL, open_positions INTEGER
);
CREATE TABLE IF NOT EXISTS events (
  ts REAL, kind TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS target_lots (
  nft_id TEXT PRIMARY KEY, first_seen_ts REAL, last_seen_ts REAL, gone_ts REAL, last_status TEXT, price REAL
);
CREATE TABLE IF NOT EXISTS sales (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, created_at TEXT, nft_id TEXT, collection_id TEXT,
  collection TEXT, model TEXT, backdrop TEXT, symbol TEXT, number INTEGER, price REAL,
  UNIQUE(nft_id, created_at)
);
CREATE TABLE IF NOT EXISTS paper_offers (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, nft_id TEXT, collection_id TEXT, collection TEXT,
  model TEXT, backdrop TEXT, number INTEGER, ask REAL, offer_price REAL, resale REAL,
  expires_ts REAL, status TEXT DEFAULT 'pending', resolved_ts REAL, sale_price REAL, pnl REAL
);
CREATE INDEX IF NOT EXISTS idx_lots_seen ON lots(last_seen_ts);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
"""


def _ts() -> float:
    return time.time()


def _median_dec(values: list[float]) -> float:
    arr = sorted(values)
    if not arr:
        return 0.0
    n = len(arr)
    mid = n // 2
    return arr[mid] if n % 2 else (arr[mid - 1] + arr[mid]) / 2.0


def _iso_ts(value) -> float | None:
    if not value:
        return None
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@dataclass
class Config:
    collections: int = 12  # core liquid collections (top by sales_24h)
    high_ticket_slots: int = 4  # extra high-floor collections (floor >= high_ticket_min_floor) by day_volume
    high_ticket_min_floor: float = 12.0
    max_collection_floor: float = 80.0  # ignore collections with floor above the bankroll (0 = off)
    core_pairs_sample: int = 1  # pair books fetched per poll for core collections (cheap, high volume)
    interval: float = 4.0
    fast_fill: bool = True  # immediate re-check of top fresh signals within the same poll
    fast_fill_max: int = 3
    fast_fill_compete: float = 0.12  # share of fast-filled signals lost to a rival bot between check and buy
    min_profit: float = 1.0  # quality filter: expected net >= 1.0 GRAM (research/optimize_filters.py)
    min_sales_24h: int = 150
    min_turnover: float = 0.10
    zone_pct: float = 2.0
    capitals: tuple[float, ...] = (100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0)
    metrics_every: int = 12
    fee: float = 0.02
    offer_fee: float = 0.01
    pairs_sample: int = 2
    pairs_pool: int = 8
    pair_ttl: float = 900.0
    hazard_haircut: float = 0.5  # share of floor-zone disappearances treated as sales (rest = delists/withdrawals)
    hazard_mult: float = 1.6  # λ calibration vs reality (research/calibrate_lambda.py: unlisted-proxy ×1.63 on 1h+6h)
    max_gap_ratio: float = 1.5  # ignore "too good" exits: exit_ask must be <= entry * max_gap_ratio
    max_exit_to_vwap: float = 1.05  # real exit target = min(pair ask target, VWAP24/avg1h * this) — caps stale F2 asks
    max_target_age_hours: float = 24.0  # F2 ask must be listed within this many hours (stale asks are not a target)
    exit_reference: str = "collection"  # "collection": target = second cheapest other lot - 0.01 (no cheaper substitutes); "pair": legacy F2 ask
    min_floor_gap: float = 2.0  # collection mode: the second cheapest lot must be at least this many GRAM above the entry
    paper_offers: bool = True  # simulate lowball offers (0.5 GRAM target) and track acceptances from sales feed
    paper_offers_target: float = 0.5
    paper_offers_max_active: int = 10
    # merged tactics (from portals-bot MVP): crossed book, trait collection offers, mispriced flips
    crossed_book_enabled: bool = True
    crossed_offers_per_poll: int = 2  # collections checked for best collection offers per poll (partner GET)
    mispriced_flips_enabled: bool = True
    min_flip_discount: float = 0.25
    min_comparable_sales: int = 3
    trait_offer_margin: float = 0.15
    trait_min_margin: float = 0.10
    trait_max_offers: int = 5
    max_model_hold_hours: float = 0.0  # deprecated (disappearance-based); see min_sale_prob_12h
    model_speed_min_events: int = 3
    model_speed_min_hours: float = 2.0
    # confirmed-sales based liquidity (purchase actions only, NOT lot disappearances)
    min_sale_prob_12h: float = 0.25  # skip signals whose confirmed-sale P(12h) is below this (0 = off)
    min_realizable_profit: float = 0.0  # expected_net * P_sale(12h) >= this (0 = off)
    floor_sale_boost: float = 4.0  # floor-zone lots sell faster than an average listing (calibrated later)
    sale_model_min_sales: int = 3  # min confirmed sales of a model in 24h to trust its own sale hazard
    sales_sync: bool = False  # pull confirmed purchases from Partner market feed (runner enables it)
    sales_every: int = 3  # polls between sales feed syncs
    dynamic_competition: bool = True  # derive competition rate from observed confirmed purchases of signal lots
    compete_min_samples: int = 30  # min matured signals before using the observed competition rate


class Engine:
    def __init__(self, db_path: str | Path, cfg: Config | None = None, client: PortalsPublic | None = None):
        self.db_path = str(db_path)
        self.cfg = cfg or Config()
        self.client = client or PortalsPublic()
        self._lock = threading.RLock()
        self._con = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.executescript(SCHEMA)
        cols = {r["name"] for r in self._con.execute("PRAGMA table_info(collections)")}
        if "vwap_24h" not in cols:
            self._con.execute("ALTER TABLE collections ADD COLUMN vwap_24h REAL")
        for table in ("signals", "trades"):
            tcols = {r["name"] for r in self._con.execute(f"PRAGMA table_info({table})")}
            if "target_nft_id" not in tcols:
                self._con.execute(f"ALTER TABLE {table} ADD COLUMN target_nft_id TEXT")
        scols = {r["name"] for r in self._con.execute("PRAGMA table_info(signals)")}
        if "competitor_bought" not in scols:
            self._con.execute("ALTER TABLE signals ADD COLUMN competitor_bought INTEGER DEFAULT 0")
        if "offer_id" not in scols:
            self._con.execute("ALTER TABLE signals ADD COLUMN offer_id TEXT")
        # semantic cleanup: earlier versions logged upstream Portals 5xx failures as kind='error';
        # they are external failures -> reclassify as warn (history kept, engine error counter -> 0)
        self._con.execute(
            "UPDATE events SET kind='warn', text='upstream(reclassified): ' || text "
            "WHERE kind='error' AND text LIKE 'PortalsError:%'"
        )
        # housekeeping: rotate old diagnostics (keep 14 days; keep at most 1000 warns)
        cutoff = time.time() - 14 * 86400
        self._con.execute("DELETE FROM events WHERE kind IN ('warn','error') AND ts < ?", (cutoff,))
        self._con.execute(
            "DELETE FROM events WHERE kind='warn' AND rowid NOT IN ("
            " SELECT rowid FROM events WHERE kind='warn' ORDER BY ts DESC LIMIT 1000)"
        )
        self._con.commit()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pair_cache: dict[tuple[str, str, str], tuple[float, list[dict]]] = {}
        self._sales_client = None
        self.poll_count = 0
        self.started_ts = _ts()
        lp = self._get_meta("last_poll_ts")
        try:
            self.last_poll_ts: float | None = float(lp) if lp is not None else None
        except ValueError:
            self.last_poll_ts = None
        self.collections: list[dict] = []
        self.last_error: str | None = None

    # --- meta helpers -----------------------------------------------------
    def _get_meta(self, key: str) -> str | None:
        row = self._con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        self._con.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _event(self, kind: str, text: str) -> None:
        self._con.execute("INSERT INTO events(ts,kind,text) VALUES(?,?,?)", (_ts(), kind, text))

    # --- GRAM/USD and GRAM/RUB course (from /market/config) -----------------
    def _update_rates(self, now: float) -> None:
        """Refreshes meta gram_usd/gram_rub at most once per 300 s (best-effort)."""
        try:
            upd = float(self._get_meta("rates_updated_ts") or 0)
        except ValueError:
            upd = 0.0
        if self._get_meta("gram_usd") and now - upd < 300:
            return
        fn = getattr(self.client, "market_config", None)
        if fn is None:
            return
        try:
            cfg = fn() or {}
            usd = float(cfg.get("usd_course") or 0) or None
            rub = float(cfg.get("rub_course") or 0) or None
            if usd:
                self._set_meta("gram_usd", repr(usd))
            if rub:
                self._set_meta("gram_rub", repr(rub))
            self._set_meta("rates_updated_ts", repr(now))
        except Exception as exc:  # noqa: BLE001
            self._event("warn", f"rates update failed: {exc}")

    def rates(self) -> dict:
        """Current GRAM/USD and GRAM/RUB course cached in meta (None if unknown)."""
        def _num(key: str) -> float | None:
            v = self._get_meta(key)
            try:
                return float(v) if v is not None else None
            except ValueError:
                return None

        return {"gram_usd": _num("gram_usd"), "gram_rub": _num("gram_rub"),
                "updated_ts": _num("rates_updated_ts")}

    def opportunities(self, limit: int = 12, window_s: float = 1800.0) -> list[dict]:
        """Fresh still-listed opportunities for manual trading / alerts (paper info only).

        Recent signals (pending/filled within window_s) joined with lots that are
        still listed as of the last poll; expected profit is recalculated at the
        live price and converted to USD by the current course.
        """
        now = _ts()
        rate = self.rates().get("gram_usd")
        try:
            last_poll = float(self._get_meta("last_poll_ts") or 0) or float(self.last_poll_ts or now)
        except (TypeError, ValueError):
            last_poll = now
        rows = self._con.execute(
            "SELECT s.id, s.ts, s.collection_id, s.collection, s.model, s.backdrop, s.nft_id, s.entry AS sig_entry, "
            "s.exit_ask, s.expected_net AS sig_expected, s.source, s.status, s.discount_pct, l.price AS live_price, "
            "l.number AS number "
            "FROM signals s JOIN lots l ON l.nft_id = s.nft_id AND l.gone_ts IS NULL AND l.last_seen_ts = ? "
            "WHERE s.ts > ? AND s.status IN ('pending', 'filled') "
            "ORDER BY (s.exit_ask * ? - l.price) DESC LIMIT ?",
            (last_poll, now - window_s, 1 - self.cfg.fee, limit),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            price = float(d["live_price"] or d["sig_entry"] or 0)
            exp = float(d["exit_ask"] or 0) * (1 - self.cfg.fee) - price
            if exp < self.cfg.min_profit:
                continue  # the deal is gone (price rose) or too thin after the 2% fee
            sp = self.sale_probabilities(d["collection_id"], d["model"], now)
            realizable = exp * sp["prob_12h"]
            if self.cfg.min_realizable_profit > 0 and realizable < self.cfg.min_realizable_profit:
                continue
            d["price"] = price
            d["expected_now"] = exp
            d["expected_usd"] = exp * rate if rate else None
            d["age_min"] = max(0.0, (now - float(d["ts"] or now)) / 60.0)
            d["sale_prob_12h"] = sp["prob_12h"]
            d["realizable_profit"] = realizable
            d["sale_prob"] = sp
            out.append(d)
        return out

    # --- lifecycle --------------------------------------------------------
    def start_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _record_poll_failure(self, exc: Exception) -> None:
        """Classifies a failed poll: upstream Portals/network failures -> warn (not an engine bug),
        anything unexpected (DB, logic) -> error."""
        self.last_error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            if isinstance(exc, PortalsError):
                self._event("warn", f"poll skipped (upstream): {str(exc)[:200]}")
            else:
                self._event("error", self.last_error)
            self._con.commit()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001
                self._record_poll_failure(exc)
            self._stop.wait(self.cfg.interval)

    # --- polling ----------------------------------------------------------
    def _floor_zone_floors(self) -> dict[tuple[str, str, str], float]:
        """Pair floors from the previous poll (lots active at last_poll_ts)."""
        out: dict[tuple[str, str, str], float] = {}
        if not self.last_poll_ts:
            return out
        for row in self._con.execute(
            "SELECT collection_id, model, backdrop, MIN(last_price) AS f FROM ("
            "  SELECT l.collection_id, l.model, l.backdrop, l.price AS last_price "
            "  FROM lots l WHERE l.last_seen_ts = ? AND l.gone_ts IS NULL"
            ") GROUP BY collection_id, model, backdrop",
            (self.last_poll_ts,),
        ):
            out[(row["collection_id"], row["model"], row["backdrop"])] = float(row["f"])
        return out

    def poll_once(self) -> None:
        cfg = self.cfg
        now = _ts()
        prev_ts = self.last_poll_ts
        self._update_rates(now)
        tm = {"t0": time.monotonic()}

        # 1. collections: core liquid + high-ticket (bigger absolute spreads per flip)
        cols = self.client.collections(limit=100)
        selected = self._select_collections(cols)

        # metrics every N polls (and on the first poll)
        metrics_map: dict[str, dict] = {}
        if self.poll_count == 0 or self.poll_count % cfg.metrics_every == 0:
            metrics_map = self._update_metrics(selected)
        # VWAP of real sales (24h) per collection: fresh values + cached from DB
        vwap_by_id: dict[str, float] = {
            r["id"]: float(r["vwap_24h"])
            for r in self._con.execute("SELECT id, vwap_24h FROM collections WHERE vwap_24h IS NOT NULL")
        }
        for cid, m in metrics_map.items():
            if m.get("vwap"):
                vwap_by_id[cid] = float(m["vwap"])
        avg_by_id: dict[str, float] = {
            r["id"]: float(r["avg_sale_1h"])
            for r in self._con.execute("SELECT id, avg_sale_1h FROM collections WHERE avg_sale_1h IS NOT NULL")
        }
        for cid, m in metrics_map.items():
            if m.get("avg"):
                avg_by_id[cid] = float(m["avg"])

        prev_floors = self._floor_zone_floors()
        seen_ids: set[str] = set()
        floor_zone_ids: list[str] = []
        current_items: dict[str, dict] = {}
        current_pairs: dict[tuple[str, str, str], list[dict]] = {}

        # parallel collection fetch: starts are staggered by the client throttle (0.55 s per path),
        # responses are awaited concurrently -> a 12-collection poll takes ~2x less time
        def _fetch_col(col: dict):
            try:
                return col, self.client.nfts_search(col["id"], limit=50, offset=0, sort="price_asc"), None
            except Exception as exc:  # noqa: BLE001
                return col, None, exc

        with ThreadPoolExecutor(max_workers=max(1, min(6, len(selected))), thread_name_prefix="gf-search") as ex:
            fetched = list(ex.map(_fetch_col, selected))
        for col, resp, err in fetched:
            cid = col["id"]
            if err is not None:
                self._event("warn", f"search {col.get('name')} failed: {err}")
                continue
            items = [x for x in (resp or {}).get("results", []) if x.get("status") in (None, "listed")]
            floor = float(col.get("floor_price") or 0)
            for it in items:
                try:
                    price = float(it.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                nid = it.get("id")
                if not nid:
                    continue
                current_items[nid] = it
                seen_ids.add(nid)
                model, backdrop = parse_pair(it)
                current_pairs.setdefault((cid, model, backdrop), []).append(it)
                if floor and price <= floor * (1 + cfg.zone_pct / 100):
                    floor_zone_ids.append(nid)

        tm["fetch"] = time.monotonic()

        prev_col_floor: dict[str, float] = {}
        for _r in self._con.execute("SELECT id, floor FROM collections"):
            try:
                if _r["floor"] and float(_r["floor"]) > 0:
                    prev_col_floor[_r["id"]] = float(_r["floor"])
            except (TypeError, ValueError):
                pass

        # 2. update collections table
        for col in selected:
            self._con.execute(
                "INSERT INTO collections(id,name,floor,listed,sales_24h,day_volume,avg_sale_1h,vwap_24h,updated_ts) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, floor=excluded.floor, "
                "listed=excluded.listed, sales_24h=excluded.sales_24h, day_volume=excluded.day_volume, "
                "avg_sale_1h=COALESCE(excluded.avg_sale_1h, collections.avg_sale_1h), "
                "vwap_24h=COALESCE(excluded.vwap_24h, collections.vwap_24h), updated_ts=excluded.updated_ts",
                (
                    col["id"], col.get("name"), float(col.get("floor_price") or 0),
                    int(col.get("listed_count") or 0), int(col.get("sales_24h_count") or 0),
                    float(col.get("day_volume") or 0), metrics_map.get(col["id"], {}).get("avg"),
                    metrics_map.get(col["id"], {}).get("vwap"), now,
                ),
            )
        self.collections = selected
        col_by_id = {c["id"]: c for c in selected}

        # ---- confirmed-sales liquidity gate: P(sale within 12h) from CONFIRMED purchases,
        # not from lot disappearances (delist / price change / withdraw are not sales) ----
        if cfg.sales_sync and self.poll_count % max(1, cfg.sales_every) == 0:
            self._sync_sales(now)
        sale_prob_cache: dict[tuple[str, str], dict] = {}

        def _sale_gate(cid: str, model: str, expected: float) -> dict | None:
            key = (cid, model)
            sp = sale_prob_cache.get(key)
            if sp is None:
                sp = self.sale_probabilities(cid, model, now)
                sale_prob_cache[key] = sp
            p12 = sp["prob_12h"]
            if cfg.min_sale_prob_12h > 0 and p12 < cfg.min_sale_prob_12h:
                return None
            if cfg.min_realizable_profit > 0 and expected * p12 < cfg.min_realizable_profit:
                return None
            return sp

        compete_rate = cfg.fast_fill_compete
        if cfg.dynamic_competition:
            compete_rate = self.competition_estimate(now)["rate"]
        slow_skipped = 0
        # collection exit reference: for a candidate lot, the cheapest OTHER listed lot in the same
        # collection is the substitute a buyer can choose; realistic resale = that price - 0.01
        col_prices: dict[str, list[tuple[float, str]]] = {}
        for _nid, _it in current_items.items():
            try:
                _p = float(_it.get("price") or 0)
            except (TypeError, ValueError):
                _p = 0.0
            if _p > 0:
                col_prices.setdefault(_it.get("collection_id"), []).append((_p, _nid))
        for _arr in col_prices.values():
            _arr.sort()

        def _alt_exit(cid: str, nid: str) -> tuple[float, str] | None:
            for price, other in col_prices.get(cid) or []:
                if other != nid:
                    return max(0.01, price - 0.01), other
            return None

        # 3. signals: new/price-dropped lots below previous pair floor; pair-gap candidates
        new_signals: list[dict] = []
        if cfg.exit_reference == "collection":
            # floor-outlier: cheapest lot of the collection below the previous floor and at least
            # `min_floor_gap` GRAM cheaper than the next cheapest lot; sell just below that second lot
            for _cid, _arr in col_prices.items():
                if len(_arr) < 2:
                    continue
                _p1, _n1 = _arr[0]
                _p2, _n2 = _arr[1]
                if _p2 - _p1 < cfg.min_floor_gap:
                    continue
                _it1 = current_items.get(_n1)
                if not _it1:
                    continue
                _col = col_by_id.get(_cid, {})
                _sales = int(_col.get("sales_24h_count") or 0)
                if _sales < cfg.min_sales_24h:
                    continue
                _listed = int(_col.get("listed_count") or 0)
                _turn = (_sales / _listed) if _listed else 0.0
                if _turn < cfg.min_turnover:
                    continue
                _refs = [v for v in (vwap_by_id.get(_cid), avg_by_id.get(_cid)) if v and v > 0]
                if not _refs:
                    continue
                _pf = prev_col_floor.get(_cid)
                if _pf and _p1 >= _pf:
                    continue  # entry must be below the previous collection floor
                if not _pf and _p1 >= min(_refs) * 0.95:
                    continue  # first poll / no previous floor: must be clearly under real sale prices
                _exit = max(0.01, _p2 - 0.01)
                _exp = _exit * (1 - cfg.fee) - _p1
                if _exp < cfg.min_profit:
                    continue
                if _exit > _p1 * cfg.max_gap_ratio:
                    continue
                if _exit > min(_refs) * cfg.max_exit_to_vwap:
                    continue
                _model, _bd = parse_pair(_it1)
                if _sale_gate(_cid, _model, _exp) is None:
                    slow_skipped += 1
                    continue
                if self._signal_exists(_n1, _p1):
                    continue
                new_signals.append({
                    "ts": now, "collection_id": _cid, "collection": _col.get("name", "?"),
                    "model": _model, "backdrop": _bd, "nft_id": _n1, "entry": _p1, "exit_ask": _exit,
                    "expected_net": _exp, "discount_pct": (1 - _p1 / (_exit + 0.01)) * 100,
                    "pair_depth": sum(1 for pr, _ in _arr if abs(pr - _p1) < 0.011), "turnover": _turn,
                    "sales_24h": _sales, "source": "floor_gap", "target_nft_id": _n2,
                })
        if cfg.mispriced_flips_enabled:
            new_signals.extend(self._mispriced_signals(current_items, col_by_id, prev_col_floor,
                                                       vwap_by_id, avg_by_id, now))
        if cfg.crossed_book_enabled:
            new_signals.extend(self._crossed_book_signals(now, current_items, col_by_id))
        for nid, it in current_items.items():
            price = float(it.get("price") or 0)
            model, backdrop = parse_pair(it)
            cid = it.get("collection_id")
            key = (cid, model, backdrop)
            prev_floor = prev_floors.get(key)
            if not prev_floor:
                continue
            col = col_by_id.get(cid, {})
            if int(col.get("sales_24h_count") or 0) < cfg.min_sales_24h:
                continue
            listed = int(col.get("listed_count") or 0)
            turnover = (int(col.get("sales_24h_count") or 0) / listed) if listed else 0.0
            if turnover < cfg.min_turnover:
                continue
            row = self._con.execute("SELECT price, last_seen_ts FROM lots WHERE nft_id=?", (nid,)).fetchone()
            new_or_drop = row is None or (row["last_seen_ts"] != self.last_poll_ts and row["price"] > price + 0.005)
            # also catch a lot that was not in the previous poll's snapshot
            if row is not None and row["last_seen_ts"] != self.last_poll_ts and row["price"] <= price + 0.005:
                new_or_drop = False
            if not new_or_drop:
                continue
            if cfg.exit_reference == "collection":
                alt = _alt_exit(cid, nid)
                if alt is None:
                    continue
                exit_ask, alt_nid = alt
                if (exit_ask + 0.01 - price) < cfg.min_floor_gap:
                    continue  # second lot must be several GRAM above the entry
                pf = prev_col_floor.get(cid)
                if pf and price >= pf:
                    continue  # entry must be below the previous collection floor
            else:
                exit_ask, alt_nid = prev_floor - 0.01, None
            expected = exit_ask * (1 - cfg.fee) - price
            if expected < cfg.min_profit:
                continue
            if exit_ask > price * cfg.max_gap_ratio:
                continue
            vwap = vwap_by_id.get(cid)
            avg1 = avg_by_id.get(cid)
            sale_refs = [v for v in (vwap, avg1) if v and v > 0]
            if not sale_refs:
                continue  # no confirmed sale reference yet
            if exit_ask > min(sale_refs) * cfg.max_exit_to_vwap:
                continue  # target is far above real recent sale prices -> not credible
            if _sale_gate(cid, model, expected) is None:
                slow_skipped += 1
                continue
            if self._signal_exists(nid, price):
                continue
            sig = {
                "ts": now, "collection_id": cid, "collection": col.get("name", "?"), "model": model,
                "backdrop": backdrop, "nft_id": nid, "entry": price, "exit_ask": exit_ask,
                "expected_net": expected, "discount_pct": (1 - price / (exit_ask + 0.01)) * 100,
                "pair_depth": len(current_pairs.get(key, [])), "turnover": turnover,
                "sales_24h": int(col.get("sales_24h_count") or 0), "source": "below_prev_floor",
                "target_nft_id": alt_nid,
            }
            new_signals.append(sig)

        # enrich pair books: for a few cheapest pairs per collection fetch the
        # pair's own order book (cached), so F2 is visible even when it is not
        # among the collection's 50 cheapest lots
        enriched_pairs: dict[tuple[str, str, str], list[dict]] = dict(current_pairs)
        if cfg.exit_reference != "collection" and cfg.pairs_sample > 0:
            by_col_pairs: dict[str, list[tuple[float, tuple[str, str, str]]]] = {}
            for key, lots in current_pairs.items():
                if key[0] not in col_by_id:
                    continue
                by_col_pairs.setdefault(key[0], []).append((min(float(x["price"]) for x in lots), key))
            to_fetch: list[tuple[str, str, str]] = []
            for cid, lst in by_col_pairs.items():
                # deterministic pool order by pair key (NOT by price: prices change between polls
                # and would reshuffle the rotation window, defeating the pair-book cache)
                lst.sort(key=lambda kv: (kv[1][1], kv[1][2]))
                pool: list[tuple[str, str, str]] = []
                for _, key in lst:
                    if key not in pool:
                        pool.append(key)
                if not pool:
                    continue
                # rotate across ALL pairs of the snapshot (not just the first N alphabetical ones)
                # so rare / high-ticket pairs with big F1->F2 gaps are discovered over successive polls
                col_floor = float(col_by_id.get(cid, {}).get("floor_price") or 0)
                sample = cfg.pairs_sample if col_floor >= cfg.high_ticket_min_floor else max(1, cfg.core_pairs_sample)
                start = (self.poll_count * sample) % len(pool)
                picked = [pool[(start + i) % len(pool)] for i in range(min(sample, len(pool)))]
                for key in picked:
                    cached = self._pair_cache.get(key)
                    if cached and now - cached[0] < cfg.pair_ttl:
                        if cached[1]:
                            enriched_pairs[key] = cached[1]
                    else:
                        to_fetch.append(key)
            if to_fetch:
                def _fetch_pair(key):
                    _, model, backdrop = key
                    try:
                        resp = self.client.pair_listings(key[0], model, backdrop, limit=10)
                        book = [x for x in resp.get("results", []) if x.get("status") in (None, "listed")]
                        return key, book, None
                    except Exception as exc:  # noqa: BLE001
                        return key, [], exc

                with ThreadPoolExecutor(max_workers=min(6, len(to_fetch)), thread_name_prefix="gf-pair") as ex:
                    for key, book, err in ex.map(_fetch_pair, to_fetch):
                        if err is not None:
                            self._event("warn", f"pair book {key[1]}/{key[2]} failed: {err}")
                            continue
                        self._pair_cache[key] = (now, book)
                        if book:
                            enriched_pairs[key] = book

        tm["pair"] = time.monotonic()

        # pair-gap candidates among current pair books (existing mispricing)
        for key, lots in enriched_pairs.items():
            lots = sorted(lots, key=lambda x: float(x["price"]))
            if len(lots) < 2:
                continue
            f1 = float(lots[0]["price"]); f2 = float(lots[1]["price"])
            if f1 <= 0:
                continue
            cid, model, backdrop = key
            cand_id = lots[0].get("id")
            alt_nid = None
            if cfg.exit_reference == "collection":
                # realistic exit: undercut the cheapest OTHER lot in the collection (no cheaper
                # substitutes left for the buyer); entry must be below the previous floor and the
                # second lot must be several GRAM higher
                alt = _alt_exit(cid, cand_id)
                if alt is None:
                    continue
                exit_ask, alt_nid = alt
                if (exit_ask + 0.01 - f1) < cfg.min_floor_gap:
                    continue
                pf = prev_col_floor.get(cid)
                if pf and f1 >= pf:
                    continue
            else:
                if cfg.max_target_age_hours > 0:
                    tgt_listed = _iso_ts(lots[1].get("listed_at"))
                    if tgt_listed is None or now - tgt_listed > cfg.max_target_age_hours * 3600.0:
                        continue
                exit_ask = f2 - 0.01  # real next ask in the pair (legacy pair mode)
            expected = exit_ask * (1 - cfg.fee) - f1
            if expected < cfg.min_profit:
                continue
            if exit_ask > f1 * cfg.max_gap_ratio:
                continue
            vwap = vwap_by_id.get(cid)
            avg1 = avg_by_id.get(cid)
            sale_refs = [v for v in (vwap, avg1) if v and v > 0]
            if not sale_refs:
                continue  # no confirmed sale reference yet
            if exit_ask > min(sale_refs) * cfg.max_exit_to_vwap:
                continue  # F2 is far above real recent sale prices -> reject the signal
            col = col_by_id.get(cid, {})
            if int(col.get("sales_24h_count") or 0) < cfg.min_sales_24h:
                continue
            listed = int(col.get("listed_count") or 0)
            turnover = (int(col.get("sales_24h_count") or 0) / listed) if listed else 0.0
            if turnover < cfg.min_turnover:
                continue
            if _sale_gate(cid, model, expected) is None:
                slow_skipped += 1
                continue
            nid = lots[0]["id"]
            if nid not in current_items:
                continue
            if self._signal_exists(nid, f1):
                continue
            new_signals.append({
                "ts": now, "collection_id": cid, "collection": col.get("name", "?"), "model": model,
                "backdrop": backdrop, "nft_id": nid, "entry": f1, "exit_ask": exit_ask,
                "expected_net": expected, "discount_pct": (1 - f1 / (exit_ask + 0.01)) * 100,
                "pair_depth": len(lots), "turnover": turnover,
                "sales_24h": int(col.get("sales_24h_count") or 0), "source": "pair_gap",
                "target_nft_id": alt_nid or lots[1].get("id"),  # lot we plan to sell against
            })

        seen_new: set[str] = set()
        for sig in new_signals:
            if sig["nft_id"] in seen_new:
                continue
            seen_new.add(sig["nft_id"])
            self._con.execute(
                "INSERT INTO signals(ts,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,"
                "expected_net,discount_pct,pair_depth,turnover,sales_24h,source,target_nft_id,offer_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sig["ts"], sig["collection_id"], sig["collection"], sig["model"], sig["backdrop"], sig["nft_id"],
                 sig["entry"], sig["exit_ask"], sig["expected_net"], sig["discount_pct"], sig["pair_depth"],
                 sig["turnover"], sig["sales_24h"], sig["source"], sig.get("target_nft_id"), sig.get("offer_id")),
            )
        self.last_new_signals = new_signals

        # 3b. fast confirm: immediately re-check the top fresh signals in this same poll.
        # A real bot reacts within seconds, so it may fill a signal right after detecting it
        # instead of waiting for the next poll (speeds up reaction, mirrors a fast sniper).
        if cfg.fast_fill and new_signals:
            fn_nft = getattr(self.client, "nft", None)
            if fn_nft is not None:
                fresh = sorted(new_signals, key=lambda x: -x["expected_net"])[: max(0, cfg.fast_fill_max)]

                def _check_nft(sig):
                    try:
                        return sig, fn_nft(sig["nft_id"]), None
                    except Exception as exc:  # noqa: BLE001
                        return sig, None, exc

                with ThreadPoolExecutor(max_workers=max(1, min(4, len(fresh))), thread_name_prefix="gf-fast") as ex:
                    checked = list(ex.map(_check_nft, fresh)) if fresh else []
                for sig, it, err in checked:
                    row = self._con.execute(
                        "SELECT id FROM signals WHERE nft_id=? AND entry=? AND status='pending' ORDER BY id DESC LIMIT 1",
                        (sig["nft_id"], sig["entry"]),
                    ).fetchone()
                    if not row:
                        continue
                    sid = row["id"]
                    if err is not None:
                        self._event("warn", f"fast confirm failed: {err}")
                        continue
                    if not it or it.get("status") not in (None, "listed"):
                        self._con.execute(
                            "UPDATE signals SET status='missed', resolved_ts=?, reason='gone' WHERE id=?", (now, sid)
                        )
                        continue
                    try:
                        cur = float(it.get("price") or 0)
                    except (TypeError, ValueError):
                        cur = 0.0
                    if cur <= 0 or cur > sig["entry"] + 0.011:
                        self._con.execute(
                            "UPDATE signals SET status='missed', resolved_ts=?, reason=? WHERE id=?",
                            (now, f"price_up {sig['entry']}->{cur}", sid),
                        )
                        continue
                    exp_new = (sig["exit_ask"] * (1 - cfg.fee) - cur
                               - (0.01 if sig.get("source") == "crossed_book" else 0.0))
                    if exp_new < cfg.min_profit:
                        self._con.execute(
                            "UPDATE signals SET status='missed', resolved_ts=?, reason=? WHERE id=?",
                            (now, f"price_up {sig['entry']}->{cur}", sid),
                        )
                        continue
                    # guard: a lot already bought in paper cannot be bought again (fast_fill path
                    # used to bypass the pending-resolver dup check)
                    if self._con.execute("SELECT 1 FROM trades WHERE nft_id=? LIMIT 1", (sig["nft_id"],)).fetchone():
                        self._con.execute(
                            "UPDATE signals SET status='missed', resolved_ts=?, reason='dup' WHERE id=?", (now, sid)
                        )
                        continue
                    s2 = dict(sig)
                    s2["id"] = sid
                    s2["entry"] = cur
                    s2["expected_net"] = exp_new
                    if abs(cur - sig["entry"]) > 0.005:
                        self._con.execute(
                            "UPDATE signals SET entry=?, expected_net=?, discount_pct=? WHERE id=?",
                            (cur, exp_new, (1 - cur / (sig["exit_ask"] + 0.01)) * 100, sid),
                        )
                    # realistic competition: a rival bot may snatch the lot between our check and
                    # our buy; deterministic per signal (sid) so results are reproducible without
                    # making one unlucky nft_id always lose on every re-signal
                    if compete_rate > 0 and random.Random(
                            f"compete:{sid}:{sig['nft_id']}").random() < compete_rate:
                        self._con.execute(
                            "UPDATE signals SET status='missed', resolved_ts=?, reason='competition' WHERE id=?",
                            (now, sid),
                        )
                        continue
                    self._open_trade(s2, now)
                    self._con.execute("UPDATE signals SET status='filled', resolved_ts=? WHERE id=?", (now, sid))

        tm["fast"] = time.monotonic()

        # 4. resolve pending signals from previous polls (did the bot manage to buy?)
        pending = [dict(r) for r in self._con.execute("SELECT * FROM signals WHERE status='pending' AND ts < ?", (now - 1,))]
        for s in pending:
            if self._con.execute("SELECT 1 FROM trades WHERE nft_id=? LIMIT 1", (s["nft_id"],)).fetchone():
                self._con.execute(
                    "UPDATE signals SET status='missed', resolved_ts=?, reason='dup' WHERE id=?", (now, s["id"])
                )
                continue
            it = current_items.get(s["nft_id"])
            if it is None:
                self._con.execute(
                    "UPDATE signals SET status='missed', resolved_ts=?, reason='gone' WHERE id=?", (now, s["id"])
                )
                continue
            cur = float(it.get("price") or 0)
            if cur <= s["entry"] + 0.011:
                # still available at the same or a lower price -> paper fill at the current ask
                expected_new = (s["exit_ask"] * (1 - cfg.fee) - cur
                                - (0.01 if s.get("source") == "crossed_book" else 0.0))
                if expected_new < cfg.min_profit:
                    self._con.execute(
                        "UPDATE signals SET status='missed', resolved_ts=?, reason=? WHERE id=?",
                        (now, f"price_up {s['entry']}->{cur}", s["id"]),
                    )
                    continue
                if abs(cur - s["entry"]) > 0.005:
                    # seller lowered the price: fill at the better price and update the signal
                    self._con.execute(
                        "UPDATE signals SET entry=?, expected_net=?, discount_pct=? WHERE id=?",
                        (cur, expected_new, (1 - cur / (s["exit_ask"] + 0.01)) * 100, s["id"]),
                    )
                    s = dict(s)
                    s["entry"] = cur
                    s["expected_net"] = expected_new
                self._open_trade(s, now)
                self._con.execute("UPDATE signals SET status='filled', resolved_ts=? WHERE id=?", (now, s["id"]))
            else:
                self._con.execute(
                    "UPDATE signals SET status='missed', resolved_ts=?, reason=? WHERE id=?",
                    (now, f"price_up {s['entry']}->{cur}", s["id"]),
                )

        # 5. update lots table
        for nid, it in current_items.items():
            price = float(it.get("price") or 0)
            cid = it.get("collection_id")
            model, backdrop = parse_pair(it)
            col = col_by_id.get(cid, {})
            floor = float(col.get("floor_price") or 0)
            row = self._con.execute("SELECT nft_id FROM lots WHERE nft_id=?", (nid,)).fetchone()
            if row is None:
                self._con.execute(
                    "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,symbol,number,price,"
                    "first_seen_ts,last_seen_ts,listed_at_ts,floor_at_first,last_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (nid, cid, col.get("name", "?"), model, backdrop, parse_symbol(it),
                     it.get("external_collection_number"), price, now, now, _iso_ts(it.get("listed_at")),
                     floor, "listed"),
                )
            else:
                self._con.execute(
                    "UPDATE lots SET price=?, last_seen_ts=?, gone_ts=NULL, last_status='listed' WHERE nft_id=?",
                    (price, now, nid),
                )

        # 6. mark missing lots gone (verify by ids): only lots from the PREVIOUS snapshot that are
        # not in the current snapshot are re-checked. This prevents re-verifying thousands of
        # stale lots every poll (the lots table grows over hours -> polls stay fast).
        if prev_ts:
            active_prev = {
                r["nft_id"] for r in self._con.execute(
                    "SELECT nft_id FROM lots WHERE last_seen_ts = ? AND gone_ts IS NULL", (prev_ts,)
                )
            }
        else:
            active_prev = set()
        missing = sorted(active_prev - seen_ids)
        for i in range(0, len(missing), 50):
            batch = missing[i : i + 50]
            found: dict[str, dict] = {}
            try:
                data = self.client.search_by_ids(batch, limit=len(batch))
                for r in data.get("results", []):
                    found[r.get("id")] = r
            except Exception as exc:  # noqa: BLE001
                self._event("warn", f"ids check failed: {exc}")
                continue
            for nid in batch:
                r = found.get(nid)
                if r is None or r.get("status") not in (None, "listed"):
                    self._con.execute(
                        "UPDATE lots SET gone_ts=?, last_status=? WHERE nft_id=? AND gone_ts IS NULL",
                        (now, str((r or {}).get("status") or "missing"), nid),
                    )
                else:
                    # still listed but fell out of the snapshot: refresh price only, keep last_seen_ts
                    # (so it is not re-verified on every next poll)
                    self._con.execute(
                        "UPDATE lots SET price=?, gone_ts=NULL, last_status='listed' WHERE nft_id=?",
                        (float(r.get("price") or 0), nid),
                    )

        tm["ids"] = time.monotonic()

        # 6b. track fate of F2 target lots (the ask we plan to sell against)
        self._track_target_lots(now)
        tm["tgt"] = time.monotonic()

        # 7. manage open paper trades: exit simulation + mark to market
        self._manage_trades(now, enriched_pairs)

        # 8. equity snapshots for capital buckets
        self._save_equity(now)

        self.poll_count += 1
        self.last_poll_ts = now
        self._set_meta("last_poll_ts", repr(now))
        self._set_meta("poll_count", str(self.poll_count))
        if cfg.paper_offers:
            self._track_paper_offers(now)
        self._con.commit()
        t_end = time.monotonic()
        try:
            print(
                f"poll#{self.poll_count - 1} {t_end - tm['t0']:.1f}s "
                f"fetch={tm['fetch'] - tm['t0']:.1f} pair={tm['pair'] - tm['fetch']:.1f} "
                f"fast={tm['fast'] - tm['pair']:.1f} ids={tm['ids'] - tm['fast']:.1f} "
                f"tgt={tm['tgt'] - tm['ids']:.1f} rest={t_end - tm['tgt']:.1f} slow={slow_skipped}",
                flush=True,
            )
        except Exception:  # noqa: BLE001
            pass

    def _track_target_lots(self, now: float) -> None:
        """Tracks the fate of target F2 lots (nft_id we plan to sell against) for open trades."""
        tids = [
            r["target_nft_id"] for r in self._con.execute(
                "SELECT DISTINCT target_nft_id FROM trades WHERE target_nft_id IS NOT NULL AND status='open'"
            )
        ]
        if not tids:
            return
        for tid in tids:
            row = self._con.execute("SELECT gone_ts, last_status FROM target_lots WHERE nft_id=?", (tid,)).fetchone()
            if row is None:
                self._con.execute(
                    "INSERT INTO target_lots(nft_id, first_seen_ts, last_seen_ts) VALUES(?,?,?)", (tid, now, now)
                )
            elif row["gone_ts"] is None and row["last_status"] is None:
                self._con.execute("UPDATE target_lots SET last_seen_ts=? WHERE nft_id=?", (now, tid))
        # target fate is analytics: checking all active targets every poll is expensive
        # (hundreds of lots -> several search_by_ids batches, ~10s at 1 req/s) -> every 5th poll
        if self.poll_count % 5 != 0:
            return
        active = [
            r["nft_id"] for r in self._con.execute("SELECT nft_id FROM target_lots WHERE gone_ts IS NULL")
        ]
        for i in range(0, len(active), 50):
            batch = active[i:i + 50]
            found: dict[str, dict] = {}
            try:
                data = self.client.search_by_ids(batch, limit=len(batch))
                for r in data.get("results", []):
                    found[r.get("id")] = r
            except Exception as exc:  # noqa: BLE001
                self._event("warn", f"target ids check failed: {exc}")
                continue
            for tid in batch:
                r = found.get(tid)
                if r is None or r.get("status") not in (None, "listed"):
                    self._con.execute(
                        "UPDATE target_lots SET gone_ts=?, last_status=? WHERE nft_id=? AND gone_ts IS NULL",
                        (now, str((r or {}).get("status") or "missing"), tid),
                    )
                else:
                    self._con.execute(
                        "UPDATE target_lots SET last_seen_ts=?, price=?, last_status='listed' WHERE nft_id=?",
                        (now, float(r.get("price") or 0), tid),
                    )

    # --- helpers ----------------------------------------------------------
    def _select_collections(self, cols: list[dict]) -> list[dict]:
        """Core liquid collections (top by sales_24h) + high-ticket collections (floor >=
        high_ticket_min_floor, top by day_volume) that also pass the liquidity filters.
        High-ticket flips bring much bigger absolute spreads (e.g. floor 35-55 GRAM)."""
        cfg = self.cfg

        def _num(c: dict, key: str) -> float:
            try:
                return float(c.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0

        eligible: list[dict] = []
        for c in cols:
            sales = int(_num(c, "sales_24h_count"))
            listed = int(_num(c, "listed_count"))
            floor = _num(c, "floor_price")
            turnover = (sales / listed) if listed else 0.0
            if sales < cfg.min_sales_24h or turnover < cfg.min_turnover:
                continue
            if floor <= 0 or (cfg.max_collection_floor > 0 and floor > cfg.max_collection_floor):
                continue
            eligible.append(c)
        core = sorted(eligible, key=lambda c: -int(_num(c, "sales_24h_count")))[: max(0, cfg.collections)]
        chosen = {c.get("id") for c in core}
        extra: list[dict] = []
        if cfg.high_ticket_slots > 0:
            high = [c for c in eligible if c.get("id") not in chosen
                    and _num(c, "floor_price") >= cfg.high_ticket_min_floor]
            high.sort(key=lambda c: -_num(c, "day_volume"))
            extra = high[: cfg.high_ticket_slots]
        return core + extra

    # --- confirmed sales (purchase actions only), sale probabilities, competition ---
    def _get_sales_client(self):
        """Read-only Partner API client for the market feed (confirmed purchases / bids)."""
        if self._sales_client is not None:
            return self._sales_client
        if not self.cfg.sales_sync:
            return None
        token = os.environ.get("PORTALS_PARTNER_TOKEN", "").strip()
        if not token:
            try:
                p = Path(__file__).resolve().parent.parent / ".secrets" / "portals_partner_token.txt"
                token = p.read_text(encoding="utf-8").strip() if p.exists() else ""
            except OSError:
                token = ""
        if not token:
            return None
        try:
            from .portals_partner import PortalsPartner
            self._sales_client = PortalsPartner(token, min_interval=1.5)
        except Exception as exc:  # noqa: BLE001
            self._event("warn", f"sales client init failed: {exc}")
            self._sales_client = None
        return self._sales_client

    def _ingest_sale_actions(self, actions: list[dict], now: float) -> int:
        added = 0
        for a in actions:
            if a.get("type") != "purchase":
                continue
            nft = a.get("nft") or {}
            nid = nft.get("id")
            created = str(a.get("created_at") or "")
            ts = _iso_ts(created) or now
            model, backdrop = parse_pair(nft) if nft else ("?", "?")
            symbol = parse_symbol(nft) if nft else "?"
            try:
                price = float(a.get("amount") or nft.get("price") or 0)
            except (TypeError, ValueError):
                price = 0.0
            cur = self._con.execute(
                "INSERT OR IGNORE INTO sales(ts,created_at,nft_id,collection_id,collection,model,backdrop,"
                "symbol,number,price) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ts, created, nid, nft.get("collection_id"), nft.get("name"), model, backdrop, symbol,
                 nft.get("external_collection_number"), price),
            )
            if cur.rowcount:
                added += 1
            # confirmed competitor purchase of a lot we signalled recently (within 30 min)
            if nid:
                self._con.execute(
                    "UPDATE signals SET competitor_bought=1 WHERE nft_id=? AND ts <= ? AND ts >= ? "
                    "AND COALESCE(competitor_bought,0)=0",
                    (nid, ts, ts - 1800.0),
                )
            # paper offers: a purchase at/below our offer price = the seller accepted such an offer
            if nid and price > 0:
                for of in self._con.execute(
                    "SELECT id, offer_price, resale FROM paper_offers WHERE nft_id=? AND status='pending' "
                    "AND ts <= ? AND expires_ts >= ?", (nid, ts, ts),
                ).fetchall():
                    if price <= float(of["offer_price"]) + 0.011:
                        pnl = float(of["resale"]) * (1 - self.cfg.fee) - float(of["offer_price"]) - 0.01
                        self._con.execute(
                            "UPDATE paper_offers SET status='accepted', resolved_ts=?, sale_price=?, pnl=? WHERE id=?",
                            (ts, price, pnl, of["id"]),
                        )
        return added

    def _sync_sales(self, now: float) -> int:
        """Pulls confirmed purchases (market feed, READ-ONLY) into `sales`; never treats
        disappearing lots as sales. Also lazily backfills one collection per sync."""
        client = self._get_sales_client()
        if client is None:
            return 0
        added = 0
        try:
            cursor = self._get_meta("sales_cursor")
            if not cursor:
                cursor = datetime.fromtimestamp(now - 30, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            resp = client.market_actions_after(cursor, limit=20)
            added += self._ingest_sale_actions(resp.get("actions") or [], now)
            nxt = resp.get("next")
            if nxt:
                self._set_meta("sales_cursor", str(nxt))
                if not self._get_meta("sales_since"):
                    self._set_meta("sales_since", repr(now))
        except Exception as exc:  # noqa: BLE001
            if "422" in str(exc) or "CURSOR_EXPIRED" in str(exc):
                self._set_meta(
                    "sales_cursor",
                    datetime.fromtimestamp(now - 300, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
        try:
            done = set(json.loads(self._get_meta("sales_backfill_done") or "[]"))
            pending = [c.get("id") for c in self.collections if c.get("id") and c.get("id") not in done]
            if pending:
                cid = pending[0]
                resp2 = client.market_actions(collection_id=cid, limit=20)
                added += self._ingest_sale_actions(resp2.get("actions") or [], now)
                done.add(cid)
                self._set_meta("sales_backfill_done", json.dumps(sorted(done)))
        except Exception:  # noqa: BLE001
            pass
        if added:
            self._con.commit()
        return added

    def _model_sales_stats(self, collection_id: str, model: str, now: float) -> dict | None:
        sold = int(self._con.execute(
            "SELECT COUNT(*) c FROM sales WHERE collection_id=? AND model=? AND ts > ?",
            (collection_id, model, now - 86400.0),
        ).fetchone()["c"] or 0)
        if not self.last_poll_ts:
            return None
        snap = int(self._con.execute(
            "SELECT COUNT(*) c FROM lots WHERE collection_id=? AND last_seen_ts=? AND gone_ts IS NULL",
            (collection_id, self.last_poll_ts),
        ).fetchone()["c"] or 0)
        k = int(self._con.execute(
            "SELECT COUNT(*) c FROM lots WHERE collection_id=? AND model=? AND last_seen_ts=? AND gone_ts IS NULL",
            (collection_id, model, self.last_poll_ts),
        ).fetchone()["c"] or 0)
        if snap <= 0 or k <= 0:
            return None
        col = self._con.execute("SELECT listed FROM collections WHERE id=?", (collection_id,)).fetchone()
        listed = float((col["listed"] if col else 0) or 0)
        if listed <= 0:
            return None
        return {"sales": sold, "listed_est": max(1.0, k * listed / snap)}

    def sale_probabilities(self, collection_id: str, model: str | None = None,
                           now: float | None = None) -> dict:
        """Real sale probability from CONFIRMED purchases (not lot disappearances):
        P(sale within t) = 1 - exp(-lambda_sale * t), t = 30m, 1h, 3h, 6h, 12h."""
        now = now if now is not None else _ts()
        col = self._con.execute("SELECT sales_24h, listed FROM collections WHERE id=?", (collection_id,)).fetchone()
        sales24 = float(col["sales_24h"] or 0) if col else 0.0
        listed = float(col["listed"] or 0) if col else 0.0
        lam = 0.0
        source = "collection_sales"
        events = sales24
        if listed > 0 and sales24 > 0:
            lam = (sales24 / 24.0) / listed * self.cfg.floor_sale_boost
        if model:
            m = self._model_sales_stats(collection_id, model, now)
            if m and m["sales"] >= self.cfg.sale_model_min_sales and m["listed_est"] > 0:
                lam = (m["sales"] / 24.0) / m["listed_est"] * self.cfg.floor_sale_boost
                source = "model_sales"
                events = float(m["sales"])
        out: dict = {"lambda_h": lam, "source": source, "sales_24h": events}
        for k, h in (("30m", 0.5), ("1h", 1.0), ("3h", 3.0), ("6h", 6.0), ("12h", 12.0)):
            out[f"prob_{k}"] = (1.0 - math.exp(-lam * h)) if lam > 0 else 0.0
        return out

    def competition_estimate(self, now: float | None = None) -> dict:
        """Competition rate: share of matured signals whose lot was CONFIRMED bought by someone
        else within 30 min (from the sales feed). Falls back to the config value until enough
        observations are collected."""
        now = now if now is not None else _ts()
        if not self.cfg.dynamic_competition:
            return {"rate": self.cfg.fast_fill_compete, "source": "config", "sold": 0, "eligible": 0}
        since = self._get_meta("sales_since")
        try:
            since_f = float(since) if since else now - 6 * 3600.0
        except ValueError:
            since_f = now - 6 * 3600.0
        row = self._con.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(CASE WHEN competitor_bought=1 THEN 1 ELSE 0 END),0) s "
            "FROM signals WHERE ts >= ? AND ts < ?", (since_f, now - 1800.0),
        ).fetchone()
        eligible = int(row["c"] or 0)
        sold = int(row["s"] or 0)
        if eligible < self.cfg.compete_min_samples:
            return {"rate": self.cfg.fast_fill_compete, "source": "config", "sold": sold, "eligible": eligible}
        rate = min(0.35, max(0.03, sold / eligible))
        return {"rate": rate, "source": "observed", "sold": sold, "eligible": eligible}

    def confirmed_sale_stats(self, now: float | None = None) -> dict:
        """Empirical P(confirmed purchase within t) for our signals (needs sales feed)."""
        now = now if now is not None else _ts()
        since_raw = self._get_meta("sales_since")
        try:
            since_f = float(since_raw) if since_raw else 0.0
        except ValueError:
            since_f = 0.0
        out: dict = {"since": since_f, "available": since_f > 0}
        if since_f <= 0:
            for k in ("30m", "1h", "3h", "6h", "12h"):
                out[k] = {"eligible": 0, "sold": 0, "prob": None}
            return out
        for k, h in (("30m", 0.5), ("1h", 1.0), ("3h", 3.0), ("6h", 6.0), ("12h", 12.0)):
            row = self._con.execute(
                "SELECT COUNT(*) c, COALESCE(SUM(CASE WHEN EXISTS("
                " SELECT 1 FROM sales x WHERE x.nft_id = s.nft_id AND x.ts > s.ts AND x.ts <= s.ts + ?"
                ") THEN 1 ELSE 0 END),0) sold FROM signals s WHERE s.ts >= ? AND s.ts <= ?",
                (h * 3600.0, since_f, now - h * 3600.0),
            ).fetchone()
            n = int(row["c"] or 0)
            sold = int(row["sold"] or 0)
            out[k] = {"eligible": n, "sold": sold, "prob": (sold / n) if n else None}
        return out

    def _track_paper_offers(self, now: float) -> int:
        """Records lowball offers from offer_candidates() and resolves them against the sales feed."""
        self._con.execute(
            "UPDATE paper_offers SET status='expired', resolved_ts=? WHERE status='pending' AND expires_ts <= ?",
            (now, now),
        )
        active = int(self._con.execute(
            "SELECT COUNT(*) c FROM paper_offers WHERE status='pending'").fetchone()["c"] or 0)
        room = self.cfg.paper_offers_max_active - active
        if room <= 0:
            return 0
        added = 0
        for c in self.offer_candidates(limit=max(1, room * 2), target=self.cfg.paper_offers_target):
            if self._con.execute(
                    "SELECT 1 FROM paper_offers WHERE nft_id=? AND ts > ? LIMIT 1",
                    (c["nft_id"], now - 86400.0)).fetchone():
                continue
            self._con.execute(
                "INSERT INTO paper_offers(ts,nft_id,collection_id,collection,model,backdrop,number,ask,"
                "offer_price,resale,expires_ts,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, c["nft_id"], c["collection_id"], c["collection"], c["model"], c["backdrop"],
                 c["number"], c["ask"], c["offer_price"], c["resale"], now + 86400.0, "pending"),
            )
            added += 1
            if added >= room:
                break
        return added

    def offer_candidates(self, limit: int = 10, target: float = 0.5,
                         max_discount: float = 25.0) -> list[dict]:
        """Item offers slightly below the floor: if accepted, reselling at the floor nets `target`
        after 2% fee + 0.01 offer fee. One floor lot per selected collection."""
        if not self.last_poll_ts:
            return []
        now = _ts()
        fee = self.cfg.fee
        offer_fee = 0.01
        rows = self._con.execute(
            "SELECT l.nft_id, l.collection_id, l.collection, l.model, l.backdrop, l.number, l.price, "
            "c.floor FROM lots l JOIN collections c ON c.id=l.collection_id "
            "WHERE l.last_seen_ts=? AND l.gone_ts IS NULL ORDER BY l.price ASC",
            (self.last_poll_ts,),
        ).fetchall()
        seen: set[str] = set()
        out: list[dict] = []
        for r in rows:
            cid = r["collection_id"]
            if cid in seen:
                continue
            seen.add(cid)
            ask = float(r["price"] or 0)
            floor = float(r["floor"] or ask)
            if ask <= 0 or floor <= 0:
                continue
            offer = math.floor((floor * (1 - fee) - offer_fee - target) * 100.0 + 1e-9) / 100.0
            if offer <= 0 or offer >= ask:
                continue
            disc = (1 - offer / ask) * 100.0
            if disc > max_discount:
                continue
            net = floor * (1 - fee) - offer - offer_fee
            if net < target:
                continue
            sp = self.sale_probabilities(cid, r["model"], now)
            out.append({
                "nft_id": r["nft_id"], "collection_id": cid, "collection": r["collection"],
                "model": r["model"], "backdrop": r["backdrop"], "number": r["number"],
                "ask": ask, "offer_price": offer, "discount_pct": disc, "resale": floor,
                "expected_net": net, "sale_prob_12h": sp["prob_12h"],
                "realizable_profit": net * sp["prob_12h"],
            })
        out.sort(key=lambda x: (-x["realizable_profit"], x["discount_pct"]))
        return out[: max(0, limit)]

    def collection_offer_candidates(self, limit: int = 8) -> list[dict]:
        """Trait-aware collection offers: bid slightly below the cheapest listing of a specific
        (model, backdrop) trait, so resale at the trait floor nets >= trait_offer_margin."""
        if not self.last_poll_ts:
            return []
        rows = self._con.execute(
            "SELECT nft_id, collection_id, collection, model, backdrop, number, price FROM lots "
            "WHERE last_seen_ts=? AND gone_ts IS NULL ORDER BY price ASC", (self.last_poll_ts,),
        ).fetchall()
        by_col: dict[str, dict[tuple[str, str], dict]] = {}
        for r in rows:
            try:
                p = float(r["price"] or 0)
            except (TypeError, ValueError):
                continue
            if p <= 0:
                continue
            d = by_col.setdefault(r["collection_id"], {})
            key = (r["model"], r["backdrop"])
            if key not in d:
                d[key] = {"A": p, "ask": p, "nft_id": r["nft_id"], "collection": r["collection"],
                          "model": r["model"], "backdrop": r["backdrop"], "number": r["number"]}
        out: list[dict] = []
        now = _ts()
        for cid, traits in by_col.items():
            plans = []
            for (model, backdrop), t in traits.items():
                a = t["A"]
                cap = math.floor(a * 0.88 * 100.0 + 1e-9) / 100.0
                if cap < 0.5:
                    continue
                bid = math.floor(a * (1 - self.cfg.fee - self.cfg.trait_offer_margin) * 100.0 + 1e-9) / 100.0
                bid = min(bid, cap)
                bid = max(0.5, bid)
                if bid > cap or bid >= t["ask"]:
                    continue
                margin = (a * (1 - self.cfg.fee) - bid) / a if a else 0.0
                if margin < self.cfg.trait_min_margin:
                    continue
                sp = self.sale_probabilities(cid, model, now)
                plans.append({
                    "collection_id": cid, "collection": t["collection"], "model": model, "backdrop": backdrop,
                    "number": t["number"], "nft_id": t["nft_id"], "ask": t["ask"], "A": a, "bid": bid,
                    "margin": margin, "expected_net": a * (1 - self.cfg.fee) - bid - 0.01,
                    "sale_prob_12h": sp["prob_12h"],
                })
            plans.sort(key=lambda x: (-x["A"], -x["margin"]))
            out.extend(plans[: self.cfg.trait_max_offers])
        out.sort(key=lambda x: (-(x["expected_net"] * max(0.01, x["sale_prob_12h"])), -x["A"]))
        return out[: max(0, limit)]

    def _mispriced_signals(self, current_items: dict, col_by_id: dict, prev_col_floor: dict,
                           vwap_by_id: dict, avg_by_id: dict, now: float) -> list[dict]:
        cfg = self.cfg
        out: list[dict] = []
        rows = self._con.execute(
            "SELECT collection_id, model, backdrop, symbol, price FROM sales WHERE ts > ?",
            (now - 14 * 86400.0,),
        ).fetchall()
        sales_by: dict[tuple[str, str, str], list[tuple[float, str]]] = {}
        for r in rows:
            try:
                p = float(r["price"] or 0)
            except (TypeError, ValueError):
                continue
            if p > 0:
                sales_by.setdefault((r["collection_id"], r["model"], r["backdrop"]), []).append(
                    (p, str(r["symbol"] or "?")))
        by_col: dict[str, dict[tuple[str, str], list[tuple[float, str, dict]]]] = {}
        for nid, it in current_items.items():
            cid = it.get("collection_id")
            try:
                p = float(it.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if p <= 0:
                continue
            m, b = parse_pair(it)
            by_col.setdefault(cid, {}).setdefault((m, b), []).append((p, nid, it))
        for cid, traits in by_col.items():
            col = col_by_id.get(cid, {})
            sales24 = int(col.get("sales_24h_count") or 0)
            if sales24 < cfg.min_sales_24h:
                continue
            listed = int(col.get("listed_count") or 0)
            turn = (sales24 / listed) if listed else 0.0
            if turn < cfg.min_turnover:
                continue
            pf = prev_col_floor.get(cid)
            cur_floor = float(col.get("floor_price") or 0)
            if pf and cur_floor and cur_floor < pf * 0.98:
                continue  # collection floor is falling -> no mispriced flips
            refs = [v for v in (vwap_by_id.get(cid), avg_by_id.get(cid)) if v and v > 0]
            for (model, backdrop), lots in traits.items():
                lots_sorted = sorted(lots, key=lambda x: x[0])
                price0, nid0, it0 = lots_sorted[0]
                others = [p for p, _, _ in lots_sorted[1:]]
                srows = sales_by.get((cid, model, backdrop), [])
                comp_prices = others + [p for p, _ in srows]
                if len(comp_prices) < cfg.min_comparable_sales:
                    continue
                cand_sym = parse_symbol(it0)
                comp_syms = [parse_symbol(x[2]) for x in lots_sorted[1:]] + [s for _, s in srows]
                if comp_syms and len(set(comp_syms)) == 1 and comp_syms[0] != cand_sym:
                    continue  # cheaper because of a different symbol, not a mispriced trait
                fair = _median_dec(comp_prices)
                if fair <= 0 or price0 > fair * (1 - cfg.min_flip_discount):
                    continue
                cheapest_other = min(others) if others else fair
                target = math.floor(min(fair, cheapest_other) * 0.995 * 100.0 + 1e-9) / 100.0
                expected = target * (1 - cfg.fee) - price0
                if expected < cfg.min_profit:
                    continue
                if refs and target > min(refs) * cfg.max_exit_to_vwap:
                    continue
                sp = self.sale_probabilities(cid, model, now)
                if cfg.min_sale_prob_12h > 0 and sp["prob_12h"] < cfg.min_sale_prob_12h:
                    continue
                if cfg.min_realizable_profit > 0 and expected * sp["prob_12h"] < cfg.min_realizable_profit:
                    continue
                if self._signal_exists(nid0, price0):
                    continue
                out.append({
                    "ts": now, "collection_id": cid, "collection": col.get("name", "?"), "model": model,
                    "backdrop": backdrop, "nft_id": nid0, "entry": price0, "exit_ask": target,
                    "expected_net": expected, "discount_pct": (1 - price0 / (target + 0.01)) * 100,
                    "pair_depth": len(lots_sorted), "turnover": turn, "sales_24h": sales24,
                    "source": "mispriced_flip", "target_nft_id": None,
                })
                if len(out) >= 5:
                    return out
        return out

    def _crossed_book_signals(self, now: float, current_items: dict, col_by_id: dict) -> list[dict]:
        """Buy a listing cheaper than the best active collection offer and immediately sell into it.
        Uses READ-ONLY Partner GET /collection-offers/{id}/all (no POST) on a rotating subset."""
        cfg = self.cfg
        client = self._get_sales_client()
        if client is None or not col_by_id:
            return []
        cids = list(col_by_id.keys())
        n = max(1, min(cfg.crossed_offers_per_poll, len(cids)))
        start = (self.poll_count * n) % len(cids)
        picked = [cids[(start + i) % len(cids)] for i in range(n)]
        offers_by_col: dict[str, list[dict]] = {}
        for cid in picked:
            offs: list[dict] = []
            for scope in ("broad", "trait"):
                try:
                    data = client.collection_offers(cid, scope=scope, limit=100, offset=0) or {}
                except Exception:  # noqa: BLE001
                    continue
                for raw in data.get("offers") or []:
                    if raw.get("status") not in (None, "pending"):
                        continue
                    try:
                        avail = raw.get("available_nfts")
                        avail_i = int(avail if avail is not None else (raw.get("max_nfts") or 1))
                        if avail_i <= 0:
                            continue
                        amt = float(raw.get("amount") or 0)
                    except (TypeError, ValueError):
                        continue
                    if amt <= 0:
                        continue
                    sc = raw.get("scope") or {}
                    offs.append({"id": raw.get("id"), "amount": amt, "avail": avail_i,
                                 "models": list(sc.get("models") or []),
                                 "backdrops": list(sc.get("backdrops") or []),
                                 "symbols": list(sc.get("symbols") or [])})
            offers_by_col[cid] = offs
        remaining: dict[str, int] = {o["id"]: o["avail"] for offs in offers_by_col.values() for o in offs}
        out: list[dict] = []
        for nid, it in current_items.items():
            cid = it.get("collection_id")
            offs = offers_by_col.get(cid)
            if not offs:
                continue
            try:
                price = float(it.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            col = col_by_id.get(cid, {})
            sales24 = int(col.get("sales_24h_count") or 0)
            if sales24 < cfg.min_sales_24h:
                continue
            listed = int(col.get("listed_count") or 0)
            turn = (sales24 / listed) if listed else 0.0
            if turn < cfg.min_turnover:
                continue
            model, backdrop = parse_pair(it)
            symbol = parse_symbol(it)
            best = None
            for o in offs:
                if remaining.get(o["id"], o["avail"]) <= 0:
                    continue
                if o["models"] and model not in o["models"]:
                    continue
                if o["backdrops"] and backdrop not in o["backdrops"]:
                    continue
                if o["symbols"] and symbol not in o["symbols"]:
                    continue
                if best is None or o["amount"] > best["amount"]:
                    best = o
            if best is None:
                continue
            profit = best["amount"] * (1 - cfg.fee) - price - 0.01
            if profit < max(1.0, price * 0.04):
                continue
            if self._signal_exists(nid, price):
                continue
            remaining[best["id"]] = remaining.get(best["id"], best["avail"]) - 1
            out.append({
                "ts": now, "collection_id": cid, "collection": col.get("name", "?"), "model": model,
                "backdrop": backdrop, "nft_id": nid, "entry": price, "exit_ask": best["amount"],
                "expected_net": profit, "discount_pct": (1 - price / best["amount"]) * 100 if best["amount"] else 0,
                "pair_depth": 1, "turnover": turn, "sales_24h": sales24,
                "source": "crossed_book", "target_nft_id": None, "offer_id": best["id"],
            })
        out.sort(key=lambda x: -x["expected_net"])
        return out[:10]

    def _signal_exists(self, nft_id: str, entry: float) -> bool:
        # a lot can be bought only once: never signal an nft that already has a paper trade
        if self._con.execute("SELECT 1 FROM trades WHERE nft_id=? LIMIT 1", (nft_id,)).fetchone():
            return True
        row = self._con.execute(
            "SELECT 1 FROM signals WHERE nft_id=? AND ABS(entry-?) < 0.011 AND ts > ? LIMIT 1",
            (nft_id, entry, _ts() - 6 * 3600),
        ).fetchone()
        return row is not None

    def _model_speed(self, now: float) -> dict[tuple[str, str], float]:
        """Empirical time-to-sale per (collection, model): observed lot-hours / disappeared lots,
        scaled by the same haircut/calibration as the collection hazard. Only models with enough
        history are returned; callers fall back to the collection hazard for the rest."""
        rows = self._con.execute(
            "SELECT collection_id, model, first_seen_ts, gone_ts FROM lots "
            "WHERE model IS NOT NULL AND floor_at_first IS NOT NULL AND floor_at_first > 0"
        ).fetchall()
        agg: dict[tuple[str, str], list[float]] = {}
        for r in rows:
            key = (r["collection_id"], r["model"])
            end = r["gone_ts"] or now
            hours = max(0.0, (end - r["first_seen_ts"]) / 3600.0)
            d = agg.setdefault(key, [0.0, 0.0])
            d[1] += hours
            if r["gone_ts"]:
                d[0] += 1.0
        scale = self.cfg.hazard_haircut * self.cfg.hazard_mult
        out: dict[tuple[str, str], float] = {}
        if scale <= 0:
            return out
        for key, (gone, hours) in agg.items():
            if gone >= self.cfg.model_speed_min_events and hours >= self.cfg.model_speed_min_hours:
                out[key] = (hours / gone) / scale
        return out

    def _hazard(self, collection_id: str) -> float:
        """Observed hazard (disappearances per lot-hour) in the floor zone for a collection."""
        rows = self._con.execute(
            "SELECT first_seen_ts, gone_ts, floor_at_first FROM lots WHERE collection_id=?", (collection_id,)
        ).fetchall()
        now = _ts()
        events = 0
        lot_hours = 0.0
        for r in rows:
            if not r["floor_at_first"]:
                continue
            # all tracked lots are in the floor zone (we only take 50 cheapest)
            end = r["gone_ts"] or now
            lot_hours += max(0.0, (end - r["first_seen_ts"]) / 3600.0)
            if r["gone_ts"]:
                events += 1
        if events >= 3 and lot_hours > 0.5:
            return max(0.01, (events / lot_hours) * self.cfg.hazard_haircut * self.cfg.hazard_mult)
        col = self._con.execute("SELECT sales_24h, listed FROM collections WHERE id=?", (collection_id,)).fetchone()
        if col and col["listed"]:
            turnover = min(0.95, col["sales_24h"] / col["listed"])
            # average listing hazard x3 (floor-zone lots sell faster than average) x calibration
            return max(0.01, -math.log(1 - turnover) / 24.0 * 3.0 * self.cfg.hazard_mult)
        return 0.05

    def _open_trade(self, sig: dict, now: float) -> None:
        lam = self._hazard(sig["collection_id"])
        delay_h = random.Random(sig["id"] * 7919 + 17).expovariate(lam)
        delay_h = min(max(delay_h, 0.05), 72.0)
        probs = [1 - math.exp(-lam * h) for h in (1, 6, 24, 72)]
        cur = self._con.execute(
            "INSERT INTO trades(signal_id,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,"
            "expected_net,fee,opened_ts,scheduled_exit_ts,status,mark,mark_ts,lam,prob_1h,prob_6h,prob_24h,"
            "prob_72h,target_nft_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sig["id"], sig["collection_id"], sig["collection"], sig["model"], sig["backdrop"], sig["nft_id"],
                sig["entry"], sig["exit_ask"], sig["expected_net"], self.cfg.fee, now, now + delay_h * 3600,
                "open", sig["entry"], now, lam, probs[0], probs[1], probs[2], probs[3],
                sig.get("target_nft_id"),
            ),
        )
        if sig.get("source") == "crossed_book":
            # buy + instant sell into the matched collection offer: trade closes immediately
            self._con.execute(
                "UPDATE trades SET status='closed', scheduled_exit_ts=?, exit_ts=?, exit_price=?, pnl=?, "
                "mark=?, mark_ts=? WHERE id=?",
                (now, now, sig["exit_ask"], sig["expected_net"], sig["exit_ask"], now, cur.lastrowid),
            )

    def _manage_trades(self, now: float, current_pairs: dict) -> None:
        for t in [dict(r) for r in self._con.execute("SELECT * FROM trades WHERE status='open'")]:
            key = (t["collection_id"], t["model"], t["backdrop"])
            lots = current_pairs.get(key) or []
            # exclude the paper-bought lot itself: we model it as removed from the book
            others = [float(x["price"]) for x in lots if x.get("id") != t["nft_id"]]
            floor_now = min(others, default=None)
            mark = t["exit_ask"] if floor_now is None else min(t["exit_ask"], floor_now - 0.01)
            if t["scheduled_exit_ts"] <= now:
                # sell into the market as it is now (may be below the original target)
                exit_price = mark
                proceeds = exit_price * (1 - t["fee"])
                pnl = proceeds - t["entry"]
                self._con.execute(
                    "UPDATE trades SET status='closed', exit_ts=?, exit_price=?, pnl=?, mark=?, mark_ts=? WHERE id=?",
                    (now, exit_price, pnl, exit_price, now, t["id"]),
                )
            else:
                self._con.execute("UPDATE trades SET mark=?, mark_ts=? WHERE id=?", (mark, now, t["id"]))

    def _update_metrics(self, selected: list[dict]) -> dict[str, dict]:
        """Fetches hourly metrics in parallel: last-hour avg price and VWAP over 24h (real sales)."""
        def _one(col: dict):
            try:
                return col["id"], self.client.metrics(col["id"], group_by="hour")
            except Exception:  # noqa: BLE001
                return col["id"], None

        out: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(selected))), thread_name_prefix="gf-metrics") as ex:
            fetched = list(ex.map(_one, selected))
        for cid, m in fetched:
            if not m:
                continue
            hist = m.get("history") or []
            if not hist:
                continue
            avg = float(hist[-1].get("avg_price") or 0) or None
            vol = 0.0
            cnt = 0.0
            for h in hist:
                try:
                    v = float(h.get("total_volume") or 0)
                    a = float(h.get("avg_price") or 0)
                except (TypeError, ValueError):
                    continue
                if v > 0 and a > 0:
                    vol += v
                    cnt += v / a
            vwap = (vol / cnt) if cnt > 0 else None
            out[cid] = {"avg": avg, "vwap": vwap}
            self._con.execute(
                "UPDATE collections SET avg_sale_1h=?, vwap_24h=? WHERE id=?", (avg, vwap, cid)
            )
        return out

    def _save_equity(self, now: float) -> None:
        for cap in self.cfg.capitals:
            s = self.portfolio_state(cap, now)
            self._con.execute(
                "INSERT INTO equity(ts,capital,cash,positions_value,equity,open_positions) VALUES(?,?,?,?,?,?)",
                (now, cap, s["cash"], s["positions_value"], s["equity"], s["open_positions"]),
            )

    # --- portfolio simulation --------------------------------------------
    def portfolio_state(self, capital: float, now: float | None = None) -> dict:
        """Sequential simulation of one capital bucket over all trades."""
        now = now or _ts()
        trades = [dict(r) for r in self._con.execute("SELECT * FROM trades ORDER BY opened_ts, id")]
        cash = capital
        positions: dict[int, dict] = {}
        peak = capital
        max_dd = 0.0
        taken = 0
        realized = 0.0

        def proceeds_of(p: dict) -> float:
            if p["status"] == "closed" and p["exit_price"] is not None:
                return p["exit_price"] * (1 - p["fee"])
            return p["exit_ask"] * (1 - p["fee"])

        for t in trades:
            # close first
            for tid in [k for k, p in positions.items() if p["scheduled_exit_ts"] <= t["opened_ts"]]:
                p = positions.pop(tid)
                proceeds = proceeds_of(p)
                cash += proceeds
                realized += proceeds - p["entry"]
            if cash >= t["entry"] and t["opened_ts"] <= now:
                cash -= t["entry"]
                positions[t["id"]] = t
                taken += 1
                eq = cash + sum(p["entry"] for p in positions.values())
                peak = max(peak, eq)
                max_dd = max(max_dd, peak - eq)
        # close positions whose exit time has passed by `now`, then mark the rest
        for tid in [k for k, p in positions.items() if p["scheduled_exit_ts"] <= now]:
            p = positions.pop(tid)
            proceeds = proceeds_of(p)
            cash += proceeds
            realized += proceeds - p["entry"]
        unrealized = 0.0
        positions_value = 0.0
        for p in positions.values():
            mark = p["mark"] if p["mark"] else p["entry"]
            value = mark * (1 - p["fee"])
            positions_value += value
            unrealized += value - p["entry"]
        equity = cash + positions_value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        return {
            "capital": capital, "cash": cash, "positions_value": positions_value, "equity": equity,
            "open_positions": len(positions), "trades_taken": taken, "realized_pnl": realized,
            "unrealized_pnl": unrealized, "max_drawdown": max_dd,
            "return_pct": (equity / capital - 1) * 100,
        }

    # --- statistics -------------------------------------------------------
    def stats(self) -> dict:
        now = _ts()
        uptime_min = (now - self.started_ts) / 60
        n_sig = self._con.execute("SELECT COUNT(*) c FROM signals").fetchone()["c"]
        by_status = {r["status"]: r["c"] for r in self._con.execute("SELECT status, COUNT(*) c FROM signals GROUP BY status")}
        reasons = {r["reason"]: r["c"] for r in self._con.execute(
            "SELECT COALESCE(reason,'?') reason, COUNT(*) c FROM signals WHERE status='missed' GROUP BY reason")}
        trades = [dict(r) for r in self._con.execute("SELECT * FROM trades")]
        closed = [t for t in trades if t["status"] == "closed"]
        opened = [t for t in trades if t["status"] == "open"]
        exp_nets = [t["expected_net"] for t in trades]
        pnls = [t["pnl"] for t in closed]
        wins = sum(1 for p in pnls if p > 0)
        # realized + marked
        marked_pnl = []
        for t in trades:
            if t["status"] == "closed":
                marked_pnl.append(t["pnl"])
            else:
                marked_pnl.append((t["mark"] or t["entry"]) * (1 - t["fee"]) - t["entry"])
        port = [self.portfolio_state(c, now) for c in self.cfg.capitals]
        rates = self.rates()
        usd = rates["gram_usd"]
        if usd:
            for p in port:
                p["equity_usd"] = p["equity"] * usd
                p["pnl_usd"] = (p["equity"] - p["capital"]) * usd
                p["realized_usd"] = p["realized_pnl"] * usd
                p["unrealized_usd"] = p["unrealized_pnl"] * usd
                p["capital_usd"] = p["capital"] * usd
        # per collection
        per_col: dict[str, dict] = {}
        for t in trades:
            d = per_col.setdefault(t["collection"], {"trades": 0, "exp": 0.0, "closed": 0, "pnl": 0.0})
            d["trades"] += 1
            d["exp"] += t["expected_net"]
            if t["status"] == "closed":
                d["closed"] += 1
                d["pnl"] += t["pnl"]
        hazards = {
            r["id"]: round(self._hazard(r["id"]), 4)
            for r in self._con.execute("SELECT id FROM collections")
        }
        filled = int(by_status.get("filled", 0))
        missed = int(by_status.get("missed", 0))
        ev24 = [t["prob_24h"] * t["expected_net"] for t in trades]
        realized_sum = sum(pnls) if pnls else 0.0
        sum_marked = sum(marked_pnl) if marked_pnl else 0.0
        lots_tracked = self._con.execute("SELECT COUNT(*) c FROM lots").fetchone()["c"]
        lots_gone = self._con.execute("SELECT COUNT(*) c FROM lots WHERE gone_ts IS NOT NULL").fetchone()["c"]
        # signals and fill rate by source (pair_gap / below_prev_floor)
        by_source: dict[str, dict] = {}
        for r in self._con.execute(
            "SELECT source, COUNT(*) total, SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) filled, "
            "SUM(CASE WHEN status='missed' THEN 1 ELSE 0 END) missed FROM signals GROUP BY source"
        ):
            fl, ms = int(r["filled"] or 0), int(r["missed"] or 0)
            by_source[r["source"] or "?"] = {
                "signals": int(r["total"] or 0), "filled": fl, "missed": ms,
                "fill_rate": (fl / (fl + ms) * 100) if (fl + ms) else None,
            }
        # open positions: marked below target, in minus, worst open
        open_marked_down = 0
        open_in_minus = 0
        worst_open = None
        for t in opened:
            mark = t["mark"] if t["mark"] is not None else t["entry"]
            if (t["exit_ask"] or 0) and mark < t["exit_ask"] - 0.005:
                open_marked_down += 1
            mpnl = mark * (1 - t["fee"]) - t["entry"]
            if mpnl < 0:
                open_in_minus += 1
            if worst_open is None or mpnl < worst_open["marked_pnl"]:
                worst_open = {
                    "id": t["id"], "collection": t["collection"], "model": t["model"],
                    "backdrop": t["backdrop"], "entry": t["entry"], "exit_ask": t["exit_ask"],
                    "mark": mark, "marked_pnl": mpnl,
                }
        unrealized_sum = sum_marked - realized_sum
        day_ago = now - 86400
        l24_sig = self._con.execute("SELECT COUNT(*) c FROM signals WHERE ts > ?", (day_ago,)).fetchone()["c"]
        l24_tr = self._con.execute("SELECT COUNT(*) c FROM trades WHERE opened_ts > ?", (day_ago,)).fetchone()["c"]
        l24_cl = self._con.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(pnl), 0) s FROM trades WHERE status='closed' AND exit_ts > ?", (day_ago,)
        ).fetchone()
        last24h = {
            "signals": int(l24_sig or 0), "trades": int(l24_tr or 0),
            "closed": int(l24_cl["c"] or 0), "realized": float(l24_cl["s"] or 0.0),
            "realized_usd": (float(l24_cl["s"] or 0.0) * usd) if usd else None,
        }

        def _usd(v):
            return v * usd if (usd and v is not None) else None

        return {
            "now": now, "uptime_min": uptime_min, "polls": self.poll_count,
            "last24h": last24h,
            "gram_usd": usd, "gram_rub": rates["gram_rub"], "rates_updated_ts": rates["updated_ts"],
            "realized_usd": _usd(realized_sum), "unrealized_usd": _usd(unrealized_sum),
            "sum_marked_usd": _usd(sum_marked), "avg_expected_usd": _usd(statistics.mean(exp_nets) if exp_nets else None),
            "avg_closed_usd": _usd(statistics.mean(pnls) if pnls else None),
            "avg_ev24_usd": _usd(statistics.mean(ev24) if ev24 else None),
            "collections": len(self.collections), "signals": n_sig, "signals_by_status": by_status,
            "filled": filled, "missed": missed,
            "fill_rate": (filled / (filled + missed) * 100) if (filled + missed) else None,
            "missed_reasons": reasons, "trades": len(trades), "open": len(opened), "closed": len(closed),
            "avg_expected_net": statistics.mean(exp_nets) if exp_nets else None,
            "median_expected_net": statistics.median(exp_nets) if exp_nets else None,
            "avg_closed_pnl": statistics.mean(pnls) if pnls else None,
            "win_rate": (wins / len(pnls) * 100) if pnls else None,
            "avg_marked_pnl": statistics.mean(marked_pnl) if marked_pnl else None,
            "sum_marked_pnl": sum_marked,
            "realized_sum": realized_sum,
            "unrealized_sum": unrealized_sum,
            "avg_ev24": statistics.mean(ev24) if ev24 else None,
            "sum_ev24": sum(ev24) if ev24 else 0.0,
            "lots_tracked": lots_tracked, "lots_gone": lots_gone,
            "by_source": by_source,
            "open_marked_down": open_marked_down, "open_in_minus": open_in_minus,
            "worst_open": worst_open,
            "portfolios": port, "per_collection": per_col, "hazards": hazards,
            "sale_stats": self.confirmed_sale_stats(now),
            "competition": self.competition_estimate(now),
            "paper_offers": {
                "pending": int(self._con.execute("SELECT COUNT(*) c FROM paper_offers WHERE status='pending'").fetchone()["c"] or 0),
                "accepted": int(self._con.execute("SELECT COUNT(*) c FROM paper_offers WHERE status='accepted'").fetchone()["c"] or 0),
                "expired": int(self._con.execute("SELECT COUNT(*) c FROM paper_offers WHERE status='expired'").fetchone()["c"] or 0),
                "pnl": float(self._con.execute("SELECT COALESCE(SUM(pnl),0) s FROM paper_offers WHERE status='accepted'").fetchone()["s"] or 0.0),
            },
            "last_error": self.last_error,
        }

    def report_text(self, full: bool = True) -> str:
        s = self.stats()
        def f(v, d=2):
            return "-" if v is None else f"{v:.{d}f}"
        lines = []
        usd = s.get("gram_usd")
        rub = s.get("gram_rub")

        def u(v, sign=False):
            if v is None or not usd:
                return ""
            return (f"${v:+.2f}" if sign else f"${v:.2f}")

        lines.append("GIFTFLIP — PAPER-СИМУЛЯЦИЯ (реальных сделок нет)")
        if usd:
            lines.append(f"курс: 1 GRAM = ${usd:.4f}" + (f" = {rub:.2f} ₽" if rub else ""))
        lines.append(f"uptime: {s['uptime_min']:.0f} мин | опросов: {s['polls']} | коллекций: {s['collections']}")
        lines.append(f"Сигналы: {s['signals']} {s['signals_by_status']} | fill rate: {f(s['fill_rate'], 1)}%")
        lines.append(f"  пропуски: {s['missed_reasons']}")
        lines.append(f"Сделки (paper): {s['trades']} (открыто {s['open']}, закрыто {s['closed']})")
        avg_exp = f"+{s['avg_expected_net']:.2f}" if s['avg_expected_net'] is not None else "-"
        med_exp = f"{s['median_expected_net']:.2f}" if s['median_expected_net'] is not None else "-"
        lines.append(f"  ожидаемая прибыль на сделку: avg {avg_exp} (мед. {med_exp}) GRAM | "
                     f"EV24: {f(s['avg_ev24'])}")
        lines.append(f"  закрытые: avg {f(s['avg_closed_pnl'])} GRAM"
                     + (f" ({u(s['avg_closed_usd'], True)})" if u(s.get('avg_closed_usd')) else "")
                     + f", винрейт {f(s['win_rate'], 1)}%, сумма {f(s['realized_sum'])} GRAM"
                     + (f" ({u(s['realized_usd'], True)})" if u(s.get('realized_usd')) else ""))
        lines.append(f"  открытые (бумажная оценка по цели, НЕ реализовано): {f(s['unrealized_sum'])} GRAM"
                     + (f" ({u(s['unrealized_usd'], True)})" if u(s.get('unrealized_usd')) else ""))
        lines.append(f"  лоты у флора: {s['lots_tracked']} отслежено, {s['lots_gone']} ушло")
        if s["by_source"]:
            parts = ", ".join(
                f"{k}: {v['signals']} сигн / fill {f(v['fill_rate'], 1)}%"
                for k, v in s["by_source"].items()
            )
            lines.append(f"  по источникам: {parts}")
        wo = s["worst_open"]
        lines.append(
            f"  открытые: mark<цели {s['open_marked_down']} из {s['open']}, в минусе {s['open_in_minus']}"
            + (f"; худшая #{wo['id']} {wo['collection']} ({wo['marked_pnl']:+.2f})" if wo else "")
        )
        lines.append("")
        lines.append("Портфели по капиталу:")
        for p in s["portfolios"]:
            usd_note = f" ({p['equity_usd']:,.2f} $)" if p.get("equity_usd") is not None else ""
            lines.append(
                f"  {p['capital']:>7.0f} GRAM: сделок {p['trades_taken']:>2}, equity {p['equity']:.2f}{usd_note}, "
                f"realized {p['realized_pnl']:+.2f}, open {p['open_positions']} ({p['unrealized_pnl']:+.2f}), "
                f"maxDD {p['max_drawdown']:.2f}, return {p['return_pct']:+.2f}%"
            )
        if full:
            lines.append("")
            lines.append("коллекции (floor / VWAP24 / sales24 / listed / lam):")
            vw = {r["id"]: r["vwap_24h"] for r in self._con.execute("SELECT id, vwap_24h FROM collections")}
            for c in self.collections[:12]:
                cid = c["id"]
                lines.append(f"  {c.get('name','?')[:22]:22} floor {float(c.get('floor_price') or 0):7.2f} "
                             f"vwap {float(vw.get(cid) or 0):7.2f} sales24 {int(c.get('sales_24h_count') or 0):5d} "
                             f"listed {int(c.get('listed_count') or 0):6d} lam {s['hazards'].get(cid, 0):.3f}")
            lines.append("")
            lines.append("последние сделки:")
            rows = self._con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 12").fetchall()
            for t in rows:
                lines.append(
                    f"  #{t['id']} {t['collection'][:18]:18} {t['model'][:14]:14}/{t['backdrop'][:12]:12} "
                    f"entry {t['entry']:.2f} ask {t['exit_ask']:.2f} exp {t['expected_net']:+.2f} "
                    f"{t['status']} mark {t['mark']:.2f}"
                )
            if self.last_error:
                lines.append("")
                lines.append("last error: " + self.last_error)
        return "\n".join(lines)

    def final_report(self) -> dict:
        s = self.stats()
        s["summary_text"] = self.report_text(full=True)
        return s


def _locked(method):
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    wrapper.__name__ = method.__name__
    return wrapper


for _name in ("poll_once", "stats", "portfolio_state", "report_text", "final_report", "rates",
              "opportunities"):
    setattr(Engine, _name, _locked(getattr(Engine, _name)))
