import csv
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from learning import production_replay


def candles(start=1_700_000_000, count=4):
    return [{"from": start + i * 60, "open": 1.0 + i * .001, "high": 1.01 + i * .001,
             "low": .99 + i * .001, "close": 1.0 + i * .001} for i in range(count)]


class ProductionReplayTests(unittest.TestCase):
    def test_validates_complete_ohlc_series_and_hashes_it(self):
        result = production_replay.validate_candles(candles())
        self.assertTrue(result["valid"])
        self.assertEqual(result["count"], 4)
        self.assertEqual(len(result["sha256"]), 64)

    def test_rejects_duplicate_timestamps(self):
        rows = candles()
        rows[2]["from"] = rows[1]["from"]
        self.assertIn("duplicate", production_replay.validate_candles(rows)["reason"])

    def test_records_missing_minutes_without_rejecting_other_complete_sessions(self):
        rows = candles()
        rows.pop(2)
        result = production_replay.validate_candles(rows)
        self.assertTrue(result["valid"])
        self.assertEqual(result["gap_count"], 1)
        self.assertEqual(result["gaps"][0]["missing_minutes"], 1)

    def test_rejects_unordered_source_rows(self):
        rows = candles()
        rows[2], rows[1] = rows[1], rows[2]
        self.assertIn("strictly increasing", production_replay.validate_candles(rows)["reason"])

    def test_rejects_invalid_ohlc_ranges(self):
        rows = candles()
        rows[0]["high"] = 0.5
        self.assertIn("invalid OHLC", production_replay.validate_candles(rows)["reason"])

    def test_separates_regular_and_otc_and_runs_all_production_strategies(self):
        assets = {"EURUSD": candles(), "EURUSD-OTC": candles(start=1_700_100_000)}
        data = SimpleNamespace(candles=assets)
        calls = []
        def fake_replay(strategy, asset, rows, expiries, diagnostics):
            calls.append((strategy, asset, tuple(expiries)))
            diagnostics.update({"signals_emitted": 1, "no_signal": 0, "rejections": {}})
            return [{"strategy": strategy, "asset": asset, "ts": rows[0]["from"] + 60,
                     "direction": "call", "regime": "trend", "shadow": {2: {"result": "win", "end_ts": rows[0]["from"] + 180}}}]
        def fake_observations(signals, expiries, exposure):
            return [{"strategy": s["strategy"], "asset": s["asset"], "expiry": 2, "result": "win"} for s in signals]
        with mock.patch.object(production_replay.backtest, "replay", side_effect=fake_replay), \
             mock.patch.object(production_replay.backtest, "to_observations", side_effect=fake_observations):
            result = production_replay.replay_production(data)
        self.assertEqual({x[0] for x in calls}, {"B", "M", "E", "F"})
        self.assertEqual(len(calls), 8)
        self.assertEqual(result["evidence_type"], "historical_production_strategy_replay_not_broker_confirmed")
        self.assertEqual(result["strategies"]["E"]["markets"]["REGULAR"]["2"]["n"], 1)
        self.assertEqual(result["strategies"]["E"]["markets"]["OTC"]["2"]["n"], 1)

    def test_invalid_asset_is_excluded_and_reported(self):
        rows = candles()
        rows[2]["from"] = rows[1]["from"]
        data = SimpleNamespace(candles={"BROKEN": rows})
        with mock.patch.object(production_replay.backtest, "replay") as replay:
            result = production_replay.replay_production(data)
        replay.assert_not_called()
        self.assertIn("BROKEN", result["rejected_assets"])
        self.assertEqual(result["valid_assets"], {})

    def test_manifest_records_file_hash_and_validation(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "EURUSD.csv")
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["from", "open", "high", "low", "close"])
            writer.writeheader()
            writer.writerows(candles())
        manifest = production_replay.write_manifest(folder, os.path.join(folder, "manifest.json"))
        self.assertTrue(manifest["files"][0]["validation"]["valid"])
        self.assertEqual(manifest["files"][0]["market"], "REGULAR")
        self.assertEqual(len(manifest["files"][0]["file_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
