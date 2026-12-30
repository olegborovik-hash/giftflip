"""CLI for the giftflip toolkit.

  python -m giftflip scan   [--collections 12] [--pairs 10] [--zone 1.5] [--target 0.3]
  python -m giftflip plan   [--scan data/scan-*.json] [--max-discount 8] [--target 0.3]
  python -m giftflip cplan  [--collections 12] [--target 0.3]
  python -m giftflip watch  [--interval 60] [--collections 10] [--minutes 60]
  python -m giftflip stats  [--db data/flipwatch.db]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .planner import (
    collection_plan,
    item_plan,
    print_collection_plan,
    print_item_plan,
    write_csv,
)
from .portals import PortalsPublic
from .scanner import print_report, save, scan
from .watch import print_stats, run_watch

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DEFAULT_DB = DATA_DIR / "flipwatch.db"


def latest_scan() -> Path:
    files = sorted(DATA_DIR.glob("scan-*.json"))
    if not files:
        raise SystemExit("no scan-*.json in data/, run `python -m giftflip scan` first")
    return files[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="giftflip")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="snapshot scan of Portals order books")
    p_scan.add_argument("--collections", type=int, default=12)
    p_scan.add_argument("--pairs", type=int, default=10, help="pairs sampled per collection")
    p_scan.add_argument("--zone", type=float, default=1.5, help="floor zone width, %% above collection floor")
    p_scan.add_argument("--target", type=float, default=0.3)
    p_scan.add_argument("--out", default=str(DATA_DIR))

    p_plan = sub.add_parser("plan", help="item-offer plan from a scan snapshot")
    p_plan.add_argument("--scan", default=None)
    p_plan.add_argument("--max-discount", type=float, default=8.0)
    p_plan.add_argument("--target", type=float, default=0.3)
    p_plan.add_argument("--limit", type=int, default=20)

    p_cplan = sub.add_parser("cplan", help="collection-offer plan from live floors")
    p_cplan.add_argument("--collections", type=int, default=12)
    p_cplan.add_argument("--target", type=float, default=0.3)

    p_watch = sub.add_parser("watch", help="paper watch: track floor-zone lots over time")
    p_watch.add_argument("--interval", type=float, default=60.0, help="seconds between polls")
    p_watch.add_argument("--collections", type=int, default=10)
    p_watch.add_argument("--pages", type=int, default=1)
    p_watch.add_argument("--zone", type=float, default=2.0)
    p_watch.add_argument("--minutes", type=float, default=None, help="stop after N minutes (default: forever)")
    p_watch.add_argument("--db", default=str(DEFAULT_DB))

    p_stats = sub.add_parser("stats", help="print watch statistics")
    p_stats.add_argument("--db", default=str(DEFAULT_DB))

    args = parser.parse_args(argv)
    if args.cmd == "scan":
        client = PortalsPublic()
        result = scan(
            client,
            n_collections=args.collections,
            pairs_per_collection=args.pairs,
            floor_zone_pct=args.zone,
            target=args.target,
        )
        path = save(result, args.out)
        print_report(result)
        print(f"saved: {path}")
        return 0
    if args.cmd == "plan":
        scan_path = Path(args.scan) if args.scan else latest_scan()
        result = json.loads(scan_path.read_text(encoding="utf-8"))
        rows = item_plan(result, target=args.target, max_discount=args.max_discount)
        path = write_csv(rows, DATA_DIR, "offer-plan")
        print_item_plan(rows, limit=args.limit)
        print(f"saved: {path}")
        return 0
    if args.cmd == "cplan":
        client = PortalsPublic()
        rows = collection_plan(client, n_collections=args.collections, target=args.target)
        path = write_csv(rows, DATA_DIR, "collection-plan")
        print_collection_plan(rows)
        print(f"saved: {path}")
        return 0
    if args.cmd == "watch":
        run_watch(
            args.db,
            interval=args.interval,
            n_collections=args.collections,
            pages=args.pages,
            zone_pct=args.zone,
            duration=(args.minutes * 60 if args.minutes else None),
        )
        return 0
    if args.cmd == "stats":
        print_stats(args.db)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
