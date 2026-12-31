"""Persistent trading batches: the only trading limits for PRACTICE auto-trading.

One batch = a numbered run of trades that ends at the FIRST of:
  * loss limit    -$20.00 confirmed net (and a new $1 stake could not fit inside it)
  * profit target +$30.00 confirmed net
  * trade cap     100 accepted trades
Every number is a constant in this file. Nothing the learning system produces can change them
(learning.safety.verify_scanner_invariants checks this source; learning parameters are a signal-only whitelist).

Persistence (fail closed):
  * the batch number, counts, P/L and the trade list are written to a local file AND to the bot-state branch
    BEFORE an order is sent (a reservation) and after every result, so a restarted scanner resumes the SAME batch;
  * if the shared state cannot be read or saved, can_open() refuses: no state, no trading;
  * every writer carries an instance id; if another scanner instance has written newer state, this one is fenced
    and can never place an order again (no duplicate orders from two runners).
Pure Python: no broker, no network client. The store is injected (GitHubFileStore in the cloud).
"""
import json
import os
import tempfile
import threading
import time

BATCH_STAKE = 1.0
BATCH_LOSS_LIMIT = 20.0
BATCH_PROFIT_TARGET = 30.0
BATCH_MAX_TRADES = 100
PRACTICE_ONLY = True
SCHEMA = 1
HISTORY_KEEP = 60
STALE_GRACE_SECONDS = 180       # past expiry + this, a result nobody tracked is counted as an (unverified) loss

RECONCILE_WINDOW_SECONDS = 1800  # scanner opt-in: a confirmed order is looked up at the broker this long past expiry before it is written off

SETTLED = ("won", "lost", "draw", "unverified")
LIVE_STATES = ("reserved", "open")


class BatchError(Exception):
    pass


def _now_iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _blank_batch(number, ts):
    return {"batch": int(number), "status": "running", "stop_reason": "", "started_at": _now_iso(ts), "ended_at": "",
            "net": 0.0, "wins": 0, "losses": 0, "draws": 0, "unverified": 0, "trades": [],
            "report_sent": False, "archived": False, "learning": {"status": "not_started", "detail": ""}}


