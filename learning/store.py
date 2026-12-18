"""Permanent structured record of signals and outcomes (SQLite, WAL) with a git-friendly JSONL mirror.

Facts are immutable: a signal id is inserted once (INSERT OR IGNORE) and its outcome per expiry is never overwritten.
A restart reopens the same file; on a fresh runner the store is rebuilt from the JSONL mirror (import_jsonl), so the
learning history is never lost when the scanner restarts.
"""
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals(
  id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy TEXT NOT NULL, version_id TEXT, asset TEXT NOT NULL,
  direction TEXT NOT NULL, ts INTEGER NOT NULL, day TEXT NOT NULL, hour INTEGER NOT NULL,
  regime TEXT, conditions TEXT);
CREATE TABLE IF NOT EXISTS outcomes(
  signal_id TEXT NOT NULL, expiry INTEGER NOT NULL, result TEXT NOT NULL CHECK(result IN ('win','loss','draw')),
  PRIMARY KEY(signal_id, expiry));
CREATE TABLE IF NOT EXISTS live_trades(
  signal_id TEXT PRIMARY KEY, order_id TEXT, expiry INTEGER, stake REAL, outcome TEXT, net REAL);
CREATE INDEX IF NOT EXISTS ix_sig_ts ON signals(ts);
CREATE INDEX IF NOT EXISTS ix_sig_strat ON signals(strategy, source);
"""


def _day(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class SignalStore:
    def __init__(self, path):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ---------- writing ----------
    def add_signal(self, sig, outcomes, source):
        """sig: id,strategy,asset,direction,ts,regime,conditions[,version_id]. outcomes: {expiry: 'win'|'loss'|'draw'}."""
        ts = int(sig["ts"])
        cur = self.db.execute(
            "INSERT OR IGNORE INTO signals(id,source,strategy,version_id,asset,direction,ts,day,hour,regime,conditions) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (sig["id"], source, sig["strategy"], sig.get("version_id"), sig["asset"], sig["direction"], ts,
             _day(ts), time.gmtime(ts).tm_hour, sig.get("regime", ""), json.dumps(sig.get("conditions") or {}, sort_keys=True)))
        for expiry, result in (outcomes or {}).items():
            if result in ("win", "loss", "draw"):
                self.db.execute("INSERT OR IGNORE INTO outcomes(signal_id,expiry,result) VALUES(?,?,?)",
                                (sig["id"], int(expiry), result))
        return cur.rowcount == 1

    def ingest_journal(self, snapshot, source="live_journal"):
        """Fold in a SignalJournal snapshot ({'rows': [...]}) written by the scanner. Returns the number of new signals."""
        added = 0
        payload = snapshot or {}
        indexed_rows = {}
        for row in list(payload.get("rows", [])) + list(payload.get("pending", [])):
            if row.get("id"):
                indexed_rows[str(row["id"])] = row
        for row in indexed_rows.values():
            if not row.get("id") or not row.get("direction"):
                continue
            sig = {"id": row["id"], "strategy": row.get("strategy") or "?", "asset": row.get("asset") or "?",
                   "direction": row["direction"], "ts": row.get("ts", 0), "regime": row.get("regime", ""),
                   "conditions": row.get("conditions") or {}}
            outcomes = {m: r for m, r in (row.get("shadow") or {}).items() if isinstance(r, str)}
            added += self.add_signal(sig, outcomes, source)
            trade = row.get("trade")
            if trade and trade.get("outcome"):
                self.db.execute("INSERT OR IGNORE INTO live_trades VALUES(?,?,?,?,?,?)",
                                (row["id"], trade.get("order_id"), trade.get("expiry"), trade.get("stake"),
                                 trade.get("outcome"), trade.get("net")))
        self.db.commit()
        return added

    def ingest_replay(self, signals, source):
        added = 0
        for s in signals:
            outcomes = {e: v["result"] for e, v in s["shadow"].items()}
            added += self.add_signal(s, outcomes, source)
        self.db.commit()
        return added

    # ---------- reading ----------
    def observations(self, strategy=None, source=None, since=None, until=None):
        q = ("SELECT s.id,s.strategy,s.version_id,s.asset,s.direction,s.ts,s.day,s.hour,s.regime,s.conditions,"
             "o.expiry,o.result FROM signals s JOIN outcomes o ON o.signal_id=s.id WHERE 1=1")
        args = []
        for col, val, op in (("s.strategy", strategy, "="), ("s.source", source, "="), ("s.ts", since, ">="), ("s.ts", until, "<")):
            if val is not None:
                q += f" AND {col}{op}?"
                args.append(val)
        q += " ORDER BY s.ts, s.id, o.expiry"
        out = []
        for r in self.db.execute(q, args):
            d = dict(r)
            d["conditions"] = json.loads(d["conditions"] or "{}")
            out.append(d)
        return out

    def broker_trades(self, strategy=None):
        """Return journal-linked, settled broker trades; distinct from shadow outcomes."""
        query = ("SELECT s.strategy,s.asset,s.direction,s.ts,s.day,l.signal_id,l.order_id,l.expiry,l.stake,l.outcome,l.net "
                 "FROM signals s JOIN live_trades l ON l.signal_id=s.id WHERE l.outcome IS NOT NULL")
        args = []
        if strategy is not None:
            query += " AND s.strategy=?"
            args.append(str(strategy).upper())
        query += " ORDER BY s.ts,l.order_id"
        return [dict(row) for row in self.db.execute(query, args)]

    def broker_summary(self, strategy=None):
        """Summarize settled broker results using recorded net P/L where available."""
        rows = self.broker_trades(strategy)
        def result(row):
            value = str(row.get("outcome") or "").strip().lower()
            return "win" if value in ("win", "won") else "loss" if value in ("loss", "lost") else "draw" if value in ("draw", "tie") else "unknown"
        wins = sum(result(r) == "win" for r in rows)
        losses = sum(result(r) == "loss" for r in rows)
        draws = sum(result(r) == "draw" for r in rows)
        nets = [float(r["net"]) for r in rows if r.get("net") is not None]
        gross_win = sum(x for x in nets if x > 0)
        gross_loss = -sum(x for x in nets if x < 0)
        decided = wins + losses
        return {"n": len(rows), "wins": wins, "losses": losses, "draws": draws,
                "unknown_outcomes": len(rows) - wins - losses - draws,
                "win_rate": wins / decided if decided else None,
                "net_known": len(nets), "net": round(sum(nets), 2) if nets else None,
                "expectancy": round(sum(nets) / len(nets), 4) if len(nets) == len(rows) and rows else None,
                "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (None if not gross_win else "infinite"),
                "order_ids": [r["order_id"] for r in rows]}

    def counts(self):
        row = self.db.execute("SELECT (SELECT COUNT(*) FROM signals) s, (SELECT COUNT(*) FROM outcomes) o, "
                              "(SELECT COUNT(*) FROM live_trades) t").fetchone()
        return {"signals": row["s"], "outcomes": row["o"], "live_trades": row["t"]}

    # ---------- mirror ----------
    def export_jsonl(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        n = 0
        with open(tmp, "w", encoding="utf-8") as handle:
            for r in self.db.execute("SELECT * FROM signals ORDER BY ts,id"):
                rec = dict(r)
                rec["conditions"] = json.loads(rec["conditions"] or "{}")
                rec["outcomes"] = {str(o["expiry"]): o["result"] for o in self.db.execute(
                    "SELECT expiry,result FROM outcomes WHERE signal_id=? ORDER BY expiry", (rec["id"],))}
                t = self.db.execute("SELECT order_id,expiry,stake,outcome,net FROM live_trades WHERE signal_id=?", (rec["id"],)).fetchone()
                rec["live_trade"] = dict(t) if t else None
                handle.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
                n += 1
        os.replace(tmp, path)
        return n

    def import_jsonl(self, path):
        added = 0
        try:
            handle = open(path, encoding="utf-8")
        except FileNotFoundError:
            return 0
        with handle:
            for line in handle:
                if not line.strip():
                    continue
                rec = json.loads(line)
                added += self.add_signal(rec, rec.get("outcomes"), rec.get("source", "import"))
                t = rec.get("live_trade")
                if t:
                    self.db.execute("INSERT OR IGNORE INTO live_trades VALUES(?,?,?,?,?,?)",
                                    (rec["id"], t["order_id"], t["expiry"], t["stake"], t["outcome"], t["net"]))
        self.db.commit()
        return added
