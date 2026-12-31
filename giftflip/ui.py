"""Telegram bot UI: HTML cards + inline keyboards for the GiftFlip monitor."""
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


def _kb(rows: list[list[tuple[str, str]]]) -> dict:
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


NAV = [
    [("📊 Статус", "status"), ("📈 Отчёт", "report")],
    [("💼 Позиции", "positions"), ("🏆 Топ", "top")],
    [("🗂 Коллекции", "collections"), ("📡 Сигналы", "signals")],
    [("😱 Стресс-тест", "stress"), ("🧾 Сделки", "closed")],
    [("🧪 Реальность", "reality"), ("🏠 Меню", "menu")],
]
NAV_BACK = [
    [("🔄 Обновить", "refresh"), ("🏠 Меню", "menu")],
]


def _portfolios(s: dict) -> str:
    lines = []
    for p in s["portfolios"]:
        lines.append(
            f"<code>{p['capital']:>6.0f}</code> GRAM · сделок {p['trades_taken']:>2} · equity {p['equity']:.2f} "
            f"({p['return_pct']:+.2f}%) · realized {p['realized_pnl']:+.2f} · open {p['open_positions']} "
            f"({p['unrealized_pnl']:+.2f}) · DD {p['max_drawdown']:.2f}"
        )
    return "\n".join(lines) if lines else "—"


def menu(engine) -> tuple[str, dict]:
    s = engine.stats()
    lines = [
        "🎁 <b>GiftFlip Monitor</b> · <i>paper</i>",
        "<blockquote>Симуляция без реальных сделок · комиссия 2% · цель +0.30 GRAM</blockquote>",
        "",
        f"📡 Сигналы: <b>{s['signals']}</b> · исполнено <b>{s['filled']}</b> "
        f"({_f(s['fill_rate'], 1)}%) · пропущено {s['missed']}",
        f"📊 Сделки: <b>{s['trades']}</b> · открыто {s['open']} · закрыто {s['closed']}",
        f"💰 Realized: <b>{_f(s['realized_sum'], 2, True)} GRAM</b> · винрейт {_f(s['win_rate'], 1)}%",
        f"📈 Бумажно (к цели): <b>{_f(s['unrealized_sum'], 2, True)} GRAM</b> · EV24 {_f(s['avg_ev24'])}",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}",
    ]
    if s.get("last_error"):
        lines.append(f"⚠️ ошибка: <code>{esc(s['last_error'][:120])}</code>")
    lines.append("")
    lines.append("<i>Выбери раздел ↓</i>")
    return "\n".join(lines), _kb(NAV)


def status(engine) -> tuple[str, dict]:
    s = engine.stats()
    miss_share = (s["missed"] / (s["filled"] + s["missed"]) * 100) if (s["filled"] + s["missed"]) else None
    lines = [
        "📊 <b>Статус GiftFlip</b>",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}",
        f"📡 Сигналы: {s['signals']} {esc(str(s['signals_by_status']))}",
        f"🎯 Fill rate: {_f(s['fill_rate'], 1)}% · конкуренция {_f(miss_share, 1)}%",
        f"📊 Сделки: {s['trades']} · открыто {s['open']} · закрыто {s['closed']}",
        f"💰 Закрытые: {_f(s['realized_sum'], 2, True)} GRAM · винрейт {_f(s['win_rate'], 1)}%",
        f"📈 Бумажно (по цели): {_f(s['unrealized_sum'], 2, True)} GRAM",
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
    lines = [
        "📈 <b>Полный отчёт</b>",
        f"⏱ {s['uptime_min']:.0f} мин · опросов {s['polls']} · коллекций {s['collections']}",
        f"Сигналы: {s['signals']} {esc(str(s['signals_by_status']))}",
    ]
    if s["missed_reasons"]:
        lines.append("пропуски: " + esc(str(s["missed_reasons"])))
    lines += [
        f"Сделки: {s['trades']} (открыто {s['open']}, закрыто {s['closed']})",
        f"Ожидаемая прибыль: avg {_f(s['avg_expected_net'], 2, True)} · мед. {_f(s['median_expected_net'])} GRAM · EV24 {_f(s['avg_ev24'])}",
        f"Закрытые: avg {_f(s['avg_closed_pnl'], 2, True)} GRAM · винрейт {_f(s['win_rate'], 1)}% · сумма {_f(s['realized_sum'], 2, True)}",
        f"Открытые (бумажно, НЕ реализовано): {_f(s['unrealized_sum'], 2, True)} GRAM",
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
                f"{t['entry']:.2f}→{t['exit_ask']:.2f} · {_f(t['expected_net'], 2, True)} · {t['status']}"
            )
    return "\n".join(lines), _kb(NAV_BACK)


