"""Historical replay backtester (no lookahead, realistic expiry, out-of-sample split).

How a trade is simulated for candle i (all steps use only data that exists at that moment):
  1. The strategy sees ONLY candles[..i] (closed 1-minute candles) and the COMPLETE 5-minute
     candles that ended at or before candle i's close. The same trailing windows the live
     scanner uses are passed, so the strategy code is the live code, untouched.
  2. Entry = the OPEN of candle i+1 (the first price after the signal candle closed; the live
     bot enters ~10-60s later, so this is an optimistic-but-causal approximation).
  3. Expiry timestamp = order_expiry.calculate_raw_expiry(entry time + ENTRY_DELAY, minutes),
     the same rule the live order uses. Exit price = the close of the candle ending at that time.
  4. win/loss/draw from entry vs exit and direction; win pays `payout` per $1, loss costs $1.
  5. Live exposure rules are applied per expiry: one open trade per asset, max 3 open trades.
Data caveats: results are only as good as the candles supplied; OTC prices are broker-synthetic;
the payout is an assumption (default = the +0.83 observed on the demo account).
"""
import argparse
import bisect
import csv
import json
import os
import sys
import time

from breakout_retest_filter import build_entry_signal
from ema_strategy import calculate_signal as calculate_ema_signal
from expiry_policy import (CANDIDATE_EXPIRIES, DEFAULT_EXPIRY, SHADOW_EXPIRIES, build_evidence)
from fusion_strategy import calculate_signal as calculate_fusion_signal
from market_conditions import describe_conditions
from momentum_strategy import calculate_signal as calculate_momentum_signal
from order_expiry import calculate_raw_expiry
from trade_stats import DEFAULT_PAYOUT, summarize
from trend_filter import classify_trend

ENTRY_DELAY = 10          # seconds between the candle close and the order (live: ~10-60s)
MAX_OPEN = 3
# (1-minute window, 5-minute window) exactly as scanner.py requests them.
WINDOWS = {"B": (60, 60), "M": (50, 0), "E": (300, 100), "F": (300, 100)}
WARMUP = {"B": 60, "M": 50, "E": 300, "F": 300}


