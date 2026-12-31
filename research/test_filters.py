"""Regression test for the quality filter (min_profit = 1.0 GRAM).

Checks that on the final night DB the new threshold has positive expected value
under the realistic/fees stress scenarios and that the config defaults match.
"""
import statistics
from pathlib import Path

from giftflip.engine import Config
from giftflip.live import evaluate
from decimal import Decimal

import research.optimize_filters as opt

# 1. defaults
cfg = Config()
assert abs(cfg.min_profit - 1.0) < 1e-9, cfg.min_profit
assert abs(cfg.hazard_mult - 1.6) < 1e-9
print("defaults ok: min_profit=%.2f hazard_mult=%.2f" % (cfg.min_profit, cfg.hazard_mult))

# 2. live.evaluate uses the same threshold (default target = 1.0)
good = {"nft_id": "n1", "entry": Decimal("10.0"), "exit_ask": Decimal("12.5")}  # exp = 12.5*0.98-10 = 2.25
weak = {"nft_id": "n2", "entry": Decimal("10.0"), "exit_ask": Decimal("10.8")}  # exp = 0.584
assert evaluate(good, Decimal("1.0"), Decimal("1.5")) is not None
assert evaluate(weak, Decimal("1.0"), Decimal("1.5")) is None
print("live target ok: exp 2.25 passes, exp 0.58 filtered")

# 3. night DB: exp>=1.0 subset has positive EV in realistic and fees scenarios
db = "data/giftflip_bot_night.db"
if Path(db).exists():
    rows = opt.load(db)
    assert len(rows) >= 300, len(rows)
    sub = opt.apply_filter(rows, min_exp=1.0)
    assert 100 <= len(sub) <= 200, len(sub)
    r = opt.eval_subset(sub)
    assert r["real"] > 0.5, r
    assert r["fees"] > 0.3, r
    sim = opt.simulate_50(sub)
    assert sim["real"] > 0 and sim["fees"] > 0, sim
    print("night DB exp>=1.0: n=%d EV real %+.2f fees %+.2f | P50 real %+.2f fees %+.2f"
          % (len(sub), r["real"], r["fees"], sim["real"], sim["fees"]))
else:
    print("night DB not found, skipped stats part")

print("FILTER TESTS OK")
