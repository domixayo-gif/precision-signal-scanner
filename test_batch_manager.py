"""Batch limits ($1 stake, -$20 loss, +$30 profit, 100 trades), persistence, fencing and next-batch logic."""
import os
import tempfile
import unittest

import batch_manager as bm
from batch_manager import BatchManager


class FakeStore:
    def __init__(self):
        self.data, self.fail_save, self.fail_load = None, False, False

    def load(self):
        if self.fail_load:
            raise OSError("network down")
        return None if self.data is None else __import__("json").loads(__import__("json").dumps(self.data))

    def save(self, data):
        if self.fail_save:
            raise OSError("write refused")
        self.data = __import__("json").loads(__import__("json").dumps(data))
        return True


class Clock:
    def __init__(self, t=1_800_000_000):
        self.t = t

    def __call__(self):
        return self.t


def meta(n=0, strategy="M"):
    return {"strategy": strategy, "asset": f"EURUSD-OTC{n}", "direction": "call", "expiry": 1, "journal_id": f"j{n}"}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "batch_state.json")
        self.store, self.clock = FakeStore(), Clock()

    def make(self, instance="A", **kw):
        return BatchManager(self.path, store=self.store, instance_id=instance, clock=self.clock, **kw)

    def trade(self, m, n, profit, strategy="M"):
        ok, why = m.reserve(f"k{n}", meta(n, strategy))
        self.assertTrue(ok, why)
        self.assertTrue(m.confirm(f"k{n}", f"o{n}"))
        self.assertTrue(m.record_result(f"o{n}", profit))
        return m.evaluate()


class LimitTests(Base):
    def test_constants_are_the_owners_numbers(self):
        self.assertEqual((bm.BATCH_STAKE, bm.BATCH_LOSS_LIMIT, bm.BATCH_PROFIT_TARGET, bm.BATCH_MAX_TRADES), (1.0, 20.0, 30.0, 100))

    def test_loss_limit_stops_at_minus_20(self):
        m = self.make()
        stop = None
        for n in range(25):
            stop = self.trade(m, n, -1.0)
            if stop:
                break
        self.assertEqual(stop, "loss_limit")
        self.assertEqual(m.summary()["net"], -20.0)
        self.assertEqual(m.summary()["accepted"], 20)
        self.assertFalse(m.can_open()[0])

    def test_loss_never_exceeds_20_even_with_open_trades(self):
        m = self.make()
        for n in range(20):
            ok, _ = m.reserve(f"k{n}", meta(n))
            self.assertTrue(ok)
        self.assertEqual(m.open_stake(), 20.0)
        ok, why = m.reserve("k20", meta(20))
        self.assertFalse(ok)
        self.assertIn("loss limit", why)

    def test_profit_target_stops_at_30(self):
        m = self.make()
        stop = None
        for n in range(60):
            stop = self.trade(m, n, 0.83)
            if stop:
                break
        self.assertEqual(stop, "profit_target")
        self.assertGreaterEqual(m.summary()["net"], 30.0)
        self.assertLess(m.summary()["net"], 30.0 + 1.0)

    def test_trade_cap_is_100_accepted_trades(self):
        m = self.make()
        stop = None
        for n in range(120):
            stop = self.trade(m, n, 0.83 if n % 2 == 0 else -1.0)   # drifts slowly: never reaches +30/-20 first
            if stop:
                break
        self.assertEqual(stop, "trade_cap")
        self.assertEqual(m.summary()["accepted"], 100)
        self.assertFalse(m.can_open()[0])

    def test_unknown_requests_count_against_the_cap(self):
        m = self.make(loss_limit=1000, profit_target=1000)
        for n in range(100):
            self.assertTrue(m.reserve(f"k{n}", meta(n))[0])
        self.assertFalse(m.reserve("k100", meta(100))[0])

    def test_stake_is_fixed_never_changes_after_losses(self):
        m = self.make()
        self.assertFalse(m.can_open(2.0)[0])
        self.assertFalse(m.reserve("x", meta(1), stake=2.0)[0])
        for n in range(5):
            self.trade(m, n, -1.0)
        self.assertTrue(all(t["stake"] == 1.0 for t in m.current["trades"]))
        self.assertTrue(m.can_open(1.0)[0])

    def test_practice_only(self):
        m = self.make()
        ok, why = m.reserve("k", meta(1), account_mode="REAL")
        self.assertFalse(ok)
        self.assertIn("PRACTICE", why)

    def test_unverified_counts_as_a_loss(self):
        m = self.make()
        m.reserve("k1", meta(1))
        m.confirm("k1", "o1")
        m.record_unverified("o1")
        s = m.summary()
        self.assertEqual((s["net"], s["unverified"]), (-1.0, 1))

    def test_unplaced_reservation_is_released_and_not_counted(self):
        m = self.make()
        m.reserve("k1", meta(1))
        m.release("k1", "broker rejected")
        self.assertEqual(m.summary()["accepted"], 0)
        self.assertEqual(m.open_stake(), 0.0)

    def test_waits_for_settlement_before_closing(self):
        m = self.make()
        self.assertTrue(m.reserve("slow", meta(900))[0])
        m.confirm("slow", "oslow")                       # stays open while the profit target is reached
        n = 0
        while not m.evaluate():
            self.assertTrue(m.reserve(f"k{n}", meta(n))[0])
            m.confirm(f"k{n}", f"o{n}")
            m.record_result(f"o{n}", 0.83)
            n += 1
        self.assertEqual(m.current["stop_reason"], "profit_target")
        self.assertFalse(m.ready_to_finalize())          # the open trade has not settled yet
        self.assertFalse(m.can_open()[0])                # and nothing new may be opened meanwhile
        self.assertIsNone(m.finalize())
        m.record_result("oslow", -1.0)
        self.assertTrue(m.ready_to_finalize())
        self.assertEqual(m.finalize()["status"], "closed")

    def test_loss_stop_with_no_room_for_another_stake(self):
        m = self.make()
        for n in range(11):
            self.trade(m, n, -1.0)
        # an odd payout path: land between -19 and -20 so another $1 stake cannot fit
        self.assertTrue(m.reserve("a", meta(50))[0]); m.confirm("a", "oa"); m.record_result("oa", -0.5)
        for n in range(60, 67):
            self.trade(m, n, -1.0)
        self.assertEqual(round(m.summary()["net"], 2), -18.5)
        self.assertTrue(m.reserve("b", meta(70))[0]); m.confirm("b", "ob"); m.record_result("ob", -1.0)
        self.assertEqual(m.evaluate(), "loss_limit")     # -19.5: a further $1 could break -$20


