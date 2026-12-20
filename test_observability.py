import unittest
from datetime import datetime, timezone

from learning.observability import build_observability_report


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        self.batches = [
            {"batch": 1, "status": "closed", "trades": [
                {"order_id": "o1", "journal_id": "j1", "state": "won", "profit": 0.75, "stake": 1.0,
                 "strategy": "E", "asset": "EURUSD-OTC", "direction": "call", "expiry": 2,
                 "hour": 10, "regime": "trend", "reserved_at": "2026-12-18T10:00:00Z",
                 "settled_at": "2026-12-18T10:02:00Z"},
                {"order_id": "o2", "journal_id": "j2", "state": "lost", "profit": -1.0, "stake": 1.0,
                 "strategy": "E", "asset": "GBPUSD", "direction": "put", "expiry": 2,
                 "hour": 11, "regime": "range", "reserved_at": "2026-12-18T11:00:00Z",
                 "settled_at": "2026-12-18T11:02:00Z"},
            ]},
            {"batch": 2, "status": "running", "trades": [
                {"order_id": "o3", "journal_id": "j3", "state": "won", "profit": 0.83, "stake": 1.0,
                 "strategy": "M", "asset": "EURUSD", "direction": "call", "expiry": 1},
            ]},
        ]
        self.journal = [
            {"id": "j1", "ts": 1_797_600_000, "strategy": "E", "asset": "EURUSD-OTC", "direction": "call",
             "regime": "trend", "trade": {"order_id": "o1", "expiry": 2, "outcome": "WIN", "net": 0.75}},
            {"id": "j2", "ts": 1_797_603_600, "strategy": "E", "asset": "GBPUSD", "direction": "put",
             "regime": "range", "trade": {"order_id": "o2", "expiry": 2, "outcome": "LOSS", "net": -1.0}},
        ]

    def test_only_closed_broker_archives_are_used_and_breakdowns_are_available(self):
        report = build_observability_report(self.batches, self.journal, now=self.now)
        self.assertEqual(report["broker_confirmed"]["n"], 2)
        self.assertAlmostEqual(report["broker_confirmed"]["net"], -0.25)
        self.assertEqual(report["breakdowns"]["market_type"]["OTC"]["n"], 1)
        self.assertEqual(report["breakdowns"]["direction"]["put"]["n"], 1)
        self.assertEqual(report["breakdowns"]["expiry_minutes"]["2"]["n"], 2)
        self.assertEqual(report["data_quality"]["journal_link_coverage"], 1.0)

    def test_fresh_status_is_marked_fresh_and_contains_no_secret_fields(self):
        status = {"updated_utc": "2026-12-18T11:55:00Z", "account": "PRACTICE (DEMO)",
                  "practice_verified_by_broker": True, "auto_mode": True,
                  "orders": {"accepted": 3, "unknown": 0}, "last_scan": {"decisions": [{"asset": "EURUSD", "status": "rejected", "reason": "trend filter"}]}, "secret": "do-not-copy"}
        report = build_observability_report(self.batches, self.journal, status, self.now)
        self.assertEqual(report["status_freshness"]["freshness"], "fresh")
        self.assertNotIn("secret", report["last_known_status"])
        self.assertEqual(report["last_known_status"]["last_scan"]["decisions"][0]["reason"], "trend filter")

    def test_old_status_is_explicitly_stale_not_current(self):
        status = {"updated_utc": "2026-12-17T20:09:43Z", "auto_mode": True}
        report = build_observability_report(self.batches, self.journal, status, self.now)
        self.assertEqual(report["status_freshness"]["freshness"], "stale")
        self.assertIn("historical only", report["warning"])

    def test_persisted_scan_decisions_are_summarised_separately(self):
        decisions = [
            {"id": "1", "ts": 100, "strategy": "E", "asset": "EURUSD", "status": "rejected", "reason": "trend conflict"},
            {"id": "2", "ts": 101, "strategy": "E", "asset": "GBPUSD", "status": "queued_for_execution", "reason": ""},
        ]
        report = build_observability_report(self.batches, self.journal, now=self.now, scan_decisions=decisions)
        history = report["scan_decision_history"]
        self.assertEqual(history["total"], 2)
        self.assertEqual(history["analysis_limit"], 50000)
        self.assertEqual(history["by_status"]["rejected"], 1)
        self.assertEqual(history["top_rejection_reasons"]["trend conflict"], 1)
        self.assertEqual(history["recent"][-1]["asset"], "GBPUSD")

    def test_missing_order_ids_are_visible_as_data_quality_failures(self):
        batch = {"batch": 9, "status": "closed", "trades": [
            {"journal_id": "", "state": "won", "profit": 0.75, "strategy": "E"},
        ]}
        report = build_observability_report([batch], self.journal, now=self.now)
        self.assertEqual(report["data_quality"]["missing_broker_order_id"], 1)
        self.assertEqual(report["data_quality"]["missing_journal_id"], 1)
        self.assertEqual(report["data_quality"]["journal_link_coverage"], 0.0)

    def test_missing_stake_does_not_produce_partial_per_stake_metrics(self):
        batch = {"batch": 10, "status": "closed", "trades": [
            {"order_id": "o1", "journal_id": "j1", "state": "won", "profit": 0.75,
             "stake": 0, "strategy": "E"},
        ]}
        report = build_observability_report([batch], self.journal, now=self.now)
        self.assertEqual(report["data_quality"]["missing_or_invalid_stake"], 1)
        self.assertIsNone(report["broker_confirmed"]["avg_stake"])
        self.assertIsNone(report["broker_confirmed"]["realised_net_per_stake"])

    def test_missing_status_is_unavailable_not_guessed(self):
        report = build_observability_report(self.batches, self.journal, None, self.now)
        self.assertEqual(report["status_freshness"]["availability"], "unavailable")
        self.assertIsNone(report["last_known_status"])


if __name__ == "__main__":
    unittest.main()
