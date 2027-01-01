"""Runs the paper-trading engine + Telegram bot (long polling) + local web dashboard.

Usage:
  python -m giftflip.runner --minutes 110 --interval 60 --collections 12

Token: .secrets/giftflip_bot_token.txt (created from BotFather) or env GIFTFLIP_BOT_TOKEN.

Telegram UI: HTML cards + inline buttons (giftflip/ui.py).
Web dashboard: http://127.0.0.1:<webapp-port>/ (giftflip/webapp.py, index.html).
For a Telegram Mini App button pass --webapp-public-url https://... (needs HTTPS).

No real trades are made: monitoring and simulation only.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from . import settings, ui
from .engine import Config, Engine
from .profiles import Profiles
from .webapp import start_webapp

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CHATS_FILE = DATA_DIR / "bot_chats.json"
TOKEN_FILE = ROOT / ".secrets" / "giftflip_bot_token.txt"

VIEW_CMDS = {
    "start": "menu", "menu": "menu", "status": "status", "report": "report",
    "now": "now", "positions": "positions", "top": "top", "collections": "collections",
    "signals": "signals", "stress": "stress", "trades": "closed", "closed": "closed", "offers": "offers",
    "reality": "reality", "live": "live", "errors": "errors", "profile": "profile",
    "guide": "guide", "help": "help",
}
CALLBACK_KEYS = {
    "menu", "status", "report", "now", "offers", "positions", "top", "collections", "signals",
    "stress", "closed", "reality", "live", "errors", "profile", "guide", "help", "refresh", "more", "chart",
}


def view_ctx(profiles: Profiles, prof: dict | None) -> dict:
    """Context passed to ui.render: current profile (+ user list for the owner)."""
    if not prof:
        return {"profile": None, "profiles": None}
    return {"profile": prof, "profiles": profiles.list_users() if prof.get("role") == "owner" else None}


class TgBot:
    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"

    def call(self, method: str, http_timeout: float = 40, **params):
        url = f"{self.base}/{method}?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=http_timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, method: str, payload: dict, timeout: float = 20):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}/{method}", data=data, headers={"content-type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8")
            return json.loads(body) if body else {}

    def send(self, chat_id: int, text: str, reply_markup: dict | None = None, parse_mode: str | None = "HTML"):
        text = text or "(empty)"
        if parse_mode:
            chunks = [text[:4096]]
        else:
            chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)]
        for idx, chunk in enumerate(chunks):
            payload = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if idx == 0 and reply_markup:
                payload["reply_markup"] = reply_markup
            try:
                self.post("sendMessage", payload)
            except Exception as exc:  # noqa: BLE001
                print("send failed:", exc, flush=True)

    def send_document(self, chat_id: int, filename: str, content: bytes, caption: str | None = None) -> None:
        boundary = "----giftflip" + uuid.uuid4().hex
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
            )

        field("chat_id", str(chat_id))
        if caption:
            field("caption", caption[:900])
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8") + content + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        req = urllib.request.Request(
            f"{self.base}/sendDocument", data=b"".join(parts),
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(req, timeout=40) as r:
            r.read()

    def send_photo(self, chat_id: int, content: bytes, caption: str | None = None,
                   filename: str = "chart.png") -> None:
        boundary = "----giftflip" + uuid.uuid4().hex
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
            )

        field("chat_id", str(chat_id))
        if caption:
            field("caption", caption[:900])
            field("parse_mode", "HTML")
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{filename}"\r\n'
            f"Content-Type: image/png\r\n\r\n".encode("utf-8") + content + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        req = urllib.request.Request(
            f"{self.base}/sendPhoto", data=b"".join(parts),
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(req, timeout=40) as r:
            r.read()

    def updates(self, offset: int, timeout: int = 20):
        try:
            data = self.call("getUpdates", http_timeout=timeout + 15, offset=offset, timeout=timeout)
            return data.get("result", [])
        except Exception:  # noqa: BLE001
            return []


def load_token() -> str:
    import os

    if os.environ.get("GIFTFLIP_BOT_TOKEN"):
        return os.environ["GIFTFLIP_BOT_TOKEN"].strip()
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    raise SystemExit("bot token not found: .secrets/giftflip_bot_token.txt")


def load_chats() -> set[int]:
    try:
        return set(json.loads(CHATS_FILE.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return set()


def save_chats(chats: set[int]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    CHATS_FILE.write_text(json.dumps(sorted(chats)), encoding="utf-8")


def register_commands(bot: TgBot) -> None:
    cmds = [
        {"command": "menu", "description": "Главное меню"},
        {"command": "status", "description": "Краткий статус"},
        {"command": "report", "description": "Полный отчёт"},
        {"command": "positions", "description": "Открытые позиции"},
        {"command": "top", "description": "Топ позиций по прибыли"},
        {"command": "collections", "description": "Коллекции и ликвидность"},
        {"command": "signals", "description": "Последние сигналы"},
        {"command": "stress", "description": "Стресс-тест (худшие сценарии)"},
        {"command": "trades", "description": "Закрытые сделки"},
        {"command": "reality", "description": "Проверка реальности сделок"},
        {"command": "now", "description": "Лучшие возможности сейчас"},
        {"command": "offers", "description": "Офферы чуть ниже флора (план ставок)"},
        {"command": "live", "description": "Готовность live-пилота (Partner API)"},
        {"command": "errors", "description": "Ошибки и сводка за 24 часа"},
        {"command": "chart", "description": "График кривой капитала"},
        {"command": "alerts", "description": "Настройки алертов (сигналы, висящие, просадка)"},
        {"command": "profile", "description": "Профиль и доступ"},
        {"command": "guide", "description": "Как читать бота — простое объяснение"},
        {"command": "users", "description": "Профили пользователей (владелец)"},
        {"command": "export", "description": "Экспорт CSV сделок и отчёта файлом"},
        {"command": "help", "description": "Справка"},
    ]
    try:
        bot.post("setMyCommands", {"commands": cmds})
    except Exception as exc:  # noqa: BLE001
        print("setMyCommands failed:", exc, flush=True)


def set_webapp_menu_button(bot: TgBot, url: str) -> None:
    try:
        bot.post("setChatMenuButton", {
            "menu_button": {"type": "web_app", "text": "Открыть GiftFlip", "web_app": {"url": url}}
        })
        print("webapp menu button set:", url, flush=True)
    except Exception as exc:  # noqa: BLE001
        print("setChatMenuButton failed:", exc, flush=True)


def send_chart(bot: TgBot, engine: Engine, chat_id: int) -> None:
    from .chart import equity_png

    png = equity_png(engine)
    if not png:
        bot.send(chat_id, "📉 Для графика пока мало данных — нужен хотя бы один опрос.")
        return
    s = engine.stats()
    rate = s.get("gram_usd")
    caption = f"📉 <b>GiftFlip · equity</b> · {s['trades']} сделок"
    if rate:
        caption += f" · закрытые {ui._both(s['realized_sum'], rate, True)}"
    bot.send_photo(chat_id, png, caption=caption)


def build_trades_csv(engine: Engine) -> tuple[bytes, int]:
    """CSV of all paper trades (open + closed) for /export."""
    with engine._lock:
        rows = [dict(r) for r in engine._con.execute("SELECT * FROM trades ORDER BY id")]
    cols = ["id", "status", "collection", "model", "backdrop", "entry", "exit_ask", "expected_net",
            "mark", "prob_1h", "prob_6h", "prob_24h", "prob_72h", "opened_ts", "exit_ts", "exit_price", "pnl"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k) for k in cols})
    return buf.getvalue().encode("utf-8"), len(rows)


def export_chat(bot: TgBot, engine: Engine, chat_id: int) -> None:
    csv_bytes, n = build_trades_csv(engine)
    bot.send_document(chat_id, "giftflip_trades.csv", csv_bytes, caption=f"paper-сделки: {n}")
    bot.send_document(chat_id, "giftflip_report.txt", engine.report_text(full=True).encode("utf-8"),
                      caption="текущий отчёт")
    plan = []
    try:
        plan = engine.offer_candidates(limit=10)
    except Exception:  # noqa: BLE001
        plan = []
    offers_json = json.dumps({"offers": [{
        "nft_id": c["nft_id"], "collection": c["collection"], "number": c["number"],
        "ask": c["ask"], "offer_price": f"{c['offer_price']:.2f}",
        "discount_pct": round(c["discount_pct"], 2), "expiration_days": 1,
    } for c in plan]}, ensure_ascii=False, indent=1).encode("utf-8")
    bot.send_document(chat_id, "offers_plan.json", offers_json, caption=f"план офферов: {len(plan)}")
    bot.send(chat_id, "📤 Экспорт отправлен: giftflip_trades.csv + giftflip_report.txt + offers_plan.json")


def notify_new_trades(bot: TgBot, engine: Engine, chats: set[int], state: dict, now: float) -> None:
    """Batched notifications about new paper entries and closed positions (no spam)."""
    if not chats:
        return
    with engine._lock:
        rows = engine._con.execute(
            "SELECT t.id, t.collection, t.model, t.backdrop, t.entry, t.exit_ask, t.expected_net, t.nft_id, "
            "l.number AS number FROM trades t LEFT JOIN lots l ON l.nft_id = t.nft_id "
            "WHERE t.id > ? ORDER BY t.id",
            (state["last_trade_id"],),
        ).fetchall()
        closed = engine._con.execute(
            "SELECT t.id, t.collection, t.pnl, t.exit_ts, t.nft_id, l.number AS number FROM trades t "
            "LEFT JOIN lots l ON l.nft_id = t.nft_id "
            "WHERE t.status='closed' AND t.exit_ts > ? ORDER BY t.exit_ts",
            (state["last_closed_ts"],),
        ).fetchall()
    for r in rows:
        state["pending_trades"].append(dict(r))
        state["last_trade_id"] = max(state["last_trade_id"], r["id"])
    for r in closed:
        state["pending_closed"].append(dict(r))
        if r["exit_ts"]:
            state["last_closed_ts"] = max(state["last_closed_ts"], r["exit_ts"])
    if not state["pending_trades"] and not state["pending_closed"]:
        return
    if now - state["last_sent"] < state["interval"]:
        return
    rate = engine.rates().get("gram_usd")
    lines = ["🔔 <b>Новые paper-сделки</b> · <i>симуляция</i>"]
    if state["pending_trades"]:
        lines.append(f"🟢 Входов: <b>{len(state['pending_trades'])}</b>")
        for t in state["pending_trades"][-6:]:
            usd = f" · ≈ +${t['expected_net'] * rate:.2f}" if rate else ""
            lines.append(
                f"• {ui.lot_link(t['collection'], t.get('number'), t.get('nft_id'), 18)} "
                f"{ui.esc(t['model'][:12])}/{ui.esc(t['backdrop'][:10])} · "
                f"{t['entry']:.2f}→{t['exit_ask']:.2f} · <b>{t['expected_net']:+.2f}</b> GRAM{usd}"
            )
        if len(state["pending_trades"]) > 6:
            lines.append(f"… и ещё {len(state['pending_trades']) - 6}")
    if state["pending_closed"]:
        ssum = sum(c["pnl"] or 0 for c in state["pending_closed"])
        usd = f" (${ssum * rate:+.2f})" if rate else ""
        lines.append(f"✅ Закрыто: <b>{len(state['pending_closed'])}</b> · сумма <b>{ssum:+.2f} GRAM</b>{usd}")
        for c in state["pending_closed"][-6:]:
            cusd = f" (${c['pnl'] * rate:+.2f})" if (rate and c.get("pnl") is not None) else ""
            lines.append(
                f"• #{c['id']} {ui.lot_link(c['collection'], c.get('number'), c.get('nft_id'), 18)} · "
                f"<b>{c['pnl']:+.2f}</b>{cusd}"
            )
    text = "\n".join(lines)
    for cid in chats:
        bot.send(cid, text, reply_markup=ui._kb(ui.NOTIFY_KB))
    state["pending_trades"].clear()
    state["pending_closed"].clear()
    state["last_sent"] = now


def hot_alerts_scan(bot: TgBot, engine: Engine, chats: set[int], state: dict, *,
                    min_profit: float = 2.0, cooldown: float = 30.0, now: float | None = None) -> int:
    """Instant push for fresh high-value signals (called every ~1.5 s from a background thread).

    state: {"last_signal_id": int, "last_sent": float}. Returns the number of messages sent.
    """
    if not chats:
        return 0
    now = now if now is not None else time.time()
    with engine._lock:
        rows = [dict(r) for r in engine._con.execute(
            "SELECT s.id, s.ts, s.collection, s.model, s.backdrop, s.nft_id, s.entry, s.exit_ask, "
            "s.expected_net, s.discount_pct, s.status, s.source, l.number AS number "
            "FROM signals s LEFT JOIN lots l ON l.nft_id = s.nft_id "
            "WHERE s.id > ? ORDER BY s.id LIMIT 30", (state["last_signal_id"],)
        )]
    if not rows:
        return 0
    fresh = [r for r in rows if (r["expected_net"] or 0) >= min_profit]
    if not fresh:
        # nothing valuable in this batch: consume it
        state["last_signal_id"] = max(state["last_signal_id"], rows[-1]["id"])
        return 0
    if now - state.get("last_sent", 0.0) < cooldown:
        # cooldown active: keep the high-value signals pending (do NOT advance last_signal_id)
        return 0
    top = sorted(fresh, key=lambda r: -(r["expected_net"] or 0))[:3]
    rate = engine.rates().get("gram_usd")
    lines = ["🚨 <b>Горячий сигнал!</b> <i>paper-симуляция</i>"]
    for r in top:
        usd = f" · ≈ +${r['expected_net'] * rate:.2f}" if rate else ""
        stat = "✅ paper-вход открыт" if r["status"] == "filled" else "⏳ лот в листинге"
        lines.append(
            f"• <b>{ui.lot_link(r['collection'], r.get('number'), r.get('nft_id'), 18)}</b> "
            f"{ui.esc(r['model'][:12])}/{ui.esc(r['backdrop'][:10])}\n"
            f"   вход {r['entry']:.2f} → цель {r['exit_ask']:.2f} · <b>+{r['expected_net']:.2f}</b> GRAM{usd} · "
            f"диск. {r['discount_pct']:.1f}% · {stat}"
        )
    if len(fresh) > len(top):
        lines.append(f"… и ещё {len(fresh) - len(top)}")
    lines.append("")
    lines.append("<i>Нажми «🔥 Сейчас» — все свежие возможности для ручного входа.</i>")
    text = "\n".join(lines)
    sent = 0
    for cid in list(chats):
        bot.send(cid, text, reply_markup=ui._kb(ui.NOTIFY_KB))
        sent += 1
    state["last_sent"] = now
    state["last_signal_id"] = max(state["last_signal_id"], rows[-1]["id"])
    return sent


def risk_alerts_scan(bot: TgBot, engine: Engine, chats: set[int], state: dict, *,
                     stuck_hours: float = 6.0, drawdown_pct: float = 5.0,
                     dd_cooldown: float = 1800.0, now: float | None = None) -> int:
    """Push risk alerts: open positions stuck longer than stuck_hours, portfolio drawdown from its peak.

    state: {"stuck_sent": set[int], "dd_last_ts": float}. Returns the number of messages sent.
    """
    if not chats:
        return 0
    now = now if now is not None else time.time()
    sent_ids = state.setdefault("stuck_sent", set())
    lines: list[str] = []
    with engine._lock:
        opened = [dict(r) for r in engine._con.execute(
            "SELECT id, collection, model, backdrop, entry, exit_ask, mark, opened_ts, expected_net "
            "FROM trades WHERE status='open' ORDER BY opened_ts")]
        eq_peaks = {r["capital"]: r["peak"] for r in engine._con.execute(
            "SELECT capital, MAX(equity) peak FROM equity GROUP BY capital")}
    rate = engine.rates().get("gram_usd")
    stuck = [t for t in opened if t["opened_ts"] and now - t["opened_ts"] >= stuck_hours * 3600
             and t["id"] not in sent_ids]
    if stuck:
        stuck.sort(key=lambda t: t["opened_ts"])
        lines.append(f"⏳ <b>Висят дольше {stuck_hours:g} ч</b>: {len(stuck)}")
        for t in stuck[:5]:
            mark = t["mark"] if t["mark"] is not None else t["entry"]
            hrs = (now - t["opened_ts"]) / 3600.0
            usd = f" · ≈ ${(mark - t['entry']) * rate:+.2f}" if rate else ""
            lines.append(
                f"• #{t['id']} {ui.esc(t['collection'][:16])} {ui.esc(t['model'][:10])}/{ui.esc(t['backdrop'][:8])} · "
                f"{hrs:.1f} ч · вход {t['entry']:.2f} · mark {mark:.2f} · цель {t['exit_ask']:.2f}{usd}"
            )
        if len(stuck) > 5:
            lines.append(f"… и ещё {len(stuck) - 5}")
        for t in stuck:
            sent_ids.add(t["id"])
    dd = None
    if drawdown_pct > 0:
        with engine._lock:
            for cap, peak in eq_peaks.items():
                if not peak or peak <= 0:
                    continue
                ps = engine.portfolio_state(cap, now)
                pct = (peak - ps["equity"]) / peak * 100.0
                if pct >= drawdown_pct and (dd is None or pct > dd["pct"]):
                    dd = {"capital": cap, "peak": peak, "equity": ps["equity"], "pct": pct}
    if dd and now - state.get("dd_last_ts", 0.0) >= dd_cooldown:
        usd_s = f" (${dd['equity'] * rate:.2f})" if rate else ""
        lines.append(f"📉 <b>Просадка портфеля {dd['capital']:g} GRAM</b>: −{dd['pct']:.1f}% "
                     f"(пик {dd['peak']:.2f} → {dd['equity']:.2f} GRAM{usd_s})")
        state["dd_last_ts"] = now
    if not lines:
        return 0
    text = "⚠️ <b>Риск-алерт</b> <i>paper-симуляция</i>\n\n" + "\n".join(lines) + "\n\n<i>Пороги: /alerts</i>"
    sent = 0
    for cid in list(chats):
        bot.send(cid, text, reply_markup=ui._kb(ui.NOTIFY_KB))
        sent += 1
    return sent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="giftflip.runner")
    parser.add_argument("--minutes", type=float, default=110.0)
    parser.add_argument("--interval", type=float, default=4.0)
    parser.add_argument("--collections", type=int, default=12, help="core liquid collections (top by sales_24h)")
    parser.add_argument("--high-ticket-slots", type=int, default=4,
                        help="extra high-ticket collections (floor >= min floor) by day_volume")
    parser.add_argument("--high-ticket-min-floor", type=float, default=12.0)
    parser.add_argument("--max-collection-floor", type=float, default=80.0,
                        help="skip collections whose floor is above the bankroll (0 = off)")
    parser.add_argument("--min-profit", type=float, default=1.0)
    parser.add_argument("--min-sales", type=int, default=150)
    parser.add_argument("--min-turnover", type=float, default=0.10)
    parser.add_argument("--metrics-every", type=int, default=12)
    parser.add_argument("--pairs-sample", type=int, default=2)
    parser.add_argument("--pairs-pool", type=int, default=8)
    parser.add_argument("--pair-ttl", type=float, default=900.0)
    parser.add_argument("--max-gap-ratio", type=float, default=1.5)
    parser.add_argument("--max-exit-to-vwap", type=float, default=1.05,
                        help="exit target is capped at VWAP24 * this (stale far F2 asks are not a real target)")
    parser.add_argument("--max-target-age-hours", type=float, default=24.0,
                        help="F2 ask must be listed within this many hours (0 = off, legacy pair mode)")
    parser.add_argument("--exit-reference", choices=("collection", "pair"), default="collection",
                        help="collection = target undercuts the cheapest OTHER lot (no cheaper substitutes)")
    parser.add_argument("--min-floor-gap", type=float, default=2.0,
                        help="collection mode: second cheapest lot must be at least this many GRAM above entry")
    parser.add_argument("--max-hold-hours", type=float, default=0.0,
                        help="deprecated (disappearance-based), ignored; see --min-sale-prob-12h")
    parser.add_argument("--min-sale-prob-12h", type=float, default=0.25,
                        help="skip signals whose CONFIRMED-sale P(12h) is below this (0 = off)")
    parser.add_argument("--min-realizable-profit", type=float, default=0.0,
                        help="skip signals with expected_net * P_sale(12h) below this (0 = off)")
    parser.add_argument("--sales-sync", dest="sales_sync", action="store_true", default=True,
                        help="pull confirmed purchases from Partner market feed (read-only key)")
    parser.add_argument("--no-sales-sync", dest="sales_sync", action="store_false")
    parser.add_argument("--hazard-mult", type=float, default=1.6,
                        help="lambda calibration multiplier (see research/calibrate_lambda.py)")
    parser.add_argument("--digest-min", type=float, default=30.0)
    parser.add_argument("--capitals", default="100,250,500,1000,2000,5000")
    parser.add_argument("--db", default=str(DATA_DIR / "giftflip_bot.db"))
    parser.add_argument("--webapp-port", type=int, default=8787, help="local dashboard port (0 = off)")
    parser.add_argument("--webapp-key", default="", help="optional access key for /api/state (?k=...)")
    parser.add_argument("--webapp-public-url", default="", help="HTTPS URL for the Telegram Mini App menu button")
    parser.add_argument("--notify-interval", type=float, default=120.0, help="min seconds between trade notifications")
    parser.add_argument("--hot-alerts", dest="hot_alerts", action="store_true", default=True,
                        help="instant alerts for fresh high-value signals (default on)")
    parser.add_argument("--no-hot-alerts", dest="hot_alerts", action="store_false")
    parser.add_argument("--hot-min-profit", type=float, default=2.0, help="GRAM threshold for hot alerts")
    parser.add_argument("--hot-cooldown", type=float, default=30.0, help="min seconds between hot alerts")
    parser.add_argument("--owner-id", type=int, default=0,
                        help="Telegram id of the owner (default: env GIFTFLIP_OWNER_ID / data/owner.json / bot_chats.json)")
    parser.add_argument("--profiles-db", default="", help="path to profiles SQLite (default: data/profiles.db)")
    args = parser.parse_args(argv)

    capitals = tuple(float(x) for x in args.capitals.split(",") if x.strip())
    cfg = Config(
        collections=args.collections,
        high_ticket_slots=args.high_ticket_slots,
        high_ticket_min_floor=args.high_ticket_min_floor,
        max_collection_floor=args.max_collection_floor,
        interval=args.interval,
        min_profit=args.min_profit,
        min_sales_24h=args.min_sales,
        min_turnover=args.min_turnover,
        metrics_every=args.metrics_every,
        capitals=capitals,
        pairs_sample=args.pairs_sample,
        pairs_pool=args.pairs_pool,
        pair_ttl=args.pair_ttl,
        max_gap_ratio=args.max_gap_ratio,
        max_exit_to_vwap=args.max_exit_to_vwap,
        max_target_age_hours=args.max_target_age_hours,
        exit_reference=args.exit_reference,
        min_floor_gap=args.min_floor_gap,
        hazard_mult=args.hazard_mult,
        max_model_hold_hours=args.max_hold_hours,
        min_sale_prob_12h=args.min_sale_prob_12h,
        min_realizable_profit=args.min_realizable_profit,
        sales_sync=args.sales_sync,
    )
    (Path(args.db).parent).mkdir(parents=True, exist_ok=True)
    engine = Engine(args.db, cfg)

    if args.webapp_port:
        try:
            start_webapp(args.db, port=args.webapp_port, access_key=args.webapp_key or None)
            print(f"webapp: http://127.0.0.1:{args.webapp_port}/", flush=True)
        except OSError as exc:
            print(f"webapp start failed (port {args.webapp_port}): {exc}", flush=True)

    profiles = Profiles(args.profiles_db or None)
    owner_id = profiles.ensure_owner(args.owner_id or None)
    print(f"access: owner-only (owner_id={owner_id}); profiles db: {profiles.db_path}", flush=True)

    bot = TgBot(load_token())
    chats = load_chats()
    # owner-only mode: notifications and chats are restricted to allowed profiles
    allowed = {c for c in chats if profiles.is_allowed(c)}
    allowed.add(owner_id)
    if allowed != chats:
        chats = allowed
        save_chats(chats)
    register_commands(bot)
    if args.webapp_public_url:
        url = args.webapp_public_url
        if args.webapp_key:
            url += ("&" if "?" in url else "?") + "k=" + urllib.parse.quote(args.webapp_key)
        set_webapp_menu_button(bot, url)

    engine.start_thread()

    started = time.time()
    deadline = started + args.minutes * 60
    last_digest = started
    offset = 0
    with engine._lock:
        last_trade_id = engine._con.execute("SELECT COALESCE(MAX(id),0) FROM trades").fetchone()[0]
    notify_state = {
        "last_trade_id": last_trade_id, "last_closed_ts": time.time(), "last_sent": 0.0,
        "interval": args.notify_interval, "pending_trades": [], "pending_closed": [],
    }
    print(f"runner started: {args.minutes} min, interval {args.interval}s, collections {args.collections}", flush=True)

    if not settings.FILE.exists():
        settings.save({"hot_min_profit": args.hot_min_profit, "hot_cooldown": args.hot_cooldown})
    with engine._lock:
        last_signal_id = engine._con.execute("SELECT COALESCE(MAX(id),0) FROM signals").fetchone()[0]
    hot_state = {"last_signal_id": last_signal_id, "last_sent": 0.0}
    alert_state: dict = {"stuck_sent": set(), "dd_last_ts": 0.0}
    if chats:
        def _bg_loop():
            tick = 0
            st = settings.load()
            while time.time() < deadline:
                try:
                    if tick and tick % 10 == 0:
                        st = settings.load()
                    if args.hot_alerts:
                        hot_alerts_scan(bot, engine, chats, hot_state, min_profit=float(st["hot_min_profit"]),
                                        cooldown=float(st["hot_cooldown"]))
                    if st.get("risk_alerts", True):
                        risk_alerts_scan(bot, engine, chats, alert_state,
                                         stuck_hours=float(st["stuck_hours"]),
                                         drawdown_pct=float(st["drawdown_pct"]))
                except Exception as exc:  # noqa: BLE001
                    print("bg alert failed:", exc, flush=True)
                tick += 1
                time.sleep(1.5)

        threading.Thread(target=_bg_loop, name="hot-alerts", daemon=True).start()

    while time.time() < deadline:
        ups = bot.updates(offset, timeout=20)
        for u in ups:
            offset = u["update_id"] + 1

            # --- inline button pressed ---
            if "callback_query" in u:
                cq = u["callback_query"]
                cqid = cq.get("id")
                data = (cq.get("data") or "").strip().lower()
                msg = cq.get("message") or {}
                chat_id = (msg.get("chat") or {}).get("id")
                mid = msg.get("message_id")
                user = cq.get("from") or {}
                prof, is_new = (profiles.get_or_register(chat_id, user.get("username") or "",
                                                         user.get("first_name") or "")
                                if chat_id else (None, False))
                if not chat_id or not prof or not profiles.is_allowed(chat_id):
                    try:
                        bot.post("answerCallbackQuery", {"callback_query_id": cqid,
                                                         "text": "🔒 Доступ ограничен"})
                    except Exception:  # noqa: BLE001
                        pass
                    if chat_id and is_new:
                        profiles.log_event("blocked", f"callback from {chat_id}")
                    continue
                if chat_id not in chats:
                    chats.add(chat_id)
                    save_chats(chats)
                try:
                    extra = {"text": "Обновлено ✅"} if data == "refresh" else {}
                    bot.post("answerCallbackQuery", {"callback_query_id": cqid, **extra})
                except Exception:  # noqa: BLE001
                    pass
                if data == "chart":
                    try:
                        send_chart(bot, engine, chat_id)
                    except Exception as exc:  # noqa: BLE001
                        bot.send(chat_id, f"⚠️ ошибка графика: {exc}", parse_mode=None)
                    continue
                if not mid:
                    continue
                key = data if data.split(":", 1)[0] in CALLBACK_KEYS else "menu"
                try:
                    text, kb = ui.render(engine, key, view_ctx(profiles, prof))
                    try:
                        bot.post("editMessageText", {
                            "chat_id": chat_id, "message_id": mid, "text": text[:4096],
                            "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": kb,
                        })
                    except Exception:  # noqa: BLE001  (message too old / too long -> send new)
                        bot.send(chat_id, text, reply_markup=kb)
                except Exception as exc:  # noqa: BLE001
                    bot.send(chat_id, f"⚠️ ошибка: {exc}", parse_mode=None)
                continue

            # --- text message / command ---
            msg = u.get("message") or {}
            chat = msg.get("chat") or {}
            chat_id = chat.get("id")
            user = msg.get("from") or {}
            text = (msg.get("text") or "").strip()
            if not chat_id:
                continue
            prof, is_new = profiles.get_or_register(chat_id, user.get("username") or "",
                                                    user.get("first_name") or "")
            cmd = text.split()[0].split("@")[0].lower() if text else ""
            if not profiles.is_allowed(chat_id):
                # closed mode: invite code first (opens access for other people), then polite refusal
                m = re.search(r"GF-[A-Z0-9]{6}", text.upper())
                if m:
                    ok, why = profiles.redeem_invite(m.group(0), chat_id, user.get("username") or "",
                                                     user.get("first_name") or "")
                    if ok:
                        chats.add(chat_id)
                        save_chats(chats)
                        bot.send(chat_id, "✅ <b>Доступ открыт!</b> " + ui.esc(why) + "\n\n" + ui.WELCOME,
                                 reply_markup=ui.REPLY_KEYBOARD)
                        try:
                            vt, kb = ui.render(engine, "menu", view_ctx(profiles, profiles.get(chat_id)))
                            bot.send(chat_id, vt, reply_markup=kb)
                        except Exception as exc:  # noqa: BLE001
                            bot.send(chat_id, f"⚠️ ошибка: {exc}", parse_mode=None)
                        continue
                    bot.send(chat_id, f"❌ Код не подошёл: {ui.esc(why)}. Доступ только по приглашению владельца.")
                    continue
                # register the request once, answer politely, do not add to chats
                if is_new:
                    profiles.log_event("blocked", f"message from {chat_id}")
                    bot.send(
                        chat_id,
                        "🔒 <b>GiftFlip Monitor</b> — закрытый бот-помощник для флипа подарков Portals.\n\n"
                        "Бот следит за ценами, подсказывает выгодные лоты и ведёт статистику. "
                        "Сейчас доступ только по приглашению владельца — ваша заявка сохранена, "
                        "владелец может открыть доступ.",
                        parse_mode="HTML",
                    )
                elif cmd == "/start":
                    bot.send(chat_id, "🔒 Доступ ограничен. Ожидайте подтверждения владельца.\n"
                                      "Есть код-приглашение? Отправьте: <code>/start GF-XXXXXX</code>", parse_mode="HTML")
                continue
            if chat_id not in chats:
                chats.add(chat_id)
                save_chats(chats)
            if not cmd:
                continue
            ctx = view_ctx(profiles, prof)
            # reply-keyboard buttons (bottom of chat) -> text messages mapped to views
            reply_key = ui.REPLY_MAP.get(text.strip().lower())
            if reply_key:
                try:
                    view_text, kb = ui.render(engine, reply_key, ctx)
                    bot.send(chat_id, view_text, reply_markup=kb)
                except Exception as exc:  # noqa: BLE001
                    bot.send(chat_id, f"⚠️ ошибка: {exc}", parse_mode=None)
                continue
            if cmd == "/start":
                bot.send(chat_id, ui.WELCOME, reply_markup=ui.REPLY_KEYBOARD)
                try:
                    view_text, kb = ui.render(engine, "menu", ctx)
                    bot.send(chat_id, view_text, reply_markup=kb)
                except Exception as exc:  # noqa: BLE001
                    bot.send(chat_id, f"⚠️ ошибка: {exc}", parse_mode=None)
                continue
            # --- owner-only admin commands ---
            if cmd in ("/allow", "/deny", "/budget"):
                if prof.get("role") != "owner":
                    bot.send(chat_id, "⛔ Команда только для владельца.")
                    continue
                parts = text.split()
                try:
                    if cmd == "/allow" and len(parts) >= 2:
                        target = int(parts[1])
                        ok = profiles.set_status(target, "active")
                        bot.send(chat_id, f"✅ Доступ открыт: <code>{target}</code>" if ok
                                 else f"⚠️ Профиль {target} не найден.")
                    elif cmd == "/deny" and len(parts) >= 2:
                        target = int(parts[1])
                        if target == owner_id:
                            bot.send(chat_id, "⚠️ Нельзя закрыть доступ владельцу.")
                        else:
                            ok = profiles.set_status(target, "blocked")
                            bot.send(chat_id, f"🚫 Доступ закрыт: <code>{target}</code>" if ok
                                     else f"⚠️ Профиль {target} не найден.")
                    elif cmd == "/budget" and len(parts) >= 3:
                        target = int(parts[1])
                        amount = float(parts[2].replace(",", "."))
                        ok = profiles.set_budget(target, amount)
                        bot.send(chat_id, f"💼 Бюджет <code>{target}</code>: {amount:.0f} GRAM" if ok
                                 else f"⚠️ Профиль {target} не найден.")
                    else:
                        bot.send(chat_id, "Формат: /allow &lt;id&gt;, /deny &lt;id&gt;, /budget &lt;id&gt; &lt;GRAM&gt;")
                except ValueError:
                    bot.send(chat_id, "⚠️ Некорректный id или сумма.")
                continue
            if cmd == "/users":
                if prof.get("role") != "owner":
                    bot.send(chat_id, "⛔ Команда только для владельца.")
                    continue
                users = profiles.list_users()
                lines = [f"👥 <b>Профили</b> ({len(users)})"]
                for usr in users:
                    uname = ("@" + usr["username"]) if usr.get("username") else ""
                    lines.append(
                        f"• <code>{usr['telegram_id']}</code> {ui.esc(uname)} · {ui.esc(usr['role'])} · "
                        f"{ui.esc(usr['status'])} · {usr['budget']:.0f} G"
                    )
                bot.send(chat_id, "\n".join(lines))
                continue
            if cmd in ("/invite", "/invites", "/revoke"):
                if prof.get("role") != "owner":
                    bot.send(chat_id, "⛔ Команда только для владельца.")
                    continue
                parts = text.split()
                try:
                    if cmd == "/invite":
                        days = float(parts[1].replace(",", ".")) if len(parts) >= 2 else 30.0
                        inv = profiles.create_invite(owner_id, max_uses=0, ttl_hours=days * 24.0)
                        bot.send(
                            chat_id,
                            "🎟 <b>Код-приглашение на " + f"{days:g} дн." + "</b>\n\n<code>" + inv["code"] + "</code>\n\n"
                            "Без ограничения по числу людей. Пусть человек напишет боту:\n"
                            f"<code>/start {inv['code']}</code> (или просто код).\n\n"
                            "<i>/invites — активные коды · /revoke &lt;CODE&gt; — отозвать.</i>",
                        )
                    elif cmd == "/invites":
                        invs = profiles.list_invites(active_only=True)
                        if not invs:
                            bot.send(chat_id, "Активных кодов нет. Создать: /invite [дней] (по умолчанию 30)")
                        else:
                            lines = [f"🎟 <b>Активные коды</b> ({len(invs)})"]
                            for iv in invs:
                                uses = "∞" if iv.get("unlimited") else f"{iv['used']}/{iv['max_uses']}"
                                left = f"{iv['left_d']:g} дн" if iv["left_d"] >= 1 else f"{iv['left_h']:g} ч"
                                lines.append(f"• <code>{iv['code']}</code> · {uses} · ещё {left}")
                            bot.send(chat_id, "\n".join(lines))
                    else:  # /revoke
                        if len(parts) >= 2 and profiles.revoke_invite(parts[1]):
                            bot.send(chat_id, f"🚫 Код <code>{parts[1].upper()}</code> отозван.")
                        else:
                            bot.send(chat_id, "Формат: /revoke &lt;CODE&gt;")
                except ValueError:
                    bot.send(chat_id, "⚠️ Формат: /invite [дней], /revoke &lt;CODE&gt;.")
                continue
            if cmd == "/export":
                try:
                    export_chat(bot, engine, chat_id)
                except Exception as exc:  # noqa: BLE001
                    bot.send(chat_id, f"⚠️ ошибка экспорта: {exc}", parse_mode=None)
                continue
            if cmd == "/chart":
                try:
                    try:
                        bot.post("sendChatAction", {"chat_id": chat_id, "action": "upload_photo"})
                    except Exception:  # noqa: BLE001
                        pass
                    send_chart(bot, engine, chat_id)
                except Exception as exc:  # noqa: BLE001
                    bot.send(chat_id, f"⚠️ ошибка графика: {exc}", parse_mode=None)
                continue
            if cmd == "/alerts":
                cur = settings.load()
                parts = text.split()
                if len(parts) == 1:
                    bot.send(
                        chat_id,
                        "🔔 <b>Алерты</b>\n"
                        f"• Горячие сигналы: от {float(cur['hot_min_profit']):g} GRAM, пауза {float(cur['hot_cooldown']):g} с\n"
                        f"• Висящие позиции: {float(cur['stuck_hours']):g} ч\n"
                        f"• Просадка: {float(cur['drawdown_pct']):g}%\n"
                        f"• Риск-алерты: {'вкл' if cur['risk_alerts'] else 'выкл'}\n\n"
                        "<i>Изменить: /alerts 2.5 60 · /alerts stuck 8 · /alerts dd 3 · /alerts on|off</i>",
                    )
                    continue
                if prof.get("role") != "owner":
                    bot.send(chat_id, "⛔ Настройки — только для владельца.")
                    continue
                p1 = parts[1].lower()
                try:
                    if p1 in ("on", "off"):
                        settings.save({"risk_alerts": p1 == "on"})
                        bot.send(chat_id, f"🔔 Риск-алерты: {'вкл' if p1 == 'on' else 'выкл'}")
                    elif p1 == "stuck" and len(parts) >= 3:
                        v = float(parts[2].replace(",", "."))
                        settings.save({"stuck_hours": v})
                        bot.send(chat_id, f"⏳ Висящие позиции: порог {v:g} ч")
                    elif p1 == "dd" and len(parts) >= 3:
                        v = float(parts[2].replace(",", "."))
                        settings.save({"drawdown_pct": v})
                        bot.send(chat_id, f"📉 Просадка: порог {v:g}%")
                    elif len(parts) >= 2:
                        vals: dict = {"hot_min_profit": float(parts[1].replace(",", "."))}
                        if len(parts) >= 3:
                            vals["hot_cooldown"] = float(parts[2].replace(",", "."))
                        s2 = settings.save(vals)
                        bot.send(chat_id, f"🚨 Горячие сигналы: ≥ {float(s2['hot_min_profit']):g} GRAM, "
                                          f"пауза {float(s2['hot_cooldown']):g} с")
                    else:
                        bot.send(chat_id, "Формат: /alerts [min GRAM] [cooldown s] · /alerts stuck &lt;ч&gt; · "
                                          "/alerts dd &lt;%&gt; · /alerts on|off")
                except ValueError:
                    bot.send(chat_id, "⚠️ Некорректное число.")
                continue
            key = VIEW_CMDS.get(cmd.lstrip("/")) if cmd.startswith("/") else None
            try:
                try:
                    bot.post("sendChatAction", {"chat_id": chat_id, "action": "typing"})
                except Exception:  # noqa: BLE001
                    pass
                if key is None:
                    key = "help"
                view_text, kb = ui.render(engine, key, ctx)
                bot.send(chat_id, view_text, reply_markup=kb)
            except Exception as exc:  # noqa: BLE001
                bot.send(chat_id, f"⚠️ ошибка: {exc}", parse_mode=None)

        if args.digest_min and time.time() - last_digest >= args.digest_min * 60:
            last_digest = time.time()
            try:
                text, kb = ui.render(engine, "status")
                for cid in chats:
                    bot.send(cid, "⏱ <b>Промежуточный отчёт</b>\n\n" + text, reply_markup=kb)
            except Exception as exc:  # noqa: BLE001
                print("digest failed:", exc, flush=True)

        try:
            notify_new_trades(bot, engine, chats, notify_state, time.time())
        except Exception as exc:  # noqa: BLE001
            print("notify failed:", exc, flush=True)

    engine.stop()
    time.sleep(2)
    final = engine.final_report()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    report_txt = DATA_DIR / f"report-{stamp}.txt"
    report_json = DATA_DIR / f"report-{stamp}.json"
    report_txt.write_text(final["summary_text"], encoding="utf-8")
    report_json.write_text(json.dumps(final, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("FINAL REPORT SAVED:", report_txt, flush=True)
    print(final["summary_text"], flush=True)
    for cid in chats:
        bot.send(cid, "✅ ФИНАЛЬНЫЙ ОТЧЁТ\n" + final["summary_text"], parse_mode=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
