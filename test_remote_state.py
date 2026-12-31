import base64, datetime, json, os, tempfile, unittest
from remote_state import GitHubFileStore
from risk_limits import DailyLossTracker


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}
    def json(self): return self._body
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(f"HTTP {self.status_code}")


class FakeHttp:
    def __init__(self, files=None, put_codes=(200,)):
        self.files, self.puts, self.put_codes = files or {}, [], list(put_codes)
    def get(self, url, headers=None, params=None, timeout=None):
        if url in self.files:
            return Resp(200, {"content": base64.b64encode(json.dumps(self.files[url]).encode()).decode(), "sha": "abc"})
        return Resp(404)
    def put(self, url, headers=None, json=None, timeout=None):
        self.puts.append(json)
        code = self.put_codes.pop(0) if self.put_codes else 200
        return Resp(code)


class StoreTests(unittest.TestCase):
    def test_load_missing_returns_none_and_error_raises(self):
        self.assertIsNone(GitHubFileStore("t", "o/r", "b", "f.json", http=FakeHttp()).load())
        class Boom(FakeHttp):
            def get(self, *a, **k): return Resp(500)
        with self.assertRaises(Exception):
            GitHubFileStore("t", "o/r", "b", "f.json", http=Boom()).load()

    def _flaky(self, *trouble):
        """An API that fails with the given troubles first, then works."""
        todo, url = list(trouble), "https://api.github.com/repos/o/r/contents/f.json"
        class Flaky(FakeHttp):
            def _maybe_fail(self):
                if todo:
                    item = todo.pop(0)
                    if isinstance(item, int): return Resp(item)
                    raise item
            def get(self, *a, **k): return self._maybe_fail() or super().get(*a, **k)
            def put(self, *a, **k): return self._maybe_fail() or super().put(*a, **k)
        clock, slept = [0.0], []
        def sleep(s): slept.append(s); clock[0] += s
        http = Flaky({url: {"net": 1}})
        make = lambda seconds: GitHubFileStore("t", "o/r", "b", "f.json", http=http, sleep=sleep, clock=lambda: clock[0], retry_seconds=seconds)
        return make, http, slept

    def test_a_short_github_problem_is_waited_out(self):
        import requests
        make, http, slept = self._flaky(502, requests.ConnectionError("reset"), 429)
        self.assertEqual(make(10).load(), {"net": 1})
        self.assertEqual(len(slept), 3)
        make, http, slept = self._flaky(503, requests.Timeout("slow"))
        self.assertTrue(make(10).save({"net": 2}))
        self.assertEqual(len(http.puts), 1)

    def test_a_long_problem_still_fails_and_a_real_refusal_fails_at_once(self):
        make, http, slept = self._flaky(*[503] * 50)
        with self.assertRaises(Exception):
            make(10).load()
        self.assertLessEqual(sum(slept), 10)
        make, http, slept = self._flaky(403)
        with self.assertRaises(Exception):
            make(10).load()
        self.assertEqual(slept, [])
        make, http, slept = self._flaky(503)
        with self.assertRaises(Exception):
            make(0).load()                                  # other files keep the old behaviour: no waiting
        self.assertEqual(slept, [])

    def test_save_sends_branch_and_sha_and_retries_on_conflict(self):
        url = "https://api.github.com/repos/o/r/contents/f.json"
        http = FakeHttp({url: {"x": 1}}, put_codes=(409, 200))
        self.assertTrue(GitHubFileStore("t", "o/r", "bot-state", "f.json", http=http).save({"net": -2}))
        self.assertEqual(len(http.puts), 2)
        self.assertEqual(http.puts[-1]["branch"], "bot-state")
        self.assertEqual(http.puts[-1]["sha"], "abc")


class SharedDailyStateTests(unittest.TestCase):
    def setUp(self):
        self.day = datetime.datetime(2026, 12, 16, 12, tzinfo=datetime.timezone.utc)
        self.dir = tempfile.mkdtemp()

    def tracker(self, store, limit=10, name="d.json"):
        return DailyLossTracker(os.path.join(self.dir, name), limit, clock=lambda: self.day, store=store)

    class MemStore:
        def __init__(self, data=None, fail=False): self.data, self.fail, self.saves = data, fail, 0
        def load(self):
            if self.fail: raise RuntimeError("network down")
            return self.data
        def save(self, d): self.data, self.saves = d, self.saves + 1

    def test_limit_survives_a_restart_with_no_local_file(self):
        store = self.MemStore()
        self.tracker(store).record(-7)
        restarted = self.tracker(store, name="fresh.json")       # new runner: no local file
        self.assertEqual(restarted.net, -7)
        restarted.record(-3)
        self.assertTrue(restarted.blocked(0))

    def test_profit_total_survives_restart(self):
        store = self.MemStore()
        self.tracker(store).record(6)
        self.assertEqual(self.tracker(store, name="fresh.json").net_today(), 6)

    def test_unreadable_shared_state_fails_closed(self):
        t = self.tracker(self.MemStore(fail=True))
        self.assertTrue(t.load_error)
        self.assertTrue(t.blocked(0))

    def test_other_day_state_is_ignored(self):
        store = self.MemStore({"day": "2026-12-15", "net": -9})
        self.assertEqual(self.tracker(store).net, 0)

    def test_limit_off_never_blocks_even_with_error(self):
        self.assertFalse(self.tracker(self.MemStore(fail=True), limit=0).blocked(0))


if __name__ == "__main__":
    unittest.main()