def aggregate_5m(candles):
    """Complete 5-minute candles built from 1-minute candles (partial buckets are dropped)."""
    buckets = {}
    for c in candles:
        buckets.setdefault(int(c["from"]) // 300 * 300, []).append(c)
    out = []
    for start in sorted(buckets):
        group = sorted(buckets[start], key=lambda c: c["from"])
        if len(group) == 5 and [int(c["from"]) for c in group] == [start + 60 * k for k in range(5)]:
            out.append({"from": start, "open": group[0]["open"], "close": group[-1]["close"],
                        "high": max(c["high"] for c in group), "low": min(c["low"] for c in group)})
    return out


def _evaluate(strategy, asset, w1, w5):
    if strategy == "M":
        return calculate_momentum_signal(asset, w1, 60)
    if strategy == "E":
        return calculate_ema_signal(asset, w1, 60, w5)
    if strategy == "F":
        return calculate_fusion_signal(asset, w1, w5, 60)
    candidate, _retest = build_entry_signal(asset, w1, 60)
    if candidate is None:
        return None, "no retest"
    trend = classify_trend(w5)
    if trend != ("up" if candidate["direction"] == "call" else "down"):
        return None, "5m trend disagrees"
    return candidate, ""


def replay(strategy, asset, candles, expiries=SHADOW_EXPIRIES, start_index=None, end_index=None, diagnostics=None):
    """Replay one asset. Returns a list of signal dicts, each with per-expiry outcomes."""
    strategy = strategy.upper()
    candles = sorted(candles, key=lambda c: int(c["from"]))
    by_from = {int(c["from"]): c for c in candles}
    five = aggregate_5m(candles)
    five_ends = [int(c["from"]) + 300 for c in five]
    w1n, w5n = WINDOWS[strategy]
    i0 = WARMUP[strategy] if start_index is None else start_index
    i1 = len(candles) - 1 if end_index is None else min(end_index, len(candles) - 1)
    signals, seen = [], set()
    diag = diagnostics if isinstance(diagnostics, dict) else None
    if diag is not None:
        diag.update({"candles_considered": 0, "missing_next_candle": 0, "non_contiguous_window": 0,
                     "no_signal": 0, "rejections": {}, "duplicate_suppressed": 0,
                     "missing_expiry_candle": 0, "signals_emitted": 0})
    for i in range(i0, i1):
        if diag is not None:
            diag["candles_considered"] += 1
        cur = candles[i]
        close_ts = int(cur["from"]) + 60
        nxt = by_from.get(close_ts)
        if nxt is None:
            if diag is not None:
                diag["missing_next_candle"] += 1
            continue                                      # gap: cannot enter at the next open
        w1 = candles[max(0, i - w1n + 1): i + 1]
        # Never calculate indicators across a missing 1-minute bar (e.g. weekend/session gaps).
        if len(w1) != w1n or any(int(w1[j]["from"]) - int(w1[j - 1]["from"]) != 60 for j in range(1, len(w1))):
            if diag is not None:
                diag["non_contiguous_window"] += 1
            continue
        k = bisect.bisect_right(five_ends, close_ts)      # only 5m candles that have ENDED
        w5 = five[max(0, k - w5n): k] if w5n else []
        signal, _reason = _evaluate(strategy, asset, w1, w5)
        if not signal:
            if diag is not None:
                diag["no_signal"] += 1
                reason = str(_reason or "strategy returned no signal")
                diag["rejections"][reason] = diag["rejections"].get(reason, 0) + 1
            continue
        stamp = (asset, signal.get("candle_time"), signal.get("direction"))
        if stamp in seen:
            if diag is not None:
                diag["duplicate_suppressed"] += 1
            continue
        seen.add(stamp)
        entry_ts = close_ts + ENTRY_DELAY
        entry_price = float(nxt["open"])
        shadow = {}
        for minutes in expiries:
            target = calculate_raw_expiry(entry_ts, minutes)
            exit_candle = by_from.get(target - 60)
            if exit_candle is None:
                if diag is not None:
                    diag["missing_expiry_candle"] += 1
                continue
            exit_price = float(exit_candle["close"])
            if exit_price == entry_price:
                result = "draw"
            else:
                result = "win" if ((exit_price > entry_price) == (signal["direction"] == "call")) else "loss"
            shadow[minutes] = {"result": result, "end_ts": target}
        conditions = describe_conditions(w1, w5)
        signals.append({"strategy": strategy, "asset": asset, "ts": entry_ts, "direction": signal["direction"],
                        "regime": conditions.get("regime", ""), "conditions": conditions, "shadow": shadow})
        if diag is not None:
            diag["signals_emitted"] += 1
    return signals


def apply_exposure(signals, expiry, max_open=MAX_OPEN):
    """Chronologically keep only signals the live exposure guard would have allowed (per expiry)."""
    open_trades, kept = [], []
    for s in sorted(signals, key=lambda s: s["ts"]):
        if expiry not in s["shadow"]:
            continue
        open_trades = [(a, end) for a, end in open_trades if end > s["ts"]]
        if len(open_trades) >= max_open or any(a == s["asset"] for a, _ in open_trades):
            continue
        open_trades.append((s["asset"], s["shadow"][expiry]["end_ts"]))
        kept.append(s)
    return kept


def to_observations(signals, expiries=SHADOW_EXPIRIES, exposure=True):
    out = []
    for expiry in expiries:
        pool = apply_exposure(signals, expiry) if exposure else [s for s in signals if expiry in s["shadow"]]
        for s in pool:
            out.append({"strategy": s["strategy"], "ts": s["ts"], "asset": s["asset"], "regime": s["regime"],
                        "expiry": expiry, "result": s["shadow"][expiry]["result"]})
    return out


def report(observations, payout=DEFAULT_PAYOUT, train_fraction=0.6):
    """Per strategy / expiry / regime statistics with a chronological in-sample vs out-of-sample split."""
    out = {}
    for strategy in sorted({o["strategy"] for o in observations}):
        rows = [o for o in observations if o["strategy"] == strategy]
        stamps = sorted({o["ts"] for o in rows})
        cut = stamps[min(len(stamps) - 1, max(1, int(len(stamps) * train_fraction)))] if len(stamps) > 1 else None
        block = {}
        for expiry in sorted({o["expiry"] for o in rows}):
            sel = sorted([o for o in rows if o["expiry"] == expiry], key=lambda o: o["ts"])
            entry = {"all": summarize([o["result"] for o in sel], payout)}
            if cut is not None:
                entry["train"] = summarize([o["result"] for o in sel if o["ts"] < cut], payout)
                entry["test_out_of_sample"] = summarize([o["result"] for o in sel if o["ts"] >= cut], payout)
            regimes = {}
            for regime in sorted({o["regime"] for o in sel if o["regime"]}):
                regimes[regime] = summarize([o["result"] for o in sel if o["regime"] == regime], payout)
            entry["by_regime"] = regimes
            block[str(expiry)] = entry
        out[strategy] = {"default_expiry": DEFAULT_EXPIRY.get(strategy), "expiries": block}
    return out


def load_candles_csv(path):
    """CSV columns: from,open,high,low,close (header required). Bad rows are skipped."""
    out = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            try:
                out.append({"from": int(float(row["from"])), "open": float(row["open"]), "high": float(row["high"]),
                            "low": float(row["low"]), "close": float(row["close"])})
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(out, key=lambda c: c["from"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay strategies on historical 1-minute candles (no live trading, no broker).")
    parser.add_argument("--csv-dir", required=True, help="folder with one <ASSET>.csv per asset")
    parser.add_argument("--strategies", default="B,M,E,F")
    parser.add_argument("--payout", type=float, default=DEFAULT_PAYOUT)
    parser.add_argument("--out", default="backtest_report.json")
    parser.add_argument("--evidence-out", default="", help="also write expiry evidence JSON for owner review")
    args = parser.parse_args(argv)
    observations = []
    for strategy in [s.strip().upper() for s in args.strategies.split(",") if s.strip()]:
        signals = []
        for name in sorted(os.listdir(args.csv_dir)):
            if name.lower().endswith(".csv"):
                signals += replay(strategy, name[:-4], load_candles_csv(os.path.join(args.csv_dir, name)))
        observations += to_observations(signals)
        print(f"{strategy}: {len(signals)} signals", file=sys.stderr)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(report(observations, args.payout), handle, indent=1)
    if args.evidence_out:
        with open(args.evidence_out, "w", encoding="utf-8") as handle:
            json.dump(build_evidence(observations, args.payout), handle, indent=1)
    print(f"wrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
