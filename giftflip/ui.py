"""Telegram bot UI: HTML cards + inline keyboards for the GiftFlip monitor.

Money is shown in USD (by the Portals GRAM/USD course) with GRAM in parentheses:
GRAMS is falling, so the dollar value is the primary metric.
"""
from __future__ import annotations

import html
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
    """'$194.52' / '+$194.52' / '-$3.07' (minus goes before the dollar sign)."""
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


NAV = [
    [("🔥 Сейчас", "now"), ("📊 Статус", "status")],
    [("📈 Отчёт", "report"), ("🧾 Сделки", "closed")],
    [("💼 Позиции", "positions"), ("📡 Сигналы", "signals")],
    [("🗂 Коллекции", "collections"), ("🏆 Топ", "top")],
    [("😱 Стресс", "stress"), ("🧪 Реальность", "reality")],
    [("🚀 Live", "live"), ("👤 Профиль", "profile")],
    [("📖 Гайд", "guide"), ("🛠 Ошибки", "errors")],
    [("🏠 Меню", "menu")],
]
NAV_MAIN = [
    [("🔥 Сейчас", "now"), ("📊 Статус", "status")],
    [("📈 Отчёт", "report"), ("🧾 Сделки", "closed")],
    [("🚀 Live", "live"), ("👤 Профиль", "profile")],
    [("📖 Гайд", "guide"), ("📚 Ещё", "more")],
]
NAV_BACK = [
    [("🔄 Обновить", "refresh"), ("🔥 Сейчас", "now")],
    [("📖 Гайд", "guide"), ("🏠 Меню", "menu")],
]
NOTIFY_KB = [
    [("🔥 Сейчас", "now"), ("📊 Статус", "status")],
    [("📖 Гайд", "guide"), ("🏠 Меню", "menu")],
]
PAGE_SIZE = 15


def _page_kb(base: str, page: int, total: int) -> dict:
    """Keyboard for paginated lists: refresh + prev/next + quick links."""
    nav: list[tuple[str, str]] = [("🔄 Обновить", "refresh")]
    if page > 1:
        nav.append(("◀ Назад", f"{base}:{page - 1}"))
    if page * PAGE_SIZE < total:
        nav.append(("Ещё ▶", f"{base}:{page + 1}"))
    return _kb([nav, [("🔥 Сейчас", "now"), ("📖 Гайд", "guide"), ("🏠 Меню", "menu")]])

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
    "👋 <b>Привет! Это GiftFlip Monitor.</b>\n\n"
    "Бот работает только с подарками <b>Portals</b>: находит лоты, которые дешевле следующей "
    "цены в паре, и проверяет стратегию перепродажи в paper-режиме (без реальных покупок).\n\n"
    "С чего начать:\n"
    "• 🔥 <b>Сейчас</b> — свежие возможности, которые можно купить вручную в Portals\n"
    "• 📊 <b>Статус</b> — коротко о сделках и прибыли\n"
    "• 📖 <b>Гайд</b> — простое объяснение всех цифр\n\n"
    "Кнопки внизу экрана — быстрый доступ к разделам. Приятного пользования!"
)


def _portfolios(s: dict) -> str:
    lines = []
    for p in s["portfolios"]:
        usd = p.get("equity_usd")
        eq = f"${usd:.2f}" if usd is not None else f"{p['equity']:.2f} GRAM"
        lines.append(
            f"<code>{p['capital']:>6.0f}</code> GRAM → <b>{eq}</b> ({p['return_pct']:+.2f}%) · equity {p['equity']:.2f} G · "
            f"сделок {p['trades_taken']:>2} · realized {p['realized_pnl']:+.2f} · open {p['open_positions']} "
            f"({p['unrealized_pnl']:+.2f}) · DD {p['max_drawdown']:.2f}"
        )
    return "\n".join(lines) if lines else "—"


