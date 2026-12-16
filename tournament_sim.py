"""Simulated tournament environment (OFFLINE ONLY: no broker, no scanner, no network, no money).

Scores a staking policy by what a tournament actually rewards — final rank and percentage return — not by win rate.
Outcomes come either from a win probability (Monte Carlo) or from a REAL chronological sequence of backtested
outcomes (block replay), so losing streaks are those the data actually produced.

The competing field is an ASSUMPTION (documented below). Real tournament fields, prize tables and fees differ;
check the live tournament before trusting any number from here.
"""
import bisect
import random
from dataclasses import replace

from tournament_policy import (TournamentConfig, apply_rebuy, new_state, next_stake, rebuy_advice, record_result)

# Assumed field (an ASSUMPTION, not data). Competitors play at coin-flip skill. Chain players reload freely
# (their rebuy money is not our concern), which is what produces the very large balances that top real
# leaderboards show; cautious players do not. Without free reloads the field busts and rank means nothing.
_FREE_RELOADS = dict(owner_authorized_spending=True, rebuy_cost=1.0, rebuy_budget=1e9, max_rebuys=60, rebuy_threshold=1.0)
DEFAULT_FIELD = (
    (0.35, TournamentConfig(style="fixed", fixed_stake=5.0), 0.50),
    (0.25, TournamentConfig(style="partial", partial_fraction=0.20, max_chain=99, bank_on_chain_complete=False, **_FREE_RELOADS), 0.50),
    (0.25, TournamentConfig(style="all_in", max_chain=4, bank_on_chain_complete=True, **_FREE_RELOADS), 0.50),
    (0.15, TournamentConfig(style="all_in", max_chain=6, bank_on_chain_complete=True, **_FREE_RELOADS), 0.50),
)


def bernoulli_outcomes(p_win, rng, draw_prob=0.0):
    while True:
        x = rng.random()
        yield "draw" if x < draw_prob else ("win" if rng.random() < p_win else "loss")


def replay_windows(outcomes, length, stride=None):
    """Consecutive windows of a real outcome sequence (each window is one simulated tournament)."""
    stride = stride or length
    for start in range(0, max(0, len(outcomes) - length + 1), stride):
        yield iter(outcomes[start:start + length])


def play(cfg, outcome_iter, max_trades):
    """Run one tournament. Rebuys happen only if the config authorizes them (owner-controlled budget)."""
    state = new_state(cfg)
    longest_loss = run = 0
    max_dd = 0.0
    for _ in range(max_trades):
        if rebuy_advice(cfg, state).allowed:
            apply_rebuy(cfg, state)
        stake = next_stake(cfg, state)
        if stake is None:
            if state.phase != "stopped":
                state.phase, state.stop_reason = "stopped", "no affordable stake"
            break
        try:
            outcome = next(outcome_iter)
        except StopIteration:
            break
        record_result(cfg, state, stake, outcome)
        run = run + 1 if outcome == "loss" else 0
        longest_loss = max(longest_loss, run)
        max_dd = max(max_dd, (state.peak - state.balance) / state.peak if state.peak else 0.0)
    return {"final": state.balance, "return_pct": (state.balance / cfg.start_balance - 1) * 100,
            "peak": state.peak, "rebuys": state.rebuys_used, "spent": state.money_spent,
            "trades": state.trades, "longest_loss_streak": longest_loss, "max_drawdown": max_dd,
            "chains": state.chains_completed, "stopped": state.phase == "stopped"}


def field_distribution(field, size, max_trades, rng):
    """Sorted final balances of `size` simulated competitors drawn from the weighted field mix."""
    weights = [w for w, _, _ in field]
    finals = []
    for _ in range(size):
        _, cfg, p = rng.choices(field, weights=weights)[0]
        finals.append(play(cfg, bernoulli_outcomes(p, rng), max_trades)["final"])
    return sorted(finals)


def rank_in_field(sorted_field, final, n_players):
    """Estimated 1-based rank of `final` among n_players (ties share the better rank)."""
    better = len(sorted_field) - bisect.bisect_right(sorted_field, final)
    return 1 + round(better / max(1, len(sorted_field)) * (n_players - 1))


def prize_for_rank(rank, n_players, entry_fee, pool_share=0.8, paid_fraction=0.10, decay=0.75):
    """Assumed prize table: pool = pool_share * fees, paid to the top `paid_fraction`, geometric decay."""
    paid = max(1, int(n_players * paid_fraction))
    if rank > paid:
        return 0.0
    weights = [decay ** i for i in range(paid)]
    return pool_share * entry_fee * n_players * weights[rank - 1] / sum(weights)


def evaluate(cfg, outcome_streams, field=DEFAULT_FIELD, n_players=300, max_trades=200,
             entry_fee=5.0, field_samples=2000, seed=1):
    """Evaluate `cfg` over many tournaments. outcome_streams: iterable of outcome iterators (one per tournament)."""
    rng = random.Random(seed)
    sorted_field = field_distribution(field, field_samples, max_trades, rng)
    runs = []
    for stream in outcome_streams:
        r = play(cfg, stream, max_trades)
        r["rank"] = rank_in_field(sorted_field, r["final"], n_players)
        r["prize"] = prize_for_rank(r["rank"], n_players, entry_fee)
        r["net_money"] = r["prize"] - entry_fee - r["spent"]
        runs.append(r)
    n = len(runs)
    if n == 0:
        raise ValueError("no tournaments to evaluate")
    srt = lambda key: sorted(r[key] for r in runs)
    pct = lambda frac: sum(1 for r in runs if r["rank"] <= max(1, int(n_players * frac))) / n
    med = lambda xs: xs[len(xs) // 2]
    return {
        "tournaments": n, "players": n_players, "trades_each": max_trades,
        "median_return_pct": round(med(srt("return_pct")), 1),
        "mean_return_pct": round(sum(r["return_pct"] for r in runs) / n, 1),
        "p_top1pct": round(pct(0.01), 4), "p_top5pct": round(pct(0.05), 4),
        "p_top10pct": round(pct(0.10), 4), "p_paid": round(sum(1 for r in runs if r["prize"] > 0) / n, 4),
        "p_bust": round(sum(1 for r in runs if r["final"] < cfg.min_stake) / n, 4),
        "median_rank": med(srt("rank")),
        "mean_spend_on_rebuys": round(sum(r["spent"] for r in runs) / n, 2),
        "mean_prize": round(sum(r["prize"] for r in runs) / n, 2),
        "expected_net_money": round(sum(r["net_money"] for r in runs) / n, 2),
        "worst_net_money": round(min(r["net_money"] for r in runs), 2),
        "median_max_drawdown": round(med(srt("max_drawdown")), 3),
        "median_longest_loss_streak": med(srt("longest_loss_streak")),
    }


def monte_carlo(cfg, p_win, tournaments=300, seed=1, **kwargs):
    rng = random.Random(seed + 7)
    streams = (bernoulli_outcomes(p_win, rng) for _ in range(tournaments))
    return evaluate(cfg, streams, seed=seed, **kwargs)


def replay(cfg, outcomes, seed=1, **kwargs):
    length = kwargs.get("max_trades", 200)
    return evaluate(cfg, replay_windows(list(outcomes), length), seed=seed, **kwargs)
