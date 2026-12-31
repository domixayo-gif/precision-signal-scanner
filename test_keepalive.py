"""The scanner must never stay down: it hands over before the 6-hour limit, replaces itself when stuck, and chains on exit."""
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import keepalive
import scanner

MIN = 60


class Resp:
    def __init__(self, status=204, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http")


class DecideTests(unittest.TestCase):
    def test_healthy_young_run_does_nothing(self):
        self.assertIsNone(keepalive.decide(60 * MIN, 5, 0))

    def test_handoff_waits_for_a_quiet_moment_then_forces(self):
        self.assertEqual(keepalive.decide(331 * MIN, 5, 0), "handoff")
        self.assertIsNone(keepalive.decide(331 * MIN, 5, 1))          # an order request is in flight: wait
        self.assertEqual(keepalive.decide(346 * MIN, 5, 1), "handoff")  # but never later than 5h45

    def test_handoff_happens_well_before_githubs_350_minute_kill(self):
        self.assertLess(keepalive.HANDOFF_AFTER_S, keepalive.HANDOFF_HARD_S)
        self.assertLessEqual(keepalive.HANDOFF_HARD_S, 349 * MIN - 4 * MIN)

    def test_stuck_loop_is_replaced_after_three_minutes_and_not_before(self):
        self.assertIsNone(keepalive.decide(60 * MIN, 2.9 * MIN, 0))
        self.assertEqual(keepalive.decide(60 * MIN, 3 * MIN, 0), "stalled")
        self.assertEqual(keepalive.decide(60 * MIN, 3 * MIN, 3), "stalled")   # stuck even with orders "in flight"

    def test_a_frozen_bot_is_back_in_under_five_minutes(self):
        check_interval, start_up = 15, 90                                      # start-up of a new run: 58-69 s in the logs
        self.assertLess(keepalive.STALL_AFTER_S + check_interval + start_up, 5 * MIN)

    def test_no_broker_connection_for_long_moves_to_a_fresh_machine(self):
        self.assertIsNone(keepalive.decide(60 * MIN, 5, 0, since_broker_ok_s=14 * MIN))
        self.assertEqual(keepalive.decide(60 * MIN, 5, 0, since_broker_ok_s=15 * MIN), "no broker connection")

    def test_a_failed_request_is_retried_but_not_spammed(self):
        self.assertIsNone(keepalive.decide(331 * MIN, 5, 0, since_last_dispatch_s=30))
        self.assertEqual(keepalive.decide(331 * MIN, 5, 0, since_last_dispatch_s=130), "handoff")


class DispatchTests(unittest.TestCase):
    def test_posts_a_workflow_dispatch_for_the_scanner_without_leaking_the_token(self):
        calls = []
        ok = keepalive.dispatch_next_run("o/r", "SECRET", "main", post=lambda url, **kw: calls.append((url, kw)) or Resp(204))
        self.assertTrue(ok)
        url, kw = calls[0]
        self.assertTrue(url.endswith("/repos/o/r/actions/workflows/scanner.yml/dispatches"))
        self.assertEqual(kw["json"], {"ref": "main"})
        self.assertNotIn("SECRET", url)

    def test_network_errors_and_missing_credentials_never_raise(self):
        def boom(*a, **k):
            raise ConnectionError("SECRET leaked?")
        self.assertFalse(keepalive.dispatch_next_run("o/r", "SECRET", "main", post=boom))
        self.assertFalse(keepalive.dispatch_next_run("", "", "main"))
        self.assertFalse(keepalive.dispatch_next_run("o/r", "t", "main", post=lambda *a, **k: Resp(403)))


class ChainTests(unittest.TestCase):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": "10",
           "SCANNER_STARTED_AT": "1000"}      # it had been running for long: a normal restart, no waiting

    def runs(self, *items):
        return lambda *a, **k: Resp(200, {"workflow_runs": [{"id": i, "status": s} for i, s in items]})

    def test_starts_the_next_run_when_nothing_else_is_active(self):
        posted = []
        out = keepalive.chain_next(self.env, get=self.runs((10, "in_progress"), (9, "completed")),
                                   post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("dispatched", out)
        self.assertEqual(len(posted), 1)

    def test_does_not_start_a_second_run_when_a_replacement_is_already_active(self):
        posted = []
        out = keepalive.chain_next(self.env, get=self.runs((10, "in_progress"), (11, "queued")),
                                   post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("already active", out)
        self.assertEqual(posted, [])

    def test_unknown_state_prefers_starting_a_run_over_leaving_the_bot_down(self):
        def down(*a, **k):
            raise ConnectionError()
        posted = []
        out = keepalive.chain_next(self.env, get=down, post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("dispatched", out)

    def test_no_credentials_is_a_harmless_skip(self):
        self.assertIn("skipped", keepalive.chain_next({}))


class StrategyButtonTests(unittest.TestCase):
    """30 Dec 2026: tapping "E" in Telegram while E was running with AUTO on switched AUTO off and froze the whole bot."""
    def setUp(self):
        self.sent, self.saved = [], []
        def slow_save(enabled):                     # saving the AUTO preference to GitHub takes about a second
            time.sleep(0.4); self.saved.append(enabled); return True
        for p in (mock.patch.object(scanner, "telegram_send", lambda text, *a, **k: self.sent.append(text) or True),
                  mock.patch.object(scanner, "persist_auto_mode", slow_save),
                  mock.patch.object(scanner, "persist_active_strategy", lambda s: True),
                  mock.patch.object(scanner, "STATE_LOCK", threading.RLock()),            # own locks: a freeze here fails this
                  mock.patch.object(scanner, "SESSION_REPORT_LOCK", threading.Lock()),    # test instead of hanging the others
                  mock.patch.object(scanner, "SESSION_LEDGER", scanner.SessionLedger()),
                  mock.patch.object(scanner, "ACTIVE_STRATEGY", "E"),
                  mock.patch.object(scanner, "AUTO_MODE", False),
                  mock.patch.object(scanner, "AUTO_START_REQUESTED", False)):
            p.start(); self.addCleanup(p.stop)
        self.assertTrue(scanner.set_auto(True, "owner START AUTO"))
        self.saved.clear()

    def tap(self, strategy):
        """Tap a strategy button while the main loop is running; return True when neither thread is stuck."""
        stop, beats = threading.Event(), []
        def main_loop():
            while not stop.is_set():
                scanner.send_session_report_if_ready(); beats.append(time.monotonic()); time.sleep(0.01)
        loop = threading.Thread(target=main_loop, daemon=True); loop.start(); time.sleep(0.05)
        handler = threading.Thread(target=scanner.select_strategy, args=(strategy,), daemon=True); handler.start(); handler.join(5)
        time.sleep(0.1); alive = not handler.is_alive() and time.monotonic() - beats[-1] < 1
        stop.set(); loop.join(2)
        return alive and not loop.is_alive()

    def test_switching_strategy_with_auto_on_does_not_freeze_the_bot(self):
        self.assertTrue(self.tap("M"), "the Telegram handler and the main loop are waiting for each other")
        self.assertEqual(scanner.ACTIVE_STRATEGY, "M")
        self.assertFalse(scanner.AUTO_MODE)                      # a real switch still turns AUTO off ...
        self.assertFalse(scanner.AUTO_START_REQUESTED)           # ... and nothing turns it back on by itself
        self.assertEqual(self.saved, [False])

    def test_tapping_the_running_strategy_leaves_auto_on(self):
        self.assertTrue(self.tap("E"))
        self.assertTrue(scanner.AUTO_MODE)
        self.assertEqual(self.saved, [])
        self.assertIn("ALREADY SELECTED", self.sent[-1])

    def test_tapping_the_running_strategy_never_switches_auto_on(self):
        scanner.set_auto(False, "Stopped manually"); self.saved.clear()
        self.assertTrue(scanner.select_strategy("E"))
        self.assertFalse(scanner.AUTO_MODE)
        self.assertEqual(self.saved, [])


class ScannerWiringTests(unittest.TestCase):
    def test_tick_requests_a_replacement_when_the_loop_is_stuck_and_never_touches_orders(self):
        with mock.patch.object(scanner, "PROCESS_STARTED", scanner.time.monotonic() - 3600), \
             mock.patch.object(scanner, "LOOP_PROGRESS_AT", scanner.time.monotonic() - 700), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), \
             mock.patch.object(scanner.keepalive, "dispatch_next_run", return_value=True) as dispatch:
            self.assertEqual(scanner.keepalive_tick(), ("stalled", True))
            self.assertIsNone(scanner.keepalive_tick())                       # not repeated within the retry window
            self.assertEqual(dispatch.call_count, 1)

    def test_tick_is_quiet_when_healthy(self):
        with mock.patch.object(scanner, "PROCESS_STARTED", scanner.time.monotonic() - 3600), \
             mock.patch.object(scanner, "LOOP_PROGRESS_AT", scanner.time.monotonic()), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), \
             mock.patch.object(scanner.keepalive, "dispatch_next_run") as dispatch:
            self.assertIsNone(scanner.keepalive_tick())
            dispatch.assert_not_called()

    def test_a_hung_scan_counts_as_stuck_even_when_the_main_loop_is_fine(self):
        now = scanner.time.monotonic()
        with mock.patch.object(scanner, "PROCESS_STARTED", now - 3600), mock.patch.object(scanner, "LOOP_PROGRESS_AT", now), \
             mock.patch.object(scanner, "BROKER_OK_AT", now), mock.patch.object(scanner, "SCAN_PROGRESS_AT", now - 200), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), \
             mock.patch.object(scanner.keepalive, "dispatch_next_run", return_value=True):
            with mock.patch.object(scanner, "SCAN_IN_PROGRESS", False):
                self.assertIsNone(scanner.keepalive_tick())                   # nothing is scanning: an old mark means nothing
            with mock.patch.object(scanner, "SCAN_IN_PROGRESS", True):
                self.assertEqual(scanner.keepalive_tick(), ("stalled", True))

    def test_a_planned_wait_for_the_broker_is_not_a_freeze(self):
        clock, gaps = [1000.0], []
        class FakeTime:
            def __getattr__(self, name): return getattr(time, name)
            def monotonic(self): return clock[0]
            def sleep(self, s): clock[0] += s; gaps.append(clock[0] - scanner.LOOP_PROGRESS_AT)
        with mock.patch.object(scanner, "time", FakeTime()), mock.patch.object(scanner, "LOOP_PROGRESS_AT", 0.0):
            scanner.pause(scanner.RECONNECT_MAX_SECONDS)
            self.assertAlmostEqual(clock[0], 1000.0 + scanner.RECONNECT_MAX_SECONDS)
        self.assertLess(max(gaps), 10)

    def test_a_refused_request_is_asked_again_after_half_a_minute(self):
        now = scanner.time.monotonic()
        with mock.patch.object(scanner, "PROCESS_STARTED", now - 3600), mock.patch.object(scanner, "LOOP_PROGRESS_AT", now - 700), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), mock.patch.object(scanner.keepalive, "dispatch_next_run", return_value=False):
            self.assertEqual(scanner.keepalive_tick(), ("stalled", False))
            self.assertIsNone(scanner.keepalive_tick())
            scanner._KEEPALIVE_LAST[0] -= 31
            self.assertEqual(scanner.keepalive_tick(), ("stalled", False))

    def test_the_keep_running_job_follows_every_end_except_a_cancel(self):
        text = open(".github/workflows/scanner.yml", encoding="utf-8").read()       # plain text: no YAML package on the runner
        scan, job = text.split("\n  keep-running:\n")
        self.assertIn("    needs: scan\n", job)
        self.assertIn("    if: ${{ !cancelled() && github.event_name != 'pull_request' }}\n", job)
        self.assertTrue(job.rstrip().endswith("run: python3 keepalive.py chain-next"))
        self.assertNotIn("pip ", job)                                                 # a pip problem must not stop it
        self.assertNotIn("chain-next", scan)
        for piece in ("FAILED_STARTS: ${{ inputs.failed_starts }}", "SCANNER_STARTED_AT: ${{ needs.scan.outputs.started_at }}"):
            self.assertIn(piece, job)
        self.assertIn("      failed_starts:\n", scan)
        self.assertIn("started_at: ${{ steps.launch.outputs.started_at }}", scan)

    def test_the_time_limits_are_in_the_right_order(self):
        import re
        text = open(".github/workflows/scanner.yml", encoding="utf-8").read().split("\n  keep-running:\n")[0]
        job_limit, step_limit = (int(n) for n in re.findall(r"timeout-minutes: (\d+)", text))
        self.assertLess(keepalive.HANDOFF_HARD_S / MIN, step_limit)     # hand over first; else the step fails and keep-running starts
        self.assertLess(step_limit, job_limit)
        self.assertLess(job_limit, 360)                                 # GitHub's own maximum


