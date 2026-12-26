"""Paper broker for spot, long-only. Simulated cash only: there is no exchange order code anywhere in this package."""
from __future__ import annotations

import json
import os
import time

FEE = 0.001        # 0.1% per side, the standard Binance spot fee
SLIPPAGE = 0.0002  # 0.02% adverse fill per side
LIVE_TRADING = False  # hard-coded; nothing in this package reads it to place real orders


class PaperBroker:
    def __init__(self, path, start_cash=1000.0):
        self.path = path
        self.s = {"cash": start_cash, "start_cash": start_cash, "positions": {}, "trades": [], "halted": False,
                  "day": "", "day_start_equity": start_cash, "last_bar": {}}
        if os.path.exists(path):
            with open(path) as f:
                self.s.update(json.load(f))

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.s, f, indent=1)
        os.replace(tmp, self.path)

    def equity(self, prices):
        return self.s["cash"] + sum(p["qty"] * prices.get(sym, p["entry"]) for sym, p in self.s["positions"].items())

    def buy(self, sym, price, notional, now=None):
        notional = min(notional, self.s["cash"])
        if sym in self.s["positions"] or notional < 10:
            return None
        fill = price * (1 + SLIPPAGE)
        qty = notional * (1 - FEE) / fill
        self.s["cash"] -= notional
        self.s["positions"][sym] = {"qty": qty, "entry": fill, "cost": notional, "t": now or time.time()}
        return fill

    def sell(self, sym, price, now=None):
        p = self.s["positions"].pop(sym, None)
        if not p:
            return None
        fill = price * (1 - SLIPPAGE)
        proceeds = p["qty"] * fill * (1 - FEE)
        self.s["cash"] += proceeds
        t = {"sym": sym, "entry": p["entry"], "exit": fill, "pnl": proceeds - p["cost"],
             "ret_pct": (proceeds / p["cost"] - 1) * 100, "t_in": p["t"], "t_out": now or time.time()}
        self.s["trades"].append(t)
        return t
