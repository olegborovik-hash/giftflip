import csv
import statistics
from collections import Counter, defaultdict

path = r"research/kaggle-ext/confirmed_sales.csv"
rows = list(csv.DictReader(open(path, encoding="utf-8")))

with_floor = []
for r in rows:
    try:
        sold = float(r["sold_price_ton"])
        floor = float(r["floor_at_sale_ton"])
    except (ValueError, TypeError):
        continue
    if floor > 0:
        with_floor.append((sold, floor, r))

print("total sales:", len(rows), "with floor:", len(with_floor))

ratios = sorted((s / f) for s, f, _ in with_floor)
print("median sold/floor:", round(statistics.median(ratios), 4))
for q in (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95):
    print(f"  p{int(q*100)}: {ratios[min(len(ratios)-1, int(q*len(ratios)))]:.4f}")

for th in (0.0, 0.98, 0.95, 0.92, 0.90, 0.85, 0.80):
    below = sum(1 for x in ratios if x < th)
    print(f"share sold below {th:.2f}*floor: {below/len(ratios):.1%} ({below})")

print()
# below-floor discount distribution
disc = [1 - x for x in ratios if x < 1]
if disc:
    disc.sort()
    print("below-floor sales:", len(disc), "median discount:", f"{statistics.median(disc):.1%}", "p25:", f"{disc[int(len(disc)*.25)]:.1%}", "p75:", f"{disc[int(len(disc)*.75)]:.1%}")

# buckets by floor price
buckets = defaultdict(list)
for s, f, _ in with_floor:
    if f < 15:
        b = "<15"
    elif f < 30:
        b = "15-30"
    elif f < 100:
        b = "30-100"
    else:
        b = "100+"
    buckets[b].append(s / f)
for b, vals in sorted(buckets.items()):
    vals.sort()
    print(f"{b}: n={len(vals)}, median={statistics.median(vals):.3f}, below_floor={sum(1 for v in vals if v<1)/len(vals):.1%}, below_0.92={sum(1 for v in vals if v<0.92)/len(vals):.1%}")

# time listed -> sold
print()
print("time to sell (listed_at -> sold_at):")
durs = []
from datetime import datetime
for r in rows:
    try:
        a = datetime.fromisoformat(r["listed_at"])
        b = datetime.fromisoformat(r["sold_at"])
        durs.append((b - a).total_seconds() / 3600)
    except Exception:
        pass
durs.sort()
if durs:
    print("  n=", len(durs), "median h:", round(statistics.median(durs), 2), "p25:", round(durs[len(durs)//4], 2), "p75:", round(durs[3*len(durs)//4], 2))
