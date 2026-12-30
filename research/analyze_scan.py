import json
import statistics
import sys
from pathlib import Path

path = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted(Path("data").glob("scan-*.json"))[-1]
r = json.loads(path.read_text(encoding="utf-8"))
opps = r["opportunities"]
print("scan:", path.name, "pairs:", len(opps))

with2 = [o for o in opps if o["f2"] is not None]
print("with F2:", len(with2))

sane = [o for o in with2 if o["f2"] <= o["f1"] * 1.5]
print("with F2 <= 1.5*F1:", len(sane))
gaps = sorted((o["f2"] / o["f1"] - 1) * 100 for o in sane)
if gaps:
    print(f"  sane gap%: median={statistics.median(gaps):.2f} p75={gaps[int(len(gaps)*.75)]:.2f} "
          f"p90={gaps[int(len(gaps)*.9)]:.2f} max={gaps[-1]:.2f}")

direct_ok = [o for o in with2 if o["direct_profit"] >= 0.3]
direct_sane = [o for o in sane if o["direct_profit"] >= 0.3]
print(f"direct >= 0.3: all={len(direct_ok)} sane={len(direct_sane)}")
print("sane direct examples:")
for o in sorted(direct_sane, key=lambda x: -x["direct_profit"])[:12]:
    print(f"  {o['collection']:20} {o['model']:16} {o['backdrop']:14} F1={o['f1']:7.2f} F2={o['f2']:7.2f} "
          f"profit={o['direct_profit']:6.2f} depth={o['pair_depth']} turn={o['collection_turnover']:.2f}")

floor_like = [o for o in opps if o["f2"] is None or o["f2"] <= o["f1"] * 1.05]
discs = sorted(o["offer_discount_pct"] for o in floor_like)
print("floor-like pairs (no F2 or F2<=1.05*F1):", len(floor_like))
if discs:
    print(f"  needed discount%: median={statistics.median(discs):.2f} p25={discs[len(discs)//4]:.2f} "
          f"p75={discs[int(len(discs)*.75)]:.2f}")

print("\ncollection floor/turnover summary:")
for c in r["collections"]:
    print(f"  {c['name']:20} floor={c['floor_price']:6.2f} listed={c['listed_count']:6d} "
          f"sales24={c['sales_24h_count']:5d} turn={c['turnover']:.2f} zone={c['floor_zone_listings']:2d}")