class PersistenceTests(Base):
    def test_restart_resumes_same_batch_with_counts_and_pnl(self):
        m = self.make("A")
        for n in range(7):
            self.trade(m, n, -1.0 if n % 2 else 0.83)
        before = m.summary()
        again = self.make("B")          # a technical restart: new process, same shared state
        after = again.summary()
        for key in ("batch", "accepted", "wins", "losses", "net", "status"):
            self.assertEqual(before[key], after[key], key)
        self.assertEqual(len(again.current["trades"]), 7)

    def test_restart_from_shared_state_alone(self):
        m = self.make("A")
        self.trade(m, 1, -1.0)
        os.remove(self.path)             # a fresh cloud runner has no local file
        again = self.make("B")
        self.assertEqual(again.summary()["net"], -1.0)

    def test_restart_counts_orphaned_open_trades_as_risk_then_unverified(self):
        m = self.make("A")
        m.reserve("k1", meta(1)); m.confirm("k1", "o1")
        again = self.make("B")
        self.assertEqual(again.open_stake(), 1.0)                       # still at risk right after restart
        self.clock.t += 60 + bm.STALE_GRACE_SECONDS + 5
        again.expire_stale()
        s = again.summary()
        self.assertEqual((s["open"], s["unverified"], s["net"]), (0, 1, -1.0))

    def test_handover_orphans_are_settled_from_broker_history_not_booked_as_losses(self):
        m = self.make("A")
        for n in (1, 2, 3):
            m.reserve(f"k{n}", meta(n)); m.confirm(f"k{n}", f"o{n}")
        m.reserve("never", meta(9))                                      # broker never accepted this one
        again = self.make("B", reconcile_window=bm.RECONCILE_WINDOW_SECONDS)
        self.clock.t += 60 + bm.STALE_GRACE_SECONDS + 5
        history = {"o1": 0.87, "o2": -1.0}                               # o3 not indexed yet
        again.expire_stale(lookup=lambda oid: history.get(oid), skip=())
        s = again.summary()
        self.assertEqual((s["wins"], s["losses"], s["open"], s["unverified"]), (1, 1, 1, 1))
        self.assertEqual(round(s["net"], 2), round(0.87 - 1.0 - 1.0, 2))   # o3 still risk-free of write-off; "never" = -1
        self.assertEqual(sorted(again.take_reconciled()), [("o1", 0.87), ("o2", -1.0)])
        history["o3"] = 0.0
        again.expire_stale(lookup=lambda oid: history.get(oid))
        self.assertEqual(again.summary()["open"], 0)
        self.assertEqual(again.summary()["unverified"], 1)

    def test_unfound_order_is_unverified_only_after_the_reconcile_window(self):
        m = self.make("A", reconcile_window=600)
        m.reserve("k1", meta(1)); m.confirm("k1", "o1")
        self.clock.t += 60 + bm.STALE_GRACE_SECONDS + 5
        m.expire_stale(lookup=lambda oid: None)
        self.assertEqual((m.summary()["open"], m.summary()["unverified"]), (1, 0))
        self.clock.t += 601
        m.expire_stale(lookup=lambda oid: None)
        self.assertEqual((m.summary()["open"], m.summary()["unverified"]), (0, 1))

    def test_tracked_orders_are_never_reconciled_behind_their_thread(self):
        m = self.make("A", reconcile_window=600)
        m.reserve("k1", meta(1)); m.confirm("k1", "o1")
        self.clock.t += 60 + bm.STALE_GRACE_SECONDS + 5
        m.expire_stale(lookup=lambda oid: 0.87, skip={"o1"})
        self.assertEqual(m.summary()["open"], 1)

    def test_unreadable_shared_state_blocks_trading(self):
        self.store.fail_load = True
        m = self.make()
        ok, why = m.can_open()
        self.assertFalse(ok)
        self.assertIn("unavailable", why)

    def test_failed_save_blocks_the_order_and_rolls_back(self):
        m = self.make()
        self.store.fail_save = True
        ok, _ = m.reserve("k1", meta(1))
        self.assertFalse(ok)
        self.assertEqual(len(m.current["trades"]), 0)
        self.assertFalse(m.can_open()[0])         # stays closed until restart: no state, no trading

    def test_trading_continues_only_after_the_complete_record_is_saved_again(self):
        m = self.make()
        self.trade(m, 0, 0.87)
        ok, _ = m.reserve("k1", meta(1)); self.assertTrue(ok)
        m.confirm("k1", "o1")
        self.store.fail_save = True
        m.record_result("o1", -1.0)                       # the result is known here, but GitHub did not store it
        self.assertFalse(m.can_open()[0])
        self.assertFalse(m.recover())
        self.assertFalse(m.can_open()[0])
        self.store.fail_save = False
        self.assertTrue(m.recover())
        self.assertTrue(m.can_open()[0])
        for view in (m.summary(), self.make("B").summary()):        # nothing was lost, also for the next run
            self.assertEqual((view["accepted"], view["wins"], view["losses"], view["net"]), (2, 1, 1, -0.13))

    def test_a_batch_that_could_not_be_read_at_start_is_read_again_not_replaced(self):
        first = self.make()
        for n in range(3):
            self.trade(first, n, -1.0)
        os.remove(self.path)                               # a new machine: only the shared copy exists
        self.store.fail_load = True
        m = self.make("B")
        self.assertFalse(m.can_open()[0])
        self.assertFalse(m.recover())
        self.store.fail_load = False
        self.assertFalse(m.set_learning("reviewed"))                # any write before the record was read is refused ...
        self.assertFalse(m.fenced)
        self.assertEqual(self.store.data["current"]["losses"], 3)   # ... so the blank never replaces the real batch
        self.assertTrue(m.recover())
        self.assertEqual((m.summary()["accepted"], m.summary()["net"]), (3, -3.0))
        self.assertTrue(m.can_open()[0])

    def test_an_instance_that_lost_control_never_recovers(self):
        old = self.make("A"); new = self.make("B")
        self.trade(new, 0, 0.87)
        self.assertFalse(old.reserve("x", meta(9))[0])
        self.assertTrue(old.fenced)
        self.assertFalse(old.recover())
        self.assertFalse(old.can_open()[0])

    def test_second_instance_fences_the_first(self):
        a = self.make("A")
        self.assertTrue(a.reserve("k1", meta(1))[0])
        b = self.make("B")                         # a new runner took over the shared state
        ok, why = a.reserve("k2", meta(2))         # the old runner must not be able to place anything
        self.assertFalse(ok)
        self.assertTrue(a.fenced)
        self.assertTrue(b.can_open()[0])
        self.assertEqual(len(b.current["trades"]), 1)


