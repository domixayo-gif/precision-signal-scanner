"""One paper-trading cycle. Run on a schedule: python -m crypto_bot.run --state state/paper.json"""
from __future__ import annotations

import argparse
import time

from . import broker as B, feed, risk, strategy

SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def cycle(br, get_candles, now=None):
    now = now or time.time()
    log, prices = [], {}
    for sym in SYMBOLS:
        closes, last_close_ms, price = get_candles(sym, int(now * 1000))
        prices[sym] = price
        if br.s["last_bar"].get(sym) == last_close_ms:
            continue  # this closed bar was already acted on
        br.s["last_bar"][sym] = last_close_ms
        act = strategy.signal(closes, sym in br.s["positions"])
        if act == "buy":
            ok, why = risk.may_open(br, br.equity(prices), now)
            if ok and br.buy(sym, price, risk.NOTIONAL_PER_TRADE, now):
                br.s["trades_today"] = br.s.get("trades_today", 0) + 1
                log.append(f"BUY {sym} @ {price:.2f}")
            else:
                log.append(f"skip BUY {sym}: {why}")
        elif act == "sell":
            t = br.sell(sym, price, now)
            log.append(f"SELL {sym} @ {price:.2f} pnl {t['pnl']:+.2f}")
    eq = br.equity(prices)
    br.s["last_run"] = now
    br.s["equity"] = eq
    return log, eq


def status_md(br):
    s, t = br.s, br.s["trades"]
    wins = sum(1 for x in t if x["pnl"] > 0)
    rows = "\n".join(f"| {x['sym']} | {x['entry']:.2f} | {x['exit']:.2f} | {x['ret_pct']:+.2f}% | {x['pnl']:+.2f} |" for x in t[-20:])
    return (f"# Crypto paper bot (simulated money only)\n\nUNPROVEN strategy: 4h EMA50/200 trend following, long-only spot.\n\n"
            f"- Equity: ${s.get('equity', s['cash']):.2f} (start ${s['start_cash']:.2f})\n- Cash: ${s['cash']:.2f}\n"
            f"- Open: {', '.join(s['positions']) or 'none'}\n- Closed trades: {len(t)} ({wins} wins)\n"
            f"- Last run (unix): {s.get('last_run', 0):.0f}\n\n| Coin | Entry | Exit | Return | PnL $ |\n|---|---|---|---|---|\n{rows}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state/paper.json")
    a = ap.parse_args()
    br = B.PaperBroker(a.state, risk.START_CASH)
    if br.s["start_cash"] != risk.START_CASH and not br.s["trades"] and not br.s["positions"]:
        br = B.PaperBroker(a.state + ".reset", risk.START_CASH)  # nothing traded yet: restart at the new balance
        br.path = a.state
    log, eq = cycle(br, feed.closed_candles)
    br.save()
    with open(a.state.rsplit("/", 1)[0] + "/STATUS.md" if "/" in a.state else "STATUS.md", "w") as f:
        f.write(status_md(br))
    print(f"equity {eq:.2f}", *log, sep="\n")


if __name__ == "__main__":
    main()
