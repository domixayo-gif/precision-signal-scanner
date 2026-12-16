"""Plain performance statistics for binary-option outcomes (no I/O, no broker)."""
from math import sqrt

DEFAULT_PAYOUT = 0.83   # net profit per $1 stake on a win, as observed on the demo account (+$0.83)


def wilson_interval(wins, n, z=1.96):
    """95% Wilson score interval for a win rate. (0, 1) when there are no samples."""
    if n <= 0:
        return (0.0, 1.0)
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def breakeven_win_rate(payout=DEFAULT_PAYOUT):
    return 1.0 / (1.0 + payout)


def summarize(results, payout=DEFAULT_PAYOUT):
    """results: chronological iterable of 'win' / 'loss' / 'draw' (draw = stake refunded).

    expectancy is the average net result per trade, per $1 staked (draws count as 0).
    """
    wins = losses = draws = 0
    equity = peak = max_dd = 0.0
    gross_win = gross_loss = 0.0
    for r in results:
        if r == "win":
            wins += 1; equity += payout; gross_win += payout
        elif r == "loss":
            losses += 1; equity -= 1.0; gross_loss += 1.0
        else:
            draws += 1
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    n = wins + losses + draws
    decided = wins + losses
    lo, hi = wilson_interval(wins, decided)
    return {
        "n": n, "wins": wins, "losses": losses, "draws": draws,
        "win_rate": round(wins / decided, 4) if decided else None,
        "wilson_low": round(lo, 4), "wilson_high": round(hi, 4),
        "breakeven": round(breakeven_win_rate(payout), 4),
        "expectancy": round(equity / n, 4) if n else None,
        "net": round(equity, 2),
        "max_drawdown": round(max_dd, 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else None,
    }
