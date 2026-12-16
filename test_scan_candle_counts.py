"""Run the REAL scan pipeline against a fake candle feed that behaves like the broker:
a request for N candles returns N candles whose last one is still forming."""
import os, random, sys, tempfile, time, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import scanner


def broker_like_candles(asset, timeframe=60, count=60):
    now = int(time.time())
    last_start = now - now % timeframe          # the candle still forming
    price, rows = 1.1, []
    rng = random.Random(7)
    for i in range(count):
        start = last_start - (count - 1 - i) * timeframe
        price += rng.uniform(-0.0004, 0.0005)
        rows.append({"open": price, "close": price + 0.0001, "high": price + 0.0003,
                     "low": price - 0.0003, "from": start})
    return rows


class ScanCandleCountTests(unittest.TestCase):
    def scan(self, strategy):
        scanner.ACTIVE_STRATEGY = strategy
        with mock.patch.object(scanner, "fetch_candles", broker_like_candles), \
             mock.patch.object(scanner, "get_asset_names", lambda: ["EURUSD", "GBPUSD"]), \
             mock.patch.object(scanner, "ensure_connection", lambda: True), \
             mock.patch.object(scanner, "REQUEST_PAUSE_SECONDS", 0), \
             mock.patch.object(scanner.EMA_TRADE_HISTORY, "record_scan_summary", lambda **k: None):
            scanner.IQ = object()
            scanner.ASSET_CURSOR = 0
            scanner.SCAN_IN_PROGRESS = True
            scanner.scan_indicator_market(True, False, strategy, scanner.STRATEGY_GENERATION)
        return " | ".join(scanner.LAST_REJECTIONS)

    def scan_b(self):
        scanner.ACTIVE_STRATEGY = "B"
        with mock.patch.object(scanner, "fetch_candles", broker_like_candles), \
             mock.patch.object(scanner, "get_asset_names", lambda: ["EURUSD", "GBPUSD"]), \
             mock.patch.object(scanner, "ensure_connection", lambda: True), \
             mock.patch.object(scanner, "REQUEST_PAUSE_SECONDS", 0):
            scanner.IQ = object(); scanner.ASSET_CURSOR = 0; scanner.SCAN_IN_PROGRESS = True
            scanner.scan_market(True, False, "B", scanner.STRATEGY_GENERATION)
        return " | ".join(scanner.LAST_REJECTIONS)

    def test_strategy_e_is_not_starved_of_candles(self):
        reasons = self.scan("E")
        self.assertNotIn("insufficient closed 5-minute", reasons, reasons)
        self.assertNotIn("insufficient closed candles", reasons, reasons)

    def test_strategy_b_has_the_candles_it_needs(self):
        with mock.patch.object(scanner, "send_signal", lambda *a, **k: None):
            reasons = self.scan_b()
        self.assertNotIn("insufficient", reasons, reasons)
        self.assertNotIn("5-minute trend data unavailable", reasons, reasons)

    def test_strategy_m_has_the_candles_it_needs(self):
        reasons = self.scan("M")
        self.assertNotIn("insufficient", reasons.lower(), reasons)
        self.assertNotIn("invalid", reasons.lower(), reasons)

    def test_strategy_f_reaches_the_real_ema_check(self):
        import fusion_strategy
        now = int(time.time())
        fake_b = ({"direction": "call", "candle_time": now - 10, "asset": "X", "price": 1.1}, None)
        fake_m = ({"direction": "call", "candle_time": now - 10, "score": 70}, "")
        with mock.patch.object(fusion_strategy, "build_entry_signal", return_value=fake_b), \
             mock.patch.object(fusion_strategy, "calculate_momentum_signal", return_value=fake_m):
            reasons = self.scan("F")
        # Before the fix F died here with "EMA/ADX/RSI: insufficient closed candles (need 260)".
        self.assertNotIn("insufficient", reasons, reasons)
        self.assertNotIn("EMA/ADX/RSI: insufficient", reasons, reasons)


if __name__ == "__main__":
    unittest.main()


class AssetIdRegistrationTests(unittest.TestCase):
    def test_pairs_missing_from_library_table_get_their_broker_id(self):
        init = {"result": {"turbo": {"actives": {
            "99001": {"name": "front.EURTHB-OTC", "enabled": True},
            "99002": {"name": "front.JPYTHB-OTC", "enabled": True, "is_suspended": True},
        }}}}
        client = types.SimpleNamespace(get_all_init=lambda: init)
        table = scanner.OP_code.ACTIVES
        table.pop("EURTHB-OTC", None); table.pop("JPYTHB-OTC", None)
        self.addCleanup(lambda: [table.pop(k, None) for k in ("EURTHB-OTC", "JPYTHB-OTC")])
        scanner.IQ = client
        scanner.MARKET_MODE = "BOTH"
        names = scanner.get_asset_names()
        self.assertEqual(names, ["EURTHB-OTC"])
        self.assertEqual(table["EURTHB-OTC"], 99001)          # candle requests can now resolve it
        self.assertNotIn("JPYTHB-OTC", table)                 # suspended pairs are not touched

    def test_existing_library_ids_are_never_overwritten(self):
        table = scanner.OP_code.ACTIVES
        table["EURUSD-OTC"] = 76
        self.addCleanup(lambda: table.pop("EURUSD-OTC", None))
        init = {"result": {"turbo": {"actives": {"5": {"name": "front.EURUSD-OTC", "enabled": True}}}}}
        scanner.IQ = types.SimpleNamespace(get_all_init=lambda: init)
        scanner.get_asset_names()
        self.assertEqual(table["EURUSD-OTC"], 76)