class SavedSettingsTests(unittest.TestCase):
    """GitHub not answering at start must never mean "run strategy B" or "AUTO off for the next six hours"."""
    def setUp(self):
        self.sent, self.up, self.saved = [], False, []
        files = {"active_strategy.json": '{"strategy": "E"}', "auto_mode.json": '{"auto_enabled": true}'}
        def get(url, **kw):
            if not self.up:
                raise scanner.requests.ConnectionError("GitHub is not answering")
            import base64
            return Resp(200, {"content": base64.b64encode(files[url.rsplit("/", 1)[1]].encode()).decode()})
        for p in (mock.patch.object(scanner, "GITHUB_TOKEN", "t"), mock.patch.object(scanner, "GITHUB_REPOSITORY", "o/r"),
                  mock.patch.object(scanner.requests, "get", get), mock.patch.object(scanner, "_read_local_auto", lambda: None),
                  mock.patch.object(scanner, "telegram_send", lambda text, *a, **k: self.sent.append(text) or True),
                  mock.patch.object(scanner, "persist_auto_mode", lambda on: self.saved.append(on) or True),
                  mock.patch.object(scanner, "persist_active_strategy", lambda s: True),
                  mock.patch.object(scanner, "TELEGRAM_CHAT_ID", "42"), mock.patch.object(scanner, "AUTO_TRADING_ALLOWED", True),
                  mock.patch.object(scanner, "SESSION_LEDGER", scanner.SessionLedger()),
                  mock.patch.object(scanner, "ACTIVE_STRATEGY", "B"), mock.patch.object(scanner, "AUTO_MODE", False),
                  mock.patch.object(scanner, "AUTO_START_REQUESTED", False), mock.patch.object(scanner, "AUTO_STATE_PERSIST_ERROR", ""),
                  mock.patch.object(scanner, "SETTINGS_PENDING", {"strategy", "auto"})):
            p.start(); self.addCleanup(p.stop)

    def say(self, text):
        scanner.process_telegram_update({"message": {"chat": {"id": 42}, "text": text}})

    def test_unreadable_settings_are_read_again_instead_of_guessed(self):
        self.assertFalse(scanner.load_saved_settings())
        self.assertEqual(scanner.SETTINGS_PENDING, {"strategy", "auto"})
        self.assertFalse(scanner.AUTO_START_REQUESTED)
        self.up = True
        self.assertTrue(scanner.load_saved_settings())
        self.assertEqual(scanner.ACTIVE_STRATEGY, "E")
        self.assertTrue(scanner.AUTO_START_REQUESTED)

    def test_buttons_change_nothing_while_the_saved_settings_are_unknown(self):
        self.say("E — BOLLINGER"); self.say("START AUTO")
        self.assertEqual((scanner.ACTIVE_STRATEGY, scanner.AUTO_MODE, self.saved), ("B", False, []))
        self.assertTrue(all("saved settings" in m for m in self.sent))

    def test_stop_auto_always_wins_over_a_late_saved_on(self):
        self.say("STOP AUTO")
        self.assertEqual(self.saved, [False])
        self.up = True
        scanner.load_saved_settings()
        self.assertFalse(scanner.AUTO_START_REQUESTED)

    def test_start_auto_while_the_broker_is_silent_is_kept_not_turned_into_off(self):
        scanner.SETTINGS_PENDING.clear()
        with mock.patch.object(scanner, "ensure_connection", lambda: False), mock.patch.object(scanner, "IQ", None):
            self.say("START AUTO")
        self.assertEqual(self.saved, [True])
        self.assertTrue(scanner.AUTO_START_REQUESTED)
        self.assertFalse(scanner.AUTO_MODE)                      # nothing trades before the demo account is confirmed
        self.assertIn("comes on by itself", self.sent[-1])

    def test_start_auto_on_a_wrong_account_is_still_refused(self):
        scanner.SETTINGS_PENDING.clear()
        with mock.patch.object(scanner, "ensure_connection", lambda: False), mock.patch.object(scanner, "wrong_account_reported", lambda *a: True):
            self.say("START AUTO")
        self.assertEqual(self.saved, [False])
        self.assertFalse(scanner.AUTO_START_REQUESTED)
        self.assertIn("refused", self.sent[-1])

    def test_start_auto_never_has_to_be_sent_twice(self):
        """Trades still open, a batch between two reports, or GitHub not saving: the wish is kept and AUTO starts by itself."""
        scanner.SETTINGS_PENDING.clear()
        batch = lambda status, error="": types.SimpleNamespace(error=error, fenced=False, status=lambda: status, number=lambda: 5,
                                                               learning_status_of=lambda n: "dispatched")
        ended = scanner.SessionLedger(); ended.start(); ended.record_accepted("1", 1.0, "E"); ended.end("Stopped manually")
        for state, ledger in ((batch("running", "could not be saved"), None), (batch("closing"), None), (batch("closed"), None),
                              (batch("running"), ended)):
            self.saved.clear(); scanner.AUTO_START_REQUESTED = False
            with mock.patch.object(scanner, "ensure_connection", lambda: True), mock.patch.object(scanner, "BATCH", state), \
                 mock.patch.object(scanner, "SESSION_LEDGER", ledger or scanner.SessionLedger()):
                self.say("START AUTO")
            self.assertEqual(self.saved, [True])
            self.assertTrue(scanner.AUTO_START_REQUESTED)
            self.assertFalse(scanner.AUTO_MODE)
            self.assertIn("you do not need to send it again", self.sent[-1])

    def test_a_command_sent_while_the_settings_are_loading_always_wins(self):
        local = []
        for command_saved, github_says, expected in ((False, True, False), (True, False, True), (None, True, True), (None, False, False)):
            local[:] = [None]
            def get(url, **kw):                                        # the owner's command arrives while GitHub is answering
                import base64, json
                local[:] = [command_saved]
                return Resp(200, {"content": base64.b64encode(json.dumps({"auto_enabled": github_says}).encode()).decode()})
            with mock.patch.object(scanner.requests, "get", get), mock.patch.object(scanner, "_read_local_auto", lambda: local[0]):
                self.assertTrue(scanner.load_auto_mode())
            self.assertEqual(scanner.AUTO_START_REQUESTED, expected, (command_saved, github_says))

    def test_a_stop_that_could_not_be_saved_is_saved_again_until_it_is(self):
        results, tries = [False, False, True], []
        with mock.patch.object(scanner, "persist_auto_mode", lambda on: tries.append(on) or results.pop(0)), \
             mock.patch.object(scanner, "AUTO_OFF_UNSAVED", False), mock.patch.object(scanner, "AUTO_START_REQUESTED", True):
            self.say("STOP AUTO")
            self.assertTrue(scanner.AUTO_OFF_UNSAVED)
            self.assertFalse(scanner.AUTO_START_REQUESTED)              # off at once, whatever GitHub does
            self.assertFalse(scanner.retry_unsaved_stop())
            self.assertTrue(scanner.retry_unsaved_stop())
            self.assertTrue(scanner.retry_unsaved_stop())               # nothing left to do: no further request
            self.assertEqual(tries, [False, False, False])


