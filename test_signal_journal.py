import os
import tempfile
import unittest
from types import SimpleNamespace

from signal_journal import MAX_DECISIONS_PER_DAY, SignalJournal


class SignalJournalDurabilityTests(unittest.TestCase):
    def make_signal(self, asset="EURUSD", candle_time=1000):
        return {"strategy": "E", "asset": asset, "direction": "call", "candle_time": candle_time}

    def decision(self):
        return SimpleNamespace(expiry=2, reason="fixed", source="strategy_default", avoid=False)

    def record(self, journal, asset="EURUSD", candle_time=1000, now=1200):
        return journal.record_signal(self.make_signal(asset, candle_time), {"regime": "trend", "adx14": 24},
                                     self.decision(), 0.7, 100.0, "1m", now=now)

    def test_pending_signal_and_actual_order_result_survive_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "journal.json")
        first = SignalJournal(path, clock=lambda: 1200, expiries=(2,), max_per_hour=0)
        jid = self.record(first)
        first.mark_traded(jid, "order-1", 2, 1.0)
        first.record_trade_result("order-1", "WIN", 0.83)
        self.assertTrue(first.dirty)
        first.save()

        restored = SignalJournal(path, clock=lambda: 1200, expiries=(2,), max_per_hour=0)
        self.assertIn(jid, restored.pending)
        self.assertIn("order-1", restored.by_order)
        target = restored.pending[jid]["shadow"]["2"]["target_ts"]
        restored.observe("EURUSD", [{"from": target - 60, "close": 101.0}], now=target + 1)
        self.assertEqual(len(restored.rows), 1)
        restored.save()

        final = SignalJournal(path, clock=lambda: 1200, expiries=(2,), max_per_hour=0)
        self.assertEqual(final.rows[0]["trade"]["outcome"], "WIN")
        self.assertEqual(final.rows[0]["trade"]["net"], 0.83)
        self.assertEqual(final.rows[0]["shadow"]["2"], "win")

    def test_remote_shard_contains_pending_rows_and_restores_order_mapping(self):
        source = SignalJournal(os.path.join(tempfile.mkdtemp(), "source.json"), expiries=(2,), max_per_hour=0)
        jid = self.record(source)
        source.mark_traded(jid, "order-remote", 2, 1.0)
        shard = source.snapshot("1970-01-01")
        self.assertEqual(len(shard["pending"]), 1)

        restored = SignalJournal(os.path.join(tempfile.mkdtemp(), "dest.json"), expiries=(2,), max_per_hour=0)
        restored.merge_remote(shard)
        self.assertIn(jid, restored.pending)
        self.assertIn("order-remote", restored.by_order)

    def test_remote_trade_merge_keeps_known_order_id_when_filling_result(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        jid = self.record(journal)
        journal.mark_traded(jid, "order-local", 2, 1.0)
        remote = {"rows": [], "pending": [{
            "id": jid, "trade": {"outcome": "WIN", "net": 0.83},
        }], "decisions": []}
        journal.merge_remote(remote)
        trade = journal.get_row(jid)["trade"]
        self.assertEqual(trade["order_id"], "order-local")
        self.assertEqual(trade["expiry"], 2)
        self.assertEqual(trade["stake"], 1.0)
        self.assertEqual((trade["outcome"], trade["net"]), ("WIN", 0.83))
        self.assertIn("order-local", journal.by_order)

    def test_scan_decisions_are_deduplicated_persisted_and_restored(self):
        path = os.path.join(tempfile.mkdtemp(), "journal.json")
        journal = SignalJournal(path, clock=lambda: 1200, expiries=(2,), max_per_hour=0)
        decision = {"ts": 1200, "strategy": "E", "asset": "EURUSD", "status": "rejected",
                    "reason": "EMA trend conflict", "direction": "put", "candle_time": 1140}
        self.assertTrue(journal.record_decision(decision))
        self.assertFalse(journal.record_decision(decision))
        shard = journal.snapshot("1970-01-01")
        self.assertEqual(len(shard["decisions"]), 1)
        journal.save()
        restored = SignalJournal(path, clock=lambda: 1200, expiries=(2,), max_per_hour=0)
        self.assertEqual(restored.snapshot("1970-01-01")["decisions"][0]["reason"], "EMA trend conflict")

    def test_scan_decision_history_is_bounded_per_day(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        for i in range(MAX_DECISIONS_PER_DAY + 1):
            journal.record_decision({"ts": 1200 + i, "strategy": "E", "asset": f"A{i}",
                                     "status": "rejected", "reason": "no setup", "candle_time": i})
        self.assertEqual(len(journal.snapshot("1970-01-01")["decisions"]), MAX_DECISIONS_PER_DAY)

    def test_remote_decisions_merge_without_duplicate_ids(self):
        source = SignalJournal(os.path.join(tempfile.mkdtemp(), "source.json"), expiries=(2,), max_per_hour=0)
        decision = {"ts": 1200, "strategy": "E", "asset": "GBPUSD", "status": "queued_for_execution",
                    "reason": "", "direction": "call", "candle_time": 1140}
        source.record_decision(decision)
        shard = source.snapshot("1970-01-01")
        restored = SignalJournal(os.path.join(tempfile.mkdtemp(), "dest.json"), expiries=(2,), max_per_hour=0)
        restored.merge_remote(shard)
        restored.merge_remote(shard)
        self.assertEqual(len(restored.snapshot("1970-01-01")["decisions"]), 1)

    def test_hourly_signal_cap_survives_local_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "journal.json")
        first = SignalJournal(path, clock=lambda: 1800, expiries=(2,), max_per_hour=1)
        self.assertIsNotNone(self.record(first, "EURUSD", 1000, 1800))
        first.save()
        restored = SignalJournal(path, clock=lambda: 1800, expiries=(2,), max_per_hour=1)
        self.assertIsNone(self.record(restored, "GBPUSD", 2000, 1800))

    def test_auto_eligible_signal_can_bypass_the_non_execution_journal_cap(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=1)
        self.assertIsNotNone(self.record(journal, "EURUSD", 1000, 1800))
        forced = journal.record_signal(self.make_signal("GBPUSD", 2000), {}, self.decision(), 0.5, 1.1, "1m",
                                       now=1800, force=True)
        self.assertIsNotNone(forced)
        self.assertEqual(len(journal.pending), 2)

    def test_snapshot_is_detached_from_mutable_pending_rows(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        jid = self.record(journal)
        snapshot = journal.snapshot()
        journal.pending[jid]["trade"] = {"order_id": "changed-after-snapshot"}
        self.assertIsNone(snapshot["pending"][0]["trade"])

    def test_recording_a_signal_marks_journal_dirty_immediately(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        self.assertFalse(journal.dirty)
        self.record(journal)
        self.assertTrue(journal.dirty)


if __name__ == "__main__":
    unittest.main()
