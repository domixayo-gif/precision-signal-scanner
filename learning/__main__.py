"""python -m learning <command>   (run from the repository root)

  cycle    run one learning cycle          loop     run cycles forever, every --hours
  verify   check the ledger chain          history  print the version and baseline history
  restore  return to an earlier baseline   show     print the latest report
"""
import argparse
import json
import os
import sys
import time

from learning.engine import Config, run_cycle
from learning.ledger import Ledger
from learning.registry import Registry


def main(argv=None):
    ap = argparse.ArgumentParser(prog="learning")
    ap.add_argument("command", choices=["cycle", "loop", "verify", "history", "restore", "show"])
    ap.add_argument("--state-dir", default=os.getenv("LEARNING_STATE_DIR", "learning_state"))
    ap.add_argument("--history-dir", default=os.getenv("LEARNING_HISTORY_DIR", "history"))
    ap.add_argument("--journal", action="append", default=None, help="signal journal JSON path or glob (repeatable)")
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--max-experiments", type=int, default=5)
    ap.add_argument("--version", default="")
    ap.add_argument("--reason", default="manual restore")
    a = ap.parse_args(argv)
    cfg = Config(state_dir=a.state_dir, history_dir=a.history_dir, max_experiments=a.max_experiments,
                 journal_paths=a.journal or ["state/signal_journal.json", "state/journal/*.json"])
    ledger = Ledger(os.path.join(a.state_dir, "ledger.jsonl"))
    if a.command == "verify":
        ok, why = ledger.verify()
        print("ledger intact" if ok else f"LEDGER BROKEN: {why}")
        return 0 if ok else 2
    if a.command == "history":
        st = Registry(a.state_dir, ledger).state()
        print(json.dumps(st, indent=1))
        return 0
    if a.command == "restore":
        Registry(a.state_dir, ledger).restore(a.version, a.reason)
        print(f"baseline restored to {a.version}")
        return 0
    if a.command == "show":
        with open(os.path.join(a.state_dir, "reports", "latest.md"), encoding="utf-8") as handle:
            print(handle.read())
        return 0
    while True:
        try:
            out = run_cycle(cfg)
            print(out.get("aborted") or f"cycle done: baseline {out['baseline_id']}, {len(out['experiments'])} experiments, changes {out['changes']}")
        except Exception as exc:     # a failed cycle must never kill the loop or touch trading
            print(f"cycle failed: {exc!r}", file=sys.stderr)
            if a.command == "cycle":
                return 1
        if a.command == "cycle":
            return 0
        time.sleep(a.hours * 3600)


if __name__ == "__main__":
    sys.exit(main())
