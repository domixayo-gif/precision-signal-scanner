"""Read-only bridge for the scanner: which learned parameters (if any) are cleared for use.

Returns parameters only for a version whose ledger status is `promoted` (backtest + forward validated), and only when the
whole ledger chain verifies. Otherwise returns None and the scanner keeps its existing configuration. This module never
imports the broker, never reads or writes execution settings, and the returned dict is passed through the safety whitelist.
"""
import os

from learning.ledger import Ledger
from learning.registry import Registry
from learning.safety import SafetyViolation, validate_params


def cleared_params(state_dir):
    ledger_path = os.path.join(state_dir, "ledger.jsonl")
    if not os.path.exists(ledger_path):
        return None
    ledger = Ledger(ledger_path)
    ok, _ = ledger.verify()
    if not ok:
        return None
    reg = Registry(state_dir, ledger)
    st = reg.state()
    vid = st["baseline"]
    if not vid or st["versions"][vid]["status"] != "promoted":
        return None
    try:
        return {"version": vid, "params": validate_params(reg.params(vid))}
    except (SafetyViolation, OSError, ValueError, KeyError):
        return None
