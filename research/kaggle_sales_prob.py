import csv
import statistics
from collections import defaultdict
from datetime import datetime, timezone

LISTINGS = r"research/kaggle-ext/listings.csv"
SALES = r"research/kaggle-ext/confirmed_sales.csv"


def parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


listings = {}
with open(LISTINGS, encoding="utf-8") as fh:
    for r in csv.DictReader(fh):
        if r.get("marketplace") != "mrkt":
            continue
        lid = r["lot_id"]
        if lid not in listings:
            listings[lid] = r

sales = {}
with open(SALES, encoding="utf-8") as fh:
    for r in csv.DictReader(fh):
        sales[r["lot_id"]] = r

print("mrkt listings:", len(listings), "confirmed sales:", len(sales))
all_dts = []
for r in listings.values():
    t = parse_dt(r.get("listed_at")) or parse_dt(r.get("first_seen_at"))
    if t:
        all_dts.append(t)
for r in sales.values():
    t = parse_dt(r.get("sold_at"))
    if t:
        all_dts.append(t)
data_end = max(all_dts)
print("data end:", data_end)

# time from listed_at to sold_at for sold lots
durs = []
matched = 0
for lid, r in listings.items():
    s = sales.get(lid)
    if not s:
        continue
    matched += 1
    t0 = parse_dt(r.get("listed_at")) or parse_dt(r.get("first_seen_at"))
    t1 = parse_dt(s.get("sold_at"))
    if t0 and t1:
        durs.append(max(0.0, (t1 - t0).total_seconds() / 3600.0))
print("matched sold:", matched, "of", len(sales), "sales have listing row")
if durs:
    durs.sort()
    print("time to sale (h) among sold: median %.2f p25 %.2f p75 %.2f p90 %.2f" % (
        statistics.median(durs), durs[len(durs) // 4], durs[3 * len(durs) // 4], durs[int(len(durs) * 0.9)]))

# P(sell within t | listed), cohort: lots with listed_at + t <= data_end (so full window observed)
print("\nP(sold within t | listed), full-window cohorts:")
for hours in (1, 6, 24, 72):
    cohort = 0
    sold = 0
    for lid, r in listings.items():
        t0 = parse_dt(r.get("listed_at")) or parse_dt(r.get("first_seen_at"))
        if not t0:
            continue
        if (data_end - t0).total_seconds() < hours * 3600:
            continue
        cohort += 1
        if lid in sales:
            t1 = parse_dt(sales[lid].get("sold_at"))
            if t1 and (t1 - t0).total_seconds() <= hours * 3600:
                sold += 1
    print(f"  {hours:>2}h: {sold}/{cohort} = {sold/cohort:.2%}" if cohort else f"  {hours}h: no cohort")

# by price bucket (listed price)
print("\nby price bucket (P sold within 24h, full window):")
buckets = defaultdict(lambda: [0, 0])
for lid, r in listings.items():
    t0 = parse_dt(r.get("listed_at")) or parse_dt(r.get("first_seen_at"))
    if not t0 or (data_end - t0).total_seconds() < 24 * 3600:
        continue
    try:
        price = float(r.get("price_ton") or 0)
    except ValueError:
        continue
    if price <= 0:
        continue
    b = "0-15" if price < 15 else "15-30" if price < 30 else "30-100" if price < 100 else "100+"
    buckets[b][0] += 1
    if lid in sales:
        t1 = parse_dt(sales[lid].get("sold_at"))
        if t1 and (t1 - t0).total_seconds() <= 24 * 3600:
            buckets[b][1] += 1
for b in ("0-15", "15-30", "30-100", "100+"):
    n, s = buckets[b]
    print(f"  {b:>6}: n={n:5d} sold24h={s:4d} = {s/n:.2%}" if n else f"  {b}: n=0")

# overall share ever sold
ever = sum(1 for lid in listings if lid in sales)
print(f"\never sold: {ever}/{len(listings)} = {ever/len(listings):.2%}")
