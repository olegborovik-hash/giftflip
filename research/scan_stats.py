import json
import statistics
from pathlib import Path

p = sorted(Path("data").glob("scan-*.json"))[-1]
r = json.loads(p.read_text(encoding="utf-8"))
opps = r["opportunities"]
print("scan:", p.name, "pairs:", len(opps))

# S1: direct flip candidates with sane gap
sane = [o for o in opps if o["f2"] is not None and o["f2"] <= o["f1"] * 1.5]
ok = [o for o in sane if o["direct_profit"] >= 0.3]
print(f"S1 pair-gap: sane pairs {len(sane)}, net>=0.3: {len(ok)} ({len(ok)/len(opps):.1%} of all sampled)")
if ok:
    nets = sorted(o["direct_profit"] for o in ok)
    print("  net: median %.2f mean %.2f min %.2f max %.2f" % (
        statistics.median(nets), statistics.mean(nets), nets[0], nets[-1]))
    print("  by collection:", {c: sum(1 for o in ok if o["collection"] == c) for c in sorted(set(o["collection"] for o in ok))})

# S2: offer needed on flat-floor pairs (no F2 or tiny gap)
flat = [o for o in opps if o["f2"] is None or o["f2"] <= o["f1"] * 1.05]
d = sorted(o["offer_discount_pct"] for o in flat)
print(f"S2 offers: flat pairs {len(flat)}; needed discount median {statistics.median(d):.2f}% p25 {d[len(d)//4]:.2f}% p75 {d[3*len(d)//4]:.2f}%")
print(f"  discount<=3%: {sum(1 for x in d if x<=3)}, <=5%: {sum(1 for x in d if x<=5)}, <=8%: {sum(1 for x in d if x<=8)}")

# all pairs: net>=0.3 by gap ratio
allok = [o for o in opps if o["f2"] is not None and o["direct_profit"] >= 0.3]
big = [o for o in allok if o["f2"] > o["f1"] * 1.5]
print(f"outlier gaps (F2>1.5*F1) with net>=0.3: {len(big)} (excluded from S1)")
for o in sorted(big, key=lambda x: -x["direct_profit"])[:5]:
    print("   ", o["collection"], o["model"], o["backdrop"], o["f1"], "->", o["f2"], "net", round(o["direct_profit"], 2))

# collection totals from scan
cols = r["collections"]
print("collections:", len(cols), "total sales24:", sum(c["sales_24h_count"] for c in cols),
      "total listed:", sum(c["listed_count"] for c in cols))
