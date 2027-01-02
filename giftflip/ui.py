"""Telegram bot UI for GiftFlip Monitor: short, clean HTML cards + inline keyboards.

Money is shown in USD (Portals GRAM/USD course) with GRAM in parentheses.
"""
from __future__ import annotations

import html
import json
import time

from . import reality as reality_mod
from . import stress as stress_mod


def esc(s) -> str:
    return html.escape(str(s), quote=False)


def _f(v, d: int = 2, sign: bool = False) -> str:
    if v is None:
        return "—"
    return (f"{v:+.{d}f}" if sign else f"{v:.{d}f}")


def _usd_fmt(v, d: int = 2, sign: bool = False) -> str:
    if v is None:
        return "—"
    s = f"{v:+.{d}f}" if sign else f"{v:.{d}f}"
    if s.startswith("-"):
        return "-$" + s[1:]
    if s.startswith("+"):
        return "+$" + s[1:]
    return "$" + s


def _both(gram, rate, sign: bool = True, d: int = 2) -> str:
    """USD primary with GRAM in parentheses; GRAM only when the rate is unknown."""
    g = f"{_f(gram, d, sign)} GRAM"
    if rate is None or gram is None:
        return g
    return f"{_usd_fmt(gram * rate, d, sign)} <i>({g})</i>"


def _rate_tag(rate, rub=None) -> str:
    if not rate:
        return ""
    s = f" · 💱 1 GRAM = ${rate:.3f}"
    if rub:
        s += f" / {rub:.1f} ₽"
    return s


def _kb(rows: list[list[tuple[str, str]]]) -> dict:
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


PORTALS_LOT_URL = "https://t.me/portals_market_bot/market?startapp=gift_{nft_id}"


def lot_url(nft_id: str | None) -> str | None:
    """Deep link to this exact lot's card in the Portals market mini-app (buy button)."""
    if not nft_id:
        return None
    return PORTALS_LOT_URL.format(nft_id=nft_id)


def lot_link(name, number, nft_id: str | None, limit: int = 18) -> str:
    """Clickable HTML «Name #number» -> Portals lot card; plain text when id/number are missing."""
    text = esc(str(name if name is not None else "?")[:limit])
    if number not in (None, ""):
        text += f" #{number}"
    url = lot_url(nft_id)
    if url:
        return f'<a href="{html.escape(url, quote=True)}">{text}</a>'
    return text


NAV_MAIN = [
    [("🔥 Сейчас", "now"), ("📊 Статус", "status")],
    [("📈 Отчёт", "report"), ("🧾 Сделки", "closed")],
    [("🚀 Live", "live"), ("👤 Профиль", "profile")],
    [("📖 Гайд", "guide"), ("📚 Ещё", "more")],
]
NAV = NAV_MAIN
NAV_BACK = [
    [("🔄 Обновить", "refresh"), ("🔥 Сейчас", "now")],
    [("📖 Гайд", "guide"), ("🏠 Меню", "menu")],
]
NOTIFY_KB = [
    [("🔥 Сейчас", "now"), ("📊 Статус", "status")],
    [("📖 Гайд", "guide"), ("🏠 Меню", "menu")],
]
PAGE_SIZE = 15

