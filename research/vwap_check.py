import sqlite3
import time

from giftflip.portals import PortalsPublic

c = PortalsPublic()
con = sqlite3.connect(r"data/giftflip_bot.db")
con.row_factory = sqlite3.Row
cols = [dict(r) for r in con.execute("SELECT * FROM collections")]
print(f"{'collection':20} {'floor':>7} {'vwap24':>8} {'avg1h':>7}")
vw = {}
for col in cols:
    try:
        m = c.metrics(col["id"], group_by="hour")
        hist = m.get("history") or []
        vol = sum(float(x.get("total_volume") or 0) for x in hist)
        cnt = sum(float(x.get("total_volume") or 0) / float(x["avg_price"]) for x in hist if float(x.get("avg_price") or 0) > 0)
        vwap = vol / cnt if cnt > 0 else 0
        vw[col["id"]] = vwap
        print(f"{col['name'][:20]:20} {col['floor']:7.2f} {vwap:8.2f} {col['avg_sale_1h'] or 0:7.2f}")
    except Exception as exc:
        print(col["name"], "ERR", exc)

print("\ntrades exit_ask / vwap24:")
rows = [dict(r) for r in con.execute("SELECT t.*, c.name AS cname FROM trades t JOIN collections c ON t.collection_id=c.id")]
ratios = []
for r in rows:
    v = vw.get(r["collection_id"]) or 0
    ratio = r["exit_ask"] / v if v else 0
    ratios.append(ratio)
    print(f"  #{r['id']:2d} {r['collection'][:16]:16} entry {r['entry']:6.2f} exit {r['exit_ask']:6.2f} vwap {v:6.2f} ratio {ratio:5.2f}")
ratios.sort()
print("median ratio %.2f, p75 %.2f, p90 %.2f, max %.2f" % (
    ratios[len(ratios)//2], ratios[3*len(ratios)//4], ratios[int(len(ratios)*0.9)], ratios[-1]))
