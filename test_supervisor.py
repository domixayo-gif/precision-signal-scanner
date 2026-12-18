import unittest
from unittest import mock

import supervisor


class Child:
    def __init__(self, code=1):
        self.code = code

    def wait(self):
        return self.code

    def poll(self):
        return self.code

    def terminate(self):
        return None


class SupervisorTests(unittest.TestCase):
    def test_backoff_grows_to_cap_and_resets_after_stable_uptime(self):
        self.assertEqual(supervisor.next_backoff(5, 1), 10)
        self.assertEqual(supervisor.next_backoff(150, 1), 300)
        self.assertEqual(supervisor.next_backoff(300, 1), 300)
        self.assertEqual(supervisor.next_backoff(300, 600), 5)

    def test_restart_limit_stops_repeated_crash_loop(self):
        delays = []
        clock_values = iter([0, 1, 2, 3, 4, 5])
        with mock.patch.object(supervisor.subprocess, "Popen", side_effect=[Child(), Child(), Child()]), \
             mock.patch.object(supervisor.signal, "signal"):
            result = supervisor.run(command=["scanner.py"], sleep=delays.append,
                                    clock=lambda: next(clock_values), max_restarts=2)
        self.assertEqual(result, 1)
        self.assertEqual(delays, [10, 20])


if __name__ == "__main__":
    unittest.main()
