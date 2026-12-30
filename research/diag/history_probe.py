"""Read-only check of broker_results.get_binary_option_net_profit against the live practice account. Places no orders."""
import os, sys, time
from iqoptionapi.stable_api import IQ_Option
from broker_results import get_binary_option_net_profit

c = IQ_Option(os.environ["IQ_EMAIL"], os.environ["IQ_PASSWORD"])
print("connect:", c.connect(), flush=True)
c.change_balance("PRACTICE"); time.sleep(3)
print("mode:", c.get_balance_mode(), flush=True)
for oid in sys.argv[1:]:
    t = time.time()
    try:
        print("RESULT", oid, get_binary_option_net_profit(c, oid, timeout=15), "in %.1fs" % (time.time() - t), flush=True)
    except Exception as exc:
        print("RESULT", oid, "NONE", str(exc)[:150], flush=True)
