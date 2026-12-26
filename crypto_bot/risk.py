"""Risk limits for the paper bot. Defaults mirror the owner's standing rules: loss stop, profit stop, trade cap, no martingale."""
from __future__ import annotations

import time

START_CASH = 100.0           # simulated starting balance
NOTIONAL_PER_TRADE = 10.0   # fixed simulated size, never scaled up after a loss (no martingale)
DAILY_LOSS_LIMIT = 5.0      # stop opening trades for the day when equity is this far below the day's start
DAILY_PROFIT_STOP = 10.0
MAX_TRADES_PER_DAY = 10


def utc_day(now=None):
    return time.strftime("%Y-%m-%d", time.gmtime(now or time.time()))


def may_open(broker, equity, now=None):
    s = broker.s
    day = utc_day(now)
    if s["day"] != day:
        s.update(day=day, day_start_equity=equity, halted=False, trades_today=0)
    if s["halted"]:
        return False, "halted for the day"
    pnl = equity - s["day_start_equity"]
    if pnl <= -DAILY_LOSS_LIMIT:
        s["halted"] = True
        return False, "daily loss limit"
    if pnl >= DAILY_PROFIT_STOP:
        s["halted"] = True
        return False, "daily profit stop"
    if s.get("trades_today", 0) >= MAX_TRADES_PER_DAY:
        return False, "trade cap"
    return True, "ok"