def menu(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate, rub = s.get("gram_usd"), s.get("gram_rub")
    lines = [
        "🎁 <b>GiftFlip Monitor</b> · paper-режим",
        "<blockquote>Бот следит за флипами подарков Portals и симулирует сделки. "
        "Реальных покупок и продаж нет.</blockquote>",
        "",
        f"💵 <b>Закрытые paper-сделки: {_both(s['realized_sum'], rate, True)}</b>",
        f"     прибыльных {_f(s['win_rate'], 1)}% · сделок {s['trades']} (открыто {s['open']} · закрыто {s['closed']})",
        f"📈 <b>Открытые (бумажно, не деньги): {_both(s['unrealized_sum'], rate, True)}</b>",
        f"📡 Сигналы: <b>{s['signals']}</b> · взято <b>{s['filled']}</b> ({_f(s['fill_rate'], 1)}%) · пропущено {s['missed']}",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}{_rate_tag(rate, rub)}",
    ]
    if s.get("last_error"):
        lines.append(f"⚠️ ошибка: <code>{esc(s['last_error'][:120])}</code>")
    lines.append("")
    lines.append("📖 <i>Не понимаешь цифры — открой «Гайд». Выбери раздел ↓</i>")
    return "\n".join(lines), _kb(NAV_MAIN)


def more(engine) -> tuple[str, dict]:
    """Secondary sections (keeps the main menu simple: 8 buttons + 'Ещё')."""
    lines = [
        "📚 <b>Ещё разделы</b>",
        "<blockquote>Дополнительные экраны — всё то же, что и раньше, но главное меню короче.</blockquote>",
        "• 💼 <b>Позиции</b> — открытые paper-сделки (по 15 на страницу)",
        "• 🏆 <b>Топ</b> — лучшие открытые по ожидаемой прибыли",
        "• 🗂 <b>Коллекции</b> — флор, VWAP24, ликвидность, λ",
        "• 📡 <b>Сигналы</b> — последние найденные возможности (по 15)",
        "• 😱 <b>Стресс</b> — худшие сценарии",
        "• 🧪 <b>Реальность</b> — сверка модели с рынком",
        "• 🛠 <b>Ошибки</b> — сбои и сводка за 24 ч",
    ]
    kb = _kb([
        [("💼 Позиции", "positions"), ("🏆 Топ", "top")],
        [("🗂 Коллекции", "collections"), ("📡 Сигналы", "signals")],
        [("😱 Стресс", "stress"), ("🧪 Реальность", "reality")],
        [("🛠 Ошибки", "errors"), ("🏠 Меню", "menu")],
    ])
    return "\n".join(lines), kb


def status(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate, rub = s.get("gram_usd"), s.get("gram_rub")
    miss_share = (s["missed"] / (s["filled"] + s["missed"]) * 100) if (s["filled"] + s["missed"]) else None
    lines = [
        "📊 <b>Статус GiftFlip</b>",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}{_rate_tag(rate, rub)}",
        "",
        f"📡 Сигналы: <b>{s['signals']}</b> — взято {s['filled']}, пропущено {s['missed']} "
        f"(не успели/лот исчез/цена выросла)",
        f"🎯 Доля взятых (fill rate): <b>{_f(s['fill_rate'], 1)}%</b> · конкуренция {_f(miss_share, 1)}%",
        f"📊 Сделки: всего <b>{s['trades']}</b> · открыто {s['open']} · закрыто {s['closed']}",
        f"💰 Закрытые (realized): <b>{_both(s['realized_sum'], rate, True)}</b> · прибыльных {_f(s['win_rate'], 1)}%",
        f"📈 Открытые (бумажно, не деньги): <b>{_both(s['unrealized_sum'], rate, True)}</b>",
        "",
        "<b>Портфели</b> <i>(симуляция: сколько было бы на каждый капитал)</i>",
        _portfolios(s),
    ]
    if s["missed_reasons"]:
        lines.append("")
        lines.append("причины пропусков: " + esc(str(s["missed_reasons"])))
    return "\n".join(lines), _kb(NAV_BACK)


