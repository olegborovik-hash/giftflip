"""Paper watch: polls the floor zone of Portals collections and records
listing lifecycles in SQLite.

What it measures (no real money, public API only):
  - new listings that appear below the *previous* pair floor (flip signals)
  - how long such lots and other floor-zone lots stay listed before disappearing
  - changes of the pair floor over time

Run:
  python -m giftflip watch --interval 60 --collections 10
  python -m giftflip stats
"""
from __future__ import annotations

import sqlite3
import statistics
import time
from datetime import datetime
from pathlib import Path

from .portals import PortalsPublic, parse_pair, parse_symbol


def _iso_ts(value) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None

SCHEMA = """
CREATE TABLE IF NOT EXISTS lots (
  nft_id TEXT PRIMARY KEY,
  collection_id TEXT,
  collection TEXT,
  model TEXT,
  backdrop TEXT,
  symbol TEXT,
  number INTEGER,
  first_seen_ts REAL,
  first_seen_price REAL,
  listed_at_ts REAL,
  last_seen_ts REAL,
  last_price REAL,
  gone_ts REAL,
  floor_when_seen REAL,
  signal_discount_pct REAL,
  signal_net_profit REAL
);
CREATE TABLE IF NOT EXISTS events (
  ts REAL,
  nft_id TEXT,
  type TEXT,
  price REAL,
  pair_floor_prev REAL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_lots_pair ON lots(collection_id, model, backdrop);
CREATE INDEX IF NOT EXISTS idx_lots_seen ON lots(last_seen_ts);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path), timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r["name"] for r in con.execute("PRAGMA table_info(lots)")}
    if "listed_at_ts" not in cols:
        con.execute("ALTER TABLE lots ADD COLUMN listed_at_ts REAL")
    return con


def _meta_get(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _meta_set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def poll_once(
    client: PortalsPublic,
    con: sqlite3.Connection,
    n_collections: int = 10,
    pages: int = 1,
    zone_pct: float = 2.0,
    fee: float = 0.02,
) -> dict:
    now = time.time()
    prev_ts = float(_meta_get(con, "last_poll_ts") or 0)
    collections = client.collections(limit=100)
    collections.sort(key=lambda c: int(c.get("sales_24h_count") or 0), reverse=True)
    selected = collections[:n_collections]

    # previous pair floors (from lots actively seen on the previous poll)
    prev_floors: dict[tuple[str, str, str], float] = {}
    if prev_ts:
        for row in con.execute(
            "SELECT collection_id, model, backdrop, MIN(last_price) AS f FROM lots "
            "WHERE last_seen_ts=? AND gone_ts IS NULL GROUP BY collection_id, model, backdrop",
            (prev_ts,),
        ):
            prev_floors[(row["collection_id"], row["model"], row["backdrop"])] = float(row["f"])

    seen_ids: set[str] = set()
    active_prev: set[str] = {
        r["nft_id"] for r in con.execute("SELECT nft_id FROM lots WHERE last_seen_ts=? AND gone_ts IS NULL", (prev_ts,))
    } if prev_ts else set()
    new_signals: list[dict] = []
    new_count = 0

    for col in selected:
        items: list[dict] = []
        for page in range(pages):
            resp = client.nfts_search(col["id"], limit=50, offset=page * 50, sort="price_asc")
            results = resp.get("results", [])
            items.extend(results)
            if len(results) < 50:
                break
        floor = float(col.get("floor_price") or 0)
        zone_limit = floor * (1 + zone_pct / 100.0) if floor else None

        for it in items:
            if it.get("status") not in (None, "listed"):
                continue
            price = float(it.get("price") or 0)
            if price <= 0 or (zone_limit and price > zone_limit):
                continue
            nft_id = it.get("id")
            if not nft_id:
                continue
            seen_ids.add(nft_id)
            model, backdrop = parse_pair(it)
            row = con.execute("SELECT nft_id, gone_ts, first_seen_ts FROM lots WHERE nft_id=?", (nft_id,)).fetchone()
            if row is None:
                new_count += 1
                pf = prev_floors.get((col["id"], model, backdrop))
                disc = net = None
                if pf and price < pf - 0.011:
                    resale = pf - 0.01
                    net = resale * (1 - fee) - price
                    disc = (1 - price / pf) * 100
                    ev = {
                        "ts": now,
                        "nft_id": nft_id,
                        "collection": col.get("name", "?"),
                        "model": model,
                        "backdrop": backdrop,
                        "price": price,
                        "pair_floor_prev": pf,
                        "discount_pct": disc,
                        "net_profit": net,
                    }
                    new_signals.append(ev)
                    con.execute(
                        "INSERT INTO events(ts,nft_id,type,price,pair_floor_prev,note) VALUES(?,?,?,?,?,?)",
                        (now, nft_id, "signal", price, pf, f"disc={disc:.2f}% net={net:.2f}"),
                    )
                con.execute(
                    "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,symbol,number,"
                    "first_seen_ts,first_seen_price,listed_at_ts,last_seen_ts,last_price,floor_when_seen,"
                    "signal_discount_pct,signal_net_profit) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        nft_id, col["id"], col.get("name", "?"), model, backdrop, parse_symbol(it),
                        it.get("external_collection_number"), now, price, _iso_ts(it.get("listed_at")),
                        now, price, floor, disc, net,
                    ),
                )
            else:
                con.execute(
                    "UPDATE lots SET last_seen_ts=?, last_price=?, gone_ts=NULL WHERE nft_id=?",
                    (now, price, nft_id),
                )

    # lots that were active on the previous poll but are not in the cheap window now:
    # verify their real status by ids before marking them gone
    missing = sorted(active_prev - seen_ids)
    gone_count = 0
    for i in range(0, len(missing), 50):
        batch = missing[i : i + 50]
        found: dict[str, dict] = {}
        try:
            data = client._get(
                "/nfts/search",
                [("ids", ",".join(batch)), ("limit", str(len(batch)))],
            )
            for r in data.get("results", []):
                found[r.get("id")] = r
        except Exception:
            continue
        for nft_id in batch:
            r = found.get(nft_id)
            if r is None or r.get("status") not in (None, "listed"):
                con.execute("UPDATE lots SET gone_ts=? WHERE nft_id=? AND gone_ts IS NULL", (now, nft_id))
                gone_count += 1
                con.execute(
                    "INSERT INTO events(ts,nft_id,type,price,pair_floor_prev,note) VALUES(?,?,?,?,?,?)",
                    (now, nft_id, "gone", None, None, None),
                )
            else:
                con.execute(
                    "UPDATE lots SET last_seen_ts=?, last_price=?, gone_ts=NULL WHERE nft_id=?",
                    (now, float(r.get("price") or 0), nft_id),
                )

    _meta_set(con, "last_poll_ts", repr(now))
    con.commit()
    return {
        "ts": now,
        "collections": len(selected),
        "seen": len(seen_ids),
        "new": new_count,
        "gone": gone_count,
        "signals": new_signals,
    }


def run_watch(
    db_path: str | Path,
    interval: float = 60.0,
    n_collections: int = 10,
    pages: int = 1,
    zone_pct: float = 2.0,
    duration: float | None = None,
) -> None:
    client = PortalsPublic()
    con = connect(db_path)
    started = time.time()
    try:
        while True:
            res = poll_once(client, con, n_collections=n_collections, pages=pages, zone_pct=zone_pct)
            stamp = time.strftime("%H:%M:%S", time.localtime(res["ts"]))
            print(
                f"[{stamp}] seen={res['seen']} new={res['new']} gone={res['gone']} signals={len(res['signals'])}",
                flush=True,
            )
            for s in res["signals"][:10]:
                print(
                    f"   SIGNAL {s['collection']} {s['model']}/{s['backdrop']} price={s['price']:.2f} "
                    f"prevFloor={s['pair_floor_prev']:.2f} disc={s['discount_pct']:.1f}% net={s['net_profit']:.2f}",
                    flush=True,
                )
            if duration and time.time() - started >= duration:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        con.close()


def _listed_ts(r: dict) -> float:
    return r["listed_at_ts"] or r["first_seen_ts"]


def print_stats(db_path: str | Path, fee: float = 0.02) -> None:
    con = connect(db_path)
    now = time.time()
    rows = [dict(r) for r in con.execute("SELECT * FROM lots")]
    if not rows:
        print("no lots tracked yet")
        return

    signals = [r for r in rows if r["signal_discount_pct"] is not None]
    floor_zone = [r for r in rows if r["first_seen_price"] <= (r["floor_when_seen"] or 0) * 1.02]
    gone = [r for r in floor_zone if r["gone_ts"]]
    active = [r for r in floor_zone if not r["gone_ts"]]
    watched_min = (now - min(r["first_seen_ts"] for r in rows)) / 60

    print("=" * 90)
    print("FLIP WATCH STATS")
    print(f"watching for {watched_min:.1f} min | lots tracked: {len(rows)} | floor-zone: {len(floor_zone)} | gone: {len(gone)}")
    print(f"signals (new listing below previous pair floor): {len(signals)}")
    if signals:
        discs = sorted(s["signal_discount_pct"] for s in signals)
        nets = sorted(s["signal_net_profit"] for s in signals)
        print(f"  signal discount %: median={statistics.median(discs):.2f} p75={discs[int(len(discs)*0.75)]:.2f}")
        print(f"  signal net profit (buy -> relist at old floor, 2% fee): median={statistics.median(nets):.2f}")
        sg = [s for s in signals if s["gone_ts"]]
        print(f"  signals that disappeared: {len(sg)}")
    if gone:
        ages = sorted((r["gone_ts"] - _listed_ts(r)) / 3600 for r in gone)
        print(
            f"listed-at age of gone floor-zone lots: median={statistics.median(ages):.2f}h "
            f"p25={ages[len(ages)//4]:.2f}h p75={ages[int(len(ages)*0.75)]:.2f}h"
        )
    if active:
        ages_now = sorted((now - _listed_ts(r)) / 3600 for r in active)
        print(
            f"listed-at age of STILL ACTIVE floor-zone lots: median={statistics.median(ages_now):.2f}h "
            f"p25={ages_now[len(ages_now)//4]:.2f}h p75={ages_now[int(len(ages_now)*0.75)]:.2f}h"
        )
    if floor_zone:
        print(f"share of tracked floor-zone lots gone during the watch: {len(gone)/len(floor_zone):.1%}")
    # by collection
    print()
    print(f"{'collection':24} {'tracked':>7} {'gone':>5} {'signals':>7} {'med_age_h':>9} {'med_gone_h':>10}")
    by_col: dict[str, list[dict]] = {}
    for r in floor_zone:
        by_col.setdefault(r["collection"], []).append(r)
    for name, rs in sorted(by_col.items(), key=lambda kv: -len(kv[1]))[:20]:
        gs = [r for r in rs if r["gone_ts"]]
        med_active = statistics.median((now - _listed_ts(r)) / 3600 for r in rs if not r["gone_ts"]) if len(rs) > len(gs) else None
        med_gone = statistics.median((r["gone_ts"] - _listed_ts(r)) / 3600 for r in gs) if gs else None
        n_sig = sum(1 for r in rs if r["signal_discount_pct"] is not None)
        print(
            f"{name[:24]:24} {len(rs):7d} {len(gs):5d} {n_sig:7d} "
            f"{('%.2f' % med_active) if med_active is not None else '-':>9} "
            f"{('%.2f' % med_gone) if med_gone is not None else '-':>10}"
        )
    print("=" * 90)
    con.close()
