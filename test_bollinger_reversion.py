import unittest
from bollinger_reversion import bollinger, calculate_signal, rsi_wilder


def bars(closes, start=1_700_000_100):
    start -= start % 300
    out = []
    for i, c in enumerate(closes):
        out.append({"from": start + 300 * i, "open": c, "high": c * 1.0001, "low": c * 0.9999, "close": c})
    return out


FLAT = [1.1000 + 0.0002 * ((i % 4) - 1.5) for i in range(70)]


class BollingerReversionTests(unittest.TestCase):
    def test_oversold_extreme_is_a_call(self):
        closes = FLAT[:-1] + [1.0900]
        signal, reason = calculate_signal("EURUSD", [], 60, bars(closes))
        self.assertEqual(reason, "")
        self.assertEqual(signal["direction"], "call")
        self.assertEqual(signal["candle_time"], bars(closes)[-1]["from"] + 300)

    def test_overbought_extreme_is_a_put(self):
        signal, _ = calculate_signal("EURUSD", [], 60, bars(FLAT[:-1] + [1.1100]))
        self.assertEqual(signal["direction"], "put")

    def test_quiet_market_gives_no_signal(self):
        signal, reason = calculate_signal("EURUSD", [], 60, bars(FLAT))
        self.assertIsNone(signal)
        self.assertTrue(reason)

    def test_otc_pairs_are_refused(self):
        signal, reason = calculate_signal("EURUSD-OTC", [], 60, bars(FLAT[:-1] + [1.09]))
        self.assertIsNone(signal)
        self.assertIn("OTC", reason)

    def test_gap_and_short_history_are_refused(self):
        data = bars(FLAT[:-1] + [1.09])
        del data[-5]
        self.assertIsNone(calculate_signal("EURUSD", [], 60, data)[0])
        self.assertIsNone(calculate_signal("EURUSD", [], 60, data[:20])[0])

    def test_indicator_values(self):
        mean, lower, upper = bollinger([1.0] * 19 + [2.0])
        self.assertAlmostEqual(mean, 1.05)
        self.assertGreater(upper, mean)
        self.assertLess(lower, mean)
        self.assertEqual(rsi_wilder([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]), 100.0)


if __name__ == "__main__":
    unittest.main()
