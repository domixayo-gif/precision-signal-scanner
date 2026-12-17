"""Z-score reversion (former Strategy E, now research-only): signal maths, causality, retirement from the scanner, backtest wiring."""
import os, random, statistics, sys, tempfile, time, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())

import backtest
import zscore_strategy as zs

START = 1700000040 - 1700000040 % 60


def candles(closes, start=START):
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        out.append({"from": start + 60 * k, "open": prev, "close": c, "high": max(prev, c) + 1e-5, "low": min(prev, c) - 1e-5})
        prev = c
    return out


def flat_then(last, n=45, base=1.1, wiggle=1e-4, start=START):
    closes = [base + wiggle * (1 if i % 2 else -1) for i in range(n - 1)]
    return candles(closes + [last], start=start)


class SignalMathTests(unittest.TestCase):
    def test_zscore_matches_the_statistics_module(self):
        rnd = random.Random(4)
        closes = [1.1 + rnd.gauss(0, 1e-3) for _ in range(15)]
        self.assertAlmostEqual(zs.zscore(closes), (closes[-1] - statistics.mean(closes)) / statistics.stdev(closes), places=12)

    def test_extreme_high_is_put_and_extreme_low_is_call(self):
        up, _ = zs.calculate_signal("EURUSD", flat_then(1.1 + 0.01))
        dn, _ = zs.calculate_signal("EURUSD", flat_then(1.1 - 0.01))
        self.assertEqual((up["direction"], dn["direction"]), ("put", "call"))
        self.assertGreaterEqual(up["zscore"], 3.0); self.assertLessEqual(dn["zscore"], -3.0)

    def test_threshold_is_respected(self):
        sig, reason = zs.calculate_signal("EURUSD", flat_then(1.1 + 1.5e-4))
        self.assertIsNone(sig); self.assertIn("inside", reason)

    def test_candle_time_is_the_close_of_the_latest_closed_candle(self):
        data = flat_then(1.12)
        sig, _ = zs.calculate_signal("X", data)
        self.assertEqual(sig["candle_time"], data[-1]["from"] + 60)
        self.assertEqual((sig["expiry_minutes"], sig["signal_only"], sig["lookback"]), (5, True, 15))

    def test_slow_markets_are_skipped(self):
        slow = candles([1.1 + 1e-6 * (i % 3) for i in range(44)] + [1.1 + 5e-5])      # tiny moves, then a 3-sigma blip
        # a window this quiet has a huge z but the market is slow: no trade
        sig, reason = zs.calculate_signal("X", slow)
        self.assertIsNone(sig); self.assertTrue("slow" in reason or "inside" in reason or "flat" in reason, reason)
        self.assertEqual(zs.calculate_signal("X", flat_then(1.12))[0]["tempo"] in ("fast", "normal"), True)

    def test_bad_data_never_produces_a_signal(self):
        good = flat_then(1.12)
        self.assertIsNone(zs.calculate_signal("X", good[:30])[0])
        self.assertIsNone(zs.calculate_signal("X", None)[0])
        flat = candles([1.1] * 45)
        self.assertIn("flat", zs.calculate_signal("X", flat)[1])
        nan = [dict(c) for c in good]; nan[-3]["close"] = float("nan")
        self.assertIsNone(zs.calculate_signal("X", nan)[0])
        gap = [dict(c) for c in good]; gap[-5]["from"] += 60
        self.assertIn("gap", zs.calculate_signal("X", gap)[1])
        self.assertIsNone(zs.calculate_signal("X", [{"close": 1}] * 45)[0])

    def test_only_the_last_fifteen_candles_matter_and_the_future_cannot_change_a_signal(self):
        data = flat_then(1.12, n=70)
        a, _ = zs.calculate_signal("X", data)
        scrambled = [dict(c, close=c["close"] * 1.0001) for c in data[:20]] + data[20:]
        b = zs.calculate_signal("X", scrambled)[0]
        self.assertEqual((a["direction"], a["zscore"], a["candle_time"]), (b["direction"], b["zscore"], b["candle_time"]))   # z uses only the last 15
        longer = data + candles([2.0] * 5, start=data[-1]["from"] + 60)
        self.assertEqual(a, zs.calculate_signal("X", longer[:len(data)])[0])


class RetiredFromScannerTests(unittest.TestCase):
    """Strategy E (z-score reversion) is research-only: it is no longer reachable from the live scanner."""
    def setUp(self):
        import scanner
        self.sc = scanner

    def test_e_is_not_a_scanner_strategy(self):
        self.assertNotIn("E", self.sc.STRATEGY_SETTINGS)
        self.assertEqual(self.sc.ACTIVE_STRATEGY, "M")
        self.assertIsNone(self.sc.parse_strategy_command("E"))
        self.assertIsNone(self.sc.parse_strategy_command("ZSCORE"))
        self.assertFalse(hasattr(self.sc, "calculate_zscore_signal"))

    def test_no_tournament_text_in_active_scanner_source(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scanner.py"), encoding="utf-8").read().lower()
        # the only allowed mention is the retirement comment
        self.assertEqual(text.count("tournament"), 1)

    def test_execute_signal_ignores_a_stray_e_signal(self):
        sc = self.sc
        sc.AUTO_MODE = True
        broker = mock.MagicMock()
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": int(time.time()), "generation": sc.STRATEGY_GENERATION}
        with mock.patch.object(sc, "IQ", broker):
            self.assertFalse(sc.execute_signal(sig))
        self.assertEqual(broker.method_calls, [])
        sc.AUTO_MODE = False


class BacktestWiringTests(unittest.TestCase):
    def test_replay_runs_the_real_strategy_e_with_no_lookahead(self):
        rnd, price, data = random.Random(8), 1.1, []
        for k in range(6000):
            o = price; c = o + rnd.gauss(0, 1e-4) + (rnd.choice((-1, 1)) * 8e-4 if rnd.random() < 0.01 else 0.0)
            data.append({"from": START + 60 * k, "open": o, "close": c, "high": max(o, c) + 3e-5, "low": min(o, c) - 3e-5}); price = c
        sigs = backtest.replay("E", "X", data)
        self.assertGreater(len(sigs), 10)
        base = [(s["ts"], s["direction"]) for s in backtest.replay("E", "X", data, end_index=4000)]
        tampered = data[:4001] + [dict(c, close=c["close"] * 2, open=c["open"] * 2, high=c["high"] * 2, low=c["low"] * 2) for c in data[4001:]]
        self.assertEqual(base, [(s["ts"], s["direction"]) for s in backtest.replay("E", "X", tampered, end_index=4000)])
        obs = backtest.to_observations(sigs)
        wr = [o["result"] for o in obs if o["expiry"] == 5]
        self.assertAlmostEqual(wr.count("win") / max(1, wr.count("win") + wr.count("loss")), 0.5, delta=0.12)


if __name__ == "__main__":
    unittest.main()
