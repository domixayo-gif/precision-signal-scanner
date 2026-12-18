import unittest
from unittest import mock

import backtest
from order_expiry import calculate_raw_expiry


def make_candles(count=700, start=1_700_000_040):
    return [{"from": start + i * 60, "open": 1.1 + i * 0.0001, "high": 1.101 + i * 0.0001,
             "low": 1.099 + i * 0.0001, "close": 1.1 + i * 0.0001} for i in range(count)]


class ProductionBacktestTimingTests(unittest.TestCase):
    def test_only_complete_five_minute_bars_are_aggregated(self):
        rows = make_candles(12)
        bars = backtest.aggregate_5m(rows)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0]["from"] % 300, 0)
        self.assertEqual(bars[1]["from"] - bars[0]["from"], 300)

    def test_production_replay_uses_only_completed_five_minute_bars(self):
        rows = make_candles()
        seen = {}
        def evaluate(strategy, asset, w1, w5):
            seen["latest_5m"] = w5[-1]["from"] if w5 else None
            return {"direction": "call", "candle_time": w1[-1]["from"]}, ""
        with mock.patch.object(backtest, "_evaluate", side_effect=evaluate):
            signals = backtest.replay("E", "EURUSD", rows, expiries=(2,), start_index=300, end_index=301)
        self.assertEqual(len(signals), 1)
        close_ts = rows[300]["from"] + 60
        self.assertIsNotNone(seen["latest_5m"])
        self.assertLessEqual(seen["latest_5m"] + 300, close_ts)

    def test_replay_skips_indicator_windows_crossing_a_missing_candle(self):
        rows = make_candles()
        del rows[310]
        calls = []
        def evaluate(strategy, asset, w1, w5):
            calls.append(w1[-1]["from"])
            return {"direction": "call", "candle_time": w1[-1]["from"]}, ""
        with mock.patch.object(backtest, "_evaluate", side_effect=evaluate):
            backtest.replay("E", "EURUSD", rows, expiries=(2,), start_index=300, end_index=312)
        # The 300-bar indicator window is valid until the missing bar enters it; it must then be purged.
        self.assertEqual(len(calls), 10)

    def test_entry_delay_expiry_and_exit_candle_match_broker_timestamp_rule(self):
        rows = make_candles()
        def evaluate(strategy, asset, w1, w5):
            return {"direction": "call", "candle_time": w1[-1]["from"]}, ""
        with mock.patch.object(backtest, "_evaluate", side_effect=evaluate):
            signals = backtest.replay("E", "EURUSD", rows, expiries=(2,), start_index=300, end_index=301)
        signal = signals[0]
        expected_entry_ts = rows[300]["from"] + 60 + backtest.ENTRY_DELAY
        expected_expiry = calculate_raw_expiry(expected_entry_ts, 2)
        self.assertEqual(signal["ts"], expected_entry_ts)
        self.assertEqual(signal["shadow"][2]["end_ts"], expected_expiry)
        exit_candle = next(c for c in rows if c["from"] == expected_expiry - 60)
        self.assertEqual(signal["shadow"][2]["result"],
                         "win" if exit_candle["close"] > rows[301]["open"] else "loss")

    def test_replay_diagnostics_count_rejected_signal_reasons(self):
        rows = make_candles()
        diagnostics = {}
        with mock.patch.object(backtest, "_evaluate", return_value=(None, "trend filter rejected")):
            signals = backtest.replay("E", "EURUSD", rows, expiries=(2,), start_index=300, end_index=304,
                                      diagnostics=diagnostics)
        self.assertEqual(signals, [])
        self.assertEqual(diagnostics["no_signal"], 4)
        self.assertEqual(diagnostics["rejections"]["trend filter rejected"], 4)
        self.assertEqual(diagnostics["signals_emitted"], 0)

    def test_exposure_limits_one_per_asset_and_three_open(self):
        base = 1_700_000_000
        signals = [
            {"asset": "A", "ts": base, "shadow": {2: {"end_ts": base + 120, "result": "win"}}},
            {"asset": "A", "ts": base + 1, "shadow": {2: {"end_ts": base + 121, "result": "loss"}}},
            {"asset": "B", "ts": base + 2, "shadow": {2: {"end_ts": base + 122, "result": "win"}}},
            {"asset": "C", "ts": base + 3, "shadow": {2: {"end_ts": base + 123, "result": "loss"}}},
            {"asset": "D", "ts": base + 4, "shadow": {2: {"end_ts": base + 124, "result": "win"}}},
        ]
        kept = backtest.apply_exposure(signals, 2, max_open=3)
        self.assertEqual([x["asset"] for x in kept], ["A", "B", "C"])


if __name__ == "__main__":
    unittest.main()
