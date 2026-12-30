"""Minimal Telegram front-end for giftflip (long polling, stdlib only).

Run:
  set TELEGRAM_BOT_TOKEN=123:abc
  set TELEGRAM_ADMIN_ID=123456789        (optional: only this user is served)
  python -m giftflip.bot

Commands: /scan, /plan, /cplan, /stats, /help
Read-only: nothing is bought or offered here.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import time
import urllib.request
from pathlib import Path

from .planner import collection_plan, item_plan, print_collection_plan, print_item_plan
from .portals import PortalsPublic
from .scanner import save, scan
from .watch import print_stats

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "flipwatch.db"

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ADMIN_ID = int(os.environ["TELEGRAM_ADMIN_ID"]) if os.environ.get("TELEGRAM_ADMIN_ID") else None
API = f"https://api.telegram.org/bot{TOKEN}"


def _call(method: str, **params):
    data = json.dumps(params).encode("utf-8")
    req = urllib.request.Request(
        f"{API}/{method}", data=data, headers={"content-type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send(chat_id: int, text: str) -> None:
    text = text[:4000]
    try:
        _call("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True)
    except Exception as exc:  # noqa: BLE001
        print("send failed:", exc)


def handle(chat_id: int, text: str) -> None:
    cmd = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if cmd == "/scan":
            client = PortalsPublic()
            res = scan(client, n_collections=8, pairs_per_collection=6, floor_zone_pct=1.5)
            save(res, DATA_DIR)
            s = res["summary"]
            print(f"scan done: collections={s['collections_scanned']} pairs={s['pairs_sampled']} "
                  f"withF2={s['pairs_with_f2']}")
            print(f"direct>=target: {s['direct_ge_target']} (sane: {s['direct_ge_target_sane']}) "
                  f"| needed offer discount median: {s['offer_discount_median']:.2f}%")
            top = sorted(res["opportunities"], key=lambda o: -o["direct_profit"])[:8]
            for o in top:
                print(f"  {o['collection']} {o['model']}/{o['backdrop']}: F1={o['f1']} F2={o['f2']} "
                      f"direct={o['direct_profit']:.2f} offer={o['offer_for_target']:.2f} ({o['offer_discount_pct']:.1f}%)")
        elif cmd == "/plan":
            from .__main__ import latest_scan
            res = json.loads(latest_scan().read_text(encoding="utf-8"))
            rows = item_plan(res, max_discount=8.0)
            print_item_plan(rows, limit=12)
        elif cmd == "/cplan":
            rows = collection_plan(PortalsPublic(), n_collections=12)
            print_collection_plan(rows)
        elif cmd == "/stats":
            print_stats(DB_PATH)
        else:
            print("giftflip commands:\n/scan — снимок флора Portals\n/plan — оффер-план из последнего скана\n"
                  "/cplan — collection-offer план\n/stats — статистика watch")
    send(chat_id, buf.getvalue().strip() or "empty")


def main() -> None:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    print("bot started")
    offset = 0
    while True:
        try:
            upd = _call("getUpdates", offset=offset, timeout=25).get("result", [])
        except Exception as exc:  # noqa: BLE001
            print("poll error:", exc)
            time.sleep(3)
            continue
        for u in upd:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            text = msg.get("text") or ""
            if not chat_id or not text:
                continue
            if ADMIN_ID and msg.get("from", {}).get("id") != ADMIN_ID:
                continue
            try:
                handle(chat_id, text)
            except Exception as exc:  # noqa: BLE001
                send(chat_id, f"error: {exc}")


if __name__ == "__main__":
    main()
