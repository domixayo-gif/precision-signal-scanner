"""Read-only probe: does IQ Option's closed-option history contain given order ids? Places no orders."""
import json, os, sys, time
from iqoptionapi.stable_api import IQ_Option

wanted = sys.argv[1:]
c = IQ_Option(os.environ["IQ_EMAIL"], os.environ["IQ_PASSWORD"])
print("connect:", c.connect())
c.change_balance("PRACTICE"); time.sleep(2)
print("mode:", c.get_balance_mode())
api = c.api
for kinds in ("binary,turbo", "binary", "turbo", "digital-option", "binary,turbo,digital-option"):
    for n in (100, 300):
        api.get_options_v2_data = None
        try:
            api.get_options_v2(n, kinds)
        except Exception as exc:
            print(kinds, n, "request error:", exc); continue
        for _ in range(60):
            if getattr(api, "get_options_v2_data", None) is not None: break
            time.sleep(0.25)
        p = getattr(api, "get_options_v2_data", None)
        rows = (p or {}).get("msg", {}).get("closed_options", []) if isinstance(p, dict) else []
        ids = []
        for r in rows:
            v = r.get("id"); ids += v if isinstance(v, (list, tuple)) else [v]
        ts = [r.get("close_time") or r.get("expiration_time") or r.get("created") for r in rows]
        hit = [w for w in wanted if w in {str(i) for i in ids}]
        print(f"kinds={kinds!r} n={n} payload={'none' if p is None else type(p).__name__} rows={len(rows)} hits={hit} sample_ids={ids[:3]} first_keys={sorted(rows[0].keys()) if rows else None} times={ts[:2]}..{ts[-1:]}")
        if rows and n == 100 and kinds == "binary,turbo":
            print("sample row:", json.dumps(rows[0], default=str)[:600])
for w in wanted:
    try:
        print("async", w, json.dumps(c.get_async_order(int(w)), default=str)[:400])
    except Exception as exc:
        print("async", w, "error", exc)
