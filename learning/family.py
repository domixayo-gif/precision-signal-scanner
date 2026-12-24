"""A parameterised, causal signal family (reversion at extremes) that can be replayed on historical candles.

This is a separate Z-score mean-reversion RESEARCH family. It is NOT the live EMA Strategy E
(EMA20/50 pullback, ADX/DI, CHOP25/ATR and 5-minute trend confirmation). Its results must never
be described as Strategy E performance or deployed as EMA E parameters. Every candidate differs
from its Z-family parent in exactly ONE parameter, which makes experiments controlled.

Causality: a signal on candle i sees only candles[..i] (all closed). Entry is the OPEN of candle i+1 (+ENTRY_DELAY seconds),
expiry uses order_expiry.calculate_raw_expiry (the broker rule the live order uses), exit is the close at that timestamp.
"""
import time
from math import isfinite, sqrt

from backtest import ENTRY_DELAY, apply_exposure
from learning.safety import TRADEABLE_EXPIRIES, validate_params
from market_conditions import describe_conditions
from order_expiry import calculate_raw_expiry
from zscore_strategy import zscore

FAMILY = "Z"
DEFAULT_PARAMS = {"entry_mode": "zscore", "lookback": 15, "z_threshold": 3.0, "rsi_period": 14, "rsi_extreme": 15.0,
                  "expiry": 5, "min_speed": 0.6, "max_efficiency": 1.0, "max_adx": 100.0, "direction": "both",
                  "blocked_hours_utc": [], "blocked_sessions": [], "blocked_regimes": [], "blocked_assets": []}
WARMUP = 45  # describe_conditions needs 40 closed candles


def session_of(hour):
    lo = int(hour) // 6 * 6
    return f"{lo:02d}-{lo + 6:02d}"


def full_params(overrides=None):
    merged = dict(DEFAULT_PARAMS)
    merged.update(overrides or {})
    return validate_params(merged)


def differing_keys(a, b):
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def rsi(closes, period):
    if len(closes) < period + 1:
        return None
    gains = losses = 0.0
    for i in range(len(closes) - period, len(closes)):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    if gains + losses == 0:
        return None
    return 100.0 * gains / (gains + losses)


class MarketData:
    """Candles per asset, sorted, with cached causal market conditions."""

    def __init__(self, candles_by_asset):
        self.candles = {a: sorted(c, key=lambda x: int(x["from"])) for a, c in candles_by_asset.items()}
        self.by_from = {a: {int(c["from"]): c for c in cs} for a, cs in self.candles.items()}
        self._cond = {}

    def span(self):
        stamps = [int(c["from"]) for cs in self.candles.values() for c in cs]
        return (min(stamps), max(stamps)) if stamps else (0, 0)

    def conditions(self, asset, i):
        key = (asset, i)
        if key not in self._cond:
            self._cond[key] = describe_conditions(self.candles[asset][max(0, i - 199): i + 1])
        return self._cond[key]


def _contiguous(window):
    return all(int(window[k]["from"]) - int(window[k - 1]["from"]) == 60 for k in range(1, len(window)))


def _raw_direction(p, closes):
    """Return 'call'/'put'/None from price history alone (before any market-condition gate)."""
    mode = p["entry_mode"]
    if mode == "zscore":
        z = zscore(closes[-p["lookback"]:])
        if z is None or abs(z) < p["z_threshold"]:
            return None
        return "put" if z > 0 else "call"
    if mode == "rsi":
        v = rsi(closes, p["rsi_period"])
        if v is None:
            return None
        if v >= 100 - p["rsi_extreme"]:
            return "put"
        if v <= p["rsi_extreme"]:
            return "call"
        return None
    if mode == "band_reversal":      # previous close pierced the band, the latest close came back inside and toward the mean
        n = p["lookback"]
        if len(closes) < n + 1:
            return None
        z_prev, z_now = zscore(closes[-n - 1:-1]), zscore(closes[-n:])
        if z_prev is None or z_now is None or abs(z_prev) < p["z_threshold"] or abs(z_now) >= p["z_threshold"]:
            return None
        if z_prev > 0 and closes[-1] < closes[-2]:
            return "put"
        if z_prev < 0 and closes[-1] > closes[-2]:
            return "call"
    return None


def passes_gates(p, asset, cond, hour, direction):
    if asset in p["blocked_assets"] or hour in p["blocked_hours_utc"]:
        return False
    if session_of(hour) in p["blocked_sessions"]:
        return False
    if p["direction"] != "both" and direction != p["direction"]:
        return False
    if not cond:
        return False
    if cond["speed"] < p["min_speed"] or cond["efficiency"] > p["max_efficiency"] or cond["adx14"] > p["max_adx"]:
        return False
    return cond.get("regime", "") not in p["blocked_regimes"]


def replay(params, data, version_id=None, start_ts=None, end_ts=None, assets=None):
    """All signals this parameter set would have produced, with outcomes at every tradeable expiry."""
    p = full_params(params)
    out = []
    need = max(p["lookback"] + 2, p["rsi_period"] + 2, WARMUP)
    for asset in (assets or sorted(data.candles)):
        cs, by_from = data.candles[asset], data.by_from[asset]
        for i in range(need, len(cs) - 1):
            close_ts = int(cs[i]["from"]) + 60
            if start_ts is not None and close_ts < start_ts:
                continue
            if end_ts is not None and close_ts >= end_ts:
                break
            nxt = by_from.get(close_ts)
            if nxt is None:
                continue
            window = cs[i - need + 1: i + 1]
            if not _contiguous(window[-(max(p["lookback"], p["rsi_period"]) + 1):]):
                continue
            closes = [float(c["close"]) for c in window]
            if not all(isfinite(c) and c > 0 for c in closes):
                continue
            direction = _raw_direction(p, closes)
            if direction is None:
                continue
            hour = time.gmtime(close_ts).tm_hour
            cond = data.conditions(asset, i)
            if not passes_gates(p, asset, cond, hour, direction):
                continue
            entry_ts, entry_price = close_ts + ENTRY_DELAY, float(nxt["open"])
            shadow = {}
            for minutes in TRADEABLE_EXPIRIES:
                target = calculate_raw_expiry(entry_ts, minutes)
                exit_candle = by_from.get(target - 60)
                if exit_candle is None:
                    continue
                px = float(exit_candle["close"])
                res = "draw" if px == entry_price else ("win" if (px > entry_price) == (direction == "call") else "loss")
                shadow[minutes] = {"result": res, "end_ts": target}
            if p["expiry"] not in shadow:
                continue
            out.append({"id": f"{FAMILY}-{asset}-{close_ts}-{direction}", "strategy": FAMILY, "version_id": version_id,
                        "asset": asset, "direction": direction, "ts": entry_ts, "regime": cond.get("regime", ""),
                        "conditions": cond, "hour": hour, "shadow": shadow})
    return out


def trades(params, signals):
    """Signals the live exposure rules would actually have taken at the version's expiry (<=3 open, one per asset)."""
    p = full_params(params)
    taken = apply_exposure(signals, p["expiry"])
    return [{"id": s["id"], "ts": s["ts"], "day": time.strftime("%Y-%m-%d", time.gmtime(s["ts"])), "asset": s["asset"],
             "direction": s["direction"], "regime": s["regime"], "hour": s["hour"], "conditions": s["conditions"],
             "expiry": p["expiry"], "result": s["shadow"][p["expiry"]]["result"]} for s in taken]
