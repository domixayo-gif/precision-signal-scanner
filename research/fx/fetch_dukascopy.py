"""Download Dukascopy 1-minute BID candles (public datafeed) into compressed npz files.

usage: python fetch_dukascopy.py OUTDIR PAIRS YEAR_FROM YEAR_TO   e.g.  data EURUSD,GBPUSD 2022 2025
Record layout of *_candles_min_1.bi5 (lzma, big-endian, 24 bytes): seconds-from-midnight, open, close, low, high (int, price*scale), volume (float32).
"""
import datetime as dt, lzma, os, struct, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
import numpy as np

def fetch_day(pair, day):
    url = f"https://datafeed.dukascopy.com/datafeed/{pair}/{day.year}/{day.month-1:02d}/{day.day:02d}/BID_candles_min_1.bi5"
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code in (404, 403):
                return day, None
            time.sleep(1 + attempt)
        except Exception:
            time.sleep(1 + attempt)
    else:
        return day, "ERR"
    if not raw:
        return day, None
    data = lzma.decompress(raw)
    scale = 1000.0 if pair.endswith("JPY") else 100000.0
    base = int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp())
    rows = [(base + t, o / scale, h / scale, l / scale, c / scale) for t, o, c, l, h, _v in struct.iter_unpack(">IIIIIf", data)]
    return day, rows

T0 = time.time()

def main(out, pairs, y0, y1):
    os.makedirs(out, exist_ok=True)
    for pair in pairs:
        for year in range(y0, y1 + 1):
            end = min(dt.date(year, 12, 31), dt.date.today() - dt.timedelta(days=1))
            days = [dt.date(year, 1, 1) + dt.timedelta(d) for d in range((end - dt.date(year, 1, 1)).days + 1)]
            days = [d for d in days if d.weekday() < 5 or True]
            with ThreadPoolExecutor(8) as ex:
                res = list(ex.map(lambda d: fetch_day(pair, d), days))
            rows, errs = [], 0
            for _d, r in sorted(res, key=lambda x: x[0]):
                if r == "ERR": errs += 1
                elif r: rows.extend(r)
            arr = np.array(rows, dtype=np.float64)
            if len(arr):
                np.savez_compressed(os.path.join(out, f"{pair}_{year}.npz"), t=arr[:, 0].astype(np.int64), ohlc=arr[:, 1:].astype(np.float32))
            print(pair, year, len(rows), "errors", errs, "t=%.0fs" % (time.time() - T0), flush=True)

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2].split(","), int(sys.argv[3]), int(sys.argv[4]))
