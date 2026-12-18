"""Restart-on-crash supervisor for scanner.py.

Runs the scanner as a child process. If it exits for any reason other than a
requested stop, it is restarted with exponential backoff. The backoff resets
after the child has stayed up for STABLE_SECONDS. This module never connects to
a broker and never places orders. The child enforces broker-verified PRACTICE
mode; ORDER_EXECUTION=off disables demo order submission.
"""
import logging
import os
import signal
import subprocess
import sys
import time

from runtime_safety import setup_logging

BACKOFF_START = 5
BACKOFF_MAX = 300
STABLE_SECONDS = 600


def next_backoff(current, uptime, stable=STABLE_SECONDS, start=BACKOFF_START, cap=BACKOFF_MAX):
    """Delay before the next restart, given the last delay and how long the child lived."""
    if uptime >= stable:
        return start
    return min(cap, max(start, current * 2))


def run(command=None, sleep=time.sleep, clock=time.time, max_restarts=None):
    command = command or [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "scanner.py")]
    stop = {"requested": False, "child": None}

    def _stop(signum, _frame):
        stop["requested"] = True
        logging.warning("Supervisor received signal %s; stopping scanner.", signum)
        child = stop["child"]
        if child and child.poll() is None:
            child.terminate()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except ValueError:  # not in main thread (tests)
        pass

    delay, restarts = BACKOFF_START, 0
    while not stop["requested"]:
        started = clock()
        logging.info("SUPERVISOR: starting scanner (restart #%d).", restarts)
        stop["child"] = subprocess.Popen(command)
        code = stop["child"].wait()
        uptime = clock() - started
        if stop["requested"]:
            break
        logging.error("SUPERVISOR: scanner exited with code %s after %.0fs.", code, uptime)
        restarts += 1
        if max_restarts is not None and restarts > max_restarts:
            return 1
        delay = next_backoff(delay, uptime)
        logging.info("SUPERVISOR: restarting in %ds.", delay)
        sleep(delay)
    logging.info("SUPERVISOR: stopped.")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(run())
