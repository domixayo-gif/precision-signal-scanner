import json
import os
import tempfile
import unittest

from journal_persistence import publish_shards
from signal_journal import SignalJournal


class Decision:
    expiry = 2
    reason = "test"
    source = "test"
    avoid = False


class VersionedJournalStore:
    def __init__(self, data=None):
        self.data = data
        self.version = "v1" if data is not None else None
        self.mutate_before_save = False

    def load_with_version(self):
        return (json.loads(json.dumps(self.data)) if self.data is not None else None), self.version

    def save(self, data, expected_sha=None):
        if self.mutate_before_save:
            self.mutate_before_save = False
            self.version = "external-v2"
            raise RuntimeError("shared state file changed since it was read")
        if expected_sha != self.version:
            raise RuntimeError("shared state file changed since it was read")
        self.data = json.loads(json.dumps(data))
        self.version = "v2" if self.version == "v1" else "v3"
        return True


def record(journal, asset, seq):
    signal = {"strategy": "E", "asset": asset, "direction": "call", "candle_time": 1_800_000_000 + seq}
    return journal.record_signal(signal, {"regime": "trend"}, Decision(), 0.8, 1.1, "1m",
                                  now=1_800_000_000 + seq, force=True)


class JournalPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def journal(self, name):
        return SignalJournal(os.path.join(self.root, name + ".json"), clock=lambda: 1_800_000_000)

    def test_remote_rows_are_merged_before_versioned_shard_is_written(self):
        local, remote = self.journal("local"), self.journal("remote")
        record(local, "EURUSD", 1)
        record(remote, "GBPUSD", 2)
        store = VersionedJournalStore(remote.snapshot())
        publish_shards(local, [("2027-01-15", store)])
        ids = {row["asset"] for row in store.data["pending"]}
        self.assertEqual(ids, {"EURUSD", "GBPUSD"})
        with open(local.path, encoding="utf-8") as handle:
            persisted = json.load(handle)
        self.assertEqual({row["asset"] for row in persisted["pending"]}, {"EURUSD", "GBPUSD"})
        self.assertFalse(local.dirty)

    def test_decision_only_shard_is_published(self):
        local = self.journal("decisions")
        local.record_decision({"ts": 1_800_000_000, "strategy": "E", "asset": "EURUSD",
                               "status": "rejected", "reason": "trend conflict"})
        store = VersionedJournalStore()
        publish_shards(local, [("2027-01-15", store)])
        self.assertEqual(len(store.data["decisions"]), 1)
        self.assertEqual(store.data["decisions"][0]["reason"], "trend conflict")

    def test_concurrent_shard_change_refuses_stale_overwrite_and_keeps_local_copy_dirty(self):
        local, remote = self.journal("local"), self.journal("remote")
        record(local, "EURUSD", 1)
        record(remote, "GBPUSD", 2)
        store = VersionedJournalStore(remote.snapshot())
        store.mutate_before_save = True
        with self.assertRaisesRegex(RuntimeError, "changed since it was read"):
            publish_shards(local, [("2027-01-15", store)])
        self.assertTrue(local.dirty)
        with open(local.path, encoding="utf-8") as handle:
            persisted = json.load(handle)
        self.assertEqual({row["asset"] for row in persisted["pending"]}, {"EURUSD", "GBPUSD"})
        self.assertEqual(store.data["pending"][0]["asset"], "GBPUSD")


if __name__ == "__main__":
    unittest.main()
