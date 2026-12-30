import csv
import statistics
from collections import defaultdict

PATH = r"research/kaggle-ext/price_changes.csv"

total = 0
with_floor = 0
mkt_floor = defaultdict(int)
below = defaultdict(int)   # marketplace -> events new_price <= floor*0.95
below8 = defaultdict(int)
below10 = defaultdict(int)
drops = defaultdict(int)
discounts = defaultdict(list)
depths_below = defaultdict(list)

with open(PATH, encoding="utf-8", errors="ignore") as fh:
    reader = csv.DictReader(fh)
    for r in reader:
        total += 1
        try:
            new = float(r["new_price_ton"])
            old = float(r["old_price_ton"])
            floor = float(r["floor_at_change_ton"]) if r["floor_at_change_ton"] else 0.0
            depth = int(r["floor_depth"]) if r["floor_depth"] else 0
        except (ValueError, TypeError):
            continue
        if floor <= 0:
            continue
        with_floor += 1
        m = r["marketplace"]
        mkt_floor[m] += 1
        if new < old:
            drops[m] += 1
        if new <= floor * 0.95:
            below[m] += 1
            discounts[m].append(1 - new / floor)
            depths_below[m].append(depth)
        if new <= floor * 0.92:
            below8[m] += 1
        if new <= floor * 0.90:
            below10[m] += 1

print("total rows:", total, "with floor:", with_floor)
for m in sorted(set(list(drops) + list(below))):
    d = discounts[m]
    med_disc = (statistics.median(d) * 100) if d else 0
    med_depth = statistics.median(depths_below[m]) if d else 0
    print(f"{m:8} rows_with_floor={mkt_floor[m]:6d} drops={drops[m]:7d} below5%={below[m]:6d} "
          f"({below[m]/max(1,mkt_floor[m])*100:.2f}% of mkt) below8%={below8[m]:5d} below10%={below10[m]:5d} "
          f"med_disc={med_disc:.1f}% med_depth={med_depth}")
