"""Append-only, hash-chained audit ledger: the immutable record of every strategy change and test result.

Each record stores the SHA-256 of the previous record, so editing, deleting or re-ordering any earlier line breaks
every later hash and verify() reports the first broken position. The chain is stored as plain JSON lines (diff-friendly
in git). A file on a disk can always be rewritten by someone who controls the disk; the chain makes that *detectable*,
and the head hash is printed in every report and committed with the state so a rewrite also shows in git history.
"""
import hashlib
import json
import os
import time

try:
    import fcntl
except ImportError:  # pragma: no cover  (non-POSIX)
    fcntl = None

GENESIS = "0" * 64


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def record_hash(seq, ts, kind, payload, prev):
    return hashlib.sha256(canonical({"seq": seq, "ts": ts, "type": kind, "payload": payload, "prev": prev}).encode()).hexdigest()


class Ledger:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def _read(self):
        rows = []
        try:
            with open(self.path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line:
                        rows.append(json.loads(line))
        except FileNotFoundError:
            pass
        return rows

    def records(self, kind=None):
        rows = self._read()
        return [r for r in rows if kind is None or r["type"] == kind]

    def head(self):
        rows = self._read()
        return rows[-1]["hash"] if rows else GENESIS

    def append(self, kind, payload):
        """Append one record (atomic under an exclusive file lock). Returns the stored record."""
        with open(self.path, "a+", encoding="utf-8") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            last = None
            for line in handle:
                if line.strip():
                    last = line
            prev_rec = json.loads(last) if last else None
            seq = (prev_rec["seq"] + 1) if prev_rec else 0
            prev = prev_rec["hash"] if prev_rec else GENESIS
            ts = round(float(self.clock()), 3)
            rec = {"seq": seq, "ts": ts, "type": kind, "payload": json.loads(canonical(payload)), "prev": prev}
            rec["hash"] = record_hash(seq, ts, kind, rec["payload"], prev)
            handle.seek(0, os.SEEK_END)
            handle.write(canonical(rec) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return rec

    def verify(self):
        """Return (ok, problem). Checks sequence numbers, back-links and every hash."""
        prev, expected = GENESIS, 0
        for rec in self._read():
            if rec.get("seq") != expected:
                return False, f"sequence gap or reorder at record {expected}"
            if rec.get("prev") != prev:
                return False, f"broken link at record {expected}"
            if record_hash(rec["seq"], rec["ts"], rec["type"], rec["payload"], rec["prev"]) != rec.get("hash"):
                return False, f"record {expected} was modified"
            prev, expected = rec["hash"], expected + 1
        return True, ""
