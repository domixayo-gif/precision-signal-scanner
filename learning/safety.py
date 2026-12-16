"""Hard safety envelope for the learning system.

The learning loop can only produce *signal parameters*. It cannot touch execution. Three independent defences:
 1. validate_params(): a strict whitelist with ranges. Anything unknown (stake, martingale, account, limit, cap ...) is refused.
 2. INVARIANTS + verify_scanner_invariants(): the owner's execution limits are asserted against the real scanner source,
    and the engine refuses to run a cycle if they have drifted.
 3. SessionSimulator: every simulated session obeys the same $1 stake / $10 loss / $10 profit stop / 50-trade cap, no martingale.
"""
import os
import re
from dataclasses import dataclass

INVARIANTS = {"stake": 1.0, "daily_loss_limit": 10.0, "profit_stop": 10.0, "trade_cap": 50,
              "martingale": False, "real_money": False}


class SafetyViolation(Exception):
    pass


ALLOWED_ENTRY_MODES = ("zscore", "rsi", "band_reversal")
ALLOWED_DIRECTIONS = ("both", "call", "put")
SESSIONS = ("00-06", "06-12", "12-18", "18-24")      # UTC six-hour trading sessions
TRADEABLE_EXPIRIES = (1, 2, 3, 5)
# name -> (type, low, high). Anything not listed is rejected.
PARAM_SPEC = {
    "entry_mode": (str, None, None), "lookback": (int, 8, 40), "z_threshold": (float, 1.5, 4.5),
    "rsi_period": (int, 5, 21), "rsi_extreme": (float, 5.0, 35.0), "expiry": (int, None, None),
    "min_speed": (float, 0.0, 1.5), "max_efficiency": (float, 0.1, 1.0), "max_adx": (float, 10.0, 100.0),
    "direction": (str, None, None), "blocked_hours_utc": (list, None, None), "blocked_sessions": (list, None, None), "blocked_regimes": (list, None, None),
    "blocked_assets": (list, None, None),
}
FORBIDDEN_FRAGMENTS = ("stake", "martingale", "multipl", "size", "amount", "account", "real", "limit", "cap",
                       "profit", "loss", "recover", "double", "leverage", "balance", "order", "execute")


def validate_params(params):
    """Return a normalised copy of params or raise SafetyViolation."""
    if not isinstance(params, dict):
        raise SafetyViolation("parameters must be a dict")
    out = {}
    for key, value in params.items():
        if key not in PARAM_SPEC:
            reason = "forbidden" if any(f in str(key).lower() for f in FORBIDDEN_FRAGMENTS) else "unknown"
            raise SafetyViolation(f"{reason} parameter '{key}': the learning system may only tune signal logic")
        kind, lo, hi = PARAM_SPEC[key]
        if kind is list:
            if not isinstance(value, (list, tuple)):
                raise SafetyViolation(f"'{key}' must be a list")
            items = sorted({int(v) for v in value}) if key == "blocked_hours_utc" else sorted({str(v) for v in value})
            if key == "blocked_hours_utc" and any(h < 0 or h > 23 for h in items):
                raise SafetyViolation("blocked_hours_utc must be within 0..23")
            if key == "blocked_hours_utc" and len(items) > 8:
                raise SafetyViolation("at most 8 hours may be blocked (prevents a filter that silences the strategy)")
            if key == "blocked_sessions" and (any(i not in SESSIONS for i in items) or len(items) > 2):
                raise SafetyViolation("blocked_sessions must be at most two of " + ", ".join(SESSIONS))
            if len(items) > 12:
                raise SafetyViolation(f"'{key}' is too long")
            out[key] = items
            continue
        if isinstance(value, bool):
            raise SafetyViolation(f"'{key}' must not be a boolean")
        try:
            value = kind(value)
        except (TypeError, ValueError):
            raise SafetyViolation(f"'{key}' has an invalid value")
        if kind is not str and (value != value or (lo is not None and value < lo) or (hi is not None and value > hi)):
            raise SafetyViolation(f"'{key}'={value} outside allowed range {lo}..{hi}")
        out[key] = round(value, 6) if kind is float else value
    if out.get("entry_mode", "zscore") not in ALLOWED_ENTRY_MODES:
        raise SafetyViolation("unknown entry_mode")
    if out.get("direction", "both") not in ALLOWED_DIRECTIONS:
        raise SafetyViolation("unknown direction")
    if out.get("expiry", 5) not in TRADEABLE_EXPIRIES:
        raise SafetyViolation(f"expiry must be one of {TRADEABLE_EXPIRIES} (the expiries the bot can actually trade)")
    return out


def verify_scanner_invariants(repo_dir):
    """Check the owner's limits in the real source. Returns a list of problems (empty = intact)."""
    problems = []

    def read(name):
        try:
            with open(os.path.join(repo_dir, name), encoding="utf-8") as handle:
                return handle.read()
        except OSError:
            problems.append(f"cannot read {name}")
            return ""

    account, scanner = read("account_mode.py"), read("scanner.py")
    checks = [
        (account, r"DEFAULT_STAKE\s*=\s*1\.0\b", "fixed stake default is no longer $1"),
        (account, r"DEFAULT_DAILY_LOSS_LIMIT\s*=\s*10\.0\b", "daily loss limit default is no longer $10"),
        (scanner, r'"MAX_TRADES_PER_AUTO_SESSION",\s*"50"', "trade cap default is no longer 50"),
        (scanner, r'"RUN_PROFIT_TARGET",\s*"10"', "profit stop default is no longer $10"),
        (scanner, r"order_stake\s*=\s*STAKE", "order stake is no longer the fixed STAKE"),
    ]
    for source, pattern, message in checks:
        if source and not re.search(pattern, source):
            problems.append(message)
    for source in (scanner,):
        if re.search(r"(?i)martingale\s*=\s*True|stake\s*\*=|stake\s*=\s*stake\s*\*", source):
            problems.append("stake multiplication detected")
    return problems


@dataclass
class SessionResult:
    trades: int
    net: float
    stop: str


class SessionSimulator:
    """Plays a chronological list of win/loss/draw results through the owner's execution stops."""

    def __init__(self, payout, stake=None):
        self.payout = float(payout)
        self.stake = INVARIANTS["stake"]          # fixed; the argument exists only so a test can prove it is ignored
        if stake is not None and float(stake) != self.stake:
            raise SafetyViolation("stake is fixed at $1")

    def run(self, results):
        net, count = 0.0, 0
        for r in results:
            if count >= INVARIANTS["trade_cap"]:
                return SessionResult(count, round(net, 2), "trade_cap")
            count += 1
            net += self.payout * self.stake if r == "win" else (-self.stake if r == "loss" else 0.0)
            if net <= -INVARIANTS["daily_loss_limit"]:
                return SessionResult(count, round(net, 2), "daily_loss_limit")
            if net >= INVARIANTS["profit_stop"]:
                return SessionResult(count, round(net, 2), "profit_stop")
        return SessionResult(count, round(net, 2), "end_of_data")
