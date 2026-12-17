"""Owner-controlled account mode (PRACTICE by default, REAL only when fully authorized).

Pure configuration logic. It never connects to a broker or places an order.
Real-money mode is possible, but only when the owner has set EVERY one of:
  ACCOUNT_MODE=REAL
  LIVE_TRADING_CONFIRM=I-AUTHORIZE-REAL-MONEY-TRADING
  ORDER_STAKE, LIVE_MAX_STAKE (stake <= max) and DAILY_LOSS_LIMIT (> 0)
If anything is missing the scanner FAILS CLOSED to PRACTICE and says why.
Even then, each process run needs a fresh Telegram confirmation before any order.
"""
import secrets
import time
from dataclasses import dataclass, field

CONFIRM_PHRASE = "I-AUTHORIZE-REAL-MONEY-TRADING"
DEFAULT_STAKE = 1.0
DEFAULT_DAILY_LOSS_LIMIT = 20.0   # owner's limit; override with DAILY_LOSS_LIMIT (0 = off, PRACTICE only)
DEFAULT_DAILY_PROFIT_TARGET = 30.0  # stop trading for the UTC day once confirmed net profit reaches this
DEFAULT_MAX_TRADES_PER_DAY = 200    # accepted orders per UTC day


@dataclass(frozen=True)
class AccountConfig:
    mode: str = "PRACTICE"            # "PRACTICE" or "REAL"
    stake: float = DEFAULT_STAKE
    max_stake: float = 0.0
    daily_loss_limit: float = 0.0     # 0 = off (allowed in PRACTICE only)
    daily_profit_target: float = DEFAULT_DAILY_PROFIT_TARGET
    max_trades_per_day: int = DEFAULT_MAX_TRADES_PER_DAY
    warnings: tuple = field(default_factory=tuple)

    @property
    def is_real(self):
        return self.mode == "REAL"

    @property
    def label(self):
        return "REAL MONEY" if self.is_real else "PRACTICE (DEMO)"


def _positive_float(raw):
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value == value and 0 < value < float("inf") else None


def load_account_config(env):
    warnings = []
    stake = DEFAULT_STAKE
    if str(env.get("ORDER_STAKE", "")).strip():
        parsed = _positive_float(env.get("ORDER_STAKE"))
        if parsed is None:
            warnings.append("ORDER_STAKE is invalid; using the default stake.")
        else:
            stake = parsed
    daily_limit = DEFAULT_DAILY_LOSS_LIMIT
    explicit_daily = False
    raw_daily = str(env.get("DAILY_LOSS_LIMIT", "")).strip()
    if raw_daily in ("0", "0.0"):
        daily_limit = 0.0
    elif raw_daily:
        parsed = _positive_float(raw_daily)
        if parsed is None:
            warnings.append("DAILY_LOSS_LIMIT is invalid and was ignored.")
        else:
            daily_limit, explicit_daily = parsed, True
    max_stake = _positive_float(env.get("LIVE_MAX_STAKE")) or 0.0
    profit_target = DEFAULT_DAILY_PROFIT_TARGET
    raw_target = str(env.get("DAILY_PROFIT_TARGET", "")).strip()
    if raw_target:
        parsed = _positive_float(raw_target)
        if parsed is None:
            warnings.append("DAILY_PROFIT_TARGET is invalid; using the default.")
        else:
            profit_target = parsed
    max_trades = DEFAULT_MAX_TRADES_PER_DAY
    raw_trades = str(env.get("MAX_TRADES_PER_DAY", "")).strip()
    if raw_trades:
        parsed = _positive_float(raw_trades)
        if parsed is None or parsed != int(parsed):
            warnings.append("MAX_TRADES_PER_DAY is invalid; using the default.")
        else:
            max_trades = int(parsed)

    requested = str(env.get("ACCOUNT_MODE", "PRACTICE")).strip().upper() or "PRACTICE"
    if requested not in ("PRACTICE", "REAL"):
        warnings.append(f"ACCOUNT_MODE '{requested}' is not recognised; staying on PRACTICE.")
        requested = "PRACTICE"
    if requested == "PRACTICE":
        return AccountConfig("PRACTICE", stake, max_stake, daily_limit, profit_target, max_trades, tuple(warnings))

    missing = []
    if str(env.get("LIVE_TRADING_CONFIRM", "")).strip() != CONFIRM_PHRASE:
        missing.append(f"LIVE_TRADING_CONFIRM must equal {CONFIRM_PHRASE}")
    if not str(env.get("ORDER_STAKE", "")).strip() or _positive_float(env.get("ORDER_STAKE")) is None:
        missing.append("ORDER_STAKE must be set explicitly to a positive amount")
    if max_stake <= 0:
        missing.append("LIVE_MAX_STAKE must be set to a positive amount")
    elif stake > max_stake:
        missing.append("ORDER_STAKE exceeds LIVE_MAX_STAKE")
    if not explicit_daily or daily_limit <= 0:
        missing.append("DAILY_LOSS_LIMIT must be set explicitly to a positive amount")
    if missing:
        warnings.append("REAL mode requested but NOT enabled (staying on PRACTICE): " + "; ".join(missing) + ".")
        return AccountConfig("PRACTICE", stake, max_stake, daily_limit, profit_target, max_trades, tuple(warnings))
    return AccountConfig("REAL", stake, max_stake, daily_limit, profit_target, max_trades, tuple(warnings))


def mode_matches(expected, reported):
    """True only when the broker-reported balance mode is exactly the expected account."""
    reported = str(reported or "").strip().upper()
    if expected == "REAL":
        return reported == "REAL"
    return "PRACTICE" in reported


class LiveArming:
    """One-time, short-lived confirmation code the owner must send in Telegram."""

    def __init__(self, ttl_seconds=120, clock=time.time):
        self.ttl, self.clock = ttl_seconds, clock
        self._code, self._issued = None, 0.0

    def request(self):
        self._code = f"{secrets.randbelow(900000) + 100000}"
        self._issued = self.clock()
        return self._code

    def confirm(self, code):
        valid = (self._code is not None and str(code).strip() == self._code
                 and self.clock() - self._issued <= self.ttl)
        self._code = None  # single use, success or failure
        return valid
