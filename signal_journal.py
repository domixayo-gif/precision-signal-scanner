"""Journal of every signal: market conditions, chosen expiry, outcome — plus shadow outcomes.

For each signal it also measures, with NO extra broker calls and NO orders, what the
outcome WOULD have been at every shadow expiry (1, 2, 3, 5, 6 minutes), using the real
broker expiry timestamp rule (order_expiry.calculate_raw_expiry) and the closed candle
at that timestamp. Prices are only ever read after they exist (no lookahead). This is the
evidence the adaptive expiry policy needs. Secrets are never stored.
"""
import json
import os
import threading
import time

from expiry_policy import SHADOW_EXPIRIES
from order_expiry import calculate_raw_expiry

UNKNOWN_AFTER_SECONDS = 180   # candle at the expiry still missing this long after it closed => unknown


def shadow_result(direction, entry_price, exit_price):
    if exit_price > entry_price:
        up = True
    elif exit_price < entry_price:
        up = False
    else:
        return "draw"
    return "win" if (up == (direction == "call")) else "loss"


class SignalJournal:
    def __init__(self, path, clock=time.time, max_rows=3000, expiries=SHADOW_EXPIRIES, max_per_hour=40):
        self.path, self.clock, self.max_rows, self.expiries = path, clock, max_rows, tuple(expiries)
        self.max_per_hour = max_per_hour   # per strategy; keeps fast-firing strategies (M) from flooding storage
        self._hourly = {}
        self._lock = threading.RLock()
        self.rows = []          # completed signals (all shadow outcomes known)
        self.pending = {}       # id -> row still waiting for shadow outcomes
        self.by_order = {}      # order_id -> row
        self.dirty = False
        self._seq = 0
        self._keys = {}         # (strategy, asset, candle_time) -> id, so a setup re-seen on later scans is one signal
        self._load()

    # ---------- persistence ----------
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            self.rows = list(data.get("rows", []))[-self.max_rows:]
            for row in self.rows:
                self._keys[(row.get("strategy"), row.get("asset"), row.get("candle_time"))] = row.get("id")
                oid = (row.get("trade") or {}).get("order_id")
                if oid:
                    self.by_order[str(oid)] = row
        except (OSError, ValueError, AttributeError):
            self.rows = []

    def merge_remote(self, remote):
        """Fold in rows saved by an earlier runner (same id = same signal; keep ours)."""
        with self._lock:
            have = {r.get("id") for r in self.rows}
            extra = [r for r in (remote or {}).get("rows", []) if r.get("id") not in have]
            if extra:
                self.rows = sorted(extra + self.rows, key=lambda r: r.get("ts", 0))[-self.max_rows:]
                self.dirty = True

    def snapshot(self, day=None):
        """Completed rows (optionally only those from one UTC day 'YYYY-MM-DD'), safe to serialise."""
        with self._lock:
            rows = self.rows[-self.max_rows:]
            if day:
                rows = [r for r in rows if time.strftime("%Y-%m-%d", time.gmtime(r.get("ts", 0))) == day]
            return {"schema": 1, "rows": list(rows)}

    def save(self):
        with self._lock:
            data = self.snapshot()
            self.dirty = False
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, separators=(",", ":"))
        os.replace(tmp, self.path)

    def tag(self, jid, **fields):
        """Attach extra facts (e.g. which learned filter blocked it) to a journalled signal."""
        with self._lock:
            row = self.pending.get(jid) or next((r for r in reversed(self.rows) if r.get("id") == jid), None)
            if row is not None and jid:
                row.update(fields)
                self.dirty = True

    # ---------- recording ----------
    def record_signal(self, signal, conditions, decision, confidence, entry_price, analysis_timeframe, now=None):
        """Register a signal found by the scanner. Returns the journal id."""
        now = float(now if now is not None else self.clock())
        entry_price = float(entry_price)
        with self._lock:
            key = (signal.get("strategy"), signal.get("asset"), signal.get("candle_time"))
            if key in self._keys:
                return self._keys[key]
            bucket = (signal.get("strategy"), int(now) // 3600)
            if self.max_per_hour and self._hourly.get(bucket, 0) >= self.max_per_hour:
                return None
            self._hourly = {k: v for k, v in self._hourly.items() if k[1] >= bucket[1] - 1}
            self._hourly[bucket] = self._hourly.get(bucket, 0) + 1
            self._seq += 1
            jid = f"{int(now)}-{self._seq}-{signal.get('strategy','?')}-{signal.get('asset','?')}"
            targets = {}
            for minutes in self.expiries:
                try:
                    targets[str(minutes)] = {"target_ts": calculate_raw_expiry(now, minutes), "result": None}
                except ValueError:
                    targets[str(minutes)] = {"target_ts": None, "result": "unknown"}
            row = {
                "id": jid, "ts": int(now), "strategy": signal.get("strategy"), "asset": signal.get("asset"),
                "direction": signal.get("direction"), "analysis_timeframe": analysis_timeframe,
                "candle_time": signal.get("candle_time"), "entry_price": entry_price,
                "conditions": conditions or {}, "regime": (conditions or {}).get("regime", ""),
                "confidence": confidence,
                "expiry_chosen": decision.expiry, "expiry_reason": decision.reason,
                "expiry_source": decision.source, "avoided": bool(decision.avoid),
                "shadow": targets, "trade": None,
            }
            self.pending[jid] = row
            self._keys[key] = jid
            if len(self._keys) > 5000:
                self._keys = dict(list(self._keys.items())[-2500:])
            return jid

    def mark_traded(self, jid, order_id, expiry_minutes, stake):
        with self._lock:
            row = self.pending.get(jid) or next((r for r in reversed(self.rows) if r.get("id") == jid), None)
            if row is None:
                return
            row["trade"] = {"order_id": str(order_id), "expiry": int(expiry_minutes),
                            "stake": float(stake), "outcome": None, "net": None}
            self.by_order[str(order_id)] = row
            self.dirty = True

    def record_trade_result(self, order_id, outcome, net_profit):
        with self._lock:
            row = self.by_order.get(str(order_id))
            if row and row.get("trade"):
                row["trade"]["outcome"] = outcome
                row["trade"]["net"] = None if net_profit is None else round(float(net_profit), 2)
                self.dirty = True

    def observe(self, asset, closed_candles, now=None):
        """Resolve shadow outcomes for `asset` from already-closed candles. Cheap; call on every scan."""
        now = float(now if now is not None else self.clock())
        with self._lock:
            mine = [r for r in self.pending.values() if r["asset"] == asset]
            if not mine:
                return 0
            closes = {int(c["from"]): float(c["close"]) for c in closed_candles}
            changed = 0
            for row in mine:
                for minutes, shadow in row["shadow"].items():
                    if shadow["result"] is not None:
                        continue
                    target = shadow["target_ts"]
                    exit_price = closes.get(int(target) - 60) if target else None
                    if exit_price is not None and target <= now + 1:
                        shadow["exit_price"] = exit_price
                        shadow["result"] = shadow_result(row["direction"], row["entry_price"], exit_price)
                        changed += 1
                    elif now > target + UNKNOWN_AFTER_SECONDS:
                        shadow["result"] = "unknown"
                        changed += 1
            self._complete_finished()
            return changed

    def expire_stale(self, now=None):
        """Close out signals whose asset is no longer being scanned (e.g. strategy switched)."""
        now = float(now if now is not None else self.clock())
        with self._lock:
            for row in self.pending.values():
                for shadow in row["shadow"].values():
                    if shadow["result"] is None and shadow["target_ts"] and now > shadow["target_ts"] + UNKNOWN_AFTER_SECONDS:
                        shadow["result"] = "unknown"
            self._complete_finished()

    def _complete_finished(self):
        for jid in [j for j, r in self.pending.items()
                    if all(s["result"] is not None for s in r["shadow"].values())]:
            row = self.pending.pop(jid)
            row["shadow"] = {m: sh["result"] for m, sh in row["shadow"].items()}   # compact once complete
            self.rows.append(row)
            self.dirty = True
        if len(self.rows) > self.max_rows:
            for old in self.rows[:-self.max_rows]:
                oid = (old.get("trade") or {}).get("order_id")
                if oid:
                    self.by_order.pop(str(oid), None)
            self.rows = self.rows[-self.max_rows:]

    # ---------- evidence feed ----------
    def observations(self):
        """Flatten completed rows into (signal, expiry) observations for build_evidence()."""
        out = []
        with self._lock:
            for row in self.rows:
                for minutes, result in row["shadow"].items():
                    if result in ("win", "loss", "draw"):
                        out.append({"strategy": row["strategy"], "ts": row["ts"], "asset": row["asset"],
                                    "regime": row.get("regime", ""), "expiry": int(minutes), "result": result})
        return out