class NextBatchTests(Base):
    def lose_batch(self, m):
        for n in range(30):
            if self.trade(m, 1000 * m.number() + n, -1.0):
                break

    def test_next_batch_waits_for_report_and_archive(self):
        archived = []
        m = self.make(archive=lambda number, record: archived.append((number, record)))
        self.lose_batch(m)
        m.finalize()
        self.assertEqual(m.begin_next(), 0)            # report not sent / not archived yet
        self.assertTrue(m.archive_closed())
        self.assertEqual(m.begin_next(), 0)            # report still not sent
        m.mark_report_sent()
        self.assertEqual(m.begin_next(), 0)             # learning review must finish before next batch
        m.set_learning("reviewed", "no_change")
        self.assertEqual(m.begin_next(), 2)
        self.assertEqual(archived[0][0], 1)
        self.assertEqual(archived[0][1]["stop_reason"], "loss_limit")
        s = m.summary()
        self.assertEqual((s["batch"], s["accepted"], s["net"], s["status"]), (2, 0, 0.0, "running"))
        self.assertEqual(m.state["history"][0]["batch"], 1)

    def test_next_batch_waits_until_learning_is_reviewed(self):
        m = self.make(archive=lambda number, record: None)
        self.lose_batch(m)
        m.finalize()
        m.archive_closed()
        m.mark_report_sent()
        self.assertEqual(m.begin_next(), 0)
        self.assertEqual(m.current["status"], "closed")
        m.set_learning("reviewed", "no_change")
        self.assertEqual(m.begin_next(), 2)

    def test_a_late_learning_report_can_be_skipped_but_never_the_report_or_the_archive(self):
        m = self.make()
        for n in range(20):
            self.trade(m, n, -1.0)
        self.assertEqual(m.begin_next(without_review=True), 0)      # not closed yet
        m.finalize()
        self.assertEqual(m.begin_next(without_review=True), 0)      # not archived, not reported
        m.archive_closed(); m.mark_report_sent()
        self.assertEqual(m.begin_next(), 0)                         # normally it waits for the review
        self.assertEqual(m.begin_next(without_review=True), 2)
        self.assertIn(1, m.awaiting_learning())                     # the review is still asked for
        self.assertEqual((m.summary()["net"], m.summary()["accepted"]), (0.0, 0))

    def test_failed_archive_blocks_next_batch(self):
        def boom(number, record):
            raise OSError("cannot write")
        m = self.make(archive=boom)
        self.lose_batch(m)
        m.finalize()
        m.mark_report_sent()
        self.assertFalse(m.archive_closed())
        self.assertEqual(m.begin_next(), 0)

    def test_batch_number_survives_restart(self):
        m = self.make("A")
        self.lose_batch(m); m.finalize(); m.archive_closed(); m.mark_report_sent()
        m.set_learning("reviewed", "no_change")          # the next batch waits for its learning review
        self.assertEqual(m.begin_next(), 2)
        self.trade(m, 5000, -1.0)
        again = self.make("B")
        self.assertEqual(again.number(), 2)
        self.assertEqual(again.summary()["accepted"], 1)
        self.assertEqual(len(again.state["history"]), 1)

    def test_report_has_the_required_fields(self):
        m = self.make()
        self.lose_batch(m)
        m.finalize()
        text = m.build_report()
        for needle in ("BATCH 1", "loss limit", "Accepted trades: 20/100", "Wins:", "BATCH P/L: -$20.00", "Learning analysis: pending"):
            self.assertIn(needle, text)

    def test_every_stop_reason_queues_a_learning_review(self):
        m = self.make()
        for n in range(60):
            if self.trade(m, n, 0.83):
                break
        closed = m.finalize()
        self.assertEqual(closed["stop_reason"], "profit_target")
        self.assertEqual(closed["learning"]["status"], "pending")


if __name__ == "__main__":
    unittest.main()


class LearningStatusTests(Base):
    def test_history_learning_status_can_be_updated_later(self):
        m = self.make(archive=lambda n, r: None)
        for n in range(30):
            if self.trade(m, n, -1.0):
                break
        m.finalize(); m.archive_closed(); m.mark_report_sent()
        self.assertEqual(m.awaiting_learning(), [1])
        self.assertEqual(m.begin_next(), 0)               # blocked until the review has completed
        m.set_learning_for(1, "reviewed", "no_change")
        self.assertEqual(m.awaiting_learning(), [])
        self.assertEqual(m.begin_next(), 2)
        self.assertEqual(m.state["history"][0]["learning"]["status"], "reviewed")
