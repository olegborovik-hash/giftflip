import json
import shutil
import urllib.request

from giftflip import ui
from giftflip.engine import Config, Engine
from giftflip.webapp import collect_state, start_webapp

shutil.copy("data/giftflip_bot_night.db", "data/_ui_test.db")
e = Engine("data/_ui_test.db", Config(collections=12))
for key in ("menu", "status", "report", "positions", "top", "collections", "signals", "stress", "closed", "reality", "help", "refresh", "unknown"):
    text, kb = ui.render(e, key)
    assert kb and "inline_keyboard" in kb, key
    assert 0 < len(text) <= 4096, (key, len(text))
    print(f"{key:12} len={len(text):4d} buttons={sum(len(r) for r in kb['inline_keyboard'])}")
print("\n--- sample: menu ---\n" + ui.render(e, "menu")[0])
print("\n--- sample: status ---\n" + ui.render(e, "status")[0][:700])

st = collect_state("data/giftflip_bot_night.db")
print("\nstate keys:", sorted(st.keys()))
print("signals:", st["signals"]["total"], st["signals"]["by_status"], "fill%", st["signals"]["fill_rate"])
print("trades:", st["trades"]["total"], "open", st["trades"]["open"], "realized", round(st["trades"]["realized"], 2))
print("portfolios:", [(p["capital"], round(p["equity"], 2)) for p in st["portfolios"]])
print("collections:", len(st["collections"]), "open_trades:", len(st["open_trades"]))

from giftflip.runner import build_trades_csv

csv_bytes, n = build_trades_csv(e)
assert n > 0 and b"collection" in csv_bytes and b"status" in csv_bytes
print("export csv ok:", n, "rows,", len(csv_bytes), "bytes")
txt = e.report_text(full=True)
assert "по источникам" in txt and "открытые: mark<цели" in txt
print("report breakdown ok")

srv = start_webapp("data/giftflip_bot_night.db", port=8799)
try:
    with urllib.request.urlopen("http://127.0.0.1:8799/", timeout=10) as r:
        html = r.read().decode("utf-8")
    print("\nGET / ->", r.status, len(html), "html, has GiftFlip:", "GiftFlip Monitor" in html)
    with urllib.request.urlopen("http://127.0.0.1:8799/api/state", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    print("GET /api/state ->", r.status, "keys:", sorted(data.keys())[:5], "... trades:", data["trades"]["total"])
finally:
    srv.shutdown()
print("UI/WEBAPP TESTS OK")
