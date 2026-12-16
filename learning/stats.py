"""Statistics used to tell real edge from luck. Pure functions, deterministic, no I/O."""
import random
from math import erf, exp, lgamma, log, sqrt

from trade_stats import DEFAULT_PAYOUT, breakeven_win_rate, summarize, wilson_interval  # noqa: F401  (re-exported)


def _log_binom_pmf(k, n, p):
    if p <= 0:
        return 0.0 if k == 0 else float("-inf")
    if p >= 1:
        return 0.0 if k == n else float("-inf")
    return lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1) + k * log(p) + (n - k) * log(1 - p)


def binom_p_greater(wins, n, p0):
    """Exact one-sided P(X >= wins | n, p0): chance a coin with the break-even win rate does at least this well."""
    if n <= 0:
        return 1.0
    wins = max(0, min(int(wins), int(n)))
    if wins == 0:
        return 1.0
    total = sum(exp(_log_binom_pmf(k, n, p0)) for k in range(wins, n + 1))
    return min(1.0, total)


def normal_cdf(z):
    return 0.5 * (1.0 + erf(z / sqrt(2.0)))


def two_proportion_p_less(w1, n1, w2, n2):
    """One-sided p that rate1 < rate2 (used to test that recent performance fell below the reference)."""
    if n1 <= 0 or n2 <= 0:
        return 1.0
    p1, p2 = w1 / n1, w2 / n2
    pooled = (w1 + w2) / (n1 + n2)
    se = sqrt(max(pooled * (1 - pooled) * (1 / n1 + 1 / n2), 1e-12))
    return normal_cdf((p1 - p2) / se)


def longest_streak(results, kind="win"):
    best = cur = 0
    for r in results:
        cur = cur + 1 if r == kind else 0
        best = max(best, cur)
    return best


def streak_probability(n, k, p):
    """Exact P(at least one run of >= k successes in n independent trials with success prob p)."""
    if k <= 0:
        return 1.0
    if n < k:
        return 0.0
    state = [0.0] * k          # state[j] = P(current run length j, no k-run yet)
    state[0] = 1.0
    hit = 0.0
    for _ in range(n):
        new = [0.0] * k
        for j, prob in enumerate(state):
            if prob == 0.0:
                continue
            new[0] += prob * (1 - p)
            if j + 1 == k:
                hit += prob * p
            else:
                new[j + 1] += prob * p
        state = new
    return min(1.0, hit)


def luck_assessment(results, payout=DEFAULT_PAYOUT, n_tests=1):
    """Could this record be a lucky run? Compares it with a trader whose true win rate equals break-even.

    n_tests is the number of strategies/variants examined on this data; the p-value is Bonferroni-adjusted for it
    so that picking the best of many variants is not mistaken for skill.
    """
    decided = [r for r in results if r in ("win", "loss")]
    n, wins = len(decided), sum(1 for r in decided if r == "win")
    be = breakeven_win_rate(payout)
    p = binom_p_greater(wins, n, be)
    adj = min(1.0, p * max(1, int(n_tests)))
    streak = longest_streak(decided, "win")
    return {"n": n, "wins": wins, "win_rate": round(wins / n, 4) if n else None, "breakeven": round(be, 4),
            "p_value_vs_breakeven": round(p, 6), "p_value_adjusted": round(adj, 6), "tests_adjusted_for": int(n_tests),
            "longest_win_streak": streak,
            "p_streak_by_chance": round(streak_probability(n, streak, be), 4) if n else None,
            "verdict": ("insufficient data" if n < 100 else
                        "consistent with real edge" if adj < 0.05 else
                        "indistinguishable from luck")}


def pnl_of(result, payout=DEFAULT_PAYOUT):
    return payout if result == "win" else (-1.0 if result == "loss" else 0.0)


def day_block_bootstrap_delta(day_a, day_b, resamples=2000, seed=1):
    """Paired day-block bootstrap of  expectancy(A) - expectancy(B).

    day_x: {day: (sum_pnl, n_trades)}. Whole days are resampled together so intra-day correlation (many
    signals in one volatile hour) is not mistaken for independent evidence.
    Returns (observed_delta, p_value_that_delta<=0, ci_low, ci_high).
    """
    days = sorted(set(day_a) | set(day_b))
    if not days:
        return 0.0, 1.0, 0.0, 0.0

    def expectancy(sel, table):
        pnl = sum(table.get(d, (0.0, 0))[0] for d in sel)
        cnt = sum(table.get(d, (0.0, 0))[1] for d in sel)
        return pnl / cnt if cnt else 0.0

    observed = expectancy(days, day_a) - expectancy(days, day_b)
    rng = random.Random(seed)
    deltas = []
    for _ in range(resamples):
        sel = [days[rng.randrange(len(days))] for _ in days]
        deltas.append(expectancy(sel, day_a) - expectancy(sel, day_b))
    deltas.sort()
    p = sum(1 for d in deltas if d <= 0.0) / len(deltas)
    lo, hi = deltas[int(0.025 * len(deltas))], deltas[min(len(deltas) - 1, int(0.975 * len(deltas)))]
    return observed, p, lo, hi


def cusum_decline(results, target, slack=0.0, limit=4.0):
    """One-sided CUSUM for a falling win rate. Returns (alarm, statistic). Each trade contributes (target - outcome - slack)."""
    s = 0.0
    peak = 0.0
    for r in results:
        if r not in ("win", "loss"):
            continue
        s = max(0.0, s + (target - (1.0 if r == "win" else 0.0)) - slack)
        peak = max(peak, s)
    return s >= limit, round(s, 3)
