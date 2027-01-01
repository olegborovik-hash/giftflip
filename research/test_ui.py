import json
import shutil
import urllib.request

from giftflip import ui
from giftflip.engine import Config, Engine
from giftflip.webapp import collect_state, start_webapp

shutil.copy("data/giftflip_bot_night.db", "data/_ui_test.db")
e = Engine("data/_ui_test.db", Config(collections=12))
for key in ("menu", "more", "status", "report", "now", "offers", "positions", "top", "collections", "signals", "stress", "closed", "reality", "live", "errors", "profile", "guide", "help", "refresh", "unknown"):
    text, kb = ui.render(e, key)
    assert kb and "inline_keyboard" in kb, key
    assert 0 < len(text) <= 4096, (key, len(text))
    print(f"{key:12} len={len(text):4d} buttons={sum(len(r) for r in kb['inline_keyboard'])}")
print("\n--- sample: menu ---\n" + ui.render(e, "menu")[0])
print("\n--- sample: status ---\n" + ui.render(e, "status")[0][:700])
menu_txt = ui.render(e, "menu")[0]
assert "+$" in menu_txt and "GRAM" in menu_txt and "1 GRAM = $" in menu_txt, menu_txt
status_txt = ui.render(e, "status")[0]
assert "$" in status_txt and len(status_txt) <= 4096
print("USD primary in menu/status ok (rate", e.rates().get("gram_usd"), ")")
prof = {"telegram_id": 8399162674, "username": "owner", "first_name": "Owner", "role": "owner",
        "status": "active", "budget": 50.0, "created_ts": 1798700000.0, "last_seen_ts": 1798709000.0}
users = [prof, {"telegram_id": 222, "username": "vasya", "first_name": "Vasya", "role": "user",
                "status": "pending", "budget": 0.0}]
ptxt, pkb = ui.render(e, "profile", {"profile": prof, "profiles": users})
assert "Профиль" in ptxt and "owner" in ptxt and "8399162674" in ptxt and "pending" in ptxt
assert "$" in ptxt and len(ptxt) <= 4096, len(ptxt)
print("profile view ok (owner + users + USD), len", len(ptxt))
real_txt, _ = ui.render(e, "reality")
assert "Цель F2" in real_txt and len(real_txt) <= 4096, len(real_txt)
st_txt, _ = ui.render(e, "stress")
assert "Выше издержки" in st_txt and "$" in st_txt and len(st_txt) <= 4096, len(st_txt)
print("stress view: fees scenario + USD present, len", len(st_txt))
now_txt, now_kb = ui.render(e, "now")
assert "Лучшие возможности сейчас" in now_txt and "За 24ч" in now_txt and len(now_txt) <= 4096
# gift name + number is a clickable link to the exact Portals lot card
for view_key in ("positions", "signals", "closed"):
    vtxt = ui.render(e, view_key)[0]
    assert "https://t.me/portals_market_bot/market?startapp=gift_" in vtxt, (view_key, vtxt[:300])
    assert " #" in vtxt, (view_key, vtxt[:300])
print("lot links (name #number -> Portals card) ok in positions/signals/closed")
assert ui.lot_link("Pool Float", 165844, "abc-123") == '<a href="https://t.me/portals_market_bot/market?startapp=gift_abc-123">Pool Float #165844</a>'
assert ui.lot_link("Pool Float", None, None) == "Pool Float"
live_txt, _ = ui.render(e, "live")
assert "Live-пилот" in live_txt and "Ключ Partner API" in live_txt and "24 ч" in live_txt
err_txt, _ = ui.render(e, "errors")
assert "Ошибки и сводка" in err_txt and "За 24ч" in err_txt
guide_txt, _ = ui.render(e, "guide")
assert "Как читать GiftFlip" in guide_txt and "realized" in guide_txt and "paper-режим" in guide_txt
assert len(guide_txt) <= 4096, len(guide_txt)
assert "keyboard" in ui.REPLY_KEYBOARD and ui.REPLY_MAP.get("🔥 сейчас") == "now"
assert ui.REPLY_MAP.get("📖 гайд") == "guide" and "Portals" in ui.WELCOME
m_txt, m_kb = ui.render(e, "menu")
assert len(m_kb["inline_keyboard"]) == 4 and any(b["callback_data"] == "more" for r in m_kb["inline_keyboard"] for b in r)
print("simple menu ok: 4 rows (8 buttons incl. 'Ещё')")
c1_txt, c1_kb = ui.render(e, "closed")
assert any("closed:2" in b["callback_data"] for row in c1_kb["inline_keyboard"] for b in row), "no next-page button"
for paged in ("closed:2", "signals:2", "positions:2"):
    t2, kb2 = ui.render(e, paged)
    assert 0 < len(t2) <= 4096 and "inline_keyboard" in kb2, (paged, len(t2))