class WaitingCommandTests(unittest.TestCase):
    """A command sent during the minute of a restart used to be thrown away, even STOP AUTO."""
    NOW = 1_800_000_000

    def setUp(self):
        self.ran, self.sent, self.calls = [], [], []
        for p in (mock.patch.object(scanner, "TELEGRAM_CHAT_ID", "42"), mock.patch.object(scanner, "TELEGRAM_TOKEN", "t"),
                  mock.patch.object(scanner, "TELEGRAM_OFFSET", None), mock.patch.object(scanner, "RUNNING", False),
                  mock.patch.object(scanner, "telegram_send", lambda text, *a, **k: self.sent.append(text) or True),
                  mock.patch.object(scanner, "process_telegram_update", lambda u: self.ran.append(u["message"]["text"]))):
            p.start(); self.addCleanup(p.stop)

    def update(self, number, text, seconds_ago, chat=42):
        return {"update_id": number, "message": {"chat": {"id": chat}, "text": text, "date": self.NOW - seconds_ago}}

    def test_recent_commands_run_in_order_and_a_stop_runs_however_old(self):
        scanner.run_waiting_commands([self.update(1, "Stop Auto", 9 * 3600), self.update(2, "START AUTO", 8 * 3600),
                                      self.update(3, "M — MOMENTUM", 90), self.update(4, "START AUTO", 30)], now=self.NOW)
        self.assertEqual(self.ran, ["Stop Auto", "M — MOMENTUM", "START AUTO"])
        self.assertIn("1 old command(s) were not carried out", self.sent[-1])

    def test_a_strangers_message_is_never_mentioned(self):
        scanner.run_waiting_commands([self.update(1, "hello", 9 * 3600, chat=7)], now=self.NOW)
        self.assertEqual((self.ran, self.sent), ([], []))

    def test_waiting_commands_are_confirmed_before_they_run_so_none_runs_twice(self):
        waiting = [self.update(8, "STOP AUTO", 5), self.update(9, "STATUS", 4)]
        def get(url, params=None, timeout=None):
            self.calls.append((dict(params), list(self.ran)))
            return Resp(200, {"ok": True, "result": waiting if "offset" not in params else []})
        with mock.patch.object(scanner.requests, "get", get), mock.patch.object(scanner, "run_waiting_commands",
                                                                              lambda updates: [scanner._run_command(u) for u in updates]):
            scanner.telegram_listener()
            self.assertEqual(self.calls, [({"timeout": 0}, []), ({"offset": 10, "timeout": 0}, [])])
            self.assertEqual(self.ran, ["STOP AUTO", "STATUS"])
            scanner.telegram_listener()                       # the listener thread was restarted inside the same run
            self.assertEqual(self.ran, ["STOP AUTO", "STATUS"])


