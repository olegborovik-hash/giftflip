"""Offline tests for runner.hot_alerts_scan (instant push for high-value signals)."""
import os
import time

from giftflip.engine import Config, Engine
from giftflip.runner import hot_alerts_scan


class FakeBot:
    def __init__(self):
        self.sent = []

    def send(self, chat_id, text, reply_markup=None, parse_mode="HTML"):
        self.sent.append((chat_id, text, reply_markup))


db = "data/_hot_alerts_test.db"
try:
    os.remove(db)
except OSError:
    pass
e = Engine(db, Config(collections=1))
now = time.time()
cols = ("ts,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,expected_net,discount_pct,"
        "pair_depth,turnover,sales_24h,source,status")
sql = f"INSERT INTO signals({cols}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
e._con.execute(sql, (now, "c1", "TestCol", "M1", "B1", "n1", 10.0, 12.5, 2.25, 20.0, 2, 0.5, 500, "pair_gap", "filled"))
e._con.execute(
    "INSERT INTO lots(nft_id,collection_id,collection,model,backdrop,symbol,number,price,first_seen_ts,"
    "last_seen_ts,listed_at_ts,floor_at_first,last_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
    ("n1", "c1", "TestCol", "M1", "B1", "Sym", 123456, 10.0, now, now, now, 10.0, "listed"),
)
e._con.execute(sql, (now, "c1", "TestCol", "M2", "B2", "n2", 10.0, 11.0, 0.6, 9.0, 2, 0.5, 500, "pair_gap", "pending"))
e._con.commit()

bot = FakeBot()
st = {"last_signal_id": 0, "last_sent": 0.0}
n = hot_alerts_scan(bot, e, {111}, st, min_profit=2.0, cooldown=30.0, now=now)
assert n == 1 and len(bot.sent) == 1 and "Горячий сигнал" in bot.sent[0][1] and "TestCol" in bot.sent[0][1]
assert 'https://t.me/portals_market_bot/market?startapp=gift_n1' in bot.sent[0][1], bot.sent[0][1]
assert "TestCol #123456" in bot.sent[0][1], bot.sent[0][1]
assert "M2" not in bot.sent[0][1], "low-profit signal must not be included"
assert st["last_signal_id"] == 2, st
print("hot alert ok: 1 message for the 2.25 GRAM signal; low 0.6 GRAM skipped; last_id=2")

# new high-value signal during cooldown: no send, pointer NOT advanced (not swallowed)
e._con.execute(sql, (now, "c1", "TestCol", "M3", "B3", "n3", 10.0, 13.0, 2.74, 20.0, 2, 0.5, 500, "pair_gap", "pending"))
e._con.commit()
assert hot_alerts_scan(bot, e, {111}, st, min_profit=2.0, cooldown=30.0, now=now + 5.0) == 0
assert st["last_signal_id"] == 2, st
# after cooldown the pending high-value signal is sent
assert hot_alerts_scan(bot, e, {111}, st, min_profit=2.0, cooldown=30.0, now=now + 31.0) == 1
assert "M3" in bot.sent[-1][1] and st["last_signal_id"] == 3
print("cooldown ok: pending signal kept and sent after 31s")

# low-only batch: consumed without sending
e._con.execute(sql, (now, "c1", "TestCol", "M4", "B4", "n4", 10.0, 11.0, 0.4, 5.0, 2, 0.5, 500, "pair_gap", "missed"))
e._con.commit()
assert hot_alerts_scan(bot, e, {111}, st, min_profit=2.0, cooldown=30.0, now=now + 100.0) == 0
assert st["last_signal_id"] == 4 and len(bot.sent) == 2
print("low-only batch consumed ok")

# empty chats: nothing sent, pointer unchanged
assert hot_alerts_scan(bot, e, set(), st, min_profit=0.1, cooldown=0.0, now=now + 200.0) == 0
print("empty chats ok")

e._con.close()
os.remove(db)
print("HOT ALERTS TESTS OK")