def report(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate = s.get("gram_usd")
    lines = [
        "📈 <b>Полный отчёт</b>",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}"
        + _rate_tag(rate, s.get("gram_rub")),
        f"Сигналы: {s['signals']} {esc(str(s['signals_by_status']))}",
    ]
    if s["missed_reasons"]:
        lines.append("пропуски: " + esc(str(s["missed_reasons"])))
    lines += [
        f"Сделки: {s['trades']} (открыто {s['open']}, закрыто {s['closed']})",
        f"Ожидаемая прибыль: avg {_both(s['avg_expected_net'], rate, True)} · "
        f"мед. {_f(s['median_expected_net'])} GRAM · EV24 {_f(s['avg_ev24'])}",
        f"Закрытые: avg {_both(s['avg_closed_pnl'], rate, True)} · винрейт {_f(s['win_rate'], 1)}% · "
        f"сумма <b>{_both(s['realized_sum'], rate, True)}</b>",
        f"Открытые (бумажно, НЕ реализовано): {_both(s['unrealized_sum'], rate, True)}",
        f"Лоты у флора: {s['lots_tracked']} · ушло {s['lots_gone']}",
    ]
    if s.get("by_source"):
        src = ", ".join(f"{esc(k)}: {v['signals']} сигн / {_f(v['fill_rate'], 1)}%" for k, v in s["by_source"].items())
        lines.append(f"По источникам: {src}")
    wo = s.get("worst_open")
    lines.append(
        f"Открытые: mark&lt;цели {s['open_marked_down']}/{s['open']} · в минусе {s['open_in_minus']}"
        + (f" · худшая #{wo['id']} {esc(wo['collection'][:16])} {wo['marked_pnl']:+.2f}" if wo else "")
    )
    lines += [
        "",
        "<b>Портфели:</b>",
        _portfolios(s),
        "",
        "<b>Коллекции</b> (floor / VWAP24 / sales24 / listed / λ):",
    ]
    vw = {r["id"]: r["vwap_24h"] for r in engine._con.execute("SELECT id, vwap_24h FROM collections")}
    for c in engine.collections[:10]:
        cid = c["id"]
        lines.append(
            f"• {esc(str(c.get('name', '?'))[:22])} · {float(c.get('floor_price') or 0):.2f} / "
            f"{float(vw.get(cid) or 0):.2f} / {int(c.get('sales_24h_count') or 0)} / "
            f"{int(c.get('listed_count') or 0)} / {s['hazards'].get(cid, 0):.3f}"
        )
    rows = engine._con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 8").fetchall()
    if rows:
        lines.append("")
        lines.append("<b>Последние сделки</b>")
        for t in rows:
            lines.append(
                f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} · "
                f"{t['entry']:.2f}→{t['exit_ask']:.2f} · {_both(t['expected_net'], rate, True)} · {t['status']}"
            )
    return "\n".join(lines), _kb(NAV_BACK)