class BatchManager:
    def __init__(self, local_path, store=None, archive=None, instance_id="local", clock=time.time,
                 stake=BATCH_STAKE, loss_limit=BATCH_LOSS_LIMIT, profit_target=BATCH_PROFIT_TARGET,
                 max_trades=BATCH_MAX_TRADES, grace_seconds=STALE_GRACE_SECONDS, reconcile_window=0):
        self.path, self.store, self.archive, self.instance = local_path, store, archive, str(instance_id)
        self.clock, self.grace = clock, grace_seconds
        self.reconcile_window = float(reconcile_window)   # 0 = old behaviour: write off at expiry + grace
        self.reconciled = []                              # (order_id, net) settled from broker history, for the caller to propagate
        self.stake, self.loss_limit = float(stake), float(loss_limit)
        self.profit_target, self.max_trades = float(profit_target), int(max_trades)
        self.lock = threading.RLock()
        self.error = ""          # non-empty = fail closed
        self.loaded = False      # True once the saved state was really read (until then the state in memory is only a blank)
        self.fenced = False
        self.seq = self._known_seq = 0
        self.error_archive = ""
        self.state = {"schema": SCHEMA, "instance": self.instance, "seq": 0, "current": _blank_batch(1, self.clock()),
                      "history": []}
        self._load()

    # ------------------------------------------------------------------ persistence
    def _read_local(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) and "current" in data else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            self.error = "local batch state is unreadable"
            return None

    def _load(self):
        with self.lock:
            local = self._read_local()
            remote, remote_ok = None, True
            if self.store is not None:
                try:
                    remote = self.store.load()
                    if remote is not None and not (isinstance(remote, dict) and "current" in remote):
                        raise ValueError("remote batch state has an unexpected shape")
                except Exception as exc:
                    remote_ok = False
                    self.error = f"batch state could not be read from the shared store: {exc}"[:240]
            candidates = [d for d in (local, remote) if d]
            if candidates:
                best = max(candidates, key=lambda d: (int(d["current"].get("batch", 0)), int(d.get("seq", 0))))
                self.state = best
                self.seq = self._known_seq = int(best.get("seq", 0))
            if not remote_ok:
                return            # fail closed; do not write anything we cannot reconcile
            self.loaded = True
            self.state["instance"] = self.instance        # claim ownership; an older instance is now fenced
            self._expire_locked()
            self._save_locked()

    def recover(self):
        """Try again after a failed read or save. True only when the COMPLETE state is saved; until then can_open() refuses."""
        with self.lock:
            if self.fenced:
                return False                    # another instance is in charge: this one never trades again
            if self.error:
                self.error = ""
                self._save_locked() if self.loaded else self._load()      # either one sets self.error again if it still fails
            return not self.error

    def _save_locked(self):
        """Write local + shared state. Any failure sets self.error (trading stops)."""
        if not self.loaded:
            return False                        # never read = only a blank in memory: it must not overwrite the real record
        self.seq += 1
        self.state["seq"], self.state["instance"] = self.seq, self.instance
        if self.store is not None:
            try:
                remote = self.store.load()
                if (remote and remote.get("instance") not in (None, self.instance)
                        and int(remote.get("seq", 0)) > self._known_seq):
                    self.fenced = True
                    self.error = "another scanner instance owns the batch state; this one is fenced and will not trade"
                    self.seq -= 1
                    return False
                self.store.save(self.state)
                self._known_seq = self.seq
            except Exception as exc:
                self.error = f"batch state could not be saved to the shared store: {exc}"[:240]
                self.seq -= 1
                return False
        try:
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.state, handle, separators=(",", ":"))
            os.replace(tmp, self.path)
        except OSError as exc:
            if self.store is None:
                self.error = f"batch state could not be saved locally: {exc}"[:240]
                self.seq -= 1
                return False
            # the shared copy is the source of truth in the cloud; a local copy failure is only a warning
        return True

    # ------------------------------------------------------------------ views
    @property
    def current(self):
        return self.state["current"]

    def _trades(self, *states):
        return [t for t in self.current["trades"] if t["state"] in states]

    def accepted_count(self):
        """Trades that count against the cap: placed orders plus requests whose acceptance is still unknown."""
        return sum(1 for t in self.current["trades"] if t["state"] in ("reserved", "open") or t["state"] in SETTLED)

    def open_stake(self):
        return round(sum(t["stake"] for t in self._trades(*LIVE_STATES)), 2)

    def number(self):
        return self.current["batch"]

    def status(self):
        return self.current["status"]

    def summary(self):
        with self.lock:
            c = self.current
            return {"batch": c["batch"], "status": c["status"], "stop_reason": c["stop_reason"],
                    "accepted": self.accepted_count(), "wins": c["wins"], "losses": c["losses"], "draws": c["draws"],
                    "unverified": c["unverified"], "net": round(c["net"], 2), "open": len(self._trades(*LIVE_STATES)),
                    "limits": {"stake": self.stake, "loss": self.loss_limit, "profit": self.profit_target,
                               "max_trades": self.max_trades},
                    "learning": dict(c["learning"]), "started_at": c["started_at"], "ended_at": c["ended_at"],
                    "persistence_error": self.error, "fenced": self.fenced}

    # ------------------------------------------------------------------ gating
    def can_open(self, stake=None):
        """(allowed, reason). Considers every open/unknown stake as already lost."""
        with self.lock:
            stake = self.stake if stake is None else float(stake)
            if self.error:
                return False, f"batch state unavailable ({self.error})"
            if abs(stake - self.stake) > 1e-9:
                return False, f"stake must be the fixed {self.stake:.2f}"
            c = self.current
            if c["status"] != "running":
                return False, f"batch {c['batch']} is {c['status']}"
            if self.accepted_count() >= self.max_trades:
                return False, f"batch trade cap {self.max_trades} reached"
            if c["net"] >= self.profit_target:
                return False, "batch profit target reached"
            if round(c["net"] - self.open_stake() - stake, 2) < -self.loss_limit:
                return False, f"another {stake:.2f} stake could exceed the batch loss limit {self.loss_limit:.2f}"
            return True, ""

    # ------------------------------------------------------------------ trade lifecycle
    def reserve(self, key, meta, account_mode="PRACTICE", stake=None):
        """Persist a reservation BEFORE the order is sent. Returns (ok, reason)."""
        with self.lock:
            if PRACTICE_ONLY and str(account_mode).upper() != "PRACTICE":
                return False, "batch trading is PRACTICE-only"
            ok, why = self.can_open(stake)
            if not ok:
                return False, why
            if any(t["key"] == key for t in self.current["trades"]):
                return False, "duplicate reservation key"
            now = self.clock()
            expiry = int(meta.get("expiry", 1))
            trade = {"key": str(key), "order_id": "", "state": "reserved", "stake": self.stake, "profit": None,
                     "strategy": str(meta.get("strategy", "")).upper(), "asset": str(meta.get("asset", "")),
                     "direction": str(meta.get("direction", "")).lower(), "expiry": expiry,
                     "journal_id": meta.get("journal_id") or "", "regime": str(meta.get("regime", "")),
                     "hour": time.gmtime(now).tm_hour, "reserved_at": _now_iso(now),
                     "expires_ts": now + expiry * 60}
            self.current["trades"].append(trade)
            if not self._save_locked():
                self.current["trades"].pop()
                return False, self.error
            return True, ""

    def _find(self, key_or_order):
        for t in self.current["trades"]:
            if t["key"] == str(key_or_order) or (t["order_id"] and t["order_id"] == str(key_or_order)):
                return t
        return None

    def confirm(self, key, order_id):
        """The broker accepted the order (possibly late)."""
        with self.lock:
            t = self._find(key)
            if t is None or t["state"] != "reserved":
                return False
            t["state"], t["order_id"] = "open", str(order_id)
            t["expires_ts"] = self.clock() + t["expiry"] * 60
            return self._save_locked()

    def release(self, key, reason=""):
        """The order was provably never placed (rejected / cancelled before sending)."""
        with self.lock:
            t = self._find(key)
            if t is None or t["state"] != "reserved":
                return False
            t["state"], t["note"] = "not_placed", str(reason)[:120]
            return self._save_locked()

    def _settle(self, t, state, profit):
        c = self.current
        t["state"], t["profit"], t["settled_at"] = state, round(profit, 2), _now_iso(self.clock())
        c["net"] = round(c["net"] + profit, 2)
        if state == "won":
            c["wins"] += 1
        elif state == "lost":
            c["losses"] += 1
        elif state == "draw":
            c["draws"] += 1
        else:
            c["unverified"] += 1

    def record_result(self, order_id, net_profit):
        with self.lock:
            t = self._find(order_id)
            if t is None or t["state"] not in LIVE_STATES:
                return False
            value = round(float(net_profit), 2)
            self._settle(t, "won" if value > 0 else "lost" if value < 0 else "draw", value)
            return self._save_locked()

    def record_unverified(self, key_or_order):
        """Result/acceptance unknown: counted as a full loss of the stake (conservative)."""
        with self.lock:
            t = self._find(key_or_order)
            if t is None or t["state"] not in LIVE_STATES:
                return False
            self._settle(t, "unverified", -t["stake"])
            return self._save_locked()

    def _expire_locked(self, lookup=None):
        """Settle trades past expiry. A confirmed order (has an order id) is, when reconciliation is on, kept live
        until `lookup(order_id)` returns the broker's real net result; only after the reconcile window with no
        answer does it become an unverified loss. Trades the broker never accepted are written off at once."""
        changed = False
        now = self.clock()
        for t in self.current["trades"]:
            if t["state"] not in LIVE_STATES:
                continue
            due = float(t.get("expires_ts", 0)) + self.grace
            if now <= due:
                continue
            if self.reconcile_window > 0 and t.get("order_id"):
                net = None
                if lookup is not None:
                    try:
                        net = lookup(t["order_id"])
                    except Exception:
                        net = None
                if net is not None:
                    value = round(float(net), 2)
                    self._settle(t, "won" if value > 0 else "lost" if value < 0 else "draw", value)
                    self.reconciled.append((t["order_id"], value))
                    changed = True
                    continue
                if now <= due + self.reconcile_window:
                    continue          # keep it live (still counted as risk) and ask the broker again next pass
            self._settle(t, "unverified", -t["stake"])
            changed = True
        return changed

    def expire_stale(self, lookup=None, skip=()):
        """Orders nobody is tracking any more (e.g. before a restart) are settled from the broker's history when
        `lookup` can find them; otherwise they become unverified losses. `skip` = order ids a live thread is tracking."""
        with self.lock:
            skipped = {str(x) for x in skip}
            wrapped = None if lookup is None else (lambda oid: None if str(oid) in skipped else lookup(oid))
            if skipped and wrapped is None:
                wrapped = lambda oid: None
            if self._expire_locked(wrapped):
                return self._save_locked()
            return False

    def take_reconciled(self):
        with self.lock:
            out, self.reconciled = self.reconciled, []
            return out

    # ------------------------------------------------------------------ batch lifecycle
    def evaluate(self):
        """Return the stop reason the FIRST time a stop condition holds, else None."""
        with self.lock:
            c = self.current
            if c["status"] != "running":
                return None
            reason = ""
            if c["net"] >= self.profit_target:
                reason = "profit_target"
            elif c["net"] <= -self.loss_limit:
                reason = "loss_limit"
            elif self.accepted_count() >= self.max_trades:
                reason = "trade_cap"
            elif not self._trades(*LIVE_STATES) and round(c["net"] - self.stake, 2) < -self.loss_limit:
                reason = "loss_limit"       # no room left for one more fixed stake
            if not reason:
                return None
            c["status"], c["stop_reason"] = "closing", reason
            self._save_locked()
            return reason

    def ready_to_finalize(self):
        with self.lock:
            return self.current["status"] == "closing" and not self._trades(*LIVE_STATES)

    def finalize(self):
        """All trades settled: close the batch and archive its full record. Returns the closed batch or None."""
        with self.lock:
            c = self.current
            if not self.ready_to_finalize():
                return None
            c["status"], c["ended_at"] = "closed", _now_iso(self.clock())
            c["learning"] = {"status": "pending", "detail": f"waiting for the learning review ({c['stop_reason']})"}
            self._save_locked()
            return json.loads(json.dumps(c))

    def archive_closed(self):
        """Write the closed batch to its permanent record. True when saved (or nothing to save)."""
        with self.lock:
            c = self.current
            if c["status"] != "closed":
                return True
            if c["archived"]:
                return True
            record = json.loads(json.dumps(c))
            record["strategy"] = self.dominant_strategy()
            if self.archive is not None:
                try:
                    self.archive(c["batch"], record)
                except Exception as exc:
                    self.error_archive = str(exc)[:200]
                    return False
            c["archived"] = True
            return self._save_locked()

    def dominant_strategy(self):
        counts = {}
        for t in self.current["trades"]:
            if t["state"] in SETTLED or t["state"] == "open":
                counts[t["strategy"]] = counts.get(t["strategy"], 0) + 1
        return max(counts, key=counts.get) if counts else ""

    def mark_report_sent(self):
        with self.lock:
            if self.current["status"] != "closed":
                return False
            self.current["report_sent"] = True
            return self._save_locked()

    def set_learning(self, status, detail=""):
        with self.lock:
            self.current["learning"] = {"status": status, "detail": str(detail)[:200]}
            return self._save_locked()

    def set_learning_for(self, number, status, detail=""):
        """Update the learning status of the current or an earlier (history) batch."""
        with self.lock:
            if self.current["batch"] == number:
                self.current["learning"] = {"status": status, "detail": str(detail)[:200]}
                return self._save_locked()
            for entry in self.state["history"]:
                if entry["batch"] == number:
                    entry["learning"] = {"status": status, "detail": str(detail)[:200]}
                    return self._save_locked()
            return False

    def learning_status_of(self, number):
        with self.lock:
            if self.current["batch"] == number:
                return self.current["learning"]["status"]
            for entry in self.state["history"]:
                if entry["batch"] == number:
                    return entry["learning"]["status"]
            return None

    def awaiting_learning(self):
        """Batch numbers whose loss review has been requested but not yet seen."""
        with self.lock:
            out = [e["batch"] for e in self.state["history"] if e["learning"]["status"] in ("pending", "dispatched")]
            if (self.current["status"] == "closed" and self.current["archived"]
                    and self.current["learning"]["status"] in ("pending", "dispatched")):
                out.append(self.current["batch"])
            return out

    def can_begin_next(self, without_review=False):
        with self.lock:
            c = self.current
            return (not self.error and c["status"] == "closed" and c["report_sent"] and c["archived"]
                    and (without_review or c.get("learning", {}).get("status") == "reviewed"))

    def begin_next(self, without_review=False):
        """Start the next numbered batch (fresh counters, history kept). Returns its number or 0.
        without_review: the learning report is late. It is only a report, so it may not keep the bot idle; it stays on the to-do list."""
        with self.lock:
            if not self.can_begin_next(without_review):
                return 0
            c = self.current
            hist = self.state["history"]
            hist.append({"batch": c["batch"], "accepted": self.accepted_count(), "wins": c["wins"], "losses": c["losses"],
                         "draws": c["draws"], "unverified": c["unverified"], "net": round(c["net"], 2),
                         "stop_reason": c["stop_reason"], "started_at": c["started_at"], "ended_at": c["ended_at"],
                         "learning": dict(c["learning"])})
            self.state["history"] = hist[-HISTORY_KEEP:]
            self.state["current"] = _blank_batch(c["batch"] + 1, self.clock())
            if not self._save_locked():
                self.state["current"] = c
                return 0
            return self.state["current"]["batch"]

    # ------------------------------------------------------------------ reporting
    def build_report(self):
        with self.lock:
            s = self.summary()
            reasons = {"loss_limit": f"loss limit -${self.loss_limit:.0f} reached",
                       "profit_target": f"profit target +${self.profit_target:.0f} reached",
                       "trade_cap": f"{self.max_trades} accepted trades reached"}
            net = s["net"]
            lines = [f"📦 BATCH {s['batch']} COMPLETE",
                     f"Stop reason: {reasons.get(s['stop_reason'], s['stop_reason'] or 'n/a')}",
                     f"Accepted trades: {s['accepted']}/{self.max_trades}",
                     f"Wins: {s['wins']} | Losses: {s['losses']} | Draws: {s['draws']} | Unverified (counted as losses): {s['unverified']}",
                     f"BATCH P/L: {'+' if net >= 0 else '-'}${abs(net):.2f} (fixed ${self.stake:.2f} stake, no martingale)",
                     f"Learning analysis: {s['learning']['status']}" + (f" — {s['learning']['detail']}" if s["learning"]["detail"] else "")]
            return "\n".join(lines)