# persistent reply keyboard (bottom of the chat) + text->view map for its buttons
REPLY_KEYBOARD = {
    "keyboard": [
        [{"text": "🔥 Сейчас"}, {"text": "📊 Статус"}],
        [{"text": "📈 Отчёт"}, {"text": "🧾 Сделки"}],
        [{"text": "🚀 Live"}, {"text": "👤 Профиль"}],
        [{"text": "📖 Гайд"}, {"text": "🏠 Меню"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}
REPLY_MAP = {
    "🔥 сейчас": "now", "📊 статус": "status", "📈 отчёт": "report", "🧾 сделки": "closed",
    "🚀 live": "live", "👤 профиль": "profile", "📖 гайд": "guide", "🏠 меню": "menu",
}
WELCOME = (
    "👋 <b>GiftFlip Monitor</b>\n"
    "Слежу за подарками Portals и симулирую флипы (paper-режим, без реальных сделок).\n\n"
    "• 🔥 Сейчас — что купить вручную\n"
    "• 📊 Статус — коротко о прибыли\n"
    "• 📖 Гайд — что значат цифры\n\n"
    "Кнопки внизу — быстрый доступ."
)


def _page_kb(base: str, page: int, total: int, page_size: int = PAGE_SIZE) -> dict:
    nav: list[tuple[str, str]] = [("🔄 Обновить", "refresh")]
    if page > 1:
        nav.append(("◀ Назад", f"{base}:{page - 1}"))
    if page * page_size < total:
        nav.append(("Ещё ▶", f"{base}:{page + 1}"))
    return _kb([nav, [("🔥 Сейчас", "now"), ("📖 Гайд", "guide"), ("🏠 Меню", "menu")]])


def _portfolios(s: dict) -> str:
    lines = []
    for p in s["portfolios"]:
        usd = p.get("equity_usd")
        eq = f"${usd:.2f}" if usd is not None else f"{p['equity']:.2f}G"
        lines.append(
            f"<code>{p['capital']:>3.0f}</code> {eq} ({p['return_pct']:+.1f}%) · сд {p['trades_taken']} · "
            f"закр {p['realized_pnl']:+.2f}G · откр {p['open_positions']} ({p['unrealized_pnl']:+.2f}G)"
        )
    return "\n".join(lines) if lines else "—"


def menu(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate, rub = s.get("gram_usd"), s.get("gram_rub")
    lines = [
        "🎁 <b>GiftFlip</b> · paper",
        f"💵 Закрытые: <b>{_both(s['realized_sum'], rate, True)}</b> · прибыльных {_f(s['win_rate'], 0)}%",
        f"📈 Открытые: <b>{_both(s['unrealized_sum'], rate, True)}</b> <i>не деньги</i>",
        f"📊 {s['trades']} сделок · {s['signals']} сигналов ({_f(s['fill_rate'], 0)}%){_rate_tag(rate, rub)}",
    ]
    if s.get("last_error"):
        lines.append(f"⚠️ <code>{esc(str(s['last_error'])[:90])}</code>")
    return "\n".join(lines), _kb(NAV_MAIN)


def more(engine) -> tuple[str, dict]:
    lines = ["📚 <b>Ещё</b>", "Позиции · Топ · Коллекции · Сигналы · Стресс · Реальность · Ошибки"]
    kb = _kb([
        [("💼 Позиции", "positions"), ("🏆 Топ", "top")],
        [("🗂 Коллекции", "collections"), ("📡 Сигналы", "signals")],
        [("💬 Офферы", "offers"), ("📉 График", "chart")],
        [("😱 Стресс", "stress"), ("🧪 Реальность", "reality")],
        [("🛠 Ошибки", "errors"), ("🏠 Меню", "menu")],
    ])
    return "\n".join(lines), kb


def status(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate, rub = s.get("gram_usd"), s.get("gram_rub")
    lines = [
        "📊 <b>Статус</b>",
        f"⏱ {s['uptime_min']:.0f} мин · {s['polls']} опр. · {s['collections']} колл.{_rate_tag(rate, rub)}",
        f"📡 {s['signals']} сигналов · взято {s['filled']} ({_f(s['fill_rate'], 1)}%) · пропущено {s['missed']}",
        f"📊 {s['trades']} сделок · откр. {s['open']} · закр. {s['closed']}",
        f"💰 Закрытые: <b>{_both(s['realized_sum'], rate, True)}</b> · прибыльных {_f(s['win_rate'], 0)}%",
        f"📈 Открытые (бумажно): <b>{_both(s['unrealized_sum'], rate, True)}</b>",
        "",
        "<b>Портфели</b>",
        _portfolios(s),
    ]
    if s["missed_reasons"]:
        lines.append("пропуски: " + esc(str(s["missed_reasons"])))
    return "\n".join(lines), _kb(NAV_BACK)


def report(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate = s.get("gram_usd")
    lines = [
        "📈 <b>Отчёт</b>",
        f"⏱ {s['uptime_min']:.0f} мин · {s['polls']} опр. · {s['collections']} колл.{_rate_tag(rate, s.get('gram_rub'))}",
        f"Сигналы {s['signals']} · fill {_f(s['fill_rate'], 1)}% · сделки {s['trades']} "
        f"(откр. {s['open']}, закр. {s['closed']})",
        f"Закрытые: avg {_both(s['avg_closed_pnl'], rate, True)} · прибыльных {_f(s['win_rate'], 0)}% · "
        f"сумма <b>{_both(s['realized_sum'], rate, True)}</b>",
        f"Открытые (бумажно, не деньги): {_both(s['unrealized_sum'], rate, True)}",
        f"Лоты у флора: {s['lots_tracked']} · ушло {s['lots_gone']}",
    ]
    if s["missed_reasons"]:
        lines.append("пропуски: " + esc(str(s["missed_reasons"])))
    if s.get("by_source"):
        lines.append("источники: " + ", ".join(
            f"{esc(k)} {v['signals']}/{_f(v['fill_rate'], 0)}%" for k, v in s["by_source"].items()))
    wo = s.get("worst_open")
    lines.append(
        f"Открытые: mark&lt;цели {s['open_marked_down']}/{s['open']} · в минусе {s['open_in_minus']}"
        + (f" · худшая #{wo['id']} {esc(wo['collection'][:14])} {wo['marked_pnl']:+.2f}" if wo else "")
    )
    lines += ["", "<b>Портфели</b>", _portfolios(s), "", "<b>Последние сделки</b>"]
    for t in engine._con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 8"):
        lines.append(
            f"#{t['id']} {esc(t['collection'][:14])} {esc(t['model'][:10])}/{esc(t['backdrop'][:8])} · "
            f"{t['entry']:.2f}→{t['exit_ask']:.2f} · {_both(t['expected_net'], rate, True)} · {t['status']}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def positions(engine, page: int = 1) -> tuple[str, dict]:
    total = engine.stats()["open"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT t.*, l.number AS number FROM trades t LEFT JOIN lots l ON l.nft_id = t.nft_id "
        "WHERE t.status='open' ORDER BY t.id DESC LIMIT ? OFFSET ?",
        (PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    if not rows:
        return "💼 Открытых позиций нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    lines = [f"💼 <b>Открытые</b> · {total} · стр. {page}/{pages}"]
    for t in rows:
        lines.append(
            f"#{t['id']} {lot_link(t['collection'], t['number'], t['nft_id'], 13)} "
            f"{esc(t['model'][:9])}/{esc(t['backdrop'][:7])} · "
            f"{t['entry']:.2f}→{t['exit_ask']:.2f} · {_both(t['expected_net'], rate, True)} · P24 {t['prob_24h']:.0%}"
        )
    return "\n".join(lines), _page_kb("positions", page, total)


def top(engine) -> tuple[str, dict]:
    rows = engine._con.execute(
        "SELECT t.*, l.number AS number FROM trades t LEFT JOIN lots l ON l.nft_id = t.nft_id "
        "WHERE t.status='open' ORDER BY t.expected_net DESC LIMIT 12"
    ).fetchall()
    if not rows:
        return "🏆 Открытых позиций нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    lines = ["🏆 <b>Топ открытых</b>"]
    for i, t in enumerate(rows, 1):
        lines.append(
            f"{i}. {lot_link(t['collection'], t['number'], t['nft_id'], 13)} "
            f"{esc(t['model'][:9])}/{esc(t['backdrop'][:7])} · "
            f"{t['entry']:.2f}→{t['exit_ask']:.2f} · {_both(t['expected_net'], rate, True)}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def collections(engine) -> tuple[str, dict]:
    s = engine.stats()
    vw = {r["id"]: r["vwap_24h"] for r in engine._con.execute("SELECT id, vwap_24h FROM collections")}
    lines = [f"🗂 <b>Коллекции</b> · {len(engine.collections)} · floor/vwap/sales/listed/λ"]
    for c in engine.collections:
        cid = c["id"]
        lines.append(
            f"• {esc(str(c.get('name', '?'))[:18])} · {float(c.get('floor_price') or 0):.2f}/{float(vw.get(cid) or 0):.2f} · "
            f"{int(c.get('sales_24h_count') or 0)}/{int(c.get('listed_count') or 0)} · λ{s['hazards'].get(cid, 0):.2f}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def signals(engine, page: int = 1) -> tuple[str, dict]:
    total = engine._con.execute("SELECT COUNT(*) c FROM signals").fetchone()["c"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT s.*, l.number AS number FROM signals s LEFT JOIN lots l ON l.nft_id = s.nft_id "
        "ORDER BY s.id DESC LIMIT ? OFFSET ?", (PAGE_SIZE, (page - 1) * PAGE_SIZE)
    ).fetchall()
    if not rows:
        return "📡 Сигналов пока нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    icons = {"filled": "✅", "missed": "❌", "pending": "⏳"}
    lines = [f"📡 <b>Сигналы</b> · {total} · стр. {page}/{pages}"]
    for s in rows:
        lines.append(
            f"{icons.get(s['status'], '•')} {time.strftime('%H:%M', time.localtime(s['ts']))} "
            f"{lot_link(s['collection'], s['number'], s['nft_id'], 13)} "
            f"{esc(s['model'][:9])}/{esc(s['backdrop'][:7])} · "
            f"{s['entry']:.2f}→{s['exit_ask']:.2f} · {_both(s['expected_net'], rate, True)}"
        )
    return "\n".join(lines), _page_kb("signals", page, total)


def now_view(engine, page: int = 1, page_size: int = 10) -> tuple[str, dict]:
    """Fresh still-listed opportunities for manual trading / paper alerts (paged, 10 per page)."""
    s = engine.stats()
    rate = s.get("gram_usd")
    page = max(1, int(page))
    all_opps = engine.opportunities(limit=40)
    total = len(all_opps)
    pages = max(1, (total + page_size - 1) // page_size)
    if page > pages:
        page = pages
    opps = all_opps[(page - 1) * page_size: page * page_size]
    lines = [
        "🔥 <b>Лучшие возможности сейчас</b>",
        "<i>Portals → коллекция/пара → вход ≤ цены входа → продажа по цели. Прибыль после 2%.</i>",
    ]
    if total > page_size:
        lines.append(f"стр. {page}/{pages}")
    if not opps:
        lines.append("Сейчас пусто — ждём следующий опрос." if page == 1 else "Дальше пусто.")
    base_idx = (page - 1) * page_size
    for i, o in enumerate(opps, base_idx + 1):
        p12 = o.get("sale_prob_12h")
        p12s = f" · P12 {p12*100:.0f}%" if p12 is not None else ""
        rp = o.get("realizable_profit")
        rps = f" · R {_both(rp, rate, True)}" if rp is not None else ""
        lines.append(
            f"{i}. <b>{lot_link(o['collection'], o.get('number'), o.get('nft_id'), 18)}</b> "
            f"{esc(o['model'][:10])}/{esc(o['backdrop'][:8])} · "
            f"{o['price']:.2f}→{o['exit_ask']:.2f} · <b>{_both(o['expected_now'], rate, True)}</b>{p12s}{rps} · {o['age_min']:.0f}м"
        )
    l24 = s.get("last24h") or {}
    if page == 1 and l24:
        lines.append(
            f"<i>За 24ч: {l24.get('signals', 0)} сигн · {l24.get('trades', 0)} сделок · "
            f"закрыто {l24.get('closed', 0)} ({_both(l24.get('realized', 0.0), rate, True)})</i>"
        )
    kb = _page_kb("now", page, total, page_size) if total > page_size else _kb(NAV_BACK)
    return "\n".join(lines), kb


def offers(engine, limit: int = 10) -> tuple[str, dict]:
    """Item-offer plan: offer slightly below the floor, resell at the floor if accepted."""
    rate = engine.rates().get("gram_usd")
    cands = engine.offer_candidates(limit=limit)
    lines = [
        "💬 <b>Офферы ниже флора</b>",
        "<i>Оффер на лот → продавец принимает → продажа по флору с плюсом. Сбор 0.01 GRAM.</i>",
    ]
    if not cands:
        lines.append("Сейчас подходящих лотов нет — ждём опрос.")
    for i, c in enumerate(cands, 1):
        lines.append(
            f"{i}. {lot_link(c['collection'], c.get('number'), c.get('nft_id'), 16)} "
            f"{esc(c['model'][:10])}/{esc(c['backdrop'][:8])} · аск {c['ask']:.2f} → оффер "
            f"<b>{c['offer_price']:.2f}</b> (−{c['discount_pct']:.1f}%) · "
            f"<b>{_both(c['expected_net'], rate, True)}</b> · P12 {c['sale_prob_12h']*100:.0f}%"
        )
    try:
        tcs = engine.collection_offer_candidates(limit=5)
    except Exception:  # noqa: BLE001
        tcs = []
    if tcs:
        lines.append("")
        lines.append("🎯 <b>Collection offers (model/backdrop)</b>")
        for i, c in enumerate(tcs, 1):
            lines.append(
                f"{i}. {esc(str(c['collection'])[:16])} {esc(str(c['model'])[:12])}/{esc(str(c['backdrop'])[:10])} · "
                f"A {c['A']:.2f} → бид <b>{c['bid']:.2f}</b> · маржа {c['margin']*100:.0f}% · "
                f"P12 {c['sale_prob_12h']*100:.0f}%"
            )
    po = engine.stats().get("paper_offers") or {}
    if po and (po.get("pending") or po.get("accepted") or po.get("expired")):
        pnl_usd = po.get("pnl")
        lines.append(
            f"<i>Paper-офферы: ждут {po.get('pending', 0)} · принято {po.get('accepted', 0)} · "
            f"истекло {po.get('expired', 0)} · PnL {_both(pnl_usd, rate, True)}</i>"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def live_view(engine, ctx: dict | None = None) -> tuple[str, dict]:
    from .live import load_partner_token

    prof = (ctx or {}).get("profile") or {}
    budget = prof.get("budget") or 50.0
    rate = engine.rates().get("gram_usd")
    has_key = bool(load_partner_token())
    lines = [
        "🚀 <b>Live-пилот</b>",
        f"{'✅' if has_key else '⬜'} Ключ Partner API: {'найден' if has_key else 'нет'} <i>(.secrets/portals_partner_token.txt)</i>",
        "⬜ Write-доступ: включить на странице Partner API — заработает <b>через 24 ч</b> (депозит не ускоряет)",
        "⬜ Free-план: аккаунт &gt;7 дн · действие за 14 дн (депозит) · баланс ≥10 GRAM",
        f"💼 Бюджет: {budget:.0f} GRAM" + (f" (≈${budget * rate:.0f})" if rate else "")
        + " · лимиты live.py: 50 GRAM, 3 позиции",
        "",
        "1) Partner API → ключ → включить write (таймер 24 ч)",
        "2) Ключ в <code>.secrets/portals_partner_token.txt</code> (не в чат) → <code>partner_check.py</code>",
        "3) После активации: <code>python -m giftflip.live --candidates FILE --live --confirm</code>",
    ]
    try:
        from .live_campaign import STATE_FILE
        if STATE_FILE.exists():
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            offers = list((st.get("offers") or {}).values())
            positions = list((st.get("positions") or {}).values())
            active = [o for o in offers if o.get("status") == "active"]
            sold = [p for p in positions if p.get("status") == "sold"]
            open_pos = [p for p in positions if p.get("status") not in ("sold", "closed_unconfirmed")]
            realized = sum(float(p.get("pnl") or 0) for p in sold)
            lines += [
                "",
                f"<b>Кампания: {esc(str(st.get('mode') or 'LIVE'))}</b>"
                + (" · ⛔ STOPPED: " + esc(str(st.get("halt_reason"))[:80]) if st.get("halted") else
                   " · ✅ завершена" if st.get("finalized") else " · 🟢 идёт"),
                f"Бюджет {esc(str(st.get('budget') or '?'))} GRAM · офферы: "
                f"{len(active)} активных / {len(offers)} всего · принято: "
                f"{sum(1 for o in offers if o.get('status') == 'accepted')} · "
                f"позиции: {len(open_pos)} откр. / {len(sold)} продано",
                f"Реализовано: <b>{realized:+.2f} GRAM</b>"
                + (f" · обновлено {time.strftime('%H:%M:%S', time.localtime(float(st['last_cycle_ts'])))}"
                   if st.get("last_cycle_ts") else ""),
            ]
            for o in active[:5]:
                lines.append(
                    f"• оффер {esc(str(o.get('type')))} {esc(str(o.get('collection')))} "
                    f"{esc(str(o.get('model') or ''))}/{esc(str(o.get('backdrop') or ''))} "
                    f"бид {esc(str(o.get('bid')))} → цель {esc(str(o.get('target')))}"
                )
            for p in open_pos[:5]:
                lines.append(
                    f"• позиция {esc(str(p.get('collection')))} #{esc(str(p.get('number')))} "
                    f"куплено {esc(str(p.get('cost')))} · выставлено {esc(str(p.get('listed_price')))} "
                    f"({esc(str(p.get('status')))})"
                )
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines), _kb(NAV_BACK)


def errors(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate = s.get("gram_usd")
    l24 = s.get("last24h") or {}
    ev = engine._con.execute(
        "SELECT ts, kind, text FROM events WHERE kind IN ('error','warn') ORDER BY ts DESC LIMIT 8"
    ).fetchall()
    lines = [
        "🛠 <b>Ошибки и сводка за 24 ч</b>",
        f"За 24ч: сигналы <b>{l24.get('signals', 0)}</b> · сделки <b>{l24.get('trades', 0)}</b> · "
        f"закрыто <b>{l24.get('closed', 0)}</b> · <b>{_both(l24.get('realized', 0.0), rate, True)}</b>",
        (f"⚠️ last_error: <code>{esc(str(s['last_error'])[:90])}</code>" if s.get("last_error")
         else "✅ ошибок движка нет"),
        "",
    ]
    if ev:
        lines.append("<b>Последние warn/error:</b>")
        for e in ev:
            lines.append(f"• {time.strftime('%H:%M', time.localtime(e['ts']))} [{esc(e['kind'])}] "
                         f"{esc(str(e['text'])[:70])}")
    else:
        lines.append("событий нет")
    return "\n".join(lines), _kb(NAV_BACK)


GUIDE = (
    "📖 <b>Как читать GiftFlip</b>\n\n"
    "• <b>Сигнал</b> — лот дешевле соседнего в паре; цель — чуть ниже следующего лота.\n"
    "• <b>Закрытые (realized)</b> — paper-сделки, уже «проданные» по модели.\n"
    "• <b>Бумажно</b> — оценка открытых по цели. Это НЕ деньги.\n"
    "• <b>Fill rate</b> — доля сигналов, что бот успел взять.\n"
    "• <b>EV24</b> — ожидаемая прибыль на сделку.\n"
    "• <b>Стресс</b> — что если хуже: вход дороже, выход ниже, продажи медленнее.\n"
    "• <b>Реальность</b> — сверка с рынком: судьба лотов, VWAP, цель.\n"
    "• <b>🔥 Сейчас</b> — лоты для ручной покупки в Portals.\n"
    "• <b>🚀 Live</b> — готовность реальной торговли.\n"
    "• <b>Модели</b> — покупаю только быстро продающиеся: P12 — вероятность реальной продажи за 12 ч (по подтверждённым покупкам), R — ожидаемая прибыль с учётом P12.\n"
    "• <b>Ссылка</b> — нажми на название подарка с номером (#) — откроется его лот в Portals для покупки.\n"
    "• <b>💬 Офферы</b> — ставки чуть ниже флора: если продавец примет, продажа по флору даёт плюс.\n"
    "• <b>Ошибка движка</b> — неожиданный сбой; 502/503 Portals ретраятся и пишутся как warn.\n"
    "• <b>🚨 Горячий сигнал</b> — пуш при возможности ≥ 2 GRAM.\n\n"
    "<i>paper-режим · прибыль в $ по курсу Portals, GRAM в скобках · только Portals.</i>"
)

HELP = (
    "🎁 <b>GiftFlip — справка</b>\n"
    "Бот следит за подарками Portals и симулирует флипы. Реальных сделок нет.\n\n"
    "Команды: /menu /status /report /now /offers /positions /top /collections /signals /stress /trades "
    "/reality /live /errors /chart /alerts /profile /guide /export /help\n\n"
    "<b>Владелец:</b> /users · /allow &lt;id&gt; · /deny &lt;id&gt; · /budget &lt;id&gt; &lt;GRAM&gt; · "
    "/invite [дней] — код-приглашение (30 дн, без лимита людей) · /invites · /revoke &lt;CODE&gt; · "
    "/alerts [min GRAM] [пауза с] · /alerts stuck &lt;ч&gt; · /alerts dd &lt;%&gt; · /alerts on|off.\n"
    "Друг пишет боту <code>/start GF-XXXXXX</code> — доступ открыт.\n\n"
    "<i>Доступ: владелец + приглашённые. Прибыль в USD, GRAM — в скобках.</i>"
)


def reality(engine) -> tuple[str, dict]:
    r = reality_mod.collect(engine.db_path)
    rate = engine.rates().get("gram_usd")
    t, lf, mm, om, ev = r["trades"], r["lots_fate"], r["model_vs_empirical"], r["open_marks"], r["exit_vs_vwap"]
    share_s = f"{lf['share']*100:.1f}%" if lf["share"] is not None else "—"
    lines = [
        "🧪 <b>Проверка реальности</b>",
        f"Сделки {t['total']} (откр. {t['open']}, закр. {t['closed']}) · сумма {_both(t['closed_pnl_sum'], rate, True)}",
        f"Лоты-сигналы исчезли: <b>{lf['gone']}/{t['total']}</b> ({share_s}) · {esc(str(lf['statuses']))} · "
        f"медиана {lf['median_delay_h']}ч",
        "Модель vs факт:",
    ]
    for h in (1, 6, 24):
        e = mm["empirical"][f"{h}h"]
        m = mm["model_median"][f"p{h}h"]
        fs = f"{e['share']*100:.1f}% ({e['gone']}/{e['eligible']})" if e["share"] is not None else "—"
        ms = f"{m*100:.0f}%" if m is not None else "—"
        lines.append(f"  {h}ч: факт {fs} vs модель {ms}")
    lines += [
        f"Открытые: mark&lt;цели {om['marked_down']}/{om['count']} · в минусе {om['in_minus']} · "
        f"возраст мед. {om['median_age_h']}ч",
        f"Цель vs VWAP24: медиана {ev['median_ratio']} · выше VWAP {ev['above_vwap']}/{ev['n']}",
    ]
    tf = r.get("target_fate") or {}
    if tf.get("n"):
        sh = f"{tf['share']*100:.1f}%" if tf.get("share") is not None else "—"
        lines.append(f"Цель F2: n={tf['n']} · исчезло {tf['gone']} ({sh}) · медиана {tf.get('median_delay_h')}ч")
    else:
        lines.append("Цель F2: пока нет данных")
    ss = engine.confirmed_sale_stats()
    if ss.get("available"):
        parts = []
        for k in ("30m", "1h", "3h", "6h", "12h"):
            dd = ss[k]
            if dd["eligible"]:
                parts.append(f"{k} {dd['prob']*100:.0f}% ({dd['sold']}/{dd['eligible']})")
        lines.append("Подтв. продажи сигналов: " + (" · ".join(parts) if parts else "копятся данные"))
    return "\n".join(lines), _kb(NAV_BACK)


def stress(engine) -> tuple[str, dict]:
    res = stress_mod.run_scenarios(engine.db_path)
    rate = engine.rates().get("gram_usd")
    lines = [f"😱 <b>Стресс-тест</b> · сделок {res['trades']}"]
    for sc in res["scenarios"]:
        p50 = next((p["pnl"] for p in sc["by_capital"] if int(p["capital"]) == 50), None)
        p50s = f" · P50 {p50:+.2f}" if p50 is not None else ""
        lines.append(f"<b>{esc(sc['name'][:24])}</b> · EV <b>{_both(sc['avg_ev'], rate, True)}</b>{p50s}")
    lines.append("<i>P50 — PnL портфеля 50 GRAM (GRAM). «Выше издержки» = реалистичный + fee 3% + вывод −0.6 GRAM.</i>")
    return "\n".join(lines), _kb(NAV_BACK)


def closed(engine, page: int = 1) -> tuple[str, dict]:
    s = engine.stats()
    rate = s.get("gram_usd")
    total = s["closed"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT t.*, l.number AS number FROM trades t LEFT JOIN lots l ON l.nft_id = t.nft_id "
        "WHERE t.status='closed' ORDER BY t.id DESC LIMIT ? OFFSET ?",
        (PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    head = (
        f"🧾 <b>Закрытые</b> · {total} · {_both(s['realized_sum'], rate, True)} · "
        f"прибыльных {_f(s['win_rate'], 0)}%"
        + (f" · стр. {page}/{pages}" if pages > 1 else "")
    )
    if not rows:
        return head + "\n\nпока нет.", _kb(NAV_BACK)
    lines = [head]
    for t in rows:
        lines.append(
            f"#{t['id']} {lot_link(t['collection'], t['number'], t['nft_id'], 14)} "
            f"{esc(t['model'][:10])}/{esc(t['backdrop'][:8])} · "
            f"{t['entry']:.2f}→{t['exit_price']:.2f} · <b>{_both(t['pnl'], rate, True)}</b>"
        )
    return "\n".join(lines), _page_kb("closed", page, total)


def profile(engine, ctx: dict | None = None) -> tuple[str, dict]:
    """Profile card (+ owner-only user list when ctx has it)."""
    ctx = ctx or {}
    prof = ctx.get("profile")
    users = ctx.get("profiles")
    rate = engine.rates().get("gram_usd")
    lines = ["👤 <b>Профиль</b>"]
    if prof:
        uname = ("@" + prof["username"]) if prof.get("username") else ""
        lines.append(f"ID <code>{prof['telegram_id']}</code>" + (f" · {esc(uname)}" if uname else ""))
        lines.append(f"Роль <b>{esc(prof.get('role', 'user'))}</b> · статус <b>{esc(prof.get('status', 'pending'))}</b>")
        budget = prof.get("budget") or 0
        if budget:
            lines.append(f"Бюджет: {budget:.0f} GRAM" + (f" (≈${budget * rate:.0f})" if rate else ""))
        else:
            lines.append("Бюджет: не задан")
    else:
        lines.append("Профиль недоступен.")
    lines.append("🔓 Доступ: владелец и приглашённые по коду." if prof and prof.get("role") == "owner"
                 else "🔒 Доступ по приглашению.")
    if users:
        lines.append("")
        lines.append(f"<b>Профили</b> ({len(users)}):")
        for u in users[:15]:
            uname = ("@" + u["username"]) if u.get("username") else ""
            lines.append(f"• <code>{u['telegram_id']}</code> {esc(uname)} · {esc(u['role'])} · "
                         f"{esc(u['status'])} · {u['budget']:.0f}G")
    return "\n".join(lines), _kb(NAV_MAIN)


def render(engine, key: str, ctx: dict | None = None) -> tuple[str, dict]:
    key = (key or "menu").lower()
    base, _, page_s = key.partition(":")
    page = int(page_s) if page_s.isdigit() else 1
    key = base
    if key in ("menu", "start", "refresh"):
        return menu(engine)
    if key == "more":
        return more(engine)
    if key == "status":
        return status(engine)
    if key == "report":
        return report(engine)
    if key == "positions":
        return positions(engine, page)
    if key == "top":
        return top(engine)
    if key == "collections":
        return collections(engine)
    if key == "signals":
        return signals(engine, page)
    if key == "stress":
        return stress(engine)
    if key in ("closed", "trades"):
        return closed(engine, page)
    if key == "reality":
        return reality(engine)
    if key == "profile":
        return profile(engine, ctx)
    if key in ("now", "opportunities"):
        return now_view(engine, page)
    if key == "live":
        return live_view(engine, ctx)
    if key in ("offers", "offer"):
        return offers(engine)
    if key == "errors":
        return errors(engine)
    if key == "guide":
        return GUIDE, _kb(NAV_BACK)
    if key == "help":
        return HELP, _kb(NAV_MAIN)
    return menu(engine)
