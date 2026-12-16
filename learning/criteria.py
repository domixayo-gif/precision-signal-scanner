"""Measurable definition of success and failure (the 'goal' in the video's four rules), stored in the ledger.

Binary options at payout p need a win rate above 1/(1+p) just to break even (54.6% at the observed 83% payout), so
every threshold below is expressed relative to break-even, per $1 of fixed stake.
"""
from dataclasses import asdict, dataclass

from trade_stats import DEFAULT_PAYOUT


@dataclass(frozen=True)
class Criteria:
    payout: float = DEFAULT_PAYOUT
    # success: a strategy is "proven" only when ALL hold on out-of-sample data
    min_trades_proven: int = 200
    min_expectancy: float = 0.03          # net $ per $1 trade
    min_profit_factor: float = 1.10
    require_wilson_low_above_breakeven: bool = True
    max_drawdown_units: float = 15.0      # in stakes ($1 each)
    # failure: a strategy is "failing" when ANY holds
    min_trades_failing: int = 100
    failing_expectancy: float = -0.05
    failing_wilson_high_below_breakeven: bool = True
    # deterioration monitor
    recent_window: int = 100              # most recent trades compared with the reference record
    reference_min: int = 150
    deterioration_alpha: float = 0.05

    def to_dict(self):
        return asdict(self)


def classify(summary, criteria):
    """Map a trade_stats.summarize() dict onto FAILING / UNPROVEN / PROMISING / PROVEN with the reasons."""
    n = summary["n"]
    reasons = []
    if n == 0:
        return "NO_DATA", ["no trades"]
    be = summary["breakeven"]
    if n >= criteria.min_trades_failing:
        if summary["expectancy"] is not None and summary["expectancy"] <= criteria.failing_expectancy:
            reasons.append(f"expectancy {summary['expectancy']:+.3f} <= {criteria.failing_expectancy:+.3f}")
        if criteria.failing_wilson_high_below_breakeven and summary["wilson_high"] < be:
            reasons.append(f"win-rate upper bound {summary['wilson_high']:.3f} below break-even {be:.3f}")
        if summary["max_drawdown"] > criteria.max_drawdown_units * 2:
            reasons.append(f"max drawdown {summary['max_drawdown']} stakes")
        if reasons:
            return "FAILING", reasons
    ok = []
    if n < criteria.min_trades_proven:
        return "UNPROVEN", [f"only {n} trades (need {criteria.min_trades_proven})"]
    if (summary["expectancy"] or -1) < criteria.min_expectancy:
        ok.append(f"expectancy {summary['expectancy']} < {criteria.min_expectancy}")
    pf = summary["profit_factor"]
    if pf is None or pf < criteria.min_profit_factor:
        ok.append(f"profit factor {pf} < {criteria.min_profit_factor}")
    if criteria.require_wilson_low_above_breakeven and summary["wilson_low"] <= be:
        ok.append(f"win-rate lower bound {summary['wilson_low']:.3f} not above break-even {be:.3f}")
    if summary["max_drawdown"] > criteria.max_drawdown_units:
        ok.append(f"max drawdown {summary['max_drawdown']} > {criteria.max_drawdown_units}")
    if ok:
        return ("PROMISING" if (summary["expectancy"] or 0) > 0 else "UNPROVEN"), ok
    return "PROVEN", ["all success criteria met out-of-sample"]
