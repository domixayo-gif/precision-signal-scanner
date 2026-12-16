import unittest
from order_tracking import match_unrecorded_order, parse_order_response
from execution_guard import TradeExposureGuard


def row(i, amount=1.0, direction="call", created=1_800_000_010, win_amount=1.8):
    return {"id": [i], "amount": amount, "direction": direction, "created": created,
            "win_amount": win_amount}


class MatchTests(unittest.TestCase):
    def test_single_unambiguous_match(self):
        self.assertEqual(match_unrecorded_order([row(7)], 1.0, "call", 1_800_000_000)["id"], [7])

    def test_known_ids_are_ignored(self):
        self.assertIsNone(match_unrecorded_order([row(7)], 1.0, "call", 1_800_000_000, known_ids={"7"}))

    def test_wrong_stake_direction_or_time_never_match(self):
        self.assertIsNone(match_unrecorded_order([row(7, amount=2.0)], 1.0, "call", 1_800_000_000))
        self.assertIsNone(match_unrecorded_order([row(7, direction="put")], 1.0, "call", 1_800_000_000))
        self.assertIsNone(match_unrecorded_order([row(7, created=1_800_005_000)], 1.0, "call", 1_800_000_000))

    def test_missing_timestamp_is_never_guessed(self):
        r = row(7); del r["created"]
        self.assertIsNone(match_unrecorded_order([r], 1.0, "call", 1_800_000_000))

    def test_ambiguous_is_not_guessed(self):
        self.assertIsNone(match_unrecorded_order([row(7), row(8)], 1.0, "call", 1_800_000_000))

    def test_milliseconds_timestamp(self):
        self.assertIsNotNone(match_unrecorded_order([row(7, created=1_800_000_010_000)], 1.0, "call", 1_800_000_000))

    def test_parse_response(self):
        self.assertEqual(parse_order_response((True, 55)), (True, 55))
        self.assertFalse(parse_order_response((False, "nope"))[0])
        self.assertFalse(parse_order_response(None)[0])
        self.assertFalse(parse_order_response((True, None))[0])


class RenameTests(unittest.TestCase):
    def test_reserved_trade_is_rekeyed_and_still_blocks_asset(self):
        guard = TradeExposureGuard(max_open_trades=3, expiry_seconds=120)
        guard.register("unknown-1", "EURUSD", "call", 1000.0, expiry_seconds=120)
        self.assertFalse(guard.can_open("EURUSD", 1001.0)[0])
        self.assertTrue(guard.rename("unknown-1", "999"))
        self.assertFalse(guard.can_open("EURUSD", 1001.0)[0])
        self.assertTrue(guard.complete("999"))
        self.assertTrue(guard.can_open("EURUSD", 1001.0)[0])


if __name__ == "__main__":
    unittest.main()
