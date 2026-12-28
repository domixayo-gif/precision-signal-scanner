"""Strategy E (Bollinger, ~15 min) must be learned from at its own expiry and never mixed with the retired EMA E."""
import os, tempfile, time, unittest
from types import SimpleNamespace

from expiry_policy import shadow_expiries_for
from learning import strategy_review as sr
from signal_journal import SignalJournal

NOW = 1_799_000_000.0
DEC = SimpleNamespace(expiry=15, reason="fixed", source="strategy", avoid=False)


class JournalShadowTests(unittest.TestCase):
    def journal(self):
        return SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"), clock=lambda: NOW)

    def record(self, j, strategy):
        return j.record_signal({"strategy": strategy, "asset": "EURUSD", "direction": "call", "candle_time": int(NOW)},
                               {"regime": "normal|clean"}, DEC, 0.5, 1.1, 5, now=NOW)

    def test_only_e_gets_the_long_shadow_expiries(self):
        self.assertEqual(shadow_expiries_for("E"), (1, 2, 3, 5, 6, 10, 15, 20))
        for other in ("B", "M", "F"):
            self.assertEqual(shadow_expiries_for(other), (1, 2, 3, 5, 6))
        j = self.journal()
        e, b = self.record(j, "E"), self.record(j, "B")
        self.assertEqual(sorted(j.pending[e]["shadow"], key=int), ["1", "2", "3", "5", "6", "10", "15", "20"])
        self.assertEqual(sorted(j.pending[b]["shadow"], key=int), ["1", "2", "3", "5", "6"])

    def test_the_15_minute_outcome_is_resolved_from_candles_that_exist_by_then(self):
        j = self.journal()
        jid = self.record(j, "E")
        target = j.pending[jid]["shadow"]["15"]["target_ts"]
        self.assertGreaterEqual(target - NOW, 600)                 # a real 10-20 minute order, not a 1-minute one
        early = [{"from": int(target) - 60, "close": 1.2}]
        j.observe("EURUSD", early, now=target - 120)               # the future must not be read early
        self.assertIsNone(j.pending[jid]["shadow"]["15"]["result"])
        j.observe("EURUSD", early, now=target + 1)
        row = j.pending.get(jid) or next(r for r in j.rows if r["id"] == jid)       # compacted to {"15": "win"} once complete
        value = row["shadow"]["15"]
        self.assertEqual(value["result"] if isinstance(value, dict) else value, "win")


class EraSeparationTests(unittest.TestCase):
    def test_retired_ema_trades_and_signals_are_never_studied_as_e(self):
        trade = lambda expiry: {"strategy": "E", "state": "lost", "expiry": expiry, "asset": "X", "direction": "call", "regime": "r", "hour": 3, "profit": -1}
        got = sr.executed_trades([{"batch": 4, "trades": [trade(2), trade(20), trade(15)]}], "E")
        self.assertEqual(len(got), 2)                              # the 2-minute EMA order is dropped
        rows = [{"id": "old", "ts": sr.E_ERA_START_TS - 10, "strategy": "E", "direction": "call", "shadow": {"15": "win"}},
                {"id": "new", "ts": sr.E_ERA_START_TS + 10, "strategy": "E", "direction": "call", "shadow": {"15": "win"}}]
        self.assertEqual([o["id"] for o in sr.observations(rows, "E", 15)], ["new"])
        old_b = [dict(rows[0], strategy="B", shadow={"2": "win"})]
        self.assertEqual(len(sr.observations(old_b, "B", 2)), 1)    # other strategies are unaffected

    def test_e_is_reviewed_at_its_15_minute_target_not_a_2_minute_assumption(self):
        self.assertEqual(sr.REVIEW_EXPIRY["E"], 15)
        self.assertEqual(sr.DEFAULT_EXPIRY["E"], 15)


if __name__ == "__main__":
    unittest.main()
