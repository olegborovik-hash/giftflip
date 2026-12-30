"""Unit checks for runner.notify_new_trades (fake bot, copy of the night DB, no network)."""
import shutil

from giftflip.engine import Config, Engine
from giftflip.runner import notify_new_trades


class FakeBot:
    def __init__(self):
        self.sent = []

    def send(self, chat_id, text, reply_markup=None, parse_mode="HTML"):
        self.sent.append((chat_id, text))


shutil.copy("data/giftflip_bot_night.db", "data/_notify_test.db")
e = Engine("data/_notify_test.db", Config(collections=12))
bot = FakeBot()
state = {"last_trade_id": 0, "last_closed_ts": 0.0, "last_sent": 0.0, "interval": 600.0,
         "pending_trades": [], "pending_closed": []}

notify_new_trades(bot, e, {1}, state, 1000.0)
assert len(bot.sent) == 1, "expected first notification"
head = bot.sent[0][1].replace("\n", " | ")
print("first send:", len(bot.sent), "|", head[:160])
assert "Новые paper-сделки" in bot.sent[0][1]

# throttle: immediately again -> no new send
notify_new_trades(bot, e, {1}, state, 1001.0)
assert len(bot.sent) == 1, "throttle failed"
print("throttle ok")

# add one fake trade and reset throttle -> should notify again with 1 trade
e._con.execute(
    "INSERT INTO trades(signal_id,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,expected_net,"
    "fee,opened_ts,scheduled_exit_ts,status,mark,mark_ts,lam,prob_1h,prob_6h,prob_24h,prob_72h) "
    "SELECT signal_id,collection_id,collection,model,backdrop,nft_id,entry,exit_ask,expected_net,"
    "fee,opened_ts,scheduled_exit_ts,'open',mark,mark_ts,lam,prob_1h,prob_6h,prob_24h,prob_72h FROM trades LIMIT 1"
)
e._con.commit()
state["interval"] = 0.0
notify_new_trades(bot, e, {1}, state, 1002.0)
assert len(bot.sent) == 2 and "Входов: <b>1</b>" in bot.sent[1][1], bot.sent[-1][1][:200]
print("incremental ok:", bot.sent[1][1].replace("\n", " | ")[:160])
e._con.close()
print("NOTIFY TESTS OK")
