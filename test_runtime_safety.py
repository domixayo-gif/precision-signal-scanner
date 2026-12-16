import io, logging, unittest
from runtime_safety import redact, RedactingFormatter, order_execution_enabled, reconnect_delay
from supervisor import next_backoff, run


class RedactionTests(unittest.TestCase):
    def test_env_values_removed(self):
        env = {"IQ_PASSWORD": "hunter2-secret", "TELEGRAM_TOKEN": "123456:ABCdefGhIjKlMnOpQrStUvWxYz012345"}
        out = redact("login hunter2-secret failed for 123456:ABCdefGhIjKlMnOpQrStUvWxYz012345", env)
        self.assertNotIn("hunter2-secret", out)
        self.assertNotIn("ABCdef", out)

    def test_telegram_url_in_exception_text(self):
        text = "HTTPSConnectionPool: url: /bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/sendMessage"
        out = redact(text, {})
        self.assertNotIn("AAHdqTcv", out)

    def test_key_value_and_bearer(self):
        out = redact("password=abc12345 Authorization: Bearer ghp_abcdefghijklmnopqrstuvwxyz0123", {})
        self.assertNotIn("abc12345", out)
        self.assertNotIn("ghp_abcdef", out)

    def test_formatter_redacts_traceback(self):
        fmt = RedactingFormatter("%(message)s")
        try:
            raise RuntimeError("token=supersecretvalue")
        except RuntimeError:
            import sys
            rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
        self.assertNotIn("supersecretvalue", fmt.format(rec))

    def test_plain_text_untouched(self):
        self.assertEqual(redact("SCAN scanned=10/40 candidates=0", {}), "SCAN scanned=10/40 candidates=0")


class ExecutionSwitchTests(unittest.TestCase):
    def test_demo_orders_on_by_default(self):
        self.assertTrue(order_execution_enabled({}))
        self.assertTrue(order_execution_enabled({"ORDER_EXECUTION": "demo"}))

    def test_off_disables(self):
        self.assertFalse(order_execution_enabled({"ORDER_EXECUTION": "off"}))

    def test_unknown_or_live_values_fail_closed(self):
        for value in ("live", "real", "true", "1", "on"):
            self.assertFalse(order_execution_enabled({"ORDER_EXECUTION": value}))


class BackoffTests(unittest.TestCase):
    def test_reconnect_delay(self):
        self.assertEqual([reconnect_delay(i) for i in range(6)], [30, 60, 120, 240, 300, 300])

    def test_supervisor_backoff(self):
        self.assertEqual(next_backoff(5, 1), 10)
        self.assertEqual(next_backoff(200, 1), 300)
        self.assertEqual(next_backoff(300, 9999), 5)

    def test_supervisor_restarts_crashing_child(self):
        import sys
        sleeps = []
        code = run([sys.executable, "-c", "import sys; sys.exit(3)"],
                   sleep=sleeps.append, max_restarts=2)
        self.assertEqual(code, 1)
        self.assertEqual(sleeps, [10, 20])


if __name__ == "__main__":
    unittest.main()
