"""Fair, chronological comparison of production strategies on common market windows."""
from collections import defaultdict

import backtest
from expiry_policy import TRADEABLE_EXPIRIES
from learning import stats
from trade_stats import DEFAULT_PAYOUT, summarize

STRATEGIES = ("B", "M", "E", "F")


def common_windows(asset_metadata):
    """Use the same overlapping date range for every strategy within each market class."""
    groups = defaultdict(list)
    for asset, meta in asset_metadata.items():
        groups["OTC" if asset.upper().endswith("-OTC") else "REGULAR"].append((asset, meta))
    out = {}
    for market, assets in groups.items():
        if not assets:
            continue
        start = max(int(meta["start_ts"]) for _, meta in assets)
        end = min(int(meta["end_ts"]) + 60 for _, meta in assets)
        if end > start:
            out[market] = {"start_ts": start, "end_ts": end, "assets": sorted(a for a, _ in assets)}
    return out


def _split_one(signals, expiry, start_ts, end_ts):
    """Purge trades whose outcome crosses a chronological split boundary."""
    train_end = start_ts + int((end_ts - start_ts) * 0.60)
    validation_end = start_ts + int((end_ts - start_ts) * 0.80)
    accepted = backtest.apply_exposure(signals, expiry)
    buckets = {"train": [], "validation": [], "holdout": []}
    purged = 0
    for signal in accepted:
        shadow = signal.get("shadow", {}).get(expiry)
        if not shadow:
            continue
        stamp, settled = int(signal["ts"]), int(shadow["end_ts"])
        result = shadow["result"]
        if stamp < start_ts or settled > end_ts:
            purged += 1
        elif settled < train_end:
            buckets["train"].append(result)
        elif stamp >= train_end and settled < validation_end:
            buckets["validation"].append(result)
        elif stamp >= validation_end:
            buckets["holdout"].append(result)
        else:
            purged += 1
    return {"train": buckets["train"], "validation": buckets["validation"], "holdout": buckets["holdout"],
            "purged_boundary_or_range": purged,
            "boundaries": {"start_ts": start_ts, "train_end_ts": train_end,
                           "validation_end_ts": validation_end, "end_ts": end_ts}}


def compare_strategies(all_signals, asset_metadata, payout=DEFAULT_PAYOUT):
    """Compare B/M/E/F on common assets/dates with train/validation/final holdout splits."""
    windows = common_windows(asset_metadata)
    test_count = len(STRATEGIES) * len(TRADEABLE_EXPIRIES)
    result = {"method": "common assets and overlapping dates; chronological 60/20/20; expiry-boundary purge",
              "multiple_testing_correction": "Bonferroni-adjusted exact binomial p-value on final holdout",
              "tests_adjusted_for": test_count, "markets": {}}
    for market, window in windows.items():
        assets = set(window["assets"])
        market_block = {"common_window": window, "strategies": {}}
        for strategy in STRATEGIES:
            signals = [s for s in all_signals.get(strategy, [])
                       if s.get("asset") in assets and window["start_ts"] <= int(s["ts"]) < window["end_ts"]]
            per_expiry = {}
            for expiry in TRADEABLE_EXPIRIES:
                split = _split_one(signals, expiry, window["start_ts"], window["end_ts"])
                per_expiry[str(expiry)] = {
                    name: summarize(values, payout) for name, values in
                    ((name, split[name]) for name in ("train", "validation", "holdout"))
                }
                holdout = split["holdout"]
                per_expiry[str(expiry)]["holdout_luck"] = stats.luck_assessment(holdout, payout, n_tests=test_count)
                per_expiry[str(expiry)]["purged_boundary_or_range"] = split["purged_boundary_or_range"]
                per_expiry[str(expiry)]["boundaries"] = split["boundaries"]
            market_block["strategies"][strategy] = {"signals_in_common_window": len(signals), "expiries": per_expiry}
        result["markets"][market] = market_block
    return result
