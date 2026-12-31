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
    [("📊 Статус", "status"), ("📈 Отчёт", "report")],
    [("💼 Позиции", "positions"), ("🏆 Топ", "top")],
    [("🗂 Коллекции", "collections"), ("📡 Сигналы", "signals")],
    [("😱 Стресс-тест", "stress"), ("🧾 Сделки", "closed")],
    [("🧪 Реальность", "reality"), ("👤 Профиль", "profile")],
    [("🏠 Меню", "menu")],
]
NAV_BACK = [
    [("🔄 Обновить", "refresh"), ("👤 Профиль", "profile"), ("🏠 Меню", "menu")],
]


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
        "🎁 <b>GiftFlip Monitor</b> · <i>paper</i>",
        "<blockquote>Симуляция без реальных сделок · комиссия 2% · цель +0.30 GRAM</blockquote>",
        "",
        f"💵 <b>Realized: {_both(s['realized_sum'], rate, True)}</b> · винрейт {_f(s['win_rate'], 1)}%",
        f"📈 Бумажно (к цели): <b>{_both(s['unrealized_sum'], rate, True)}</b> <i>не деньги</i>",
        f"📡 Сигналы: <b>{s['signals']}</b> · исполнено <b>{s['filled']}</b> "
        f"({_f(s['fill_rate'], 1)}%) · пропущено {s['missed']}",
        f"📊 Сделки: <b>{s['trades']}</b> · открыто {s['open']} · закрыто {s['closed']} · EV24 {_f(s['avg_ev24'])}",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}{_rate_tag(rate, rub)}",
    ]
    if s.get("last_error"):
        lines.append(f"⚠️ ошибка: <code>{esc(s['last_error'][:120])}</code>")
    lines.append("")
    lines.append("<i>Выбери раздел ↓</i>")
    return "\n".join(lines), _kb(NAV)


def status(engine) -> tuple[str, dict]:
    s = engine.stats()
    rate, rub = s.get("gram_usd"), s.get("gram_rub")
    miss_share = (s["missed"] / (s["filled"] + s["missed"]) * 100) if (s["filled"] + s["missed"]) else None
    lines = [
        "📊 <b>Статус GiftFlip</b>",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}{_rate_tag(rate, rub)}",
        f"📡 Сигналы: {s['signals']} {esc(str(s['signals_by_status']))}",
        f"🎯 Fill rate: {_f(s['fill_rate'], 1)}% · конкуренция {_f(miss_share, 1)}%",
        f"📊 Сделки: {s['trades']} · открыто {s['open']} · закрыто {s['closed']}",
        f"💰 Закрытые: <b>{_both(s['realized_sum'], rate, True)}</b> · винрейт {_f(s['win_rate'], 1)}%",
        f"📈 Бумажно (по цели): <b>{_both(s['unrealized_sum'], rate, True)}</b>",
        "",
        "<b>Портфели:</b>",
        _portfolios(s),
    ]
    if s["missed_reasons"]:
        lines.append("")
        lines.append("пропуски: " + esc(str(s["missed_reasons"])))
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


def positions(engine) -> tuple[str, dict]:
    rows = engine._con.execute("SELECT * FROM trades WHERE status='open' ORDER BY id DESC LIMIT 15").fetchall()
    if not rows:
        return "💼 Открытых бумажных позиций нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    lines = [f"💼 <b>Открытые позиции</b> ({len(rows)} из открытых)"]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])}\n"
            f"   {t['entry']:.2f} → {t['exit_ask']:.2f} · ожид <b>{_both(t['expected_net'], rate, True)}</b> · "
            f"mark {t['mark']:.2f} · P24h {t['prob_24h']:.0%}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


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


def signals(engine) -> tuple[str, dict]:
    rows = engine._con.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 15").fetchall()
    if not rows:
        return "📡 Сигналов пока нет.", _kb(NAV_BACK)
    rate = engine.rates().get("gram_usd")
    icons = {"filled": "✅", "missed": "❌", "pending": "⏳"}
    lines = ["📡 <b>Последние сигналы</b>"]
    for s in rows:
        lines.append(
            f"{icons.get(s['status'], '•')} {time.strftime('%H:%M', time.localtime(s['ts']))} "
            f"{esc(s['collection'][:15])} {esc(s['model'][:12])}/{esc(s['backdrop'][:10])} · "
            f"{s['entry']:.2f}→{s['exit_ask']:.2f} · {_both(s['expected_net'], rate, True)}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


HELP = (
    "🎁 <b>GiftFlip Monitor</b> — paper-мониторинг флипов подарков Portals.\n\n"
    "Кнопки меню — основной интерфейс. Команды:\n"
    "/menu — главное меню\n/status — статус\n/report — полный отчёт\n"
    "/positions — открытые позиции\n/top — топ позиций\n/collections — коллекции\n"
    "/signals — последние сигналы\n/stress — стресс-тест (худшие сценарии)\n"
    "/trades — закрытые сделки\n/reality — проверка реальности сделок\n"
    "/profile — профиль и доступ\n/export — CSV сделок и отчёт файлом\n/help — справка\n\n"
    "<b>Владелец:</b> /users — все профили, /allow &lt;id&gt; — открыть доступ, "
    "/deny &lt;id&gt; — закрыть доступ, /budget &lt;id&gt; &lt;GRAM&gt; — лимит бюджета.\n\n"
    "<i>Прибыль показывается в USD по курсу Portals (💱), GRAM — в скобках. "
    "Сейчас закрытый режим: доступ только у владельца. Реальных покупок и продаж нет: "
    "только чтение публичного API Portals и симуляция.</i>"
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


def closed(engine) -> tuple[str, dict]:
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='closed' ORDER BY id DESC LIMIT 15"
    ).fetchall()
    s = engine.stats()
    rate = s.get("gram_usd")
    head = (
        f"🧾 <b>Закрытые сделки</b> · всего {s['closed']} · сумма {_both(s['realized_sum'], rate, True)} · "
        f"винрейт {_f(s['win_rate'], 1)}%"
    )
    if not rows:
        return head + "\n\nзакрытых сделок пока нет.", _kb(NAV_BACK)
    lines = [head]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} · "
            f"{t['entry']:.2f}→{t['exit_price']:.2f} · <b>{_both(t['pnl'], rate, True)}</b>"
        )
    return "\n".join(lines), _kb(NAV_BACK)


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
    if key in ("menu", "start", "refresh"):
        return menu(engine)
    if key == "status":
        return status(engine)
    if key == "report":
        return report(engine)
    if key == "positions":
        return positions(engine)
    if key == "top":
        return top(engine)
    if key == "collections":
        return collections(engine)
    if key == "signals":
        return signals(engine)
    if key == "stress":
        return stress(engine)
    if key in ("closed", "trades"):
        return closed(engine)
    if key == "reality":
        return reality(engine)
    if key == "profile":
        return profile(engine, ctx)
    if key == "help":
        return HELP, _kb(NAV)
    return menu(engine)
