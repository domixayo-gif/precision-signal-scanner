"""Read-only probe: which IQ Option calls still return closed-option results? Places no orders."""
import json, os, sys, time, threading
from iqoptionapi.stable_api import IQ_Option
import iqoptionapi.ws.client as wsc

wanted = sys.argv[1:]
seen = {}
orig = wsc.WebsocketClient.on_message
QUIET = {"heartbeat", "timeSync", "candle-generated", "candles-generated", "quote-generated", "front", "alert-changed",
         "instrument-quotes-generated", "top-assets-updated", "commission-changed", "live-deal-binary-option-placed",
         "live-deal-digital-option", "live-deal", "option", "positions-state", "tpsl-changed", "traders-mood-changed"}
def hook(self, message):
    try:
        m = json.loads(str(message)); n = m.get("name")
        txt = str(message)
        if n not in QUIET or any(w in txt for w in wanted):
            seen.setdefault(n, []).append(txt[:700])
    except Exception:
        pass
    return orig(self, message)
wsc.WebsocketClient.on_message = hook

c = IQ_Option(os.environ["IQ_EMAIL"], os.environ["IQ_PASSWORD"])
print("connect:", c.connect(), flush=True)
c.change_balance("PRACTICE"); time.sleep(3)
api = c.api
def names(): return {k: len(v) for k, v in seen.items()}
def show(tag, since):
    time.sleep(8)
    new = {k: v for k, v in seen.items() if k not in since}
    print(tag, "-> names after request:", {k: len(v) for k, v in seen.items()}, flush=True)
    for k, v in seen.items():
        for t in v[-1:]:
            if any(w in t for w in wanted) or "closed_options" in t:
                print("   MATCH", k, t[:700], flush=True)
base = dict(seen)
api.get_options_v2_data = None; api.get_options_v2(100, "binary,turbo"); show("get-options v2", base)
print("v2 data:", None if api.get_options_v2_data is None else str(api.get_options_v2_data)[:600], flush=True)
base = dict(seen); api.api_game_getoptions_result = None; api.get_options(100); show("api_game_getoptions", base)
print("v1 data:", str(getattr(api, "api_game_getoptions_result", None))[:600], flush=True)
base = dict(seen); api.game_betinfo.isSuccessful = None; api.get_betinfo(int(wanted[0])); show("betinfo", base)
print("betinfo:", api.game_betinfo.isSuccessful, str(getattr(api.game_betinfo, "dict", None))[:600], flush=True)
for kind in ("turbo-option", "binary-option"):
    base = dict(seen); api.position_history_v2 = None
    try: api.get_position_history_v2(kind, 30, 0, 0, 0)
    except Exception as e: print("hist v2 error", e)
    show("position-history " + kind, base)
    print("hist v2:", str(getattr(api, "position_history_v2", None))[:900], flush=True)
for w in wanted:
    print("async", w, json.dumps(c.get_async_order(int(w)), default=str)[:300], flush=True)