def positions(engine) -> tuple[str, dict]:
    rows = engine._con.execute("SELECT * FROM trades WHERE status='open' ORDER BY id DESC LIMIT 15").fetchall()
    if not rows:
        return "💼 Открытых бумажных позиций нет.", _kb(NAV_BACK)
    lines = [f"💼 <b>Открытые позиции</b> ({len(rows)} из открытых)"]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])}\n"
            f"   {t['entry']:.2f} → {t['exit_ask']:.2f} (ожид {_f(t['expected_net'], 2, True)}) · "
            f"mark {t['mark']:.2f} · P24h {t['prob_24h']:.0%}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def top(engine) -> tuple[str, dict]:
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='open' ORDER BY expected_net DESC LIMIT 12"
    ).fetchall()
    if not rows:
        return "🏆 Открытых позиций нет.", _kb(NAV_BACK)
    lines = ["🏆 <b>Топ открытых позиций</b> (по ожидаемой прибыли)"]
    for i, t in enumerate(rows, 1):
        lines.append(
            f"{i}. {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} — "
            f"{t['entry']:.2f}→{t['exit_ask']:.2f} · <b>{_f(t['expected_net'], 2, True)}</b> · P24h {t['prob_24h']:.0%}"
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
    icons = {"filled": "✅", "missed": "❌", "pending": "⏳"}
    lines = ["📡 <b>Последние сигналы</b>"]
    for s in rows:
        lines.append(
            f"{icons.get(s['status'], '•')} {time.strftime('%H:%M', time.localtime(s['ts']))} "
            f"{esc(s['collection'][:15])} {esc(s['model'][:12])}/{esc(s['backdrop'][:10])} · "
            f"{s['entry']:.2f}→{s['exit_ask']:.2f} · {_f(s['expected_net'], 2, True)}"
        )
    return "\n".join(lines), _kb(NAV_BACK)


HELP = (
    "🎁 <b>GiftFlip Monitor</b> — paper-мониторинг флипов подарков Portals.\n\n"
    "Кнопки меню — основной интерфейс. Команды:\n"
    "/menu — главное меню\n/status — статус\n/report — полный отчёт\n"
    "/positions — открытые позиции\n/top — топ позиций\n/collections — коллекции\n"
    "/signals — последние сигналы\n/stress — стресс-тест (худшие сценарии)\n"
    "/trades — закрытые сделки\n/reality — проверка реальности сделок\n"
    "/export — CSV сделок и отчёт файлом\n/help — справка\n\n"
    "<i>Реальных покупок и продаж нет: только чтение публичного API Portals и симуляция.</i>"
)


def reality(engine) -> tuple[str, dict]:
    r = reality_mod.collect(engine.db_path)
    t, lf, mm, om, ev = r["trades"], r["lots_fate"], r["model_vs_empirical"], r["open_marks"], r["exit_vs_vwap"]
    share_s = f"{lf['share']*100:.1f}%" if lf["share"] is not None else "—"
    lines = [
        "🧪 <b>Проверка реальности сделок</b>",
        "<blockquote>Сверка симуляции с рынком: судьба лотов, факт vs модель, mark-to-market, VWAP, закрытые</blockquote>",
        f"Сделки: <b>{t['total']}</b> · открыто {t['open']} · закрыто {t['closed']} · сумма {_f(t['closed_pnl_sum'], 2, True)} GRAM",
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
    lines = [
        "😱 <b>Стресс-тест: худшие сценарии</b>",
        f"<blockquote>EV-оценка: сдвиг входа, срез выхода, замедление продаж, зависшие лоты, "
        f"заморозка капитала · сделок: {res['trades']}</blockquote>",
    ]
    for sc in res["scenarios"]:
        cells = " · ".join(
            f"P{int(p['capital'])} {p['pnl']:+.2f}" for p in sc["by_capital"]
        )
        extra = ""
        if sc.get("fee"):
            extra += f" · fee {sc['fee']*100:.0f}%"
        if sc.get("withdraw_fee"):
            extra += f" · вывод −{sc['withdraw_fee']:g}"
        lines += [
            f"<b>{esc(sc['name'])}</b> · вход +{sc['slip']*100:.0f}% · выход −{sc['exit_cut']*100:.0f}% · "
            f"λ×{sc['lam_k']:g} · {sc['horizon_h']:.0f}ч · зависшие −{sc['stuck_cut']*100:.0f}%{extra}",
            f"  EV <b>{sc['avg_ev']:+.2f}</b> · мед. {sc['median_ev']:+.2f} · худш. {sc['worst_trade']:+.2f} · {cells}",
        ]
    lines.append("")
    lines.append("<i>P&lt;капитал&gt; — EV итогового PnL портфеля, GRAM. Базовый сходится с моделью; "
                 "остальные — «что если всё хуже». «Выше издержки» = реалистичный + fee 3% + вывод 0.6 GRAM "
                 "при зависании лота.</i>")
    return "\n".join(lines), _kb(NAV_BACK)


def closed(engine) -> tuple[str, dict]:
    rows = engine._con.execute(
        "SELECT * FROM trades WHERE status='closed' ORDER BY id DESC LIMIT 15"
    ).fetchall()
    s = engine.stats()
    head = (
        f"🧾 <b>Закрытые сделки</b> · всего {s['closed']} · сумма {_f(s['realized_sum'], 2, True)} GRAM · "
        f"винрейт {_f(s['win_rate'], 1)}%"
    )
    if not rows:
        return head + "\n\nзакрытых сделок пока нет.", _kb(NAV_BACK)
    lines = [head]
    for t in rows:
        lines.append(
            f"#{t['id']} {esc(t['collection'][:16])} {esc(t['model'][:12])}/{esc(t['backdrop'][:10])} · "
            f"{t['entry']:.2f}→{t['exit_price']:.2f} · <b>{_f(t['pnl'], 2, True)}</b> GRAM"
        )
    return "\n".join(lines), _kb(NAV_BACK)


def render(engine, key: str) -> tuple[str, dict]:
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
    if key == "help":
        return HELP, _kb(NAV)
    return menu(engine)
