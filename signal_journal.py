"""Journal of every signal: market conditions, chosen expiry, outcome — plus shadow outcomes.

Completed and pending rows are both persisted locally and in daily bot-state shards. This
allows a restart to restore signal-to-order mappings and prevents an accepted trade from
becoming untraceable merely because its shadow candles had not all closed yet.
"""
import hashlib
import json
import os
import threading
import time

from expiry_policy import SHADOW_EXPIRIES
from order_expiry import calculate_raw_expiry

UNKNOWN_AFTER_SECONDS = 180
MAX_DECISION_ROWS = 5000
MAX_DECISIONS_PER_DAY = 2000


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
        self.max_per_hour = max_per_hour
        self._hourly = {}
        self._lock = threading.RLock()
        self.rows = []
        self.pending = {}
        self.decisions = []
        self._decision_ids = set()
        self.by_order = {}
        self.dirty = False
        self._revision = 0
        self._seq = 0
        self._keys = {}
        self._load()

    def _mark_dirty(self):
        self.dirty = True
        self._revision += 1

    def _trim_decisions(self):
        by_day = {}
        for item in sorted(self.decisions, key=lambda d: int(d.get("ts") or 0)):
            day = time.strftime("%Y-%m-%d", time.gmtime(int(item.get("ts") or 0)))
            by_day.setdefault(day, []).append(item)
        kept = []
        for day_rows in by_day.values():
            kept.extend(day_rows[-MAX_DECISIONS_PER_DAY:])
        self.decisions = sorted(kept, key=lambda d: int(d.get("ts") or 0))[-MAX_DECISION_ROWS:]
        self._decision_ids = {str(d.get("id")) for d in self.decisions if d.get("id")}

    def _index_row(self, row, pending=False):
        jid = str(row.get("id") or "")
        if not jid:
            return
        self._keys[(row.get("strategy"), row.get("asset"), row.get("candle_time"))] = jid
        try:
            self._seq = max(self._seq, int(jid.split("-", 2)[1]))
        except (IndexError, TypeError, ValueError):
            pass
        ts = int(row.get("ts") or 0)
        if ts:
            bucket = (row.get("strategy"), ts // 3600)
            self._hourly[bucket] = self._hourly.get(bucket, 0) + 1
        oid = ((row.get("trade") or {}).get("order_id"))
        if oid:
            self.by_order[str(oid)] = row
        if pending:
            self.pending[jid] = row

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            self.rows = list(data.get("rows", []))[-self.max_rows:]
            self.decisions = list(data.get("decisions", []))
            self._trim_decisions()
            for row in self.rows:
                self._index_row(row)
            for row in list(data.get("pending", []))[-self.max_rows:]:
                jid = str(row.get("id") or "")
                if jid and jid not in self._keys.values():
                    self._index_row(row, pending=True)
        except (OSError, ValueError, AttributeError):
            self.rows, self.pending, self.decisions = [], {}, []
            self._decision_ids = set()
            self.by_order, self._keys, self._hourly = {}, {}, {}

    @staticmethod
    def _merge_row(existing, incoming):
        """Merge later persisted fields without replacing known broker results with blanks."""
        for key, value in incoming.items():
            if key == "shadow" and isinstance(value, dict):
                shadow = existing.setdefault("shadow", {})
                for expiry, result in value.items():
                    current = shadow.get(expiry)
                    if current is None or isinstance(current, dict) and current.get("result") is None:
                        shadow[expiry] = result
            elif key == "trade" and isinstance(value, dict):
                current = dict(existing.get("trade") or {})
                for trade_key, trade_value in value.items():
                    if current.get(trade_key) in (None, "", {}) and trade_value not in (None, "", {}):
                        current[trade_key] = trade_value
                if current:
                    existing["trade"] = current
            elif existing.get(key) in (None, "", {}) and value not in (None, "", {}):
                existing[key] = value
        return existing

    def merge_remote(self, remote):
        """Merge completed and pending rows from a bot-state shard, restoring order mappings."""
        with self._lock:
            incoming_rows = list((remote or {}).get("rows", [])) + list((remote or {}).get("pending", []))
            indexed = {str(r.get("id")): r for r in self.rows}
            indexed.update({str(k): v for k, v in self.pending.items()})
            changed = False
            for incoming in incoming_rows:
                jid = str(incoming.get("id") or "")
                if not jid:
                    continue
                if jid in indexed:
                    merged = self._merge_row(indexed[jid], incoming)
                    changed = True
                else:
                    merged = dict(incoming)
                    indexed[jid] = merged
                    changed = True
                if (merged.get("trade") or {}).get("order_id"):
                    self.by_order[str(merged["trade"]["order_id"])] = merged
            decision_changed = False
            for decision in list((remote or {}).get("decisions", [])):
                did = str(decision.get("id") or "")
                if did and did not in self._decision_ids:
                    self.decisions.append(dict(decision))
                    self._decision_ids.add(did)
                    decision_changed = True
            if decision_changed:
                before = len(self.decisions)
                self._trim_decisions()
                decision_changed = decision_changed or len(self.decisions) != before
            if changed:
                completed, pending = [], {}
                self._hourly = {}
                self._keys = {}
                self.by_order = {}
                for jid, row in indexed.items():
                    self._keys[(row.get("strategy"), row.get("asset"), row.get("candle_time"))] = jid
                    try:
                        self._seq = max(self._seq, int(jid.split("-", 2)[1]))
                    except (IndexError, TypeError, ValueError):
                        pass
                    ts = int(row.get("ts") or 0)
                    if ts:
                        bucket = (row.get("strategy"), ts // 3600)
                        self._hourly[bucket] = self._hourly.get(bucket, 0) + 1
                    oid = (row.get("trade") or {}).get("order_id")
                    if oid:
                        self.by_order[str(oid)] = row
                    shadows = row.get("shadow") or {}
                    is_complete = bool(shadows) and all(
                        (v in ("win", "loss", "draw", "unknown")) or
                        (isinstance(v, dict) and v.get("result") in ("win", "loss", "draw", "unknown"))
                        for v in shadows.values()
                    )
                    if is_complete:
                        row["shadow"] = {k: (v.get("result") if isinstance(v, dict) else v) for k, v in shadows.items()}
                        completed.append(row)
                    else:
                        pending[jid] = row
                self.rows = sorted(completed, key=lambda x: x.get("ts", 0))[-self.max_rows:]
                self.pending = pending
                # Rebuild indexes from retained rows only; evicted rows must not point to missing IDs.
                self._keys = {}
                self.by_order = {}
                for row in self.rows + list(self.pending.values()):
                    jid = str(row.get("id") or "")
                    if not jid:
                        continue
                    self._keys[(row.get("strategy"), row.get("asset"), row.get("candle_time"))] = jid
                    oid = (row.get("trade") or {}).get("order_id")
                    if oid:
                        self.by_order[str(oid)] = row
                self._mark_dirty()
            elif decision_changed:
                self._mark_dirty()

    def snapshot(self, day=None):
        """Return completed and pending rows, optionally filtered by their UTC signal day."""
        with self._lock:
            completed = list(self.rows)
            pending = list(self.pending.values())
            if day:
                def on_day(row):
                    return time.strftime("%Y-%m-%d", time.gmtime(row.get("ts", 0))) == day
                completed = [r for r in completed if on_day(r)]
                pending = [r for r in pending if on_day(r)]
            decisions = list(self.decisions)
            if day:
                decisions = [d for d in decisions if time.strftime("%Y-%m-%d", time.gmtime(d.get("ts", 0))) == day]
            return json.loads(json.dumps({"schema": 3, "rows": completed, "pending": pending, "decisions": decisions}))

    def save(self):
        with self._lock:
            data = json.loads(json.dumps(self.snapshot()))
            revision = self._revision
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, separators=(",", ":"))
        os.replace(tmp, self.path)
        with self._lock:
            if self._revision == revision:
                self.dirty = False

    def record_decision(self, decision):
        """Persist a bounded, deduplicated per-asset scan acceptance/rejection event."""
        item = dict(decision or {})
        item["ts"] = int(item.get("ts") or self.clock())
        identity = {k: item.get(k) for k in ("ts", "strategy", "asset", "status", "reason", "direction", "candle_time", "regime", "expiry_minutes")}
        did = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        item["id"] = did
        with self._lock:
            if did in self._decision_ids:
                return False
            self.decisions.append(item)
            self._decision_ids.add(did)
            if len(self.decisions) > MAX_DECISION_ROWS or len(self.decisions) > MAX_DECISIONS_PER_DAY:
                self._trim_decisions()
            self._mark_dirty()
            return True

    def record_signal(self, signal, conditions, decision, confidence, entry_price, analysis_timeframe, now=None, force=False):
        """Register a signal immediately, before any order can depend on it."""
        now = float(now if now is not None else self.clock())
        entry_price = float(entry_price)
        with self._lock:
            key = (signal.get("strategy"), signal.get("asset"), signal.get("candle_time"))
            if key in self._keys:
                return self._keys[key]
            bucket = (signal.get("strategy"), int(now) // 3600)
            if self.max_per_hour and self._hourly.get(bucket, 0) >= self.max_per_hour and not force:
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
                "confidence": confidence, "expiry_chosen": decision.expiry,
                "expiry_reason": decision.reason, "expiry_source": decision.source,
                "avoided": bool(decision.avoid), "shadow": targets, "trade": None,
            }
            self.pending[jid] = row
            self._keys[key] = jid
            self._mark_dirty()
            return jid

    def get_row(self, jid):
        with self._lock:
            return self.pending.get(str(jid)) or next((r for r in reversed(self.rows) if r.get("id") == str(jid)), None)

    def mark_traded(self, jid, order_id, expiry_minutes, stake):
        with self._lock:
            row = self.pending.get(jid) or next((r for r in reversed(self.rows) if r.get("id") == jid), None)
            if row is None:
                return
            row["trade"] = {"order_id": str(order_id), "expiry": int(expiry_minutes),
                            "stake": float(stake), "outcome": None, "net": None}
            self.by_order[str(order_id)] = row
            self._mark_dirty()

    def record_trade_result(self, order_id, outcome, net_profit):
        with self._lock:
            row = self.by_order.get(str(order_id))
            if row and row.get("trade"):
                row["trade"]["outcome"] = outcome
                row["trade"]["net"] = None if net_profit is None else round(float(net_profit), 2)
                self._mark_dirty()

    def observe(self, asset, closed_candles, now=None):
        """Resolve shadow outcomes for an asset from already-closed candles."""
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
            if changed:
                self._mark_dirty()
            self._complete_finished()
            return changed

    def expire_stale(self, now=None):
        """Close out signals whose asset is no longer being scanned."""
        now = float(now if now is not None else self.clock())
        with self._lock:
            changed = 0
            for row in self.pending.values():
                for shadow in row["shadow"].values():
                    if shadow["result"] is None and shadow["target_ts"] and now > shadow["target_ts"] + UNKNOWN_AFTER_SECONDS:
                        shadow["result"] = "unknown"
                        changed += 1
            if changed:
                self._mark_dirty()
            self._complete_finished()
            return changed

    def _complete_finished(self):
        finished = [j for j, r in self.pending.items()
                    if all(s["result"] is not None for s in r["shadow"].values())]
        for jid in finished:
            row = self.pending.pop(jid)
            row["shadow"] = {m: sh["result"] for m, sh in row["shadow"].items()}
            self.rows.append(row)
        if finished:
            self._mark_dirty()
        if len(self.rows) > self.max_rows:
            evicted = self.rows[:-self.max_rows]
            for old in evicted:
                oid = (old.get("trade") or {}).get("order_id")
                if oid:
                    self.by_order.pop(str(oid), None)
                key = (old.get("strategy"), old.get("asset"), old.get("candle_time"))
                self._keys.pop(key, None)
            self.rows = self.rows[-self.max_rows:]

    def observations(self):
        """Flatten completed rows into signal/expiry observations for build_evidence()."""
        out = []
        with self._lock:
            for row in self.rows:
                for minutes, result in row["shadow"].items():
                    if result in ("win", "loss", "draw"):
                        out.append({"strategy": row["strategy"], "ts": row["ts"], "asset": row["asset"],
                                    "regime": row.get("regime", ""), "expiry": int(minutes), "result": result})
        return out