def positions(engine, page: int = 1) -> tuple[str, dict]:
    total = engine.stats()["open"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='open' ORDER BY id DESC LIMIT ? OFFSET ?",
        (PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    if not rows:
        return "💼 Открытых бумажных позиций нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    lines = [f"💼 <b>Открытые позиции</b> · стр. {page}/{pages} · всего {total}"]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])}\n"
            f"   {t['entry']:.2f} → {t['exit_ask']:.2f} · ожид <b>{_both(t['expected_net'], rate, True)}</b> · "
            f"mark {t['mark']:.2f} · P24h {t['prob_24h']:.0%}"
        )
    return "\n".join(lines), _page_kb("positions", page, total)


def top(engine) -> tuple[str, dict]:
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='open' ORDER BY expected_net DESC LIMIT 12"
    ).fetchall()
    if not rows:
        return "🏆 Открытых позиций нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    lines = ["🏆 <b>Топ открытых позиций</b> (по ожидаемой прибыли)"]
    for i, t in enumerate(rows, 1):
        lines.append(
            f"{i}. {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} — "
            f"{t['entry']:.2f}→{t['exit_ask']:.2f} · <b>{_both(t['expected_net'], rate, True)}</b> · "
            f"P24h {t['prob_24h']:.0%}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def collections(engine) -> tuple[str, dict]:
    s = engine.stats()
    vw = {r["id"]: r["vwap_24h"] for r in engine._con.execute("SELECT id, vwap_24h FROM collections")}
    lines = [f"🗂 <b>Коллекции</b> ({len(engine.collections)}) · floor / VWAP24 / sales24 / listed / λ"]
    for c in engine.collections:
        cid = c["id"]
        lines.append(
            f"• {esc(str(c.get('name', '?'))[:22])} · {float(c.get('floor_price') or 0):.2f} / "
            f"{float(vw.get(cid) or 0):.2f} / {int(c.get('sales_24h_count') or 0)} / "
            f"{int(c.get('listed_count') or 0)} / {s['hazards'].get(cid, 0):.3f}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def signals(engine, page: int = 1) -> tuple[str, dict]:
    total = engine._con.execute("SELECT COUNT(*) c FROM signals").fetchone()["c"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT * FROM signals ORDER BY id DESC LIMIT ? OFFSET ?", (PAGE_SIZE, (page - 1) * PAGE_SIZE)
    ).fetchall()
    if not rows:
        return "📡 Сигналов пока нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    icons = {"filled": "✅", "missed": "❌", "pending": "⏳"}
    lines = [f"📡 <b>Последние сигналы</b> · стр. {page}/{pages} · всего {total}"]
    for s in rows:
        lines.append(
            f"{icons.get(s['status'], '•')} {time.strftime('%H:%M', time.localtime(s['ts']))} "
            f"{esc(s['collection'][:15])} {esc(s['model'][:12])}/{esc(s['backdrop'][:10])} · "
            f"{s['entry']:.2f}→{s['exit_ask']:.2f} · {_both(s['expected_net'], rate, True)}"
        )
    return "\n".join(lines), _page_kb("signals", page, total)


def now_view(engine) -> tuple[str, dict]:
    """Fresh still-listed opportunities for manual trading / paper alerts."""
    s = engine.stats()
    rate = s.get("gram_usd")
    opps = engine.opportunities(limit=10)
    lines = [
        "🔥 <b>Лучшие возможности сейчас</b>",
        "<blockquote>Свежие сигналы за последние 30 мин, лоты ещё продаются на Portals. "
        "Это подсказка для ручной покупки — бот сам ничего не покупает.</blockquote>",
        "Как пользоваться: открой Portals → найди коллекцию и пару → купи по цене ≤ «вход» → "
        "выставь на продажу по «цель». Прибыль указана после комиссии 2%.",
        "",
    ]
    if not opps:
        lines.append("Сейчас активных возможностей нет — подожди следующий опрос.")
    for i, o in enumerate(opps, 1):
        usd = f"{_usd_fmt(o['expected_usd'], 2, True)} · " if o.get("expected_usd") is not None else ""
        lines.append(
            f"{i}. <b>{esc(o['collection'][:18])}</b> {esc(o['model'][:12])}/{esc(o['backdrop'][:10])}\n"
            f"   вход {o['price']:.2f} → цель {o['exit_ask']:.2f} · <b>{usd}{_f(o['expected_now'], 2, True)} GRAM</b> · "
            f"диск. {_f(o['discount_pct'], 1)}% · {o['age_min']:.0f} мин"
        )
    l24 = s.get("last24h") or {}
    if l24:
        lines.append("")
        lines.append(f"<i>За 24ч: сигналы {l24.get('signals', 0)} · сделки {l24.get('trades', 0)} · "
                     f"закрыто {l24.get('closed', 0)} ({_both(l24.get('realized', 0.0), rate, True)})</i>")
    return "\n".join(lines), _kb(NAV_BACK)


def live_view(engine, ctx: dict | None = None) -> tuple[str, dict]:
    """Live-pilot readiness checklist (no real orders are placed)."""
    from .live import load_partner_token

    prof = (ctx or {}).get("profile") or {}
    budget = prof.get("budget") or 50.0
    rate = engine.rates().get("gram_usd")
    has_key = bool(load_partner_token())
    budget_usd = f" (≈ ${budget * rate:.0f})" if rate else ""
    lines = [
        "🚀 <b>Live-пилот (Portals Partner API)</b>",
        "<blockquote>Реальных сделок без вашего подтверждения нет. Что готово и что осталось:</blockquote>",
        ("✅" if has_key else "⬜") + f" Ключ Partner API: <b>{'найден' if has_key else 'не найден'}</b> "
        "<i>(.secrets/portals_partner_token.txt)</i>",
        "⬜ Write-доступ: включить на странице Partner API в mini app; заработает <b>через 24 ч</b> "
        "(депозит это не ускоряет — включи тумблер заранее)",
        "⬜ Free-план: аккаунт &gt; 7 дней · действие за 14 дней (депозит считается) · баланс ≥ 10 GRAM",
        f"💼 Бюджет пилота: <b>{budget:.0f} GRAM</b>{budget_usd}",
        "🛡 Лимиты live.py: max-budget 50 GRAM · max-positions 3 · цена покупки ограничена · листинг по цели",
        "",
        "<b>Порядок:</b>",
        "1️⃣ Partner API (mini app) → скопировать ключ → включить write (таймер 24 ч)",
        "2️⃣ Ключ в <code>.secrets/portals_partner_token.txt</code> (не в чат!)",
        "3️⃣ Пока идут 24 ч: можно торговать вручную по «🔥 Сейчас»",
        "4️⃣ После активации write: dry-run, затем live по вашему подтверждению",
        "",
        "<i>Ручная торговля в Portals доступна сразу после депозита: «🔥 Сейчас» показывает, что видит бот.</i>",
    ]
    return "\n".join(lines), _kb(NAV_BACK)


def errors(engine) -> tuple[str, dict]:
    """Recent errors/warnings + 24h activity summary."""
    s = engine.stats()
    rate = s.get("gram_usd")
    l24 = s.get("last24h") or {}
    ev = engine._con.execute(
        "SELECT ts, kind, text FROM events WHERE kind IN ('error','warn') ORDER BY ts DESC LIMIT 15"
    ).fetchall()
    lines = [
        "🛠 <b>Ошибки и сводка за 24 ч</b>",
        f"За 24ч: сигналы <b>{l24.get('signals', 0)}</b> · сделки <b>{l24.get('trades', 0)}</b> · "
        f"закрыто <b>{l24.get('closed', 0)}</b> · realized <b>{_both(l24.get('realized', 0.0), rate, True)}</b>",
        "",
    ]
    if ev:
        lines.append("<b>Последние ошибки/предупреждения:</b>")
        for e in ev:
            lines.append(
                f"• {time.strftime('%d.%m %H:%M', time.localtime(e['ts']))} "
                f"[{esc(e['kind'])}] {esc(str(e['text'])[:90])}"
            )
    else:
        lines.append("✅ Ошибок и предупреждений в events нет.")
    if s.get("last_error"):
        lines.append(f"⚠️ last_error: <code>{esc(str(s['last_error'])[:120])}</code>")
    return "\n".join(lines), _kb(NAV_BACK)


GUIDE = (
    "📖 <b>Как читать GiftFlip — простое объяснение</b>\n\n"
    "<b>Что делает бот.</b> Следит за ценами подарков на Portals и проверяет стратегию перепродажи "
    "(«флип»): купить лот дешевле и выставить чуть ниже следующей цены. Сейчас включён <b>paper-режим</b> — "
    "бот только считает и записывает сделки в базу; реальных покупок, продаж и переводов нет.\n\n"
    "<b>1. Сигнал.</b> Бот видит лот, который дешевле других лотов той же пары (коллекция + модель + фон) "
    "настолько, что после комиссии 2% остаётся прибыль ≥ 1 GRAM. «Цель» — цена, по которой бот планирует "
    "продать (обычно на 0.01 GRAM ниже следующего лота в паре).\n\n"
    "<b>2. Сделка.</b> Если лот всё ещё продаётся по нашей цене (бот перепроверяет сразу и на следующем "
    "опросе), появляется paper-сделка: цена входа, цена цели, ожидаемая прибыль.\n\n"
    "<b>3. Что значат цифры.</b>\n"
    "• <b>Закрытые (realized)</b> — paper-сделки, которые уже «проданы» по модели; сумма — сколько бы "
    "получилось по правилам симуляции.\n"
    "• <b>Бумажно (unrealized)</b> — оценка открытых позиций по цене цели. Это НЕ деньги: позиция ещё "
    "не закрыта.\n"
    "• <b>Fill rate</b> — доля сигналов, которые бот успел взять (остальные перехватили или лот исчез).\n"
    "• <b>EV24</b> — средняя ожидаемая прибыль на сделку с учётом вероятности продажи за 24 ч.\n"
    "• <b>Стресс-тест</b> — что будет, если покупать дороже, продавать дешевле, а продажи пойдут медленнее.\n"
    "• <b>Реальность</b> — сверка с рынком: как быстро на самом деле исчезают лоты, совпадает ли наша "
    "модель с фактом, не выше ли цель реальных продаж (VWAP).\n"
    "• <b>🔥 Сейчас</b> — свежие лоты, которые прямо сейчас можно купить вручную в Portals.\n"
    "• <b>🚀 Live</b> — что готово для реальной торговли через Partner API.\n\n"
    "<b>4. Прибыль в $.</b> Курс берётся у Portals (💱). GRAM в скобках — исходная валюта.\n\n"
    "<b>5. Ошибка движка</b> — неожиданное исключение во время опроса рынка (сбой базы или баг). "
    "Внешние сбои Portals (502/503/429) теперь ретраятся автоматически, а если не помогло — пишутся "
    "как предупреждение, а не ошибка. Бот пишет событие в таблицу events и продолжает работу со "
    "следующего опроса; счётчик в шапке сайта — сколько ошибок было за всё время и за 24 ч.\n\n"
    "<b>6. 🚨 Горячий сигнал</b> — мгновенное уведомление, когда бот находит возможность с "
    "ожидаемой прибылью ≥ 2 GRAM (порог настраивается): приходит сразу после подтверждения, "
    "не дожидаясь общего дайджеста.\n\n"
    "<i>Коротко: бот не обещает прибыль — он показывает, где она была бы по модели, и насколько "
    "реальность суровее.</i>"
)

HELP = (
    "🎁 <b>GiftFlip Monitor — справка</b>\n\n"
    "Бот работает только с подарками Portals и симулирует флипы. Реальных сделок нет.\n\n"
    "Что где смотреть (кнопки ниже):\n"
    "• 🔥 Сейчас — что можно купить вручную прямо сейчас\n"
    "• Статус — коротко: сделки и прибыль\n"
    "• Отчёт — подробно по коллекциям и портфелям\n"
    "• Позиции / Топ / Сделки — открытые и закрытые paper-сделки\n"
    "• Коллекции / Сигналы — что бот видит на рынке\n"
    "• Стресс / Реальность — насколько модель может ошибаться\n"
    "• 🚀 Live — готовность к реальной торговле\n"
    "• 👤 Профиль — ваш доступ и бюджет\n"
    "• 📖 Гайд — простое объяснение всех цифр\n\n"
    "Команды: /menu /status /report /now /positions /top /collections /signals /stress /trades "
    "/reality /live /errors /profile /guide /export /help\n\n"
    "<b>Владелец:</b> /users — профили · /allow &lt;id&gt; / /deny &lt;id&gt; · /budget &lt;id&gt; &lt;GRAM&gt; · "
    "/invite [исп.] [ч] — код-приглашение для друга · /invites — активные коды · /revoke &lt;CODE&gt;.\n"
    "Как открыть доступ другому: /invite → он пишет боту <code>/start GF-XXXXXX</code>.\n\n"
    "<i>Доступ закрытый: вы + те, кто вошёл по коду. Прибыль в USD по курсу Portals, GRAM — в скобках.</i>"
)


def reality(engine) -> tuple[str, dict]:
    r = reality_mod.collect(engine.db_path)
    rate = engine.rates().get("gram_usd")
    t, lf, mm, om, ev = r["trades"], r["lots_fate"], r["model_vs_empirical"], r["open_marks"], r["exit_vs_vwap"]
    share_s = f"{lf['share']*100:.1f}%" if lf["share"] is not None else "—"
    lines = [
        "🧪 <b>Проверка реальности сделок</b>",
        "<blockquote>Сверка симуляции с рынком: судьба лотов, факт vs модель, mark-to-market, VWAP, закрытые</blockquote>",
        f"Сделки: <b>{t['total']}</b> · открыто {t['open']} · закрыто {t['closed']} · "
        f"сумма {_both(t['closed_pnl_sum'], rate, True)}",
        f"Лоты-сигналы исчезли: <b>{lf['gone']}/{t['total']}</b> ({share_s}) · статусы: {esc(str(lf['statuses']))}",
        f"  медиана до исчезновения: {lf['median_delay_h']} ч (p25 {lf['p25_delay_h']}, p75 {lf['p75_delay_h']})",
        "",
        "<b>Модель vs факт</b> (доля лотов, исчезнувших за срок среди «дозревших» сделок):",
    ]
    for h in (1, 6, 24):
        e = mm["empirical"][f"{h}h"]
        m = mm["model_median"][f"p{h}h"]
        fs = f"{e['share']*100:.1f}% ({e['gone']}/{e['eligible']})" if e["share"] is not None else "—"
        ms = f"{m*100:.0f}%" if m is not None else "—"
        lines.append(f"  {h}ч: факт {fs} · модель {ms}")
    lines += [
        "",
        f"Открытые: mark&lt;цели {om['marked_down']}/{om['count']} · в минусе {om['in_minus']} · "
        f"mark/цель {om['median_mark_ratio']} · возраст мед. {om['median_age_h']}ч",
        f"Цель vs VWAP24: медиана {ev['median_ratio']} · выше VWAP {ev['above_vwap']}/{ev['n']} · "
        f"выше 1.2×VWAP {ev['above_vwap_12']}",
        f"Закрытые: exit/target медиана {r['closed_slippage']['median_exit_to_target']}",
    ]
    tf = r.get("target_fate") or {}
    if tf.get("n"):
        sh = f"{tf['share']*100:.1f}%" if tf.get("share") is not None else "—"
        lines.append(
            f"Цель F2 (target-лот): n={tf['n']} · исчезло {tf['gone']} ({sh}) · {esc(str(tf['statuses']))} · "
            f"медиана {tf.get('median_delay_h')}ч"
        )
    else:
        lines.append("Цель F2 (target-лот): пока нет данных — появится на новых сделках")
    return "\n".join(lines), _kb(NAV_BACK)


def stress(engine) -> tuple[str, dict]:
    res = stress_mod.run_scenarios(engine.db_path)
    rate = engine.rates().get("gram_usd")
    lines = [
        "😱 <b>Стресс-тест: худшие сценарии</b>",
        f"<blockquote>EV-оценка: сдвиг входа, срез выхода, замедление продаж, зависшие лоты, "
        f"заморозка капитала · сделок: {res['trades']}</blockquote>",
    ]
    for sc in res["scenarios"]:
        cells = " · ".join(
            f"P{int(p['capital'])} {p['pnl']:+.2f}" + (f" (${p['pnl']*rate:+.2f})" if rate else "")
            for p in sc["by_capital"]
        )
        extra = ""
        if sc.get("fee"):
            extra += f" · fee {sc['fee']*100:.0f}%"
        if sc.get("withdraw_fee"):
            extra += f" · вывод −{sc['withdraw_fee']:g}"
        lines += [
            f"<b>{esc(sc['name'])}</b> · вход +{sc['slip']*100:.0f}% · выход −{sc['exit_cut']*100:.0f}% · "
            f"λ×{sc['lam_k']:g} · {sc['horizon_h']:.0f}ч · зависшие −{sc['stuck_cut']*100:.0f}%{extra}",
            f"  EV <b>{_both(sc['avg_ev'], rate, True)}</b> · мед. {sc['median_ev']:+.2f} · "
            f"худш. {sc['worst_trade']:+.2f} · {cells}",
        ]
    lines.append("")
    lines.append("<i>P&lt;капитал&gt; — EV итогового PnL портфеля, GRAM (в скобках $ по курсу). "
                 "Базовый сходится с моделью; остальные — «что если всё хуже». «Выше издержки» = "
                 "реалистичный + fee 3% + вывод 0.6 GRAM при зависании лота.</i>")
    return "\n".join(lines), _kb(NAV_BACK)


def closed(engine, page: int = 1) -> tuple[str, dict]:
    s = engine.stats()
    rate = s.get("gram_usd")
    total = s["closed"]
    page = max(1, int(page))
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='closed' ORDER BY id DESC LIMIT ? OFFSET ?",
        (PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    head = (
        f"🧾 <b>Закрытые сделки</b> · всего {total} · сумма {_both(s['realized_sum'], rate, True)} · "
        f"прибыльных {_f(s['win_rate'], 1)}%"
        + (f" · стр. {page}/{pages}" if pages > 1 else "")
    )
    if not rows:
        return head + "\n\nзакрытых сделок пока нет.", _kb(NAV_BACK)
    lines = [head]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} · "
            f"{t['entry']:.2f}→{t['exit_price']:.2f} · <b>{_both(t['pnl'], rate, True)}</b>"
        )
    return "\n".join(lines), _page_kb("closed", page, total)


def profile(engine, ctx: dict | None = None) -> tuple[str, dict]:
    """Profile card (+ owner-only user list when ctx has it)."""
    ctx = ctx or {}
    prof = ctx.get("profile")
    users = ctx.get("profiles")
    rate = engine.rates().get("gram_usd")
    lines = ["👤 <b>Профиль и доступ</b>"]
    if prof:
        uname = ("@" + prof["username"]) if prof.get("username") else ""
        name = " ".join(x for x in [prof.get("first_name") or "", uname] if x)
        lines.append(f"ID: <code>{prof['telegram_id']}</code>" + (f" · {esc(name)}" if name else ""))
        lines.append(f"Роль: <b>{esc(prof.get('role', 'user'))}</b> · статус: <b>{esc(prof.get('status', 'pending'))}</b>")
        budget = prof.get("budget") or 0
        if budget:
            usd = f" (≈ ${budget * rate:.0f})" if rate else ""
            lines.append(f"Бюджет: <b>{budget:.0f} GRAM</b>{usd}")
        else:
            lines.append("Бюджет: не задан")
        c_ts = prof.get("created_ts")
        l_ts = prof.get("last_seen_ts")
        if c_ts:
            lines.append(
                "Создан: " + time.strftime("%d.%m %H:%M", time.localtime(c_ts))
                + (" · визит: " + time.strftime("%d.%m %H:%M", time.localtime(l_ts)) if l_ts else "")
            )
    else:
        lines.append("Профиль недоступен (запусти раннер с --owner-id).")
    lines.append("")
    if prof and prof.get("role") == "owner":
        lines.append("🔓 <b>Режим доступа:</b> закрытый — только владелец. Управление: /allow &lt;id&gt;, /deny &lt;id&gt;, /budget &lt;id&gt; &lt;GRAM&gt;.")
    else:
        lines.append("🔒 <b>Режим доступа:</b> закрытый — доступ только по приглашению владельца.")
    if users:
        lines.append("")
        lines.append(f"<b>Профили</b> ({len(users)}):")
        for u in users[:15]:
            uname = ("@" + u["username"]) if u.get("username") else ""
            lines.append(
                f"• <code>{u['telegram_id']}</code> {esc(uname)} · {esc(u['role'])} · {esc(u['status'])} · {u['budget']:.0f} G"
            )
        if len(users) > 15:
            lines.append(f"… и ещё {len(users) - 15}")
    lines.append("")
    lines.append(
        "<i>Мульти-профиль: у каждого пользователя свой портфель и свой ключ Portals Partner API; "
        "бот не хранит средства — деньги остаются на аккаунте Portals пользователя.</i>"
    )
    return "\n".join(lines), _kb(NAV)


def render(engine, key: str, ctx: dict | None = None) -> tuple[str, dict]:
    key = (key or "menu").lower()
    base, _, page_s = key.partition(":")
    page = int(page_s) if page_s.isdigit() else 1
    key = base
    if key in ("menu", "start", "refresh"):
        return menu(engine)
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
        return now_view(engine)
    if key == "live":
        return live_view(engine, ctx)
    if key == "errors":
        return errors(engine)
    if key == "more":
        return more(engine)
    if key == "guide":
        return GUIDE, _kb(NAV_BACK)
    if key == "help":
        return HELP, _kb(NAV_MAIN)
    return menu(engine)
