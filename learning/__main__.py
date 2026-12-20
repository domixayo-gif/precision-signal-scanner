"""python -m learning <command>   (run from the repository root)

  cycle    run one learning cycle          loop     run cycles forever, every --hours
  verify   check the ledger chain          history  print the version and baseline history
  restore  return to an earlier baseline   show     print the latest report
  review-batches  review closed loss-limit batches of the strategy that actually traded, forward-test candidates
  overlay-retire  remove a promoted learned filter (the strategy returns to its original rules)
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
    ap.add_argument("command", choices=["cycle", "loop", "verify", "history", "restore", "show", "review-batches", "overlay-retire"])
    ap.add_argument("--state-dir", default=os.getenv("LEARNING_STATE_DIR", "learning_state"))
    ap.add_argument("--history-dir", default=os.getenv("LEARNING_HISTORY_DIR", "history"))
    ap.add_argument("--journal", action="append", default=None, help="signal journal JSON path or glob (repeatable)")
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--max-experiments", type=int, default=5)
    ap.add_argument("--batches-dir", default=os.getenv("BATCHES_DIR", "batches"))
    ap.add_argument("--active-strategy-file", default="", help="read-only active_strategy.json from bot-state")
    ap.add_argument("--status-file", default="", help="read-only status.json from bot-state; report freshness explicitly")
    ap.add_argument("--repo-dir", default=".")
    ap.add_argument("--strategy", default="")
    ap.add_argument("--version", default="")
    ap.add_argument("--reason", default="manual restore")
    a = ap.parse_args(argv)
    cfg = Config(state_dir=a.state_dir, history_dir=a.history_dir, max_experiments=a.max_experiments,
                 journal_paths=a.journal or ["state/signal_journal.json", "state/journal/*.json"])
    ledger = Ledger(os.path.join(a.state_dir, "ledger.jsonl"))
    if a.command == "review-batches":
        from learning import strategy_review
        out = strategy_review.review_pending_batches(a.state_dir, a.batches_dir, a.journal or ["state/journal/*.json"], repo_dir=a.repo_dir, active_strategy_file=a.active_strategy_file, status_file=a.status_file)
        print(json.dumps(out, indent=1, default=str))
        return 2 if out.get("aborted") else 0
    if a.command == "overlay-retire":
        from learning import strategy_review
        if not a.strategy:
            print("--strategy is required", file=sys.stderr)
            return 2
        strategy_review.retire_overlay(a.state_dir, a.strategy.upper(), a.reason)
        print(f"learned filter for {a.strategy.upper()} retired")
        return 0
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
