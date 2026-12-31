"""Offline test: risk alerts (stuck positions, drawdown) + settings persistence."""
import os
import time
from pathlib import Path

from giftflip import settings
from giftflip.engine import Config, Engine
from giftflip.runner import risk_alerts_scan

DB = "data/_risk_alerts.db"
SET = Path("data/_risk_settings.json")
for p in (DB, SET):
    try:
        os.remove(p)
    except OSError:
        pass


class FakeBot:
    def __init__(self):
        self.sent = []

    def send(self, chat_id, text, reply_markup=None, parse_mode="HTML"):
        self.sent.append((chat_id, text))


def make_engine():
    cfg = Config(collections=1, interval=1.0, capitals=(50.0,), metrics_every=1000)
    return Engine(DB, cfg, client=object())


def add_open(engine, tid, opened_ts, entry=10.0, exit_ask=12.0, mark=10.5):
    engine._con.execute(
        "INSERT INTO trades(id, signal_id, collection_id, collection, model, backdrop, nft_id, entry, exit_ask, "
        "expected_net, fee, opened_ts, scheduled_exit_ts, status, mark, mark_ts, lam, prob_1h, prob_6h, prob_24h, prob_72h) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, None, "c", "Col", "M", "B", f"n{tid}", entry, exit_ask, 1.5, 0.02, opened_ts, opened_ts + 72 * 3600,
         "open", mark, opened_ts, 0.01, 0.1, 0.3, 0.5, 0.7),
    )
    engine._con.commit()


now = time.time()
eng = make_engine()
bot = FakeBot()
state = {"stuck_sent": set(), "dd_last_ts": 0.0}

# 1. fresh trade is not alerted
add_open(eng, 1, now - 3600)
assert risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=0, now=now) == 0
print("fresh position ok: no alert")

# 2. stuck trade (7h) -> one alert, no duplicates on the next scan
add_open(eng, 2, now - 7 * 3600)
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=0, now=now)
assert n == 1 and "Висят" in bot.sent[-1][1] and "#2" in bot.sent[-1][1], bot.sent[-1][1]
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=0, now=now + 5)
assert n == 0, "stuck alert must not repeat for the same trade"
print("stuck alert ok: sent once, no duplicate")
eng._con.close()

# 3. drawdown alert with cooldown
for p in (DB,):
    try:
        os.remove(p)
    except OSError:
        pass
eng = make_engine()
bot = FakeBot()
state = {"stuck_sent": set(), "dd_last_ts": 0.0}
eng._con.execute("INSERT INTO equity(ts, capital, cash, positions_value, equity, open_positions) VALUES(?,?,?,?,?,?)",
                 (now - 600, 50.0, 100.0, 0, 100.0, 0))
eng._con.execute("INSERT INTO equity(ts, capital, cash, positions_value, equity, open_positions) VALUES(?,?,?,?,?,?)",
                 (now, 50.0, 50.0, 0, 50.0, 0))
eng._con.commit()
# portfolio_state(50) = 50 (no trades) -> dd vs peak 100 = 50% >= 5% -> alert
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=5.0, now=now)
assert n == 1 and "Просадка" in bot.sent[-1][1] and "50.0%" in bot.sent[-1][1], bot.sent[-1][1]
# cooldown: same alert within 30 min is suppressed
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=5.0, now=now + 60)
assert n == 0, "drawdown alert must respect cooldown"
# after cooldown it fires again
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=5.0, now=now + 1801)
assert n == 1, "drawdown alert must fire again after cooldown"
# disabled threshold -> no drawdown alert
state["dd_last_ts"] = 0.0
n = risk_alerts_scan(bot, eng, {111}, state, stuck_hours=6.0, drawdown_pct=0, now=now + 4000)
assert n == 0
print("drawdown alert ok: fired, cooldown respected, fires again")
eng._con.close()

# 4. settings: defaults, save, load, persistence
d = settings.load(SET)
assert d["hot_min_profit"] == 2.0 and d["stuck_hours"] == 6.0 and d["risk_alerts"] is True, d
s = settings.save({"hot_min_profit": 2.5, "hot_cooldown": 60, "stuck_hours": 8, "drawdown_pct": 3, "risk_alerts": False}, SET)
assert s == {"hot_min_profit": 2.5, "hot_cooldown": 60.0, "stuck_hours": 8.0, "drawdown_pct": 3.0, "risk_alerts": False}, s
d = settings.load(SET)
assert d == s, d
settings.save({"bogus": 1, "hot_min_profit": "bad"}, SET)
assert settings.load(SET)["hot_min_profit"] == 2.5, "bad values must not corrupt settings"
print("settings ok:", d)

for p in (DB, SET):
    try:
        os.remove(p)
    except OSError:
        pass
print("RISK ALERTS TESTS OK")
