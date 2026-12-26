import os, tempfile, unittest
from crypto_bot import broker, risk, run, strategy


class T(unittest.TestCase):
    def test_signal_cross_and_exit(self):
        down = [100 - i * 0.1 for i in range(250)]
        up = down + [down[-1] + i * 2 for i in range(1, 60)]
        sigs = [strategy.signal(up[:n], False) for n in range(210, len(up) + 1)]
        self.assertIn("buy", sigs)
        self.assertEqual(strategy.signal(down, False), "hold")
        self.assertEqual(strategy.signal(down, True), "sell")

    def test_fees_make_flat_trade_lose(self):
        b = broker.PaperBroker(os.path.join(tempfile.mkdtemp(), "s.json"))
        b.buy("BTCUSDT", 100.0, 100.0)
        t = b.sell("BTCUSDT", 100.0)
        self.assertLess(t["pnl"], 0)
        self.assertAlmostEqual(t["pnl"], -100 * (2 * (0.001 + 0.0002)), delta=0.1)

    def test_no_double_buy_and_cash_limit(self):
        b = broker.PaperBroker(os.path.join(tempfile.mkdtemp(), "s.json"), 150.0)
        self.assertIsNotNone(b.buy("BTCUSDT", 10, 100))
        self.assertIsNone(b.buy("BTCUSDT", 10, 100))
        self.assertIsNotNone(b.buy("ETHUSDT", 10, 100))  # capped to the $50 left
        self.assertAlmostEqual(b.s["cash"], 0.0)

    def test_loss_limit_halts_and_state_persists(self):
        path = os.path.join(tempfile.mkdtemp(), "s.json")
        b = broker.PaperBroker(path)
        self.assertTrue(risk.may_open(b, 1000.0, 1_000_000)[0])
        ok, why = risk.may_open(b, 1000.0 - risk.DAILY_LOSS_LIMIT, 1_000_100)
        self.assertFalse(ok)
        b.save()
        self.assertTrue(broker.PaperBroker(path).s["halted"])

    def test_cycle_buys_once_per_bar(self):
        b = broker.PaperBroker(os.path.join(tempfile.mkdtemp(), "s.json"))
        down = [100 - i * 0.1 for i in range(250)]
        up = down + [down[-1] + i * 2 for i in range(1, 60)]
        bought = False
        for n in range(210, len(up) + 1):
            c = lambda sym, now, n=n: (up[:n], n, up[n - 1])
            log, _ = run.cycle(b, c, now=1_700_000_000 + n)
            bought = bought or any(x.startswith("BUY") for x in log)
            run.cycle(b, c, now=1_700_000_000 + n)  # same bar again: no duplicate action
        self.assertTrue(bought)
        self.assertLessEqual(len(b.s["positions"]), 2)


if __name__ == "__main__":
    unittest.main()
