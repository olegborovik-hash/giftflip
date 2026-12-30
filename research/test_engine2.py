import time

from giftflip.engine import Config, Engine

cfg = Config(collections=3, interval=5, min_sales_24h=50, min_turnover=0.05, capitals=(100.0,), pairs_pool=8)
e = Engine("data/test_bot2.db", cfg)
for i in range(3):
    t0 = time.time()
    e.poll_once()
    print(f"poll {i+1} took {time.time()-t0:.1f}s")
    print(e.report_text(full=False))
    time.sleep(5)
print(e.report_text(full=True)[:2500])
