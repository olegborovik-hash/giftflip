"""Offline test: equity PNG chart (/chart) + paged /now + chart button in the bot UI."""
import os
import time

from giftflip import ui
from giftflip.chart import equity_png
from giftflip.engine import Config, Engine

DB = "data/_chart_test.db"
try:
    os.remove(DB)
except OSError:
    pass

cfg = Config(collections=1, interval=1.0, capitals=(86.0,), metrics_every=1000)
eng = Engine(DB, cfg, client=object())

# empty DB -> no chart
assert equity_png(eng) is None, "empty db must give None"
print("empty db ok: None")

# insert an equity curve
t0 = time.time() - 600
for i in range(20):
    eq = 86.0 + i * 0.7 + (0.4 if i % 3 == 0 else -0.2)
    eng._con.execute("INSERT INTO equity(ts,capital,cash,positions_value,equity,open_positions) VALUES(?,?,?,?,?,?)",
                     (t0 + i * 30, 86.0, 90.0, 0.0, eq, 0))
eng._con.commit()
png = equity_png(eng)
assert png and png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 800, (len(png) if png else None)
print("chart png ok:", len(png), "bytes")

# UI: /now pagination (now:2 works) and the chart button is present in "more"
txt, kb = ui.render(eng, "now")
assert "Лучшие возможности сейчас" in txt
txt2, kb2 = ui.render(eng, "now:2")
assert "Лучшие возможности сейчас" in txt2 and "inline_keyboard" in kb2
m, mkb = ui.render(eng, "more")
cbs = [b["callback_data"] for row in mkb["inline_keyboard"] for b in row]
assert "chart" in cbs, cbs
print("now pagination + chart button ok:", cbs)
eng._con.close()

try:
    os.remove(DB)
except OSError:
    pass
print("CHART TESTS OK")
