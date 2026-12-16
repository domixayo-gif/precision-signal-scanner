"""Tests for the offline tournament policy + simulator."""
import ast, os, random, unittest

import tournament_policy as tp
import tournament_sim as ts
from tournament_policy import TournamentConfig as Cfg

ROOT = os.path.dirname(os.path.abspath(__file__))


def run(cfg, outcomes):
    state, stakes = tp.new_state(cfg), []
    for o in outcomes:
        stake = tp.next_stake(cfg, state)
        if stake is None:
            break
        stakes.append(stake)
        tp.record_result(cfg, state, stake, o)
    return state, stakes


class PolicyTests(unittest.TestCase):
    def test_all_in_chain_compounds_exactly_and_banks_after_max_chain(self):
        cfg = Cfg(start_balance=200, payout=0.83, max_chain=3)
        state, stakes = run(cfg, ["win", "win", "win"])
        self.assertAlmostEqual(state.balance, round(200 * 1.83 ** 3, 0), delta=3)
        self.assertEqual(stakes[0], 200.0)
        self.assertEqual((state.phase, state.chains_completed), ("conservative", 1))
        self.assertLess(tp.next_stake(cfg, state), state.balance * 0.05)   # banked: small stake now

    def test_loss_resets_the_chain_and_never_raises_the_next_stake(self):
        cfg = Cfg(style="fixed", fixed_stake=2.0)
        _, stakes = run(cfg, ["loss", "loss", "loss", "win", "loss"])
        self.assertEqual(set(stakes), {2.0})                              # fixed stake never moves after losses
        cfg = Cfg(style="partial", partial_fraction=0.1, max_chain=99, bank_on_chain_complete=False)
        state, stakes = run(cfg, ["loss", "loss", "loss"])
        self.assertTrue(stakes[0] > stakes[1] > stakes[2])                # partial stakes SHRINK with the balance

    def test_target_balance_switches_to_conservative(self):
        cfg = Cfg(style="partial", partial_fraction=0.5, max_chain=99, bank_on_chain_complete=False, target_balance=250)
        state, _ = run(cfg, ["win", "win"])
        self.assertEqual(state.phase, "conservative")

    def test_default_config_never_allows_a_rebuy(self):
        cfg = Cfg()
        state = tp.new_state(cfg); state.balance = 0.5
        self.assertFalse(tp.rebuy_advice(cfg, state).allowed)
        with self.assertRaises(PermissionError):
            tp.apply_rebuy(cfg, state)

    def test_unauthorized_spending_flag_blocks_rebuys_even_with_a_budget(self):
        cfg = Cfg(owner_authorized_spending=False, rebuy_cost=5, max_rebuys=5, rebuy_budget=100, rebuy_threshold=50)
        state = tp.new_state(cfg); state.balance = 10
        self.assertFalse(tp.rebuy_advice(cfg, state).allowed)

    def test_rebuy_budget_is_a_hard_cap(self):
        cfg = Cfg(owner_authorized_spending=True, rebuy_cost=5, max_rebuys=100, rebuy_budget=12, rebuy_threshold=1)
        state = tp.new_state(cfg)
        for _ in range(5):
            state.balance = 0.0
            if tp.rebuy_advice(cfg, state).allowed:
                tp.apply_rebuy(cfg, state)
        self.assertEqual((state.rebuys_used, state.money_spent), (2, 10.0))   # a third would exceed 12

    def test_policy_stops_when_broke_without_authorized_rebuy(self):
        state, _ = run(Cfg(), ["loss"])
        self.assertEqual(state.phase, "stopped")
        self.assertIsNone(tp.next_stake(Cfg(), state))

    def test_stake_never_exceeds_balance_or_drops_below_minimum(self):
        cfg = Cfg(style="partial", partial_fraction=0.01, start_balance=50)
        state = tp.new_state(cfg)
        self.assertEqual(tp.next_stake(cfg, state), 1.0)                  # 1% of 50 = 0.5 -> floor at min stake
        state.balance = 1.4
        self.assertLessEqual(tp.next_stake(cfg, state), 1.4)

    def test_invalid_config_is_rejected(self):
        for bad in (Cfg(style="martingale"), Cfg(max_chain=0), Cfg(rebuy_cost=-1), Cfg(partial_fraction=2)):
            with self.assertRaises(ValueError):
                bad.validate()