print("paged views ok: closed:2 / signals:2 / positions:2")
print("views now/live/errors/guide ok: lens", len(now_txt), len(live_txt), len(err_txt), len(guide_txt))
assert e.stats().get("last24h") and "realized" in e.stats()["last24h"]

st = collect_state("data/giftflip_bot_night.db")
print("\nstate keys:", sorted(st.keys()))
print("signals:", st["signals"]["total"], st["signals"]["by_status"], "fill%", st["signals"]["fill_rate"])
print("trades:", st["trades"]["total"], "open", st["trades"]["open"], "realized", round(st["trades"]["realized"], 2))
print("portfolios:", [(p["capital"], round(p["equity"], 2)) for p in st["portfolios"]])
print("collections:", len(st["collections"]), "open_trades:", len(st["open_trades"]))
assert st["rates"]["gram_usd"] and st["rates"]["gram_usd"] > 0, st["rates"]
assert len(st["recent_closed"]) > 0 and "pnl" in st["recent_closed"][0]
assert "users" in st and "rates" in st and "recent_closed" in st
assert "errors" in st and "errors_24h" in st and "warns" in st and "last_error" in st
print("errors:", st["errors"], "errors_24h:", st["errors_24h"], "warns:", st["warns"], "last_error:", (st["last_error"] or {}).get("ts"))
assert "opportunities" in st and isinstance(st["opportunities"], list)
assert "live" in st and "key_present" in st["live"] and "budget" in st["live"]
print("rates:", st["rates"], "recent_closed:", len(st["recent_closed"]), "users:", st["users"])
print("live:", st["live"], "opportunities:", len(st["opportunities"]))

from giftflip.runner import build_trades_csv

csv_bytes, n = build_trades_csv(e)
assert n > 0 and b"collection" in csv_bytes and b"status" in csv_bytes
print("export csv ok:", n, "rows,", len(csv_bytes), "bytes")
txt = e.report_text(full=True)
assert "по источникам" in txt and "открытые: mark<цели" in txt
assert "курс: 1 GRAM = $" in txt and "$" in txt
print("report breakdown + USD ok")

srv = start_webapp("data/giftflip_bot_night.db", port=8799)
try:
    with urllib.request.urlopen("http://127.0.0.1:8799/", timeout=10) as r:
        html = r.read().decode("utf-8")
    print("\nGET / ->", r.status, len(html), "html, has GiftFlip:", "GiftFlip Monitor" in html)
    for marker in ("data-sort", "f-trades", "f-sigs", "sortState", "sortRows", "moneyHTML",
                   "setInterval(tick, 10000)", "sec-closed", "RATE", "sec-now", "sec-live",
                   "opportunities", "IntersectionObserver", "target_fate", "f-closed",
                   "themeBtn", "data-theme"):
        assert marker in html, marker
    print("dashboard sort/filter/auto-refresh/USD/closed/now/live markers ok")
    with urllib.request.urlopen("http://127.0.0.1:8799/api/state", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    print("GET /api/state ->", r.status, "keys:", sorted(data.keys())[:5], "... trades:", data["trades"]["total"])
finally:
    srv.shutdown()
print("UI/WEBAPP TESTS OK")