class RetryStartTests(unittest.TestCase):
    """A start that fails (set-up, tests, lost machine) used to leave the bot down until GitHub's next schedule, hours later."""
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "secret-token", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": "9",
           "TELEGRAM_TOKEN": "tg-secret", "TELEGRAM_CHAT_ID": "42"}
    NOW = 1_800_000_000

    def chain(self, status=204, **env):
        self.slept, self.posts = [], []
        def post(url, **kw):
            self.posts.append((url.split("/")[2], kw.get("json")))
            return Resp(200 if "telegram" in url else status)
        return keepalive.chain_next({**self.env, **env}, get=lambda *a, **k: Resp(200, {"workflow_runs": []}), post=post,
                                    sleep=self.slept.append, now=lambda: self.NOW)

    def test_a_run_that_worked_for_hours_is_replaced_at_once(self):
        self.assertIn("dispatched", self.chain(SCANNER_STARTED_AT=str(self.NOW - 3 * 3600), FAILED_STARTS="4"))
        self.assertEqual((self.slept, self.posts), ([], [("api.github.com", {"ref": "main"})]))

    def test_failed_starts_are_retried_with_growing_pauses_and_the_owner_is_told(self):
        for before, wait, told in (("", 30, 0), ("0", 30, 0), ("1", 60, 1), ("2", 120, 0), ("3", 240, 0), ("4", 480, 0), ("5", 600, 0),
                                   ("9", 600, 1), ("5000", 600, 0), ("nonsense", 30, 0)):
            self.assertIn("dispatched", self.chain(FAILED_STARTS=before))
            self.assertEqual(self.slept, [wait])
            self.assertEqual(sum(host == "api.telegram.org" for host, _ in self.posts), told, before)
            count = int(before) + 1 if before.isdigit() else 1
            self.assertEqual(self.posts[-1], ("api.github.com", {"ref": "main", "inputs": {"failed_starts": str(count)}}))

    def test_a_scanner_that_dies_at_once_counts_as_a_failed_start(self):
        self.chain(SCANNER_STARTED_AT=str(self.NOW - 60), FAILED_STARTS="2")
        self.assertEqual(self.slept, [120])

    def test_a_refused_request_is_tried_again_for_many_minutes_then_reported_as_failed(self):
        self.assertIn("FAILED", self.chain(status=500, SCANNER_STARTED_AT="1000"))
        self.assertEqual(len(self.posts), keepalive.DISPATCH_ATTEMPTS)
        self.assertGreater(sum(self.slept), 15 * MIN)
        self.assertLess(keepalive.RETRY_MAX_S + sum(self.slept), 40 * MIN)          # fits in the job's 45 minutes

    def test_no_secret_is_ever_printed(self):
        import contextlib, io
        def boom(url, **kw):
            raise ConnectionError(url)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertLogs(level="WARNING") as logs:
            keepalive.chain_next({**self.env, "FAILED_STARTS": "1"}, get=boom, post=boom, sleep=lambda s: None, now=lambda: self.NOW)
        text = out.getvalue() + "".join(logs.output)
        for secret in ("secret-token", "tg-secret"):
            self.assertNotIn(secret, text)

    def test_it_works_without_the_requests_package(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def answer(self, code, body=b""):
                self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def do_GET(self): seen.append(self.path); self.answer(200, b'{"workflow_runs": []}') if "/ok" in self.path else self.answer(503)
            def do_POST(self): seen.append(self.rfile.read(int(self.headers["Content-Length"])).decode()); self.answer(204)
            def log_message(self, *a): pass
        server = HTTPServer(("127.0.0.1", 0), Handler); self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start(); self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}):
            get, post = keepalive._plain_http("GET"), keepalive._plain_http("POST")
            self.assertEqual(get(base + "/ok", params={"branch": "main"}).json(), {"workflow_runs": []})
            self.assertRaises(RuntimeError, get(base + "/down").raise_for_status)
            self.assertEqual(post(base + "/x", json={"ref": "main"}).status_code, 204)
        self.assertEqual(seen, ["/ok?branch=main", "/down", '{"ref": "main"}'])

if __name__ == "__main__":
    unittest.main()
