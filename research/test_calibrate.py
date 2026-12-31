"""Offline tests for research/calibrate_lambda.py and the hazard_mult calibration knob."""
import math
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from giftflip.engine import Config, Engine  # noqa: E402
import research.calibrate_lambda as cal  # noqa: E402

# 1. Config default
cfg = Config()
assert abs(cfg.hazard_mult - 1.6) < 1e-9, cfg.hazard_mult
assert abs(cfg.hazard_haircut - 0.5) < 1e-9
print("config defaults ok: hazard_haircut=%.2f hazard_mult=%.2f" % (cfg.hazard_haircut, cfg.hazard_mult))

# 2. _hazard scales with hazard_mult
db = "data/_calib_test.db"
try:
    os.remove(db)
except OSError:
    pass
now = time.time()
e1 = Engine(db, Config(hazard_mult=1.0))
e1._con.execute("INSERT INTO collections(id,name,floor,listed,sales_24h,day_volume,updated_ts) VALUES(?,?,?,?,?,?,?)",
                ("c1", "TestCol", 10.0, 1000, 500, 5000, now))
# 4 lots in the floor zone: 2 gone after 1h, 2 still active for 5h -> events=2 <3 -> fallback branch
# use 4 gone to trigger the observed-events branch
for i in range(5):
    e1._con.execute(
        "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,price,first_seen_ts,last_seen_ts,"
        "floor_at_first,gone_ts,last_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (f"n{i}", "c1", "TestCol", "M", "B", 10.0, now - 7200, now - 3600, 10.0, now - 3600, "unlisted"))
e1._con.commit()
h1 = e1._hazard("c1")          # hazard_mult=1.0: events/lot_hours * 0.5 = 5/5h * 0.5 = 0.5
e2 = Engine(db, Config(hazard_mult=1.6))
h2 = e2._hazard("c1")          # 0.5 * 1.6 = 0.8
assert abs(h1 - 0.5) < 1e-6, h1
assert abs(h2 - 0.8) < 1e-6, h2
print("hazard scaling ok: mult=1.0 -> %.3f, mult=1.6 -> %.3f" % (h1, h2))
e1._con.close()
e2._con.close()

# 3. calibrate() math on a temp trades/lots DB
os.remove(db)
e = Engine(db, Config())
t0 = now - 10 * 3600
rows = [
    # nft, opened_ts, gone_ts, status, lam
    ("a", t0, t0 + 0.5 * 3600, "unlisted", 0.2),        # gone within 1h, sale
    ("b", t0, t0 + 0.8 * 3600, "unlisted", 0.2),        # gone within 1h, sale
    ("c", t0, t0 + 0.9 * 3600, "withdrawn", 0.2),       # gone within 1h, not sale
    ("d", t0, t0 + 3 * 3600, "unlisted", 0.2),          # gone within 6h, sale
    ("e", t0, t0 + 2 * 3600, "giveaway_locked", 0.2),   # gone within 6h, not sale
    ("f", t0, None, None, 0.2),                          # still listed
]
for nid, opened, gone, st, lam in rows:
    e._con.execute(
        "INSERT INTO trades(signal_id,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,expected_net,"
        "fee,opened_ts,scheduled_exit_ts,status,mark,mark_ts,lam,prob_1h,prob_6h,prob_24h,prob_72h) "
        "VALUES(0,'c1','TestCol','M','B',?,10,12,1.7,0.02,?,?, 'open', 10, ?, ?, ?, ?, ?, ?)",
        (nid, opened, opened + 7200, now, lam, 1 - math.exp(-lam), 1 - math.exp(-lam * 6),
         1 - math.exp(-lam * 24), 1 - math.exp(-lam * 72)))
    e._con.execute(
        "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,price,first_seen_ts,last_seen_ts,"
        "floor_at_first,gone_ts,last_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (nid, "c1", "TestCol", "M", "B", 10.0, opened, now, 10.0, gone, st))
e._con.commit()
e._con.close()

c = cal.calibrate(db)
assert c["trades"] == 6 and c["gone_total"] == 5
assert c["gone_total"] == 5 and c["unlisted_share_of_gone"] == round(3 / 5, 4)
h1 = c["horizons"]["1h"]
assert h1["eligible"] == 6 and h1["gone"] == 3 and h1["unlisted"] == 2
assert abs(h1["share_gone"] - 0.5) < 1e-4 and abs(h1["share_unlisted"] - 2 / 6) < 1e-4
assert abs(h1["lambda_emp_unlisted"] - (-math.log(1 - 2 / 6))) < 1e-3
h6 = c["horizons"]["6h"]
assert h6["gone"] == 5 and h6["unlisted"] == 3
assert h6["ratio_unlisted_to_model"] is not None
txt = cal.format_calibration(c)
assert "КАЛИБРОВКА" in txt and "×" in txt
print("calibrate ok: 1h gone %.1f%% unlisted %.1f%%; suggestion x%s"
      % (h1["share_gone"] * 100, h1["share_unlisted"] * 100, c["suggested_lambda_multiplier"]))
os.remove(db)
print("CALIBRATE TESTS OK")
