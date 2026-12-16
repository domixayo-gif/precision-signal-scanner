"""Strategy version registry. The hash-chained ledger is the single source of truth; files are immutable snapshots.

Statuses:  genesis_unvalidated -> (baseline)           the live E rule, measured but never validated
           candidate -> backtest_validated -> promoted  passed OOS gates, then passed the forward test
           candidate -> rejected                        failed a gate (kept forever, with its test results)
           promoted -> superseded / retired             replaced by a better validated version, or withdrawn
Only `promoted` versions (or the explicit genesis seed) can ever be the baseline, and a previous baseline can be restored
(restore appends a new ledger record, it never rewrites history).
"""
import hashlib
import json
import os

from learning.family import FAMILY, DEFAULT_PARAMS, full_params
from learning.ledger import canonical

TRANSITIONS = {
    "candidate": {"backtest_validated", "rejected"},
    "backtest_validated": {"promoted", "rejected"},
    "promoted": {"superseded", "retired"},
    "superseded": {"promoted"}, "rejected": set(), "retired": set(), "genesis_unvalidated": {"superseded"},
}


class RegistryError(Exception):
    pass


def version_id(params):
    return f"{FAMILY}-{hashlib.sha256(canonical(full_params(params)).encode()).hexdigest()[:10]}"


class Registry:
    def __init__(self, state_dir, ledger):
        self.dir = os.path.join(state_dir, "versions")
        self.state_dir, self.ledger = state_dir, ledger
        os.makedirs(self.dir, exist_ok=True)

    # ---------- derived state ----------
    def state(self):
        versions, baseline, history = {}, None, []
        for rec in self.ledger.records():
            p = rec["payload"]
            if rec["type"] == "version_created":
                versions[p["id"]] = {"id": p["id"], "status": p["status"], "parent": p.get("parent"), "created_ts": rec["ts"],
                                     "hypothesis": p.get("hypothesis"), "seq": rec["seq"]}
            elif rec["type"] == "version_status" and p["id"] in versions:
                versions[p["id"]]["status"] = p["status"]
                versions[p["id"]]["status_seq"] = rec["seq"]
            elif rec["type"] == "baseline_changed":
                baseline = p["id"]
                history.append({"id": p["id"], "ts": rec["ts"], "reason": p.get("reason", ""), "seq": rec["seq"], "restore": bool(p.get("restore"))})
        return {"versions": versions, "baseline": baseline, "baseline_history": history}

    def baseline_id(self):
        return self.state()["baseline"]

    def params(self, vid):
        path = os.path.join(self.dir, f"{vid}.json")
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)["params"]

    # ---------- mutations (each appends to the ledger) ----------
    def create(self, params, parent, hypothesis, status="candidate"):
        params = full_params(params)
        vid = version_id(params)
        snap = {"id": vid, "family": FAMILY, "params": params, "parent": parent, "hypothesis": hypothesis}
        path = os.path.join(self.dir, f"{vid}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                if json.load(handle)["params"] != params:
                    raise RegistryError("version file exists with different parameters (immutable)")
            return vid
        with open(path, "x", encoding="utf-8") as handle:       # 'x': never overwrite
            json.dump(snap, handle, indent=1, sort_keys=True)
        os.chmod(path, 0o444)
        self.ledger.append("version_created", {"id": vid, "params": params, "parent": parent, "hypothesis": hypothesis, "status": status})
        return vid

    def set_status(self, vid, status, evidence):
        st = self.state()["versions"].get(vid)
        if st is None:
            raise RegistryError(f"unknown version {vid}")
        if status not in TRANSITIONS.get(st["status"], set()):
            raise RegistryError(f"illegal transition {st['status']} -> {status}")
        return self.ledger.append("version_status", {"id": vid, "status": status, "evidence": evidence})

    def set_baseline(self, vid, reason, restore=False):
        st = self.state()
        v = st["versions"].get(vid)
        if v is None or v["status"] not in ("promoted", "genesis_unvalidated") and not (
                restore and any(h["id"] == vid for h in st["baseline_history"])):
            raise RegistryError("only a promoted (forward-validated) or genesis version can be baseline")
        old = st["baseline"]
        if old and old != vid and st["versions"][old]["status"] in ("promoted", "genesis_unvalidated"):
            self.set_status(old, "superseded", {"replaced_by": vid})
        if restore and v["status"] == "superseded" and any(
                r["payload"].get("id") == vid and r["payload"].get("status") == "promoted"
                for r in self.ledger.records("version_status")):
            self.set_status(vid, "promoted", {"restored": True})   # it earned 'promoted' earlier; genesis never did
        rec = self.ledger.append("baseline_changed", {"id": vid, "previous": old, "reason": reason, "restore": restore})
        self.write_cache()
        return rec

    def restore(self, vid, reason):
        """Return to a previously validated baseline. History is preserved: this appends, never rewrites."""
        return self.set_baseline(vid, f"RESTORE: {reason}", restore=True)

    def write_cache(self):
        """Convenience pointer for consumers. Verified against the ledger by deploy.py, never trusted on its own."""
        st = self.state()
        vid = st["baseline"]
        if not vid:
            return
        data = {"baseline": vid, "status": st["versions"][vid]["status"], "params": self.params(vid), "ledger_head": self.ledger.head()}
        tmp = os.path.join(self.state_dir, "baseline.json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
        os.replace(tmp, os.path.join(self.state_dir, "baseline.json"))
