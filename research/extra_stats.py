import sqlite3
import sys
import time
from collections import Counter

DB = sys.argv[1] if len(sys.argv) > 1 else r"data/giftflip_bot.db"
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
ts0 = c.execute("SELECT MIN(ts) m FROM signals").fetchone()[0]
rows = [dict(r) for r in c.execute("SELECT * FROM signals ORDER BY ts")]
bucket = Counter(int((r["ts"] - ts0) // 900) for r in rows)
print("signals per 15-min bucket:", [bucket[i] for i in range(max(bucket) + 1)])
print("distinct nft_ids:", c.execute("SELECT COUNT(DISTINCT nft_id) FROM signals").fetchone()[0],
      "signals:", len(rows))
print("distinct pairs:", c.execute("SELECT COUNT(*) FROM (SELECT DISTINCT collection, model, backdrop FROM signals)").fetchone()[0])
print("distinct collections:", c.execute("SELECT COUNT(DISTINCT collection) FROM signals").fetchone()[0])
print("trades distinct nft:", c.execute("SELECT COUNT(DISTINCT nft_id) FROM trades").fetchone()[0])
# open trade ages (minutes since opened) at final poll time
last = c.execute("SELECT MAX(ts) m FROM equity").fetchone()[0]
ages = [round((last - r[0]) / 60, 1) for r in c.execute("SELECT opened_ts FROM trades WHERE status='open' ORDER BY opened_ts")]
print("open trades:", len(ages), "age min (min/median/max):",
      round(min(ages), 1), round(sorted(ages)[len(ages)//2], 1), round(max(ages), 1))
# signals that were filled: age at setup, etc.
print("filled signal age before open (min):",
      [round((r[0] - r[1]) / 60, 2) for r in c.execute(
          "SELECT t.opened_ts, s.ts FROM trades t JOIN signals s ON t.signal_id=s.id LIMIT 10")])
# closed trades detail
print("\nclosed trades:")
for r in c.execute("SELECT id, collection, model, backdrop, entry, exit_ask, exit_price, pnl, opened_ts, exit_ts, lam FROM trades WHERE status='closed'"):
    print(f"  #{r['id']} {r['collection']} {r['model']}/{r['backdrop']}: entry {r['entry']:.2f} exit {r['exit_price']:.2f} "
          f"pnl {r['pnl']:+.2f} hold {(r['exit_ts']-r['opened_ts'])/3600:.2f}h lam {r['lam']:.3f}")
# missed signals detail
print("\nmissed:")
for r in c.execute("SELECT collection, model, backdrop, entry, exit_ask, expected_net, reason FROM signals WHERE status='missed'"):
    print(f"  {r['collection']} {r['model']}/{r['backdrop']} entry {r['entry']:.2f} ask {r['exit_ask']:.2f} "
          f"exp {r['expected_net']:+.2f} -> {r['reason']}")
# current marks: how many open trades have mark < exit_ask (floor dropped)?
marks = c.execute("SELECT COUNT(*), SUM(CASE WHEN mark < exit_ask - 0.005 THEN 1 ELSE 0 END) FROM trades WHERE status='open'").fetchone()
print(f"\nopen marks below target: {marks[1]} of {marks[0]}")
# equity curve end per capital
for cap in (100, 500, 1000, 5000):
    e = c.execute("SELECT equity FROM equity WHERE capital=? ORDER BY ts DESC LIMIT 1", (cap,)).fetchone()
    s = c.execute("SELECT equity FROM equity WHERE capital=? ORDER BY ts LIMIT 1", (cap,)).fetchone()
    print(f"capital {cap}: {s[0]:.2f} -> {e[0]:.2f} ({(e[0]/s[0]-1)*100:+.2f}%)")
