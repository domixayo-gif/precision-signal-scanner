import unittest

from learning.fair_comparison import common_windows, compare_strategies, _split_one


class FairComparisonTests(unittest.TestCase):
    def test_common_windows_use_intersection_of_asset_dates_by_market_type(self):
        metadata = {
            "EURUSD": {"start_ts": 100, "end_ts": 1000},
            "GBPUSD": {"start_ts": 200, "end_ts": 900},
            "EURUSD-OTC": {"start_ts": 50, "end_ts": 800},
            "GBPUSD-OTC": {"start_ts": 150, "end_ts": 700},
        }
        windows = common_windows(metadata)
        self.assertEqual(windows["REGULAR"]["start_ts"], 200)
        self.assertEqual(windows["REGULAR"]["end_ts"], 960)
        self.assertEqual(windows["OTC"]["start_ts"], 150)
        self.assertEqual(windows["OTC"]["end_ts"], 760)

    def test_split_purges_boundary_crossing_trades(self):
        signals = [
            {"asset": "EURUSD", "ts": 1100, "shadow": {2: {"result": "win", "end_ts": 1200}}},
            {"asset": "EURUSD", "ts": 1400, "shadow": {2: {"result": "loss", "end_ts": 1500}}},
            {"asset": "EURUSD", "ts": 1610, "shadow": {2: {"result": "win", "end_ts": 1700}}},
            {"asset": "EURUSD", "ts": 1810, "shadow": {2: {"result": "loss", "end_ts": 1900}}},
            {"asset": "EURUSD", "ts": 1550, "shadow": {2: {"result": "win", "end_ts": 1650}}},
        ]
        result = _split_one(signals, 2, 1000, 2000)
        self.assertEqual(result["train"], ["win", "loss"])
        self.assertEqual(result["validation"], ["win"])
        self.assertEqual(result["holdout"], ["loss"])
        self.assertEqual(result["purged_boundary_or_range"], 1)

    def test_multiple_testing_adjustment_covers_both_regular_and_otc_families(self):
        metadata = {
            "EURUSD": {"start_ts": 1000, "end_ts": 2000},
            "EURUSD-OTC": {"start_ts": 1000, "end_ts": 2000},
        }
        result = compare_strategies({s: [] for s in ("B", "M", "E", "F")}, metadata, payout=0.83)
        self.assertEqual(result["tests_adjusted_for"], 32)
        self.assertEqual(result["markets"]["REGULAR"]["strategies"]["E"]["expiries"]["2"]["holdout_luck"]["tests_adjusted_for"], 32)
        self.assertEqual(result["markets"]["OTC"]["strategies"]["E"]["expiries"]["2"]["holdout_luck"]["tests_adjusted_for"], 32)

    def test_reports_no_trade_days_in_each_split(self):
        day = 86400
        signals = [
            {"asset": "EURUSD", "ts": day, "shadow": {2: {"result": "win", "end_ts": day + 120}}},
            {"asset": "EURUSD", "ts": 6 * day + 100, "shadow": {2: {"result": "loss", "end_ts": 6 * day + 220}}},
            {"asset": "EURUSD", "ts": 9 * day + 100, "shadow": {2: {"result": "win", "end_ts": 9 * day + 220}}},
        ]
        result = _split_one(signals, 2, 0, 10 * day)
        self.assertEqual(result["coverage"]["train"]["no_trade_days"], 5)
        self.assertEqual(result["coverage"]["validation"]["no_trade_days"], 1)
        self.assertEqual(result["coverage"]["holdout"]["no_trade_days"], 1)

    def test_multiple_testing_adjustment_includes_both_market_classes(self):
        metadata = {"EURUSD": {"start_ts": 1000, "end_ts": 2000},
                    "EURUSD-OTC": {"start_ts": 1000, "end_ts": 2000}}
        signals = {"E": [{"asset": "EURUSD", "ts": 1810, "shadow": {2: {"result": "win", "end_ts": 1900}}},
                         {"asset": "EURUSD-OTC", "ts": 1810, "shadow": {2: {"result": "loss", "end_ts": 1900}}}]}
        result = compare_strategies(signals, metadata, payout=0.83)
        self.assertEqual(result["tests_adjusted_for"], 96)
        self.assertEqual(result["markets"]["REGULAR"]["strategies"]["E"]["expiries"]["2"]["holdout_luck"]["tests_adjusted_for"], 96)
        self.assertEqual(result["markets"]["OTC"]["strategies"]["E"]["expiries"]["2"]["holdout_luck"]["tests_adjusted_for"], 96)

    def test_all_strategies_are_compared_with_multiple_testing_adjustment(self):
        metadata = {"EURUSD": {"start_ts": 1000, "end_ts": 2000}}
        signals = [{"asset": "EURUSD", "ts": 1810, "regime": "trend", "shadow": {2: {"result": "win", "end_ts": 1900}}}]
        all_signals = {s: signals if s == "E" else [] for s in ("B", "M", "E", "F")}
        result = compare_strategies(all_signals, metadata, payout=0.83)
        self.assertEqual(result["tests_adjusted_for"], 48)
        e = result["markets"]["REGULAR"]["strategies"]["E"]["expiries"]["2"]
        self.assertEqual(e["holdout"]["n"], 1)
        self.assertEqual(e["holdout_luck"]["tests_adjusted_for"], 48)
        self.assertEqual(e["by_regime"]["holdout"]["trend"]["n"], 1)
        self.assertIn("0.7", e["payout_sensitivity"])
        self.assertEqual(e["payout_sensitivity"]["0.7"]["summary"]["n"], 1)
        self.assertEqual(e["payout_sensitivity"]["0.7"]["luck"]["tests_adjusted_for"], 48)


if __name__ == "__main__":
    unittest.main()
