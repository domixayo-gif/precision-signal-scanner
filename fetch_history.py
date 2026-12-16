"""Download historical 1-minute candles to CSV for backtest.py. READ-ONLY: it never places an order.

    IQ_EMAIL=... IQ_PASSWORD=... python fetch_history.py --assets EURUSD-OTC,GBPUSD-OTC --days 7 --out history/

Credentials come only from the environment and are never printed. It selects the PRACTICE balance and
only calls get_candles. UNTESTED against the live broker (tests use a fake client). Run it on your own
machine/VPS, not while the scanner is running on the same IQ Option login, in case the broker allows only
one active session per account (not verified).
"""
import argparse
import csv
import os
import sys
import time

PAGE = 1000   # candles per request


def download(client, asset, days, now=None, sleep=0.3, page=PAGE):
    """Return de-duplicated, sorted candles for the last `days` days, paging backwards in time."""
    end = int(now if now is not None else time.time())
    stop = end - int(days * 86400)
    by_from = {}
    while end > stop:
        batch = client.get_candles(asset, 60, page, end) or []
        starts = [int(c["from"]) for c in batch if "from" in c]
        if not starts:
            break
        for c in batch:
            by_from[int(c["from"])] = {"from": int(c["from"]), "open": float(c["open"]), "high": float(c["max"]),
                                       "low": float(c["min"]), "close": float(c["close"])}
        oldest = min(starts)
        if oldest >= end:        # no progress -> stop instead of looping forever
            break
        end = oldest
        time.sleep(sleep)
    return [by_from[k] for k in sorted(by_from) if k >= stop]


def write_csv(path, candles):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["from", "open", "high", "low", "close"])
        for c in candles:
            writer.writerow([c["from"], c["open"], c["high"], c["low"], c["close"]])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--assets", required=True)
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--out", default="history")
    args = parser.parse_args(argv)
    email, password = os.getenv("IQ_EMAIL", ""), os.getenv("IQ_PASSWORD", "")
    if not (email and password):
        sys.exit("Set IQ_EMAIL and IQ_PASSWORD in the environment.")
    from iqoptionapi.stable_api import IQ_Option
    client = IQ_Option(email, password)
    ok, _reason = client.connect()
    if not ok:
        sys.exit("Could not connect to IQ Option (details withheld).")
    client.change_balance("PRACTICE")
    os.makedirs(args.out, exist_ok=True)
    for asset in [a.strip() for a in args.assets.split(",") if a.strip()]:
        candles = download(client, asset, args.days)
        write_csv(os.path.join(args.out, f"{asset}.csv"), candles)
        print(f"{asset}: {len(candles)} candles", file=sys.stderr)


if __name__ == "__main__":
    main()
