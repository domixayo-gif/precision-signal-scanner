"""Learned, BLOCK-ONLY signal filters for the strategy that is actually trading.

The learning system may promote a validated overlay (learning/overlay.json on the bot-state branch). The scanner reads it
here and may then SKIP a signal that matches a blocked hour / asset / market regime / direction. That is all an overlay can do:
it can only remove trades. It can never add one, change the stake, the batch limits, the expiry, the account or the
strategy's own entry conditions. Anything unexpected in the file means "no overlay" (the strategy keeps its existing rules).
"""
import time

ALLOWED_KEYS = ("blocked_hours_utc", "blocked_assets", "blocked_regimes", "direction")
MAX_BLOCKED_HOURS = 8
MAX_LIST = 12


def parse_overlay(data, strategy):
    """Return a validated overlay dict for `strategy`, or None."""
    try:
        if not isinstance(data, dict) or str(data.get("strategy", "")).upper() != str(strategy).upper():
            return None
        if data.get("status") != "promoted":
            return None
        filters = data.get("filters") or {}
        if not isinstance(filters, dict) or not filters or any(k not in ALLOWED_KEYS for k in filters):
            return None
        out = {}
        hours = filters.get("blocked_hours_utc", [])
        assets = filters.get("blocked_assets", [])
        regimes = filters.get("blocked_regimes", [])
        if not all(isinstance(x, list) for x in (hours, assets, regimes)):
            return None
        out["blocked_hours_utc"] = sorted({int(h) for h in hours})
        if any(h < 0 or h > 23 for h in out["blocked_hours_utc"]) or len(out["blocked_hours_utc"]) > MAX_BLOCKED_HOURS:
            return None
        out["blocked_assets"] = sorted({str(a) for a in assets})
        out["blocked_regimes"] = sorted({str(r) for r in regimes})
        if len(out["blocked_assets"]) > MAX_LIST or len(out["blocked_regimes"]) > MAX_LIST:
            return None
        direction = str(filters.get("direction", "both")).lower()
        if direction not in ("both", "call", "put"):
            return None
        out["direction"] = direction
        return {"strategy": str(strategy).upper(), "version": str(data.get("version", "")), "filters": out}
    except (TypeError, ValueError):
        return None


def blocks(overlay, signal):
    """Reason string when the overlay says skip this signal, else ''."""
    if not overlay:
        return ""
    f = overlay["filters"]
    asset = str(signal.get("asset", ""))
    direction = str(signal.get("direction", "")).lower()
    hour = time.gmtime(int(signal.get("candle_time") or time.time())).tm_hour
    if asset in f["blocked_assets"]:
        return f"asset {asset} blocked by learned filter {overlay['version']}"
    if hour in f["blocked_hours_utc"]:
        return f"hour {hour:02d} UTC blocked by learned filter {overlay['version']}"
    if str(signal.get("market_regime", "")) in f["blocked_regimes"]:
        return f"regime {signal.get('market_regime')} blocked by learned filter {overlay['version']}"
    if f["direction"] != "both" and direction != f["direction"]:
        return f"direction {direction} blocked by learned filter {overlay['version']}"
    return ""