class SimTests(unittest.TestCase):
    def test_play_is_deterministic_for_a_seed(self):
        a = ts.play(Cfg(max_chain=5), ts.bernoulli_outcomes(0.55, random.Random(3)), 100)
        b = ts.play(Cfg(max_chain=5), ts.bernoulli_outcomes(0.55, random.Random(3)), 100)
        self.assertEqual(a, b)

    def test_certain_wins_and_certain_losses(self):
        win = ts.play(Cfg(max_chain=4), iter(["win"] * 50), 50)
        self.assertGreater(win["final"], 200 * 1.83 ** 4 * 0.99)
        lose = ts.play(Cfg(), iter(["loss"] * 50), 50)
        self.assertTrue(lose["stopped"]); self.assertEqual(lose["spent"], 0.0)

    def test_money_spent_never_exceeds_the_budget(self):
        cfg = Cfg(max_chain=6, owner_authorized_spending=True, rebuy_cost=5, max_rebuys=50, rebuy_budget=40, rebuy_threshold=1)
        for seed in range(30):
            r = ts.play(cfg, ts.bernoulli_outcomes(0.5, random.Random(seed)), 300)
            self.assertLessEqual(r["spent"], 40.0)

    def test_replay_uses_the_real_sequence_in_order(self):
        seq = ["win", "loss", "win", "win", "loss", "loss"]
        windows = [list(w) for w in ts.replay_windows(seq, 3)]
        self.assertEqual(windows, [["win", "loss", "win"], ["win", "loss", "loss"]])

    def test_rank_and_prize_table(self):
        field = sorted([10, 20, 30, 40, 50])
        self.assertEqual(ts.rank_in_field(field, 60, 100), 1)
        self.assertEqual(ts.rank_in_field(field, 5, 100), 100)
        total = sum(ts.prize_for_rank(r, 100, 5) for r in range(1, 11))
        self.assertAlmostEqual(total, 0.8 * 5 * 100, places=6)            # the pool is paid out exactly once
        self.assertEqual(ts.prize_for_rank(11, 100, 5), 0.0)

    def test_evaluate_reports_rank_money_and_drawdown(self):
        r = ts.monte_carlo(Cfg(max_chain=5), 0.5, tournaments=40, max_trades=60, field_samples=300)
        for key in ("median_return_pct", "p_top10pct", "p_bust", "expected_net_money", "median_max_drawdown", "median_longest_loss_streak"):
            self.assertIn(key, r)
        self.assertLessEqual(r["expected_net_money"], r["mean_prize"])

    def test_chain_policy_beats_cautious_play_on_rank_but_not_for_free(self):
        rb = dict(owner_authorized_spending=True, rebuy_cost=5.0, max_rebuys=20, rebuy_budget=100.0, rebuy_threshold=1.0)
        kw = dict(tournaments=150, max_trades=150, field_samples=800)
        safe = ts.monte_carlo(Cfg(style="fixed", fixed_stake=2.0), 0.5, **kw)
        chain = ts.monte_carlo(Cfg(max_chain=7, **rb), 0.5, **kw)
        self.assertGreater(chain["p_top10pct"], safe["p_top10pct"])
        self.assertGreater(chain["mean_spend_on_rebuys"], 0)
        self.assertGreater(chain["p_bust"], safe["p_bust"])


class IsolationTests(unittest.TestCase):
    def test_tournament_modules_import_no_broker_or_network_code(self):
        banned = {"iqoptionapi", "requests", "socket", "urllib", "scanner", "supervisor"}
        for name in ("tournament_policy.py", "tournament_sim.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            roots = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots.add(node.module.split(".")[0])
            self.assertFalse(roots & banned, (name, roots & banned))

    def test_the_live_scanner_never_imports_tournament_staking_code(self):
        with open(os.path.join(ROOT, "scanner.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertFalse({"tournament_policy", "tournament_sim"} & imported)


if __name__ == "__main__":
    unittest.main()
