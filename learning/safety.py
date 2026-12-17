"""Hard safety envelope for the learning system.

The learning loop can only produce *signal parameters*. It cannot touch execution. Three independent defences:
 1. validate_params(): a strict whitelist with ranges. Anything unknown (stake, martingale, account, limit, cap ...) is refused.
 2. INVARIANTS + verify_scanner_invariants(): the owner's execution limits are asserted against the real scanner source,
    and the engine refuses to run a cycle if they have drifted.
 3. SessionSimulator: every simulated session obeys the same $1 stake / $20 loss / $30 profit stop / 200-trade cap, no martingale.
"""
import os
import re
from dataclasses import dataclass

INVARIANTS = {"stake": 1.0, "daily_loss_limit": 20.0, "profit_stop": 30.0, "trade_cap": 200,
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


LIVE_FILTER_SPEC = {"blocked_regimes": list, "blocked_hours_utc": list, "blocked_assets": list, "min_confidence": float}


def validate_live_filters(params):
    """Whitelist for the live-strategy filters the learning system may change. Restrictive filters only."""
    if not isinstance(params, dict):
        raise SafetyViolation("filters must be a dict")
    out = {}
    for key, value in params.items():
        if key not in LIVE_FILTER_SPEC:
            reason = "forbidden" if any(f in str(key).lower() for f in FORBIDDEN_FRAGMENTS) else "unknown"
            raise SafetyViolation(f"{reason} filter '{key}': the learning system may only restrict signals")
        if key == "min_confidence":
            if isinstance(value, bool):
                raise SafetyViolation("min_confidence must be a number")
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SafetyViolation("min_confidence must be a number")
            if not (value == value and 0.0 <= value <= 0.8):
                raise SafetyViolation("min_confidence must be between 0 and 0.8")
            out[key] = round(value, 3)
            continue
        if not isinstance(value, (list, tuple)):
            raise SafetyViolation(f"'{key}' must be a list")
        if key == "blocked_hours_utc":
            items = sorted({int(v) for v in value})
            if any(h < 0 or h > 23 for h in items) or len(items) > 8:
                raise SafetyViolation("blocked_hours_utc: hours 0..23, at most 8")
        else:
            items = sorted({str(v)[:40] for v in value})
            if len(items) > 12:
                raise SafetyViolation(f"'{key}' is too long (max 12)")
        out[key] = items
    for key in ("blocked_regimes", "blocked_hours_utc", "blocked_assets"):
        out.setdefault(key, [])
    out.setdefault("min_confidence", 0.0)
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
        (account, r"DEFAULT_DAILY_LOSS_LIMIT\s*=\s*20\.0\b", "daily loss limit default is no longer $20"),
        (account, r"DEFAULT_DAILY_PROFIT_TARGET\s*=\s*30\.0\b", "daily profit target default is no longer $30"),
        (account, r"DEFAULT_MAX_TRADES_PER_DAY\s*=\s*200\b", "daily trade cap default is no longer 200"),
        (account, r'ACCOUNT_MODE",\s*"PRACTICE"', "account mode default is no longer PRACTICE"),
        (scanner, r"profit_target=ACCOUNT\.daily_profit_target,\s*max_trades=ACCOUNT\.max_trades_per_day", "scanner no longer enforces the daily profit target and trade cap"),
        (scanner, r"DAILY\.reserve_trade\(\)", "scanner no longer reserves each trade against the daily cap"),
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
