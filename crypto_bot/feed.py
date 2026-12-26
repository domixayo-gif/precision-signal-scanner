"""Public market data, read-only, no API key. Tries several sources because some block cloud IP ranges."""
from __future__ import annotations

import json
import urllib.request

SOURCES = [
    ("binance_vision", "https://data-api.binance.vision/api/v3/klines?symbol={sym}&interval=4h&limit=300"),
    ("binance_us", "https://api.binance.us/api/v3/klines?symbol={sym}&interval=4h&limit=300"),
]
KRAKEN = "https://api.kraken.com/0/public/OHLC?pair={pair}&interval=240"
KRAKEN_PAIR = {"BTCUSDT": "XBTUSDT", "ETHUSDT": "ETHUSDT"}


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "paper-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def closed_candles(sym, now_ms):
    """Return (closes, last_close_time_ms, live_price) using only fully closed 4h candles."""
    errs = []
    for name, url in SOURCES:
        try:
            rows = _get(url.format(sym=sym))
            closed = [r for r in rows if int(r[6]) < now_ms]
            return [float(r[4]) for r in closed], int(closed[-1][6]), float(rows[-1][4])
        except Exception as e:  # noqa: BLE001 - try the next source
            errs.append(f"{name}: {e}")
    try:
        d = _get(KRAKEN.format(pair=KRAKEN_PAIR[sym]))["result"]
        rows = [v for k, v in d.items() if k != "last"][0]
        closed = [r for r in rows if int(r[0]) * 1000 + 4 * 3600 * 1000 <= now_ms]
        return [float(r[4]) for r in closed], int(closed[-1][0]) * 1000, float(rows[-1][4])
    except Exception as e:  # noqa: BLE001
        errs.append(f"kraken: {e}")
    raise RuntimeError("no data source worked: " + "; ".join(errs))
