"""Offline tests for giftflip.stress (no network).

Checks:
  * EV math of the base scenario and the new "fees" scenario (fee 3% + 0.6 GRAM withdrawal on stuck);
  * fees scenario is strictly worse than "real";
  * run_scenarios on a temp DB returns 5 scenarios in order, format_stress/UI show the new one;
  * simulate respects the cash constraint.
"""
import math
import os
import time

from giftflip import stress, ui
from giftflip.engine import Engine

t = {"entry": 10.0, "exit_ask": 12.0, "fee": 0.02, "lam": 0.1}
sc = {s["key"]: s for s in stress.SCENARIOS}

# 1. base scenario math
ev, hold, p = stress._trade_ev(t, sc["base"])
p_exp = 1 - math.exp(-0.1 * 72)
v_sold = 12.0 * 0.98 - 10.0
v_stuck = 12.0 * 0.9 * 0.98 - 10.0
ev_exp = p_exp * v_sold + (1 - p_exp) * v_stuck
assert abs(ev - ev_exp) < 1e-9, (ev, ev_exp)
assert abs(p - p_exp) < 1e-9 and abs(hold - min(72.0, 10.0)) < 1e-9
print("base ev ok: %.4f (p=%.3f, hold=%.1fh)" % (ev, p, hold))

# 2. fees scenario: seller fee 3% and -0.6 GRAM withdrawal on a stuck lot
ev_f, hold_f, p_f = stress._trade_ev(t, sc["fees"])
lam_f = 0.1 * 0.5
p_f_exp = 1 - math.exp(-lam_f * 24.0)
v_sold_f = 12.0 * 0.9 * 0.97 - 10.0 * 1.01
v_stuck_f = 12.0 * 0.75 * 0.97 - 10.0 * 1.01 - 0.6
ev_f_exp = p_f_exp * v_sold_f + (1 - p_f_exp) * v_stuck_f
assert abs(ev_f - ev_f_exp) < 1e-9, (ev_f, ev_f_exp)
ev_r = stress._trade_ev(t, sc["real"])[0]
assert ev_f < ev_r, (ev_f, ev_r)
print("fees ev ok: %.4f < real %.4f (p=%.3f, fee=%.2f, withdraw=%.1f)"
      % (ev_f, ev_r, p_f, sc["fees"]["fee"], sc["fees"]["withdraw_fee"]))

# 3. run_scenarios on a temp DB
db = "data/_stress_test.db"
try:
    os.remove(db)
except OSError:
    pass
e = Engine(db)
now = time.time()
rows = [
    ("c1", "TestCol", "M1", "B1", "n1", 10.0, 12.0, 1.76, 0.02, now - 7200, now - 3600, 0.1),
    ("c1", "TestCol", "M2", "B2", "n2", 9.0, 10.5, 1.29, 0.02, now - 3600, now - 600, 0.2),
]
for r in rows:
    e._con.execute(
        "INSERT INTO trades(collection_id, collection, model, backdrop, nft_id, entry, exit_ask, expected_net, "
        "fee, opened_ts, scheduled_exit_ts, status, lam) VALUES(?,?,?,?,?,?,?,?,?,?,?, 'open', ?)", r)
e._con.commit()

res = stress.run_scenarios(db, capitals=(50.0, 100.0))
assert res["trades"] == 2
keys = [s["key"] for s in res["scenarios"]]
assert keys == ["base", "real", "fees", "bad", "hell"], keys
by = {s["key"]: s for s in res["scenarios"]}
assert by["fees"]["fee"] == 0.03 and by["fees"]["withdraw_fee"] == 0.6
assert by["fees"]["avg_ev"] < by["real"]["avg_ev"], (by["fees"]["avg_ev"], by["real"]["avg_ev"])
assert by["base"]["avg_ev"] > 0 and by["hell"]["avg_ev"] < by["bad"]["avg_ev"]
assert all(len(s["by_capital"]) == 2 for s in res["scenarios"])
txt = stress.format_stress(res)
assert "Выше издержки" in txt and "0.6 GRAM" in txt and "fee3%+вывод" in txt
print("run_scenarios ok: 5 scenarios; avg_ev base %.2f real %.2f fees %.2f bad %.2f hell %.2f"
      % tuple(by[k]["avg_ev"] for k in ("base", "real", "fees", "bad", "hell")))

trades = stress._load_trades(db)
sim0 = stress.simulate(trades, sc["base"], 5.0)   # cash < entry -> nothing taken
assert sim0["taken"] == 0 and sim0["pnl"] == 0.0, sim0
sim100 = stress.simulate(trades, sc["base"], 100.0)
assert sim100["taken"] == 2 and sim100["pnl"] > 0, sim100
print("simulate ok: cap 5 -> taken 0; cap 100 -> taken 2, pnl %+.2f" % sim100["pnl"])

# 4. UI stress view renders the new scenario and stays within Telegram limits
text, kb = ui.render(e, "stress")
assert "Выше издержки" in text and "fee 3%" in text and "вывод −0.6" in text
assert 0 < len(text) <= 4096, len(text)
assert kb and "inline_keyboard" in kb
print("ui stress ok: len=%d" % len(text))

e._con.close()
os.remove(db)
print("STRESS TESTS OK")
