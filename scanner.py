import os, time, math, logging, threading, traceback, requests, queue, re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from iqoptionapi.stable_api import IQ_Option
import iqoptionapi.constants as OP_code
from asset_execution import find_enabled_turbo_active_id
from breakout_retest_filter import build_entry_signal
from trend_filter import classify_trend, is_strong_trend
from execution_guard import TradeExposureGuard, classify_profit
from broker_results import get_binary_option_net_profit
from order_tracking import parse_order_response, match_unrecorded_order
from account_mode import load_account_config, mode_matches, LiveArming
from risk_limits import DailyLossTracker
from batch_manager import BatchManager, BATCH_STAKE, BATCH_LOSS_LIMIT, BATCH_PROFIT_TARGET, BATCH_MAX_TRADES
import strategy_overlay
import journal_persistence
from batch_journal_reconciliation import reconcile_batch_journal
import uuid
from remote_state import GitHubFileStore
from momentum_strategy import calculate_signal as calculate_momentum_signal
from ema_strategy import calculate_signal as calculate_ema_signal
from session_reporting import SessionLedger
from ema_trade_history import EmaTradeHistory
from fusion_strategy import calculate_signal as calculate_fusion_signal
from market_conditions import describe_conditions, confidence_score
from expiry_policy import decide_expiry, load_evidence
from signal_journal import SignalJournal
import base64, json
from runtime_safety import setup_logging, order_execution_enabled, reconnect_delay

def select_breakout_expiry(direction, trend_5m, trend_15m, strong_15m=False):
    """Choose 5/10/15m from closed higher-timeframe trend alignment.

    The 5-minute trend remains mandatory. Sideways, unavailable, or opposing
    15-minute trend selects 5m; aligned 15m selects 10m; strong alignment 15m.
    """
    direction = str(direction or "").lower()
    required = "up" if direction == "call" else "down" if direction == "put" else ""
    if not required or str(trend_5m).lower() != required:
        return 5
    if str(trend_15m).lower() != required:
        return 5
    return 15 if bool(strong_15m) else 10


# PURE BREAKOUT & RETEST — PRACTICE ONLY.
BOT_NAME = "Breakout & Retest IQ Option Scanner"
# DEMO order execution is enabled when ORDER_EXECUTION is unset or "demo"; set "off" to disable orders.
# The batch manager is PRACTICE-only and every order still requires broker-verified PRACTICE mode.
AUTO_TRADING_ALLOWED = order_execution_enabled()
ACCOUNT = load_account_config(os.environ)   # PRACTICE by default; batch_manager.PRACTICE_ONLY blocks REAL orders.
ACCOUNT_MODE, ACCOUNT_LABEL = ACCOUNT.mode, ACCOUNT.label
STAKE, EXPIRY_MINUTES, CANDLE_SECONDS, LOOKBACK_CANDLES = ACCOUNT.stake, 2, 60, 60
STATE_BRANCH = os.getenv("STATE_BRANCH", "bot-state")
def _remote_store(path):
    token, repo = os.getenv("GITHUB_TOKEN", ""), os.getenv("GITHUB_REPOSITORY", "")
    return GitHubFileStore(token, repo, STATE_BRANCH, path) if token and repo else None


def _save_versioned(store, payload):
    """Save a shared snapshot only if its file version has not changed since the read."""
    loader = getattr(store, "load_with_version", None)
    if callable(loader):
        _, version = loader()
        return store.save(payload, expected_sha=version)
    return store.save(payload)

def remote_journal_configured():
    return bool(GITHUB_TOKEN or GITHUB_REPOSITORY)
# The daily loss limit is NO LONGER a trading restriction (limit 0 = never blocks). Daily P/L is still recorded for information.
DAILY = DailyLossTracker(os.path.join(os.getenv("STATE_DIR", "state"), "daily_pnl.json"), 0, store=_remote_store("daily_pnl.json"))


def _archive_batch(number, record):
    """Permanent copy of a closed batch (the learning system reads these). Raises on failure."""
    local = os.path.join(os.getenv("STATE_DIR", "state"), "batches")
    os.makedirs(local, exist_ok=True)
    local_path = os.path.join(local, f"batch-{number:04d}.json")
    if os.path.exists(local_path):
        with open(local_path, encoding="utf-8") as handle:
            existing = json.load(handle)
        if existing != record:
            raise RuntimeError(f"closed batch archive {number} already exists with different content")
    else:
        with open(local_path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, separators=(",", ":"))
    store = _remote_store(f"batches/batch-{number:04d}.json")
    if store is not None:
        existing, version = store.load_with_version()
        if existing is not None:
            if existing != record:
                raise RuntimeError(f"remote closed batch archive {number} already exists with different content")
            return True
        store.save(record, expected_sha=version)


# Persistent trading batches ($1 stake, -$20 / +$30 / 100 trades). State is shared on the bot-state branch so a restart
# resumes the SAME batch. If the state cannot be read or saved, orders are refused (fail closed).
BATCH = BatchManager(os.path.join(os.getenv("STATE_DIR", "state"), "batch_state.json"), store=_remote_store("batch_state.json"),
                     archive=_archive_batch, instance_id=f"run-{os.getenv('GITHUB_RUN_ID', 'local')}-{uuid.uuid4().hex[:8]}")
OVERLAY = None   # validated learned block-only filter for the ACTIVE strategy (see strategy_overlay.py)
STATUS_STORE = _remote_store("status.json")
# Adaptive expiry: records every signal + shadow outcomes at 1/2/3/5/6 min. A non-default expiry is used
# ONLY when the committed expiry_evidence.json proves it (see expiry_policy.py); otherwise each
# strategy keeps its existing expiry. ADAPTIVE_EXPIRY=off ignores the evidence file (journal still records).
ADAPTIVE_EXPIRY = os.getenv("ADAPTIVE_EXPIRY", "on").strip().lower() != "off"
EXPIRY_EVIDENCE = load_evidence() if ADAPTIVE_EXPIRY else None
JOURNAL = SignalJournal(os.path.join(os.getenv("STATE_DIR", "state"), "signal_journal.json"))
LIVE_ARMING = LiveArming()
MIN_CLOSED_CANDLES = 28
SCAN_INTERVAL_SECONDS, REQUEST_PAUSE_SECONDS, RECONNECT_SECONDS = 30, 0.12, 30
HEARTBEAT_SECONDS, REQUEST_TIMEOUT = 300, 15
MAX_SYMBOLS_PER_SCAN, TOP_SIGNALS, PROGRESS_EVERY = 40, 3, 10
MAX_SIGNAL_AGE_SECONDS, ORDER_REQUEST_TIMEOUT = 90, 12
MAX_CONCURRENT_TRADES = 3
# Batch limits live in batch_manager.py as constants (not environment variables) so nothing can loosen them at runtime.
MAX_TRADES_PER_AUTO_SESSION = BATCH_MAX_TRADES
RUN_PROFIT_TARGET = BATCH_PROFIT_TARGET
LATE_RESPONSE_WAIT_SECONDS, HISTORY_SETTLE_SECONDS, RESULT_EXTRA_WAIT_SECONDS = 90, 20, 90
MAX_CONSECUTIVE_ORDER_TIMEOUTS = 3
HISTORY_LOCK_WAIT_SECONDS = 2
MARKET_MODE = "BOTH"
# The newest candle the broker returns is still forming and is dropped, so ask for
# more 5-minute candles than the strategies need (EMA needs 80 closed).
FIVE_MIN_FETCH_COUNT = 100
STRATEGY_SETTINGS = {
    "B": {"name": "Breakout & Retest", "expiry_minutes": 2, "scan_interval_seconds": 30, "lookback": 60},
    "M": {"name": "Momentum 10", "expiry_minutes": 1, "scan_interval_seconds": 60, "lookback": 50},
    "E": {"name": "EMA Precision Pullback — EMA20/50 + ADX/DI + CHOP25/ATR + 5m trend", "expiry_minutes": 2, "scan_interval_seconds": 30, "lookback": 300},
    "F": {"name": "Precision Fusion X — Strict Confluence", "expiry_minutes": 2, "scan_interval_seconds": 30, "lookback": 300},
}
ACTIVE_STRATEGY = "E"
STRATEGY_GENERATION = 0
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main")
# Enabled: executable 1-minute setups must agree with the closed 5-minute trend.
FIVE_MINUTE_TREND_FILTER_ENABLED = True
IQ_EMAIL, IQ_PASSWORD = os.getenv("IQ_EMAIL", ""), os.getenv("IQ_PASSWORD", "")
TELEGRAM_TOKEN, TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", "")
setup_logging()  # redacted console + optional rotating file log (LOG_DIR); crash hooks
try:
    IQ_Option._IQ_Option__get_digital_open = lambda self: None
except Exception:
    logging.warning("Could not disable digital-open discovery.")

IQ, RUNNING, AUTO_MODE = None, True, False
TELEGRAM_OFFSET = None
STATE_LOCK = threading.RLock()
JOURNAL_PUBLISH_LOCK = threading.RLock()
JOURNAL_REMOTE_READY = False
JOURNAL_REMOTE_LOAD_ERROR = ""
CLIENT_LOCKS_GUARD = threading.Lock()
CLIENT_LOCKS = {}
RECONNECT_LOCK = threading.RLock()
SCAN_IN_PROGRESS = False
MANUAL_SCAN_REQUESTED = False
SCAN_RESULTS_QUEUE = queue.Queue()
EXECUTION_QUEUE = queue.Queue()
LAST_SIGNAL_BY_ASSET = {}
MANUAL_SIGNAL_SENT_BY_ASSET = {}
LAST_HEARTBEAT = LAST_SCAN_STARTED = LAST_SCAN_FINISHED = 0
LAST_ASSET_COUNT = LAST_SCAN_SCANNED = LAST_SCAN_TOTAL = LAST_SCAN_CANDIDATES = ASSET_CURSOR = 0
LAST_SCAN_TIMED_OUT, LAST_SCAN_ERROR = False, ""
LAST_REJECTIONS = {}
LAST_SCAN_DECISIONS = []
MAX_SCAN_DECISIONS = 100
LAST_ASSET_DIAGNOSTIC = "Asset discovery has not run yet."
LAST_ASSET_DISCOVERY_MODE = "NOT RUN"
BROKER_ACTIVE_NAMES = {}
LAST_TURBO_INIT_INFO = {}
TRADE_EXPOSURE = TradeExposureGuard(max_open_trades=MAX_CONCURRENT_TRADES,
                                     expiry_seconds=2 * 60, expiry_grace_seconds=10)
ORDER_ATTEMPTS = ORDER_ACCEPTED = ORDER_REJECTED = 0
IN_FLIGHT_ORDER_REQUESTS = 0
AUTO_SESSION_GENERATION = 0
AUTO_STOP_REASON = "Not stopped in this run"
AUTO_START_REQUESTED = False
AUTO_STATE_PERSIST_ERROR = ""
SESSION_LEDGER = SessionLedger()
EMA_TRADE_HISTORY = EmaTradeHistory()
SESSION_REPORT_LOCK = threading.Lock()
LAST_ORDER_STATUS = "No order attempt yet"
ORDER_UNKNOWN = CONSECUTIVE_ORDER_TIMEOUTS = UNKNOWN_ORDER_COUNTER = 0


def utc_now():
    return datetime.now(timezone.utc)


def money(value):
    try:
        return f"${float(value):.2f}"
    except Exception:
        return "Unavailable"


def safe_float(value, default=0.0):
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except Exception:
        return default


def clear_pending_execution_queue():
    """Discard queued signals so a stopped AUTO session cannot replay them."""
    cleared = 0
    while True:
        try:
            EXECUTION_QUEUE.get_nowait()
            cleared += 1
        except queue.Empty:
            break
    if cleared:
        logging.info("Cleared %d pending execution signal(s).", cleared)
    return cleared


def annotate_signal(signal, strategy, closed, closed_5m, candles, timeframe, require_journal=False):
    """Describe market conditions, pick the expiry (evidence-gated) and journal the signal.

    Returns False only when the committed evidence says this regime is confidently below break-even.
    Any internal error keeps the strategy's existing expiry and lets the signal through unchanged.
    """
    try:
        conditions = describe_conditions(closed, closed_5m)
        decision = decide_expiry(strategy, conditions, EXPIRY_EVIDENCE)
        confidence = confidence_score(conditions, str(signal.get("direction", "")))
        entry_price = float(candles[-1]["close"])   # latest price seen in this scan
        signal["journal_id"] = JOURNAL.record_signal(signal, conditions, decision, confidence, entry_price, timeframe,
                                                             force=require_journal)
        if require_journal and not signal.get("journal_id"):
            logging.error("AUTO signal refused: a durable journal ID could not be created.")
            return False
        signal["market_regime"], signal["expiry_reason"] = decision.regime, decision.reason
        if decision.avoid:
            logging.info("Signal skipped by evidence: %s %s regime=%s (%s)", strategy, signal.get("asset"), decision.regime, decision.reason)
            return False
        if int(decision.expiry) != int(signal.get("expiry_minutes", decision.expiry)):
            logging.info("Adaptive expiry: %s %s %s -> %dm (%s)", strategy, signal.get("asset"), decision.regime,
                         decision.expiry, decision.reason)
        signal["expiry_minutes"] = int(decision.expiry)
    except Exception:
        logging.exception("Adaptive expiry annotation failed; using the strategy's existing expiry.")
        if require_journal:
            return False
    return True


def persist_signal_before_order(signal):
    """Persist the signal context before an AUTO order can be sent."""
    jid = str(signal.get("journal_id") or "")
    if not jid:
        return False
    try:
        if not JOURNAL_REMOTE_READY or JOURNAL_REMOTE_LOAD_ERROR:
            logging.error("Refusing order: remote signal journal was not restored successfully: %s", JOURNAL_REMOTE_LOAD_ERROR or "load not complete")
            return False
        with JOURNAL_PUBLISH_LOCK:
            row = JOURNAL.get_row(jid)
            if row is None:
                return False
            JOURNAL.save()
            if GITHUB_TOKEN and GITHUB_REPOSITORY:
                day = time.strftime("%Y-%m-%d", time.gmtime(int(row.get("ts", 0))))
                store = _remote_store(f"journal/{day}.json")
                if store is None:
                    JOURNAL._mark_dirty()
                    return False
                loader = getattr(store, "load_with_version", None)
                if callable(loader):
                    remote, version = loader()
                    versioned = True
                else:
                    remote, version, versioned = store.load(), None, False
                JOURNAL.merge_remote(remote)
                if JOURNAL.get_row(jid) is None:
                    JOURNAL._mark_dirty()
                    return False
                JOURNAL.save()
                snap = JOURNAL.snapshot(day)
                if versioned:
                    store.save(snap, expected_sha=version)
                else:
                    store.save(snap)
            return True
    except Exception as exc:
        with JOURNAL._lock:
            JOURNAL._mark_dirty()
        logging.error("Could not persist signal %s before order: %s", jid, exc)
        return False


def queue_auto_signal(signal, expected_generation=None):
    """Queue only a signal produced during the current AUTO session."""
    with STATE_LOCK:
        if (not AUTO_MODE or expected_generation is None
                or expected_generation != AUTO_SESSION_GENERATION
                or not JOURNAL_REMOTE_READY or JOURNAL_REMOTE_LOAD_ERROR):
            return False
        queued = dict(signal)
        queued["_auto_generation"] = expected_generation
        EXECUTION_QUEUE.put(queued)
        return True


def client_api_lock(client):
    key = id(client)
    with CLIENT_LOCKS_GUARD:
        if key not in CLIENT_LOCKS:
            CLIENT_LOCKS[key] = threading.RLock()
        return CLIENT_LOCKS[key]


def telegram_send(message, keyboard=True):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        logging.info("Telegram unavailable: %s", message)
        return False
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": str(message)[:4000], "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"keyboard": [
            [{"text":"B — BREAKOUT"},{"text":"M — MOMENTUM"}],
            [{"text":"E — EMA"},{"text":"F — FUSION"}],
            [{"text":"START AUTO"}],
            [{"text":"STOP AUTO"},{"text":"SCAN MARKET"}],
            [{"text":"STATUS"}],
            [{"text":"REGULAR PAIRS"},{"text":"OTC PAIRS"},{"text":"BOTH MARKETS"}]
        ], "resize_keyboard": True}
    try:
        response = requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                                 json=payload, timeout=12)
        response.raise_for_status()
        return True
    except Exception as exc:
        logging.warning("Telegram send failed: %s", exc)
        return False


def send_session_report_if_ready():
    """Send one final report after accepted orders are resolved or marked unknown."""
    with SESSION_REPORT_LOCK:
        with STATE_LOCK:
            if not SESSION_LEDGER.ready_to_report():
                return False
            if IN_FLIGHT_ORDER_REQUESTS > 0:
                return False
            report = SESSION_LEDGER.build_report()
        if not report:
            return False
        if telegram_send(report):
            with STATE_LOCK:
                SESSION_LEDGER.mark_report_sent()
            logging.info("AUTO session report sent to Telegram.")
            return True
        logging.warning("AUTO session report could not be delivered; it remains eligible for retry.")
        return False


def connect_iq(timeout=40):
    """Connect without allowing a stalled IQ Option handshake to freeze the scanner loop."""
    global IQ
    logging.info("BROKER CONNECTING (%s account).", ACCOUNT_LABEL)
    if not IQ_EMAIL or not IQ_PASSWORD:
        raise RuntimeError("Missing IQ_EMAIL or IQ_PASSWORD secret.")

    result_queue = queue.Queue(maxsize=1)

    def connection_worker():
        client = None
        try:
            client = IQ_Option(IQ_EMAIL, IQ_PASSWORD)
            result = client.connect()
            if result is False:
                raise RuntimeError("IQ Option connection failed.")
            for _ in range(15):
                try:
                    if client.check_connect():
                        break
                except Exception:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("IQ Option connection timed out.")
            client.change_balance(ACCOUNT_MODE)
            time.sleep(1)
            try:
                mode = str(client.get_balance_mode()).upper()
            except Exception:
                mode = ""
            if not mode_matches(ACCOUNT_MODE, mode):
                raise RuntimeError(f"Safety stop: {ACCOUNT_MODE} account mode could not be verified (broker reports {mode or 'nothing'}).")
            balance = safe_float(client.get_balance(), 0.0)
            result_queue.put_nowait(("ok", client, balance))
        except Exception as exc:
            try:
                result_queue.put_nowait(("error", str(exc), None))
            except queue.Full:
                pass

    threading.Thread(target=connection_worker, daemon=True, name="iq-connect").start()
    try:
        result = result_queue.get(timeout=timeout)
    except queue.Empty:
        raise RuntimeError(f"IQ Option connection attempt exceeded {timeout}s; scanner will retry without freezing.")
    if result[0] != "ok":
        raise RuntimeError(result[1])
    IQ = result[1]
    balance = result[2]
    logging.info("Connected in %s. Balance %s", ACCOUNT_LABEL, money(balance))
    telegram_send(f"🟢 IQ OPTION CONNECTED\nAccount: {ACCOUNT_LABEL}\nBalance: {money(balance)}\nSelected strategy: {ACTIVE_STRATEGY} — {STRATEGY_SETTINGS[ACTIVE_STRATEGY]['name']}\nAUTO MODE: {'ON' if AUTO_MODE else 'OFF'}\nFixed stake, no martingale or recovery staking.\nManual scans never place trades.")

def practice_mode_verified(timeout=15):
    client = IQ
    if client is None:
        return False
    lock = client_api_lock(client)
    if not lock.acquire(timeout=timeout):
        logging.warning("PRACTICE verification deferred: IQ Option API is busy.")
        return False
    try:
        connected = bool(client.check_connect())
        mode = str(client.get_balance_mode()).upper() if connected else ""
        verified = connected and mode_matches(ACCOUNT_MODE, mode)
        if not verified:
            logging.warning("PRACTICE verification failed: connected=%s mode=%s", connected, mode or "unavailable")
        return verified
    except Exception as exc:
        logging.warning("PRACTICE verification error: %s", exc)
        return False
    finally:
        lock.release()


def ensure_connection():
    global IQ
    with RECONNECT_LOCK:
        if IQ is not None and practice_mode_verified():
            return True
        IQ = None
        try:
            connect_iq()
            return practice_mode_verified()
        except Exception as exc:
            logging.error("Reconnect failed: %s", exc)
            return False


def binary_fx_asset_info(asset):
    """Return (canonical FX symbol, is_otc) for supported IQ Option asset names."""
    raw = str(asset or "").strip().upper().replace("/", "").replace(" ", "")
    if "." in raw:
        raw = raw.rsplit(".", 1)[1].strip()
    if not raw or "HC" in raw:
        return "", False
    is_otc = bool(re.search(r"(?:[-_ ]?OTC)$", raw))
    if is_otc:
        raw = re.sub(r"(?:[-_ ]?OTC)$", "", raw)
    # IQ Option's regular binary/turbo feed commonly labels FX as EURNZD-op.
    # -op is a platform suffix, not an OTC marker.
    if raw.endswith("-OP"):
        raw = raw[:-3]
    name = raw.replace("-", "").replace("_", "")
    if not re.fullmatch(r"[A-Z]{6}", name):
        return "", is_otc
    currencies = {
        "USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD", "SGD",
        "HKD", "NOK", "SEK", "MXN", "TRY", "ZAR", "PLN", "CZK", "HUF",
        "DKK", "CNH", "THB", "INR", "BRL", "IDR", "MYR", "PHP", "NGN",
        "AED", "SAR"
    }
    if name[:3] not in currencies or name[3:] not in currencies or name[:3] == name[3:]:
        return "", is_otc
    return name, is_otc


def is_supported_binary_asset(asset):
    return bool(binary_fx_asset_info(asset)[0])


def get_asset_names():
    """Return only binary/turbo FX assets that match the selected market mode."""
    global LAST_ASSET_DIAGNOSTIC, LAST_ASSET_DISCOVERY_MODE
    global BROKER_ACTIVE_NAMES, LAST_TURBO_INIT_INFO
    scan_mode = str(MARKET_MODE).upper()
    LAST_ASSET_DISCOVERY_MODE = scan_mode
    client = IQ
    if client is None:
        return []
    result_queue = queue.Queue(maxsize=1)

    def worker():
        try:
            # Read the broker's binary/turbo tables. The broad opcode list can
            # contain stocks and instruments that binary buy() cannot execute.
            with client_api_lock(client):
                init_info = client.get_all_init()
            result_queue.put(("ok", init_info))
        except Exception as exc:
            result_queue.put(("error", str(exc)))

    threading.Thread(target=worker, daemon=True, name="asset-discovery").start()
    try:
        status, data = result_queue.get(timeout=REQUEST_TIMEOUT)
    except queue.Empty:
        logging.error("Binary/turbo asset discovery timed out.")
        if IQ is client:
            globals()["IQ"] = None
        return []
    if status != "ok":
        logging.warning("Binary/turbo asset discovery failed: %s", data)
        return []
    if not isinstance(data, dict):
        logging.warning("Binary/turbo asset discovery returned %s, not a dictionary.",
                        type(data).__name__)
        return []

    try:
        # IQ Option library versions may return the tables directly or wrap
        # them in "result" (and some responses use "data").
        result = data.get("result")
        if not isinstance(result, dict):
            result = data.get("data")
        if not isinstance(result, dict):
            result = data
        # Two-minute orders are submitted as TURBO. Binary-only availability
        # must never make an asset eligible for a turbo purchase.
        if not isinstance(result.get("turbo"), dict):
            logging.warning("No turbo table found in IQ Option init response; keys=%s",
                            list(result.keys())[:20])
            return []

        candidates = {}
        counts = {
            "binary_turbo_entries": 0,
            "enabled_entries": 0,
            "supported_fx": 0,
            "regular": 0,
            "otc": 0,
        }

        def flag_is_true(value):
            # Broker/library versions may encode flags as bool, 0/1 or text.
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return value != 0
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on"}
            return False

        market_data = result.get("turbo", {})
        actives = market_data.get("actives", {})
        if isinstance(actives, dict):
            active_items = actives.items()
        elif isinstance(actives, list):
            active_items = [
                (item.get("id", item.get("active_id")), item)
                for item in actives if isinstance(item, dict)
            ]
        else:
            active_items = []

        for active_id, active in active_items:
            if not isinstance(active, dict):
                continue
            counts["binary_turbo_entries"] += 1

            # Require an explicit enabled flag, but treat numeric/string
            # representations consistently. Only an explicit suspended
            # flag blocks an otherwise enabled asset.
            if not flag_is_true(active.get("enabled")):
                continue
            counts["enabled_entries"] += 1
            if flag_is_true(active.get("is_suspended")):
                continue

            raw_name = str(active.get("name", "")).strip()
            symbol, is_otc = binary_fx_asset_info(raw_name)
            if not symbol:
                continue

            counts["supported_fx"] += 1
            counts["otc" if is_otc else "regular"] += 1

            if scan_mode == "REGULAR" and is_otc:
                continue
            if scan_mode == "OTC" and not is_otc:
                continue
            # Regular "-op" broker names are converted to the canonical six-letter
            # symbol for candle requests and binary buy(); OTC names retain OTC suffix.
            broker_name = raw_name.rsplit(".", 1)[-1].strip()
            asset_key = broker_name if is_otc else symbol
            candidates[asset_key] = broker_name
            # The broker library's built-in pair table lacks many OTC pairs, so candle requests
            # for them silently return nothing ("Asset X not found on consts"). Register the
            # broker's own active ID so every discovered pair can be scanned.
            try:
                if isinstance(getattr(OP_code, "ACTIVES", None), dict) and asset_key not in OP_code.ACTIVES:
                    OP_code.ACTIVES[asset_key] = int(active_id if active_id is not None
                                                     else active.get("id", active.get("active_id")))
                    counts["registered_ids"] = counts.get("registered_ids", 0) + 1
            except (TypeError, ValueError):
                pass

        supported = sorted(candidates)
        BROKER_ACTIVE_NAMES = dict(candidates)
        LAST_TURBO_INIT_INFO = {"result": {"turbo": market_data}}
        if supported:
            LAST_ASSET_DIAGNOSTIC = (
                f"Found {len(supported)} enabled TURBO FX pairs in {scan_mode} mode "
                f"({counts['regular']} regular, {counts['otc']} OTC available)."
            )
        elif scan_mode == "REGULAR" and counts["otc"] > 0 and counts["regular"] == 0:
            LAST_ASSET_DIAGNOSTIC = (
                f"No regular FX pairs are currently enabled. The broker returned "
                f"{counts['otc']} OTC FX pairs; select BOTH MARKETS or OTC PAIRS."
            )
        elif scan_mode == "OTC" and counts["regular"] > 0 and counts["otc"] == 0:
            LAST_ASSET_DIAGNOSTIC = (
                f"No OTC FX pairs are currently enabled. The broker returned "
                f"{counts['regular']} regular FX pairs; select BOTH MARKETS or REGULAR PAIRS."
            )
        elif counts["supported_fx"] == 0:
            LAST_ASSET_DIAGNOSTIC = (
                f"The broker returned {counts['binary_turbo_entries']} turbo entries, "
                f"but none matched the supported FX-pair filter."
            )
        else:
            LAST_ASSET_DIAGNOSTIC = (
                f"No FX pairs matched market mode {scan_mode}; "
                f"regular={counts['regular']}, OTC={counts['otc']}."
            )
        logging.info(
            "IQ Option TURBO asset discovery mode=%s: entries=%d enabled=%d supported_fx=%d "
            "regular=%d otc=%d selected=%d",
            scan_mode, counts["binary_turbo_entries"], counts["enabled_entries"],
            counts["supported_fx"], counts["regular"], counts["otc"], len(supported)
        )
        logging.info("Asset discovery detail: %s", LAST_ASSET_DIAGNOSTIC)
        if counts.get("registered_ids"):
            logging.info("Registered %d broker active ID(s) missing from the library's pair table.", counts["registered_ids"])
        return supported
    except Exception as exc:
        logging.exception("Could not parse IQ Option binary/turbo active list: %s", exc)
        return []

def fetch_candles(asset, timeframe=CANDLE_SECONDS, count=LOOKBACK_CANDLES):
    global IQ
    client = IQ
    if client is None:
        return None
    result_queue = queue.Queue(maxsize=1)
    def worker():
        try:
            with client_api_lock(client):
                candles = client.get_candles(asset, timeframe, count, int(time.time()))
            result_queue.put(("ok", candles))
        except Exception as exc:
            result_queue.put(("error", str(exc)))
    threading.Thread(target=worker, daemon=True, name="candle-request").start()
    try:
        status, candles = result_queue.get(timeout=REQUEST_TIMEOUT)
    except queue.Empty:
        logging.warning("Candle request timed out for %s.", asset)
        if IQ is client:
            IQ = None
        return None
    if status != "ok" or not isinstance(candles, list):
        return []
    cleaned = []
    for candle in sorted(candles, key=lambda item: item.get("from", 0)):
        close = safe_float(candle.get("close"), float("nan"))
        opening = safe_float(candle.get("open"), float("nan"))
        high = safe_float(candle.get("max"), float("nan"))
        low = safe_float(candle.get("min"), float("nan"))
        if not all(math.isfinite(v) for v in (close, opening, high, low)) or close <= 0 or high < low:
            continue
        cleaned.append({"open":opening, "close":close, "high":high, "low":low, "from":candle.get("from", 0)})
    return cleaned


def lagos_time(timestamp):
    try:
        value = datetime.fromtimestamp(float(timestamp), ZoneInfo("Africa/Lagos")).strftime("%I:%M:%S %p")
    except Exception:
        value = datetime.fromtimestamp(float(timestamp)).strftime("%I:%M:%S %p")
    return value.lstrip("0") + " WAT"


def display_asset(asset):
    name = str(asset or "").strip()
    otc = bool(re.search(r"(?:[-_\s]?OTC)$", name, re.IGNORECASE))
    base = re.sub(r"(?:[-_\s]?OTC)$", "", name, flags=re.IGNORECASE).strip()
    if len(base) == 6 and base.isalpha():
        base = base[:3].upper() + "/" + base[3:].upper()
    else:
        base = base.replace("_", " ").replace("-", " ").strip()
    return base + (" OTC" if otc else "")


def send_signal(signal, manual=False):
    direction = "CALL 🟢" if signal["direction"] == "call" else "PUT 🔴"
    stamp = int(signal.get("candle_time", time.time()))
    sid = f"BR-{signal.get('asset','UNKNOWN')}-{signal['direction'].upper()}-{stamp}"
    zone = signal.get("zone") or (0.0, 0.0)
    telegram_send(
        f"📣 BREAKOUT & RETEST SIGNAL\n{display_asset(signal.get('asset'))} — {direction}\n"
        f"Signal ID: {sid}\nConfirmed breakout level: {signal.get('level', 0):.6f}\n"
        f"Retest zone: {zone[0]:.6f} – {zone[1]:.6f}\n"
        f"5-minute trend: {str(signal.get('trend_5m', 'not recorded')).upper()}\n"
        f"Entry: first valid closed retest candle; no extra confirmation ({lagos_time(stamp)})\n"
        f"Fixed expiry: {int(signal.get('expiry_minutes', 2))} minutes\n"
        f"{'MANUAL SCAN — no trade placed.' if manual else 'AUTO MODE — PRACTICE order only.'}"
    )

def _append_scan_decision(decisions, strategy, asset, status, reason="", signal=None):
    """Keep a bounded per-asset record of the most recent scan decision."""
    signal = signal or {}
    item = {
        "ts": int(time.time()), "strategy": str(strategy).upper(), "asset": str(asset),
        "status": str(status), "reason": str(reason or ""),
        "direction": str(signal.get("direction") or ""),
        "candle_time": signal.get("candle_time"),
        "regime": str(signal.get("market_regime") or signal.get("regime") or ""),
        "expiry_minutes": signal.get("expiry_minutes"),
    }
    decisions.append(item)
    JOURNAL.record_decision(item)


def scan_market(manual=False, auto_eligible=False, strategy=None, generation=None, auto_generation=None):
    global SCAN_IN_PROGRESS, ASSET_CURSOR, LAST_ASSET_COUNT, LAST_SCAN_FINISHED
    global LAST_SCAN_CANDIDATES, LAST_SCAN_SCANNED, LAST_SCAN_TOTAL, LAST_SCAN_TIMED_OUT
    global LAST_SCAN_ERROR, LAST_REJECTIONS, LAST_SCAN_DECISIONS
    strategy = str(strategy or ACTIVE_STRATEGY).upper()
    generation = STRATEGY_GENERATION if generation is None else int(generation)
    if strategy in ("M", "E", "F"):
        return scan_indicator_market(manual, auto_eligible, strategy, generation, auto_generation)
    results, rejected, decisions = [], {}, []
    scanned = attempted = total = 0
    timed_out, error_text = False, ""
    start = ASSET_CURSOR
    timeouts = 0
    try:
        if not ensure_connection():
            error_text = "IQ Option disconnected; reconnect failed."
            return
        assets = get_asset_names()
        total = len(assets)
        LAST_ASSET_COUNT = total
        if not assets:
            timed_out = IQ is None
            error_text = LAST_ASSET_DIAGNOSTIC
            return
        start = ASSET_CURSOR % total
        batch = [assets[(start+i) % total] for i in range(min(MAX_SYMBOLS_PER_SCAN, total))]
        logging.info("Breakout/retest scan: %d of %d assets; manual=%s auto_eligible=%s",
                     len(batch), total, manual, auto_eligible)
        for index, asset in enumerate(batch, 1):
            if not RUNNING or strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
                break
            if IQ is None and not ensure_connection():
                timed_out = True
                rejected["connection/reconnect failed"] = rejected.get("connection/reconnect failed", 0) + 1
                break
            attempted += 1
            candles = fetch_candles(asset)
            if candles is None:
                timed_out = True
                timeouts += 1
                rejected["candle timeout"] = rejected.get("candle timeout", 0) + 1
                if timeouts >= 2 or not ensure_connection():
                    break
                continue
            timeouts = 0
            scanned += 1
            if strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
                break
            # Determine closed bars from their timestamps, rather than blindly
            # dropping the final item (some broker responses omit the forming bar).
            now = int(time.time())
            closed = [c for c in candles
                      if int(c.get("from") or 0) + CANDLE_SECONDS <= now]
            JOURNAL.observe(asset, closed)
            if len(closed) < MIN_CLOSED_CANDLES:
                # Some IQ Option responses contain only a short candle history
                # even when 60 bars were requested. Retry once with a wider
                # history window; keep the exact same strategy thresholds.
                initial_closed_count = len(closed)
                retry_candles = fetch_candles(asset, timeframe=CANDLE_SECONDS, count=120)
                if retry_candles is not None:
                    retry_closed = [c for c in retry_candles
                                    if int(c.get("from") or 0) + CANDLE_SECONDS <= now]
                    if len(retry_closed) > len(closed):
                        candles, closed = retry_candles, retry_closed
                if len(closed) < MIN_CLOSED_CANDLES:
                    logging.info(
                        "Insufficient candle history for %s: initial=%d retry=%d required=%d",
                        asset, initial_closed_count, len(closed), MIN_CLOSED_CANDLES
                    )
                    rejected["insufficient closed candles"] = rejected.get("insufficient closed candles", 0) + 1
            if len(closed) >= MIN_CLOSED_CANDLES:
                candidate, retest = build_entry_signal(asset, closed, CANDLE_SECONDS)
                if candidate is None:
                    if retest.state.value == "retested":
                        rejected["first valid retest candle already passed; no late entry"] = rejected.get("first valid retest candle already passed; no late entry", 0) + 1
                        _append_scan_decision(decisions, strategy, asset, "rejected", "first valid retest candle already passed; no late entry")
                    else:
                        reason = "; ".join(retest.reasons) if retest.reasons else retest.state.value
                        rejected[reason] = rejected.get(reason, 0) + 1
                        _append_scan_decision(decisions, strategy, asset, "rejected", reason)
                else:
                    candidate.update({"strategy": "B", "generation": generation,
                                      "expiry_minutes": 2,
                                      "max_signal_age_seconds": MAX_SIGNAL_AGE_SECONDS})
                    # A valid 1-minute retest is executable only when the latest
                    # CLOSED 5-minute candles confirm the same directional trend.
                    trend_candles = fetch_candles(asset, timeframe=300, count=60)
                    if trend_candles is None:
                        rejected["5-minute trend data unavailable"] = rejected.get("5-minute trend data unavailable", 0) + 1
                        trend_candles = []
                    now = int(time.time())
                    closed_trend = [c for c in trend_candles
                                    if int(c.get("from") or 0) + 300 <= now]
                    trend = classify_trend(closed_trend)
                    if strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
                        break
                    required_trend = "up" if candidate["direction"] == "call" else "down"
                    if trend != required_trend:
                        reason = "5-minute trend unclear/sideways" if trend == "sideways" else "1-minute setup disagrees with 5-minute trend"
                        rejected[reason] = rejected.get(reason, 0) + 1
                        _append_scan_decision(decisions, strategy, asset, "rejected", reason, candidate)
                        logging.info("Trend filter blocked %s %s: 5m trend=%s required=%s",
                                     asset, candidate["direction"].upper(), trend, required_trend)
                    else:
                        candidate["trend_5m"] = trend
                        candidate["expiry_minutes"] = 2
                        # candle_time is the retest candle CLOSE time, not its open.
                        stamp = int(candidate["candle_time"])
                        age = time.time() - stamp
                        if age > MAX_SIGNAL_AGE_SECONDS or age < -5:
                            rejected["first retest signal stale"] = rejected.get("first retest signal stale", 0) + 1
                            _append_scan_decision(decisions, strategy, asset, "rejected", "first retest signal stale", candidate)
                        elif not annotate_signal(candidate, strategy, closed, closed_trend, candles, "1m+5m", require_journal=(AUTO_MODE and not manual)):
                            rejected["evidence: regime below break-even"] = rejected.get("evidence: regime below break-even", 0) + 1
                            _append_scan_decision(decisions, strategy, asset, "rejected", candidate.get("expiry_reason") or "evidence: regime below break-even", candidate)
                        elif manual:
                            candidate["entry_time"] = max(int(time.time()), stamp)
                            signal_key = f"{strategy}:{asset}"
                            if MANUAL_SIGNAL_SENT_BY_ASSET.get(signal_key) != str(stamp):
                                results.append(candidate)
                                MANUAL_SIGNAL_SENT_BY_ASSET[signal_key] = str(stamp)
                                if len(results) <= TOP_SIGNALS:
                                    send_signal(candidate, manual=True)
                                _append_scan_decision(decisions, strategy, asset, "reported_manual", "valid setup reported; no order", candidate)
                            else:
                                rejected["setup already reported"] = rejected.get("setup already reported", 0) + 1
                                _append_scan_decision(decisions, strategy, asset, "rejected", "setup already reported", candidate)
                        elif LAST_SIGNAL_BY_ASSET.get(f"{strategy}:{asset}") != str(stamp):
                            results.append(candidate)
                            if (auto_eligible and AUTO_MODE and strategy == ACTIVE_STRATEGY
                                    and generation == STRATEGY_GENERATION):
                                # Submit fresh setups through the main loop immediately,
                                # without waiting for the remaining symbols in this batch.
                                queued = queue_auto_signal(candidate, auto_generation)
                                _append_scan_decision(decisions, strategy, asset, "queued_for_execution" if queued else "candidate_not_queued",
                                                      "" if queued else "AUTO queue refused", candidate)
                                logging.info("Fresh first-retest setup queued for immediate execution: %s %s (5m trend=%s)",
                                             asset, candidate["direction"].upper(), trend)
                            else:
                                _append_scan_decision(decisions, strategy, asset, "valid_candidate", "not auto-eligible in this scan", candidate)
                        else:
                            _append_scan_decision(decisions, strategy, asset, "rejected", "signal already handled", candidate)
                            rejected["signal already handled"] = rejected.get("signal already handled", 0) + 1
            if index % PROGRESS_EVERY == 0:
                logging.info("Scan progress %d/%d; valid first retests=%d", index, len(batch), len(results))
            time.sleep(REQUEST_PAUSE_SECONDS)
    except Exception as exc:
        error_text = str(exc)
        logging.exception("Breakout/retest market scan failed")
    finally:
        if total:
            ASSET_CURSOR = (start + max(attempted, 1)) % total
        LAST_SCAN_FINISHED = time.time()
        LAST_SCAN_CANDIDATES = len(results)
        LAST_SCAN_SCANNED, LAST_SCAN_TOTAL = scanned, total
        LAST_SCAN_TIMED_OUT, LAST_SCAN_ERROR = timed_out, error_text
        LAST_REJECTIONS = dict(sorted(rejected.items(), key=lambda item: item[1], reverse=True)[:8])
        LAST_SCAN_DECISIONS = decisions[-MAX_SCAN_DECISIONS:]
        logging.info("Breakout/retest scan finished: scanned=%d/%d valid_retests=%d timeout=%s error=%s",
                     scanned, total, len(results), timed_out, error_text or "none")
        logging.info("Top rejection reasons (B): %s", "; ".join(f"{k}: {v}" for k, v in list(LAST_REJECTIONS.items())[:4]) or "none")
        if manual and not results:
            top = sorted(rejected.items(), key=lambda item: item[1], reverse=True)[:3]
            reasons = "; ".join(f"{name}: {count}" for name, count in top) or "No valid closed candles returned."
            suffix = "\nConnection timed out; scanner will reconnect." if timed_out else (f"\n{error_text}" if error_text else "")
            telegram_send(f"NO TRADE — NO VALID FIRST RETEST\nScanned: {scanned}/{total}\nTop rejection reasons: {reasons}{suffix}")
        SCAN_RESULTS_QUEUE.put({"manual": manual, "auto_eligible": auto_eligible, "results": results,
                                "timed_out": timed_out, "error": error_text,
                                "strategy": strategy, "generation": generation})
        with STATE_LOCK:
            SCAN_IN_PROGRESS = False



def send_indicator_signal(signal, manual=False):
    strategy = signal.get("strategy", ACTIVE_STRATEGY)
    name = STRATEGY_SETTINGS.get(strategy, {}).get("name", strategy)
    direction = "CALL 🟢" if signal["direction"] == "call" else "PUT 🔴"
    expiry = int(signal.get("expiry_minutes", STRATEGY_SETTINGS[strategy]["expiry_minutes"]))
    stamp = int(signal.get("candle_time", time.time()))
    if strategy == "M":
        detail = (f"Momentum score: {signal.get('score', 0)}/100\n"
                  f"Normalized momentum: {signal.get('normalized_momentum', 0):.3f}")
    elif strategy == "F":
        detail = (f"Strict confluence: {signal.get('confluence', 'not recorded')}\n"
                  f"5-minute trend: {signal.get('trend_5m', 'unknown')} | ALMA: {signal.get('alma_direction', 'unknown')}\n"
                  f"CHOP25: {signal.get('choppiness', 'unknown')} | ADX14: {signal.get('adx14', 0):.2f} | RSI14: {signal.get('rsi14', 0):.2f}")
    else:
        detail = (f"EMA20: {signal.get('ema20', 0):.6f} | EMA50: {signal.get('ema50', 0):.6f}\n"
                  f"ADX14: {signal.get('adx14', 0):.2f} | +DI/-DI: {signal.get('plus_di14', 0):.2f}/{signal.get('minus_di14', 0):.2f}\n"
                  f"RSI14: {signal.get('rsi14', 0):.2f} | CHOP25: {signal.get('chop25', 0):.2f}\n"
                  f"ATR14: {signal.get('atr14', 0):.6f} | Extension: {signal.get('extension_atr', 0):.2f} ATR\n"
                  f"5-minute trend: {signal.get('trend_5m', 'unknown').upper()}")
    telegram_send(
        f"📣 {strategy} — {name} SIGNAL\n{display_asset(signal.get('asset'))} — {direction}\n"
        f"Entry: closed 1-minute candle ({lagos_time(stamp)})\n{detail}\n"
        f"Expiry: {expiry} minute(s)\n"
        f"{'MANUAL SCAN — no trade placed.' if manual else 'AUTO MODE — PRACTICE order only.'}"
    )


def scan_indicator_market(manual, auto_eligible, strategy, generation, auto_generation=None):
    global SCAN_IN_PROGRESS, ASSET_CURSOR, LAST_ASSET_COUNT, LAST_SCAN_FINISHED, LAST_SCAN_CANDIDATES
    global LAST_SCAN_SCANNED, LAST_SCAN_TOTAL, LAST_SCAN_TIMED_OUT, LAST_SCAN_ERROR, LAST_REJECTIONS, LAST_SCAN_DECISIONS
    settings = STRATEGY_SETTINGS[strategy]
    results, rejected, decisions = [], {}, []
    scanned = attempted = total = 0
    timed_out, error_text = False, ""
    start = ASSET_CURSOR
    timeouts = 0
    try:
        if not ensure_connection():
            error_text = "IQ Option disconnected; reconnect failed."
            return
        assets = get_asset_names()
        total = len(assets)
        LAST_ASSET_COUNT = total
        if not assets:
            timed_out = IQ is None
            error_text = LAST_ASSET_DIAGNOSTIC
            return
        start = ASSET_CURSOR % total
        batch = [assets[(start + i) % total] for i in range(min(MAX_SYMBOLS_PER_SCAN, total))]
        logging.info("%s scan: %d of %d FX assets; manual=%s auto_eligible=%s",
                     strategy, len(batch), total, manual, auto_eligible)
        for index, asset in enumerate(batch, 1):
            if not RUNNING or strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
                break
            if IQ is None and not ensure_connection():
                timed_out = True
                rejected["connection/reconnect failed"] = rejected.get("connection/reconnect failed", 0) + 1
                break
            attempted += 1
            candles = fetch_candles(asset, timeframe=CANDLE_SECONDS, count=settings["lookback"])
            if candles is None:
                timed_out = True
                timeouts += 1
                rejected["candle timeout"] = rejected.get("candle timeout", 0) + 1
                _append_scan_decision(decisions, strategy, asset, "rejected", "candle timeout")
                if timeouts >= 2 or not ensure_connection():
                    break
                continue
            timeouts = 0
            scanned += 1
            if strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
                break
            now = int(time.time())
            closed = [c for c in candles
                      if int(c.get("from") or 0) + CANDLE_SECONDS <= now]
            JOURNAL.observe(asset, closed)
            closed_trend = []
            if strategy == "M":
                signal, reason = calculate_momentum_signal(asset, closed, CANDLE_SECONDS)
            elif strategy == "E":
                # EMA Precision requires 260 closed 1-minute candles plus
                # 80 closed 5-minute candles for higher-timeframe alignment.
                trend_candles = fetch_candles(asset, timeframe=300, count=FIVE_MIN_FETCH_COUNT)
                if trend_candles is None:
                    signal, reason = None, "5-minute EMA trend candle request timed out"
                else:
                    closed_trend = [c for c in trend_candles
                                    if int(c.get("from") or 0) + 300 <= now]
                    signal, reason = calculate_ema_signal(
                        asset, closed, CANDLE_SECONDS, closed_trend
                    )
            else:
                trend_candles = fetch_candles(asset, timeframe=300, count=FIVE_MIN_FETCH_COUNT)
                if trend_candles is None:
                    signal, reason = None, "5-minute candle request timed out"
                else:
                    closed_trend = [c for c in trend_candles
                                    if int(c.get("from") or 0) + 300 <= now]
                    signal, reason = calculate_fusion_signal(
                        asset, closed, closed_trend, CANDLE_SECONDS
                    )
            if signal is None:
                rejected[reason or "no valid setup"] = rejected.get(reason or "no valid setup", 0) + 1
            else:
                signal.update({
                    "strategy": strategy, "generation": generation,
                    "expiry_minutes": settings["expiry_minutes"],
                    "max_signal_age_seconds": MAX_SIGNAL_AGE_SECONDS,
                })
                stamp = int(signal["candle_time"])
                age = time.time() - stamp
                signal_key = f"{strategy}:{asset}"
                logging.info("SIGNAL FOUND: strategy=%s asset=%s direction=%s candle_age=%.0fs (order placed only if AUTO and ORDER_EXECUTION=demo)",
                             strategy, asset, str(signal.get("direction", "")).upper(), age)
                if age > MAX_SIGNAL_AGE_SECONDS or age < -5:
                    rejected["signal candle is stale"] = rejected.get("signal candle is stale", 0) + 1
                    _append_scan_decision(decisions, strategy, asset, "rejected", "signal candle is stale", signal)
                elif not annotate_signal(signal, strategy, closed, closed_trend, candles, "1m" if strategy == "M" else "1m+5m", require_journal=(AUTO_MODE and not manual)):
                    rejected["evidence: regime below break-even"] = rejected.get("evidence: regime below break-even", 0) + 1
                    _append_scan_decision(decisions, strategy, asset, "rejected", signal.get("expiry_reason") or "evidence: regime below break-even", signal)
                elif manual:
                    if MANUAL_SIGNAL_SENT_BY_ASSET.get(signal_key) != str(stamp):
                        results.append(signal)
                        MANUAL_SIGNAL_SENT_BY_ASSET[signal_key] = str(stamp)
                        if len(results) <= TOP_SIGNALS:
                            send_indicator_signal(signal, manual=True)
                        _append_scan_decision(decisions, strategy, asset, "reported_manual", "valid setup reported; no order", signal)
                    else:
                        rejected["setup already reported"] = rejected.get("setup already reported", 0) + 1
                        _append_scan_decision(decisions, strategy, asset, "rejected", "setup already reported", signal)
                elif LAST_SIGNAL_BY_ASSET.get(signal_key) != str(stamp):
                    results.append(signal)
                    if (auto_eligible and AUTO_MODE and strategy == ACTIVE_STRATEGY
                            and generation == STRATEGY_GENERATION):
                        queued = queue_auto_signal(signal, auto_generation)
                        _append_scan_decision(decisions, strategy, asset, "queued_for_execution" if queued else "candidate_not_queued",
                                              "" if queued else "AUTO queue refused", signal)
                        logging.info("%s signal queued for immediate PRACTICE execution: %s %s",
                                     strategy, asset, signal["direction"].upper())
                    else:
                        _append_scan_decision(decisions, strategy, asset, "valid_candidate", "not auto-eligible in this scan", signal)
                else:
                    rejected["signal already handled"] = rejected.get("signal already handled", 0) + 1
                    _append_scan_decision(decisions, strategy, asset, "rejected", "signal already handled", signal)
            if index % PROGRESS_EVERY == 0:
                logging.info("%s scan progress %d/%d; candidates=%d",
                             strategy, index, len(batch), len(results))
            time.sleep(REQUEST_PAUSE_SECONDS)
    except Exception as exc:
        error_text = str(exc)
        logging.exception("%s market scan failed", strategy)
    finally:
        if total:
            ASSET_CURSOR = (start + max(attempted, 1)) % total
        LAST_SCAN_FINISHED = time.time()
        LAST_SCAN_CANDIDATES = len(results)
        LAST_SCAN_SCANNED, LAST_SCAN_TOTAL = scanned, total
        LAST_SCAN_TIMED_OUT, LAST_SCAN_ERROR = timed_out, error_text
        LAST_REJECTIONS = dict(sorted(rejected.items(), key=lambda item: item[1], reverse=True)[:8])
        LAST_SCAN_DECISIONS = decisions[-MAX_SCAN_DECISIONS:]
        if strategy == "E":
            try:
                EMA_TRADE_HISTORY.record_scan_summary(
                    assets_available=total,
                    assets_attempted=attempted,
                    assets_scanned=scanned,
                    valid_candidates=len(results),
                    rejections=rejected,
                    auto_mode=AUTO_MODE,
                    manual_scan=manual,
                    session_id=f"{os.getenv('GITHUB_RUN_ID', 'local')}-{auto_generation if auto_generation is not None else AUTO_SESSION_GENERATION}",
                    market_mode=MARKET_MODE,
                    timed_out=timed_out,
                    error=error_text,
                )
            except Exception:
                logging.exception("Could not write EMA scan audit CSV.")
        logging.info("%s scan finished: scanned=%d/%d candidates=%d timeout=%s error=%s",
                     strategy, scanned, total, len(results), timed_out, error_text or "none")
        logging.info("Top rejection reasons (%s): %s", strategy, "; ".join(f"{k}: {v}" for k, v in list(LAST_REJECTIONS.items())[:4]) or "none")
        if manual and not results and strategy == ACTIVE_STRATEGY and generation == STRATEGY_GENERATION:
            top = sorted(rejected.items(), key=lambda item: item[1], reverse=True)[:3]
            reasons = "; ".join(f"{name}: {count}" for name, count in top) or "No valid closed candles returned."
            suffix = f"\n{error_text}" if error_text else ""
            telegram_send(f"NO TRADE — {strategy}\nScanned: {scanned}/{total}\nTop rejection reasons: {reasons}{suffix}")
        SCAN_RESULTS_QUEUE.put({
            "manual": manual, "auto_eligible": auto_eligible, "results": results,
            "timed_out": timed_out, "error": error_text,
            "strategy": strategy, "generation": generation,
        })
        with STATE_LOCK:
            SCAN_IN_PROGRESS = False

def start_scan(manual=False):
    global SCAN_IN_PROGRESS, LAST_SCAN_STARTED
    with STATE_LOCK:
        if SCAN_IN_PROGRESS:
            return False
        SCAN_IN_PROGRESS = True
        LAST_SCAN_STARTED = time.time()
        eligible = bool(AUTO_MODE and not manual)
        auto_generation = AUTO_SESSION_GENERATION if eligible else None
        strategy = ACTIVE_STRATEGY
        generation = STRATEGY_GENERATION
    threading.Thread(target=scan_market,
                     kwargs={"manual": manual, "auto_eligible": eligible,
                             "strategy": strategy, "generation": generation,
                             "auto_generation": auto_generation},
                     daemon=True, name=f"market-scan-{strategy}").start()
    return True


def _parse_int_env(name, default):
    try:
        return int(float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _handle_cap_and_target():
    """Batch limits ($20 loss / $30 profit / 100 trades). Stops AUTO (resumably) when a batch must close."""
    if BATCH.error and AUTO_MODE:
        set_auto(False, f"Batch state unavailable: {BATCH.error}"[:200])   # a safety stop: persisted OFF, never auto-resumed
        telegram_send(f"🛑 AUTO OFF (safety): batch state could not be read or saved, so trading is blocked. {BATCH.error[:160]}")
        return
    reason = BATCH.evaluate()
    if not reason:
        return
    number = BATCH.number()
    text = {"loss_limit": f"loss limit -{money(BATCH_LOSS_LIMIT)} reached",
            "profit_target": f"profit target +{money(BATCH_PROFIT_TARGET)} reached",
            "trade_cap": f"{BATCH_MAX_TRADES} accepted trades reached"}.get(reason, reason)
    logging.warning("BATCH %d STOP: %s. No new orders; waiting for open trades to settle.", number, text)
    if AUTO_MODE:
        # Not a safety shutdown: the AUTO preference stays ON so the next numbered batch starts after the report.
        set_auto(False, f"Batch {number}: {text}", persist=False, resumable=True)
    telegram_send(f"📦 BATCH {number} STOPPING: {text}.\nNo new orders. Waiting for open trades to settle, then the report and learning review run.")


LEARNING_RETRY_SECONDS = 600       # a failed dispatch is retried at most this often (the 6-hourly cycle is the backup)
LEARNING_STALE_SECONDS = 2700      # a dispatched review that never shows up is requested again after this long
_LEARNING_LOCK = threading.Lock()
_LEARNING_INFLIGHT = {}            # batch number -> monotonic time of the last dispatch attempt


def _dispatch_learning(batch_number):
    """Ask the cloud learning workflow to review a CLOSED, archived batch (it never touches trading).

    One dispatch per batch at a time: the in-flight table blocks duplicates, failures are retried after a delay, and the
    workflow itself is serialised (concurrency group) and idempotent (a batch is reviewed once). A failure only changes
    the batch's learning status; it never touches orders or limits."""
    with _LEARNING_LOCK:
        last = _LEARNING_INFLIGHT.get(batch_number)
        if last is not None and time.monotonic() - last < LEARNING_RETRY_SECONDS:
            return False
        _LEARNING_INFLIGHT[batch_number] = time.monotonic()
    def worker():
        if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
            BATCH.set_learning_for(batch_number, "pending", "no GitHub token: the next scheduled/manual learning cycle will review it")
            return
        try:
            response = requests.post(
                f"https://api.github.com/repos/{GITHUB_REPOSITORY}/actions/workflows/learning.yml/dispatches",
                headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {GITHUB_TOKEN}",
                         "X-GitHub-Api-Version": "2022-11-28"},
                json={"ref": GITHUB_REF_NAME}, timeout=10)
            response.raise_for_status()
            BATCH.set_learning_for(batch_number, "dispatched", f"learning review of batch {batch_number} started in the cloud")
            logging.info("Learning review dispatched for batch %d.", batch_number)
        except Exception as exc:
            BATCH.set_learning_for(batch_number, "pending", f"dispatch failed ({str(exc)[:80]}); retrying, the 6-hourly learning cycle is the backup")
            logging.warning("Could not dispatch the learning workflow for batch %d: %s", batch_number, exc)
    threading.Thread(target=worker, daemon=True, name="learning-dispatch").start()
    return True


def learning_housekeeping():
    """Dispatch learning for every finished (closed + archived) batch whose review is still outstanding."""
    now = time.monotonic()
    for number in BATCH.awaiting_learning():
        status = BATCH.learning_status_of(number)
        with _LEARNING_LOCK:
            last = _LEARNING_INFLIGHT.get(number)
        if status == "dispatched" and last is not None and now - last >= LEARNING_STALE_SECONDS:
            BATCH.set_learning_for(number, "pending", "no review seen after the dispatch; asking again")
            status = "pending"
        elif status == "dispatched" and last is None:
            with _LEARNING_LOCK:
                _LEARNING_INFLIGHT[number] = now      # dispatched before a restart: start the staleness clock now
        if status == "pending":
            _dispatch_learning(number)


def load_overlay():
    """Read the learned block-only filter for the ACTIVE strategy (None = strategy keeps its existing rules)."""
    global OVERLAY
    def worker():
        global OVERLAY
        try:
            store = _remote_store("learning/overlay.json")
            OVERLAY = strategy_overlay.parse_overlay(store.load(), ACTIVE_STRATEGY) if store is not None else None
            logging.info("Learned filter overlay for %s: %s", ACTIVE_STRATEGY, OVERLAY["version"] if OVERLAY else "none (strategy unchanged)")
        except Exception as exc:
            OVERLAY = None
            logging.warning("Could not load the learned filter overlay; strategy unchanged: %s", exc)
    threading.Thread(target=worker, daemon=True, name="overlay-loader").start()


_LEARNING_STATUS_AT = [0.0]


def refresh_learning_status(min_interval=120):
    """Read-only: show finished learning reviews (bot-state learning/batch_reviews/) in the batch history and status."""
    if not BATCH.awaiting_learning() or time.monotonic() - _LEARNING_STATUS_AT[0] < min_interval:
        return
    _LEARNING_STATUS_AT[0] = time.monotonic()
    def worker():
        try:
            for number in BATCH.awaiting_learning():
                # A review JSON is written before the learning workflow finishes. Only the
                # completion marker, written after the overlay has been saved, releases the next batch.
                marker = _remote_store(f"learning/batch_reviews/batch-{number:04d}.complete.json")
                completed = marker.load() if marker is not None else None
                if not completed or not completed.get("completed"):
                    continue
                store = _remote_store(f"learning/batch_reviews/batch-{number:04d}.json")
                data = store.load() if store is not None else None
                if data:
                    BATCH.set_learning_for(number, "reviewed", f"{data.get('verdict', 'done')} (strategies: {', '.join(r.get('strategy', '?') for r in data.get('reviews', [])) or 'none'}); learning workflow completed and overlay saved")
                    logging.info("Learning workflow completed for batch %d: %s", number, data.get("verdict"))
        except Exception as exc:
            logging.warning("Could not read learning review status: %s", exc)
    threading.Thread(target=worker, daemon=True, name="learning-status").start()


def batch_housekeeping():
    """Called from the main loop: settle stale orders, close finished batches, report, start the next batch."""
    try:
        BATCH.expire_stale()
        _handle_cap_and_target()
        if BATCH.ready_to_finalize():
            closed = BATCH.finalize()
            if closed:
                logging.warning("BATCH %d CLOSED: %s net=%s accepted=%d", closed["batch"], closed["stop_reason"],
                                money(closed["net"]), BATCH.summary()["accepted"])
        if BATCH.status() == "closed":
            if not BATCH.current["archived"] and not BATCH.archive_closed():
                logging.error("Batch %d could not be archived yet; will retry: %s", BATCH.number(), BATCH.error_archive)
            elif not BATCH.current["report_sent"]:
                learning_housekeeping()          # archived and persisted: request the review before the report is written
                if telegram_send(BATCH.build_report()):
                    BATCH.mark_report_sent()
            elif (AUTO_START_REQUESTED and not AUTO_MODE and AUTO_TRADING_ALLOWED and ACCOUNT_MODE == "PRACTICE"
                  and JOURNAL_REMOTE_READY and not JOURNAL_REMOTE_LOAD_ERROR
                  and not STRATEGY_SETTINGS.get(ACTIVE_STRATEGY, {}).get("signal_only")):
                # Never roll into another batch until the previous batch's complete learning
                # workflow has finished and its resulting filter is loaded into memory.
                learning_status = BATCH.learning_status_of(BATCH.number())
                if learning_status != "reviewed":
                    logging.info("BATCH %d remains closed: waiting for completed learning review (status=%s).",
                                 BATCH.number(), learning_status)
                else:
                    store = _remote_store("learning/overlay.json")
                    if store is None:
                        raise RuntimeError("Cannot start next batch: learning overlay store is unavailable")
                    overlay_data = store.load()  # synchronous: no race with the next batch's first scan
                    OVERLAY = strategy_overlay.parse_overlay(overlay_data, ACTIVE_STRATEGY)
                    number = BATCH.begin_next()
                    if number:
                        logging.warning("BATCH %d STARTED automatically after batch %d learning completed; overlay=%s.",
                                        number, number - 1, OVERLAY["version"] if OVERLAY else "unchanged")
                        telegram_send(f"📦 BATCH {number} STARTED — previous batch learning completed; fixed {money(BATCH_STAKE)} stake, stop at -{money(BATCH_LOSS_LIMIT)} / +{money(BATCH_PROFIT_TARGET)} / {BATCH_MAX_TRADES} trades.")

    except Exception:
        logging.exception("Batch housekeeping failed; trading stays blocked until the next successful pass.")
    try:
        learning_housekeeping()
        refresh_learning_status()
    except Exception:
        logging.exception("Learning housekeeping failed; trading and batch state are unaffected.")


def _track_order_result(client, order_id, asset, direction, stake, expiry_minutes, strategy):
    """Wait for the broker-confirmed result in the background (never blocks the scan loop)."""
    global LAST_ORDER_STATUS
    try:
        if not practice_mode_verified():
            raise RuntimeError("PRACTICE account verification failed before result lookup")
        net_profit = get_binary_option_net_profit(
            client, order_id, lock=client_api_lock(client),
            timeout=expiry_minutes * 60 + RESULT_EXTRA_WAIT_SECONDS)
    except Exception as exc:
        DAILY.record_assumed_loss(stake, event_id=f"order:{order_id}")
        BATCH.record_unverified(order_id)   # unknown result counts as a full loss of the stake
        JOURNAL.record_trade_result(order_id, "UNVERIFIED", None)
        with STATE_LOCK:
            SESSION_LEDGER.mark_unconfirmed(order_id)
            TRADE_EXPOSURE.complete(order_id)
        if strategy == "E":
            try:
                EMA_TRADE_HISTORY.record_result(order_id, "UNVERIFIED")
            except Exception:
                logging.exception("Could not mark EMA CSV history row unverified.")
        LAST_ORDER_STATUS = f"RESULT UNVERIFIED: order {order_id}"
        logging.error("RESULT UNVERIFIED for order %s: %s", order_id, exc)
        telegram_send(f"⚠️ RESULT NOT VERIFIED\nOrder {order_id} ({display_asset(asset)} {direction.upper()}).\nIt is excluded from P/L. Reason: {str(exc)[:180]}")
        send_session_report_if_ready()
        return
    DAILY.record(net_profit, event_id=f"order:{order_id}")
    BATCH.record_result(order_id, net_profit)
    outcome = classify_profit(net_profit)
    JOURNAL.record_trade_result(order_id, outcome, net_profit)
    try:
        balance_after = float(client.get_balance())
    except Exception:
        balance_after = None
    with STATE_LOCK:
        SESSION_LEDGER.record_result(order_id, net_profit)
        if strategy == "E":
            try:
                EMA_TRADE_HISTORY.record_result(order_id, outcome, net_profit, balance_after=balance_after)
            except Exception:
                logging.exception("Could not update EMA CSV history with broker result.")
        TRADE_EXPOSURE.complete(order_id)
    LAST_ORDER_STATUS = f"RESULT CONFIRMED: {outcome} on order {order_id} (net {money(net_profit)})"
    logging.info("RESULT CONFIRMED order=%s asset=%s outcome=%s net=%s", order_id, asset, outcome, money(net_profit))
    telegram_send(f"{'✅' if outcome == 'WIN' else '🔴' if outcome == 'LOSS' else '⚪'} {outcome}\n{display_asset(asset)} {direction.upper()} — order {order_id}\nNet {money(net_profit)} | Stake {money(stake)} (fixed)")
    _handle_cap_and_target()
    send_session_report_if_ready()


def _register_accepted_order(client, order_id, asset, direction, stake, expiry_minutes, strategy,
                             signal, auto_generation, available_balance, candle_time,
                             accepted_at, reserved_key=None, track=True, late=False, batch_key=None):
    """Record an accepted order everywhere and (optionally) start result tracking."""
    global ORDER_ACCEPTED, LAST_ORDER_STATUS, CONSECUTIVE_ORDER_TIMEOUTS
    if batch_key is not None and not BATCH.confirm(batch_key, order_id):
        logging.error("Batch state could not confirm accepted order %s; trading is blocked until it is healthy.", order_id)
    with STATE_LOCK:
        ORDER_ACCEPTED += 1
        CONSECUTIVE_ORDER_TIMEOUTS = 0
        SESSION_LEDGER.record_accepted(order_id, stake, strategy)
        if reserved_key and TRADE_EXPOSURE.rename(reserved_key, order_id):
            pass
        else:
            TRADE_EXPOSURE.register(order_id, asset, direction, accepted_at,
                                    expiry_seconds=expiry_minutes * 60)
        if strategy == "E":
            try:
                EMA_TRADE_HISTORY.record_accepted(
                    order_id, asset, direction, stake, None, accepted_at, expiry_minutes,
                    {
                        "session_id": f"{os.getenv('GITHUB_RUN_ID', 'local')}-{auto_generation}",
                        "strategy": strategy, "market_mode": MARKET_MODE,
                        "balance_before": available_balance, "candle_time": candle_time,
                        "price": signal.get("price"), "ema20": signal.get("ema20"),
                        "ema50": signal.get("ema50"), "rsi14": signal.get("rsi14"),
                        "adx14": signal.get("adx14"),
                    })
            except Exception:
                logging.exception("Could not write accepted EMA trade to CSV history.")
    try:
        JOURNAL.mark_traded(signal.get("journal_id"), order_id, expiry_minutes, stake)
    except Exception:
        logging.exception("Could not link order to the signal journal.")
    LAST_ORDER_STATUS = f"ACCEPTED{' (late)' if late else ''}: {display_asset(asset)} {direction.upper()} — order {order_id}"
    logging.info("ORDER ACCEPTED%s order=%s asset=%s direction=%s stake=%s exposure=%d/%d",
                 " (late confirmation)" if late else "", order_id, asset, direction.upper(),
                 money(stake), TRADE_EXPOSURE.count(time.time()), MAX_CONCURRENT_TRADES)
    telegram_send(f"🟡 {ACCOUNT_LABEL} ORDER ACCEPTED{' (confirmed late)' if late else ''}\n{display_asset(asset)} — {direction.upper()}\nOrder ID: {order_id}\n"
                  f"Strategy: {strategy} | Stake: {money(stake)} (fixed) | Expiry: {expiry_minutes} minute(s)\n"
                  f"Open exposure: {TRADE_EXPOSURE.count(time.time())}/{MAX_CONCURRENT_TRADES}\n"
                  f"Batch {BATCH.number()}: {BATCH.summary()['accepted']}/{BATCH_MAX_TRADES} trades | net {money(BATCH.summary()['net'])}")
    if track:
        threading.Thread(target=_track_order_result, name=f"result-{order_id}",
                         args=(client, order_id, asset, direction, stake, expiry_minutes, strategy),
                         daemon=True).start()
    _handle_cap_and_target()


def _reconcile_unknown_order(client, result_queue, reserved_key, ctx, requested_at):
    """Resolve an order request whose acceptance was not confirmed within the request timeout.

    1. Keep listening for a late reply from the same request (until the expiry has passed).
    2. Otherwise, after expiry, look for exactly one matching trade in the broker's
       closed-option history (never guessing when ambiguous).
    The asset stays reserved in the exposure guard meanwhile, so no duplicate order
    is placed on it.
    """
    global LAST_ORDER_STATUS
    asset, direction, stake = ctx["asset"], ctx["direction"], ctx["stake"]

    def finish(status, response):
        """Handle a reply from the original request. Returns True when resolved."""
        if status == "result":
            accepted, order_id = parse_order_response(response)
            if accepted:
                logging.warning("LATE ORDER CONFIRMATION asset=%s order=%s", asset, order_id)
                _register_accepted_order(client, order_id, asset, direction, stake, ctx["expiry_minutes"],
                                         ctx["strategy"], ctx["signal"], ctx["auto_generation"],
                                         ctx["available_balance"], ctx["candle_time"], time.time(),
                                         reserved_key=reserved_key, late=True, batch_key=ctx.get("batch_key"))
                return True
        BATCH.release(ctx.get("batch_key"), f"late reply: {status}")
        with STATE_LOCK:
            TRADE_EXPOSURE.complete(reserved_key)
        logging.info("Late reply shows NO order was placed for %s (%s).", asset, status)
        telegram_send(f"ℹ️ Timed-out order for {display_asset(asset)} {direction.upper()} was NOT placed (reply: {str(response)[:120]}).")
        return True

    def poll_reply(wait):
        try:
            return result_queue.get(timeout=max(0.0, wait))
        except queue.Empty:
            return None

    settle_at = requested_at + ctx["expiry_minutes"] * 60 + HISTORY_SETTLE_SECONDS
    listen_until = max(time.time() + LATE_RESPONSE_WAIT_SECONDS, settle_at)
    while time.time() < listen_until:
        reply = poll_reply(min(1.0, listen_until - time.time()))
        if reply is not None:
            finish(*reply)
            return
    match = None
    reply = poll_reply(0)
    if reply is not None:
        finish(*reply)
        return
    # A hung broker call can still hold the client lock. The history request is only a
    # websocket send, so if the lock cannot be taken quickly, proceed without it.
    lock = client_api_lock(client)
    have_lock = lock.acquire(timeout=HISTORY_LOCK_WAIT_SECONDS)
    payload = None
    try:
        api = getattr(client, "api", None)
        api.get_options_v2_data = None
        api.get_options_v2(100, "binary,turbo")
        for _ in range(20):
            payload = getattr(api, "get_options_v2_data", None)
            if payload is not None:
                break
            time.sleep(0.5)
    except Exception as exc:
        logging.error("Broker-history reconciliation failed: %s", exc)
    finally:
        if have_lock:
            lock.release()
    rows = ((payload.get("msg") or {}).get("closed_options", [])) if isinstance(payload, dict) else []
    with STATE_LOCK:
        known = set(SESSION_LEDGER.order_ids) | set(SESSION_LEDGER.unconfirmed)
    match = match_unrecorded_order(rows, stake, direction, requested_at, known)
    if match is not None:
        raw_id = match.get("id")
        order_id = str(raw_id[0] if isinstance(raw_id, (list, tuple)) else raw_id)
        logging.warning("TIMED-OUT ORDER FOUND IN BROKER HISTORY asset=%s order=%s", asset, order_id)
        _register_accepted_order(client, order_id, asset, direction, stake, ctx["expiry_minutes"],
                                 ctx["strategy"], ctx["signal"], ctx["auto_generation"],
                                 ctx["available_balance"], ctx["candle_time"], requested_at,
                                 reserved_key=reserved_key, late=True, batch_key=ctx.get("batch_key"))
        return
    DAILY.record_assumed_loss(stake, event_id=f"unknown:{ctx.get('batch_key') or reserved_key}")
    BATCH.record_unverified(ctx.get("batch_key"))   # acceptance unknown: counted as a full loss and against the cap
    # Keep the asset reservation until the requested expiry plus grace has elapsed.
    # The broker may have accepted the order even when neither response nor history is available yet.
    LAST_ORDER_STATUS = f"UNTRACKED: {display_asset(asset)} {direction.upper()} — acceptance unknown, nothing found in broker history"
    logging.error("UNTRACKED ORDER REQUEST asset=%s direction=%s: no reply and no unambiguous match in broker history.", asset, direction)
    telegram_send(f"⚠️ ORDER UNKNOWN\n{display_asset(asset)} {direction.upper()}: no broker reply and no unambiguous matching trade in broker history. It is NOT in the P/L. Check the practice account manually.")


def execute_signal(signal):
    global ORDER_ATTEMPTS, ORDER_ACCEPTED, ORDER_REJECTED, ORDER_UNKNOWN, IN_FLIGHT_ORDER_REQUESTS
    global LAST_ORDER_STATUS, CONSECUTIVE_ORDER_TIMEOUTS, UNKNOWN_ORDER_COUNTER
    if not AUTO_TRADING_ALLOWED or not AUTO_MODE:
        return False
    strategy = str(signal.get("strategy", "B")).upper()
    generation = int(signal.get("generation", STRATEGY_GENERATION))
    auto_generation = int(signal.get("_auto_generation", AUTO_SESSION_GENERATION))
    if auto_generation != AUTO_SESSION_GENERATION:
        logging.info("Skipping queued signal from an older AUTO session generation.")
        return False
    if BATCH.error:
        _handle_cap_and_target()
        return False
    allowed_now, batch_reason = BATCH.can_open()
    if not allowed_now:
        logging.info("Batch %d: no order for %s (%s).", BATCH.number(), signal.get("asset"), batch_reason)
        _handle_cap_and_target()
        return False
    if not practice_mode_verified():
        set_auto(False, "PRACTICE mode could not be verified")
        telegram_send("🛑 AUTO STOPPED: PRACTICE mode could not be verified.")
        return False
    if strategy != ACTIVE_STRATEGY or generation != STRATEGY_GENERATION:
        logging.info("Skipping signal from inactive strategy/generation: %s/%s", strategy, generation)
        return False
    expiry_minutes = int(signal.get("expiry_minutes", STRATEGY_SETTINGS[strategy]["expiry_minutes"]))
    asset = str(signal.get("asset", ""))
    direction = str(signal.get("direction", "")).lower()
    candle_time = int(signal.get("candle_time") or time.time())
    age = time.time() - candle_time
    max_age = int(signal.get("max_signal_age_seconds", MAX_SIGNAL_AGE_SECONDS))
    signal_key = f"{strategy}:{asset}"
    order_stake = STAKE  # fixed; never changed by any result
    if age > max_age or age < -5:
        logging.info("Skipping stale %s signal %s (age %.1fs)", strategy, asset, age)
        return False
    if not asset or direction not in ("call", "put") or LAST_SIGNAL_BY_ASSET.get(signal_key) == str(candle_time):
        return False
    blocked_by_overlay = strategy_overlay.blocks(OVERLAY, dict(signal, candle_time=candle_time))
    if blocked_by_overlay:
        logging.info("Skipping %s %s: %s", strategy, asset, blocked_by_overlay)
        return False
    with STATE_LOCK:
        allowed, exposure_reason = TRADE_EXPOSURE.can_open(asset, time.time())
        if not allowed:
            logging.info("Skipping %s %s: %s (open trades %d/%d).",
                         asset, direction.upper(), exposure_reason,
                         TRADE_EXPOSURE.count(time.time()), MAX_CONCURRENT_TRADES)
            return False
    client = IQ
    try:
        available_balance = safe_float(client.get_balance(), 0.0)
    except Exception:
        available_balance = 0.0
    if available_balance < order_stake:
        set_auto(False, "Insufficient PRACTICE balance")
        telegram_send("🛑 AUTO OFF: insufficient PRACTICE balance for the fixed stake; no order placed.")
        return False
    if ACCOUNT.is_real and order_stake > ACCOUNT.max_stake:
        set_auto(False, "Stake exceeds LIVE_MAX_STAKE")
        telegram_send("🛑 AUTO OFF: stake exceeds LIVE_MAX_STAKE; no order placed.")
        return False
    # Every accepted order must be traceable to a durable signal record before broker execution.
    if not persist_signal_before_order(signal):
        logging.error("Refusing AUTO order for %s: signal journal could not be persisted.", asset)
        return False
    # Persist a reservation BEFORE sending: it counts against the cap and the $20 loss room even if the reply is lost.
    batch_key = f"req-{uuid.uuid4().hex[:12]}"
    reserved_ok, reserve_reason = BATCH.reserve(batch_key, {"strategy": strategy, "asset": asset, "direction": direction,
                                                           "expiry": expiry_minutes, "journal_id": signal.get("journal_id"),
                                                           "regime": signal.get("market_regime", "")},
                                               account_mode=ACCOUNT_MODE, stake=order_stake)
    if not reserved_ok:
        logging.warning("Batch %d refused the order for %s: %s", BATCH.number(), asset, reserve_reason)
        _handle_cap_and_target()
        return False
    # Mark this candle before sending the request, so a timed-out request is never retried for the same candle.
    LAST_SIGNAL_BY_ASSET[signal_key] = str(candle_time)
    result_queue = queue.Queue(maxsize=1)
    def worker():
        try:
            if not practice_mode_verified():
                result_queue.put(("safety", "PRACTICE verification failed"))
                return
            # Never hold STATE_LOCK across a broker call: a hung request must not freeze the bot.
            def _still_wanted():
                return (AUTO_MODE and auto_generation == AUTO_SESSION_GENERATION
                        and strategy == ACTIVE_STRATEGY and generation == STRATEGY_GENERATION)
            if not _still_wanted():
                result_queue.put(("cancelled", "strategy changed before order submission"))
                return
            with client_api_lock(client):
                if not _still_wanted():
                    result_queue.put(("cancelled", "strategy changed before order submission"))
                    return
                if not callable(getattr(client, "buy_by_raw_expirations", None)):
                    raise RuntimeError("Installed IQ Option API does not support explicit expiry timestamps; order was not submitted.")
                broker_asset = BROKER_ACTIVE_NAMES.get(asset)
                if not broker_asset:
                    result_queue.put(("unavailable", "No exact TURBO broker asset mapping from discovery"))
                    return
                active_id = find_enabled_turbo_active_id(LAST_TURBO_INIT_INFO, broker_asset)
                if active_id is None:
                    result_queue.put(("unavailable", "Asset is not enabled in the latest TURBO availability snapshot"))
                    return
                if not isinstance(getattr(OP_code, "ACTIVES", None), dict):
                    result_queue.put(("unavailable", "IQ Option active-ID table is unavailable"))
                    return
                OP_code.ACTIVES[broker_asset] = active_id
                server_time = getattr(getattr(getattr(client, "api", None), "timesync", None),
                                      "server_timestamp", None)
                from order_expiry import calculate_raw_expiry
                raw_expiry = calculate_raw_expiry(server_time, expiry_minutes)
                option_type = "turbo" if expiry_minutes <= 5 else "binary"
                response = client.buy_by_raw_expirations(
                    order_stake, broker_asset, direction, option_type, raw_expiry
                )
            result_queue.put(("result", response))
        except Exception as exc:
            try:
                result_queue.put(("error", str(exc)))
            except queue.Full:
                pass
    ORDER_ATTEMPTS += 1
    IN_FLIGHT_ORDER_REQUESTS += 1
    requested_at = time.time()
    LAST_ORDER_STATUS = f"REQUEST SENT: {display_asset(asset)} {direction.upper()}; awaiting broker confirmation"
    logging.info("ORDER REQUEST attempt=%d strategy=%s asset=%s direction=%s stake=%s expiry=%sm",
                 ORDER_ATTEMPTS, strategy, asset, direction.upper(), money(order_stake), expiry_minutes)
    threading.Thread(target=worker, daemon=True, name="place-practice-order").start()
    try:
        status, response = result_queue.get(timeout=ORDER_REQUEST_TIMEOUT)
    except queue.Empty:
        # The broker may still accept this order. Do NOT forget it: reserve the
        # asset, keep listening for the late reply, then reconcile with history.
        IN_FLIGHT_ORDER_REQUESTS = max(0, IN_FLIGHT_ORDER_REQUESTS - 1)
        ORDER_UNKNOWN += 1
        CONSECUTIVE_ORDER_TIMEOUTS += 1
        UNKNOWN_ORDER_COUNTER += 1
        reserved_key = f"unknown-{UNKNOWN_ORDER_COUNTER}"
        with STATE_LOCK:
            SESSION_LEDGER.note_unknown_order_request()
            TRADE_EXPOSURE.register(reserved_key, asset, direction, requested_at,
                                    expiry_seconds=expiry_minutes * 60 + LATE_RESPONSE_WAIT_SECONDS)
        LAST_ORDER_STATUS = f"TIMEOUT: {display_asset(asset)} {direction.upper()}; acceptance unknown — reconciling"
        logging.warning("ORDER REQUEST TIMED OUT after %ss: %s %s — asset reserved, reconciling (timeout %d in a row).",
                        ORDER_REQUEST_TIMEOUT, asset, direction.upper(), CONSECUTIVE_ORDER_TIMEOUTS)
        telegram_send(f"⚠️ ORDER RESPONSE TIMED OUT\n{display_asset(asset)} {direction.upper()}\nThe order may or may not exist. The pair is reserved and I will reconcile it with the broker. No retry was made.")
        if CONSECUTIVE_ORDER_TIMEOUTS >= MAX_CONSECUTIVE_ORDER_TIMEOUTS:
            set_auto(False, f"{CONSECUTIVE_ORDER_TIMEOUTS} consecutive order timeouts")
            telegram_send("🛑 AUTO OFF for this run: repeated order timeouts. Check the broker connection, then send START AUTO.")
        ctx = {"asset": asset, "direction": direction, "stake": order_stake, "expiry_minutes": expiry_minutes,
               "strategy": strategy, "signal": signal, "auto_generation": auto_generation,
               "available_balance": available_balance, "candle_time": candle_time, "batch_key": batch_key}
        threading.Thread(target=_reconcile_unknown_order, name=f"reconcile-{UNKNOWN_ORDER_COUNTER}",
                         args=(client, result_queue, reserved_key, ctx, requested_at), daemon=True).start()
        return False
    IN_FLIGHT_ORDER_REQUESTS = max(0, IN_FLIGHT_ORDER_REQUESTS - 1)
    if status in ("cancelled", "unavailable", "safety"):
        BATCH.release(batch_key, f"{status}: {str(response)[:80]}")   # provably never sent to the broker
    if status == "cancelled":
        logging.info("Order safely cancelled before broker submission: %s", response)
        return False
    if status == "unavailable":
        LAST_ORDER_STATUS = f"SKIPPED — {display_asset(asset)} {direction.upper()}: {response}"
        logging.info("Skipped broker order locally for %s: %s", asset, response)
        telegram_send(f"⚪ ORDER SKIPPED — NOT SENT TO BROKER\n{display_asset(asset)} {direction.upper()}\nReason: {str(response)[:180]}")
        return False
    if status == "safety":
        ORDER_REJECTED += 1
        LAST_ORDER_STATUS = f"BLOCKED: {display_asset(asset)} {direction.upper()} — PRACTICE verification failed"
        set_auto(False, str(response))
        telegram_send("🛑 AUTO STOPPED: " + str(response))
        return False
    if status != "result":
        ORDER_REJECTED += 1
        BATCH.record_unverified(batch_key)   # the request failed mid-flight: it may exist at the broker, so count it as a loss
        detail = str(response)
        LAST_ORDER_STATUS = f"REQUEST ERROR: {display_asset(asset)} {direction.upper()} — {detail[:140]}"
        logging.warning("Order request failed for %s: %r", asset, response)
        telegram_send(f"⚠️ ORDER NOT CONFIRMED\n{display_asset(asset)} {direction.upper()}\nNo trade was confirmed.\nExecution error: {detail[:220]}")
        if "insufficient funds" in detail.lower():
            set_auto(False, "Broker rejected order: insufficient funds")
        return False
    accepted, order_id = parse_order_response(response)
    if not accepted:
        ORDER_REJECTED += 1
        BATCH.release(batch_key, "broker rejected the order")
        detail = re.sub(r"[\r\n]+", " ", str(order_id))[:220]
        LAST_ORDER_STATUS = f"BROKER REJECTED: {display_asset(asset)} {direction.upper()} — {detail[:120]}"
        logging.info("Practice order rejected for %s: %r", asset, response)
        telegram_send(f"⚪ ORDER REJECTED\n{display_asset(asset)} {direction.upper()}\nNo trade was confirmed.\nBroker response: {detail}")
        if "insufficient funds" in detail.lower():
            set_auto(False, "Broker rejected order: insufficient funds")
            telegram_send("🛑 AUTO MODE OFF — insufficient PRACTICE funds.")
        return False
    CONSECUTIVE_ORDER_TIMEOUTS = 0
    _register_accepted_order(client, order_id, asset, direction, order_stake, expiry_minutes, strategy,
                             signal, auto_generation, available_balance, candle_time, time.time(), batch_key=batch_key)
    return True


def set_auto(enabled, reason="", persist=True, resumable=False):
    """Turn AUTO on/off. Every stop except a temporary connection drop (resumable=True)
    clears the saved "AUTO wanted" flag, so a safety stop is never undone automatically."""
    global AUTO_MODE, AUTO_SESSION_GENERATION, AUTO_STOP_REASON, AUTO_START_REQUESTED
    enabled = bool(enabled)
    if enabled and (not JOURNAL_REMOTE_READY or JOURNAL_REMOTE_LOAD_ERROR):
        telegram_send("🛑 AUTO start refused: the saved signal journal has not been restored. No untracked orders will be placed.")
        logging.error("AUTO start refused because remote signal journal is unavailable: %s", JOURNAL_REMOTE_LOAD_ERROR or "not loaded")
        return False
    if enabled and ACCOUNT_MODE != "PRACTICE":
        persist = False  # REAL mode is never auto-resumed after a restart
    transitioned_off = False
    with STATE_LOCK:
        if enabled and not AUTO_MODE:
            if not SESSION_LEDGER.start():
                logging.warning("AUTO start refused: previous session report is still awaiting a broker result.")
                return False
        if enabled != AUTO_MODE:
            AUTO_SESSION_GENERATION += 1
        clear_pending_execution_queue()
        if enabled:
            AUTO_STOP_REASON = "None — AUTO is ON"
        else:
            AUTO_STOP_REASON = str(reason or "Stopped manually")[:240]
            transitioned_off = AUTO_MODE
        AUTO_MODE = enabled
        if transitioned_off:
            SESSION_LEDGER.end(AUTO_STOP_REASON)
    if not enabled and not resumable:
        AUTO_START_REQUESTED = False  # even if saving below fails or persist=False
    if persist:
        saved = persist_auto_mode(enabled)
        if saved:
            AUTO_START_REQUESTED = enabled
        elif enabled:
            with STATE_LOCK:
                AUTO_MODE = False
                AUTO_STOP_REASON = "AUTO start refused because persistent state could not be saved"
            logging.error("AUTO start refused: could not persist enabled state.")
            return False
    logging.info("AUTO mode %s: %s (session generation=%d)",
                 "ON" if enabled else "OFF", reason or "manual",
                 AUTO_SESSION_GENERATION)
    if transitioned_off:
        send_session_report_if_ready()
    return True


def strategy_label(strategy=None):
    key = str(strategy or ACTIVE_STRATEGY).upper()
    return f"{key} — {STRATEGY_SETTINGS.get(key, {}).get('name', 'Unknown strategy')}"


def strategy_expiry(strategy=None):
    key = str(strategy or ACTIVE_STRATEGY).upper()
    return int(STRATEGY_SETTINGS.get(key, STRATEGY_SETTINGS["B"])["expiry_minutes"])


def persist_active_strategy(strategy):
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return False
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/active_strategy.json"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        current = requests.get(url, headers=headers, params={"ref": GITHUB_REF_NAME}, timeout=8)
        payload = {
            "message": f"Select {strategy} strategy",
            "content": base64.b64encode((json.dumps({"strategy": strategy}) + "\n").encode()).decode(),
            "branch": GITHUB_REF_NAME,
        }
        if current.status_code == 200:
            payload["sha"] = current.json().get("sha")
        elif current.status_code != 404:
            current.raise_for_status()
        response = requests.put(url, headers=headers, json=payload, timeout=8)
        response.raise_for_status()
        return True
    except Exception as exc:
        logging.warning("Could not persist active strategy selection: %s", exc)
        return False


def _local_auto_path():
    return os.path.join(os.getenv("STATE_DIR", "state"), "auto_mode.json")


def _write_local_auto(enabled):
    try:
        os.makedirs(os.path.dirname(_local_auto_path()) or ".", exist_ok=True)
        with open(_local_auto_path(), "w", encoding="utf-8") as handle:
            json.dump({"auto_enabled": bool(enabled)}, handle)
        return True
    except OSError as exc:
        logging.error("Could not save local AUTO state: %s", exc)
        return False


def _read_local_auto():
    """True/False from the local state file, or None if there is none."""
    try:
        with open(_local_auto_path(), encoding="utf-8") as handle:
            return bool(json.load(handle).get("auto_enabled", False))
    except (OSError, ValueError):
        return None


def persist_auto_mode(enabled):
    """Save the AUTO preference locally and, when configured, to the repo."""
    local_ok = _write_local_auto(enabled)
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return local_ok
    return local_ok and _persist_auto_mode_github(enabled)


def _persist_auto_mode_github(enabled):
    """Persist the operator's AUTO preference across GitHub Actions restarts."""
    global AUTO_STATE_PERSIST_ERROR
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        AUTO_STATE_PERSIST_ERROR = "GitHub token/repository unavailable; AUTO preference was not saved."
        logging.error(AUTO_STATE_PERSIST_ERROR)
        return False
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/auto_mode.json"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    content = json.dumps({"auto_enabled": bool(enabled)}, separators=(",", ":")) + "\n"
    for attempt in range(2):
        try:
            current = requests.get(url, headers=headers, params={"ref": GITHUB_REF_NAME}, timeout=8)
            payload = {
                "message": "Enable persistent AUTO mode" if enabled else "Stop persistent AUTO mode",
                "content": base64.b64encode(content.encode()).decode(),
                "branch": GITHUB_REF_NAME,
            }
            if current.status_code == 200:
                payload["sha"] = current.json().get("sha")
            elif current.status_code != 404:
                current.raise_for_status()
            response = requests.put(url, headers=headers, json=payload, timeout=8)
            if response.status_code == 409 and attempt == 0:
                continue
            response.raise_for_status()
            AUTO_STATE_PERSIST_ERROR = ""
            return True
        except Exception as exc:
            if attempt == 1:
                AUTO_STATE_PERSIST_ERROR = f"Could not persist AUTO state: {exc}"
                logging.error(AUTO_STATE_PERSIST_ERROR)
                return False
    return False


def load_auto_mode():
    """Load the last explicit Telegram START/STOP preference."""
    global AUTO_START_REQUESTED, AUTO_STATE_PERSIST_ERROR
    local = _read_local_auto()
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        AUTO_START_REQUESTED = bool(local)
        if local is None:
            logging.warning("No saved AUTO preference; AUTO stays OFF until START AUTO is sent.")
        return
    if local is False:
        AUTO_START_REQUESTED = False   # a local OFF (e.g. a safety stop) always wins
        logging.warning("Local state says AUTO is OFF; not resuming.")
        return
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/auto_mode.json"
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    try:
        response = requests.get(url, headers=headers, params={"ref": GITHUB_REF_NAME}, timeout=8)
        if response.status_code == 404:
            AUTO_START_REQUESTED = False
            logging.warning("No saved AUTO preference; AUTO remains OFF until START AUTO is sent.")
            return
        response.raise_for_status()
        raw = base64.b64decode(response.json().get("content", "")).decode()
        AUTO_START_REQUESTED = bool(json.loads(raw).get("auto_enabled", False))
        logging.info("Loaded persistent AUTO preference: %s", "ON" if AUTO_START_REQUESTED else "OFF")
    except Exception as exc:
        AUTO_START_REQUESTED = False
        AUTO_STATE_PERSIST_ERROR = f"Could not load AUTO preference; AUTO safely remains OFF: {exc}"
        logging.error(AUTO_STATE_PERSIST_ERROR)


def load_active_strategy():
    global ACTIVE_STRATEGY
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/active_strategy.json"
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    try:
        response = requests.get(url, headers=headers, params={"ref": GITHUB_REF_NAME}, timeout=8)
        if response.status_code == 404:
            return
        response.raise_for_status()
        raw = base64.b64decode(response.json().get("content", "")).decode()
        selected = str(json.loads(raw).get("strategy", "B")).upper()
        if selected in STRATEGY_SETTINGS:
            ACTIVE_STRATEGY = selected
    except Exception as exc:
        logging.warning("Could not load saved strategy selection; defaulting to B: %s", exc)


def select_strategy(strategy):
    global ACTIVE_STRATEGY, STRATEGY_GENERATION, MANUAL_SCAN_REQUESTED
    strategy = str(strategy).upper()
    if strategy not in STRATEGY_SETTINGS:
        return False
    with STATE_LOCK:
        set_auto(False, "Strategy changed; AUTO must be restarted manually")
        ACTIVE_STRATEGY = strategy
        STRATEGY_GENERATION += 1
        MANUAL_SCAN_REQUESTED = False
        while True:
            try:
                EXECUTION_QUEUE.get_nowait()
            except queue.Empty:
                break
    persisted = persist_active_strategy(strategy)
    status = "Saved for future workflow restarts." if persisted else "Selected for this running session."
    telegram_send(f"✅ STRATEGY SELECTED\n{strategy_label(strategy)}\nAUTO MODE: OFF\n{status}\nSend START AUTO when ready. Switching never starts orders automatically.")
    logging.info("Selected strategy %s; generation=%d; persisted=%s",
                 strategy, STRATEGY_GENERATION, persisted)
    return True


def parse_strategy_command(command):
    normalized = command.strip().upper().replace("—", "-")
    aliases = {
        "B": "B", "/B": "B", "STRATEGY B": "B", "/STRATEGY B": "B",
        "B - BREAKOUT": "B", "BREAKOUT": "B", "BREAKOUT & RETEST": "B",
        "M": "M", "/M": "M", "STRATEGY M": "M", "/STRATEGY M": "M",
        "M - MOMENTUM": "M", "MOMENTUM": "M", "MOMENTUM 10": "M",
        "E": "E", "/E": "E", "STRATEGY E": "E", "/STRATEGY E": "E",
        "E - EMA": "E", "EMA": "E", "EMA STRATEGY": "E",
        "F": "F", "/F": "F", "STRATEGY F": "F", "/STRATEGY F": "F",
        "F - FUSION": "F", "FUSION": "F", "PRECISION FUSION X": "F",
    }
    return aliases.get(normalized)


def status_message():
    connected = practice = False
    balance = "Unavailable"
    try:
        connected = bool(IQ is not None and IQ.check_connect())
        if connected:
            practice = mode_matches(ACCOUNT_MODE, IQ.get_balance_mode())
            if practice:
                balance = money(IQ.get_balance())
    except Exception:
        connected = practice = False
    age = f"{int(time.time()-LAST_SCAN_FINISHED)} seconds ago" if LAST_SCAN_FINISHED else "Not completed yet"
    return (f"📊 IQ OPTION SCANNER STATUS\nConnection: {'CONNECTED' if connected else 'DISCONNECTED'}\n"
            f"Practice verification: {'OK' if practice else 'NOT VERIFIED'}\nBalance: {balance}\n"
            f"Selected strategy: {strategy_label()}\nAUTO MODE: {'ON' if AUTO_MODE else 'OFF'}\n"
            f"Stake: fixed {money(STAKE)} (never changed by results) | Expiry: {strategy_expiry()} minute(s)\n"
            f"AUTO state detail: {AUTO_STOP_REASON}\n"
            f"Order execution: {'DEMO ORDERS ON' if AUTO_TRADING_ALLOWED else 'OFF (scan/alert only)'}\n"
            f"Unknown-acceptance order requests: {ORDER_UNKNOWN}\n"
            f"Market selection: {MARKET_MODE}\n"
            f"Last discovery mode: {LAST_ASSET_DISCOVERY_MODE}\n"
            f"Asset discovery: {LAST_ASSET_DIAGNOSTIC}\n"
            f"Breakout 5-minute trend filter: {'ON' if FIVE_MINUTE_TREND_FILTER_ENABLED else 'OFF'}\n"
            f"Order requests: {ORDER_ATTEMPTS} | Accepted: {ORDER_ACCEPTED} | Rejected: {ORDER_REJECTED} | Timed-out/unknown: {ORDER_UNKNOWN}\n"
            f"Last order: {LAST_ORDER_STATUS}\n"
            f"Open trades: {TRADE_EXPOSURE.count(time.time())}/{MAX_CONCURRENT_TRADES}\n"
            f"Batch {BATCH.number()} ({BATCH.status()}): {BATCH.summary()['accepted']}/{BATCH_MAX_TRADES} trades | net {money(BATCH.summary()['net'])} | limits -{money(BATCH_LOSS_LIMIT)} / +{money(BATCH_PROFIT_TARGET)}\n"
            f"Batch W/L/D/unverified: {BATCH.summary()['wins']}/{BATCH.summary()['losses']}/{BATCH.summary()['draws']}/{BATCH.summary()['unverified']} | learning: {BATCH.summary()['learning']['status']}"
            f"{' | BATCH STATE ERROR: ' + BATCH.error if BATCH.error else ''}\n"
            f"Session P/L (confirmed): {money(SESSION_LEDGER.net_profit)} | W/L/D: {SESSION_LEDGER.wins}/{SESSION_LEDGER.losses}/{SESSION_LEDGER.draws}\n"

            f"Discovered assets: {LAST_ASSET_COUNT}\nLast scan: {age}\n"
            f"Last batch: {LAST_SCAN_SCANNED}/{LAST_SCAN_TOTAL}\nCandidates: {LAST_SCAN_CANDIDATES}\n"
            f"Scan in progress: {'YES' if SCAN_IN_PROGRESS else 'NO'}\n"
            f"Last timeout: {'YES' if LAST_SCAN_TIMED_OUT else 'NO'}\n"
            f"Last error: {LAST_SCAN_ERROR or 'None'}\n"
            f"Top rejection reasons: {'; '.join(f'{k}: {v}' for k,v in LAST_REJECTIONS.items()) or 'No scan data yet'}")


def process_telegram_update(update):
    global MANUAL_SCAN_REQUESTED, MARKET_MODE
    message = update.get("message") or update.get("callback_query", {}).get("message")
    if not message:
        return
    chat_id = str(message.get("chat", {}).get("id", ""))
    # Fail closed: with no configured chat ID, nobody may command the bot.
    if not TELEGRAM_CHAT_ID or chat_id != str(TELEGRAM_CHAT_ID):
        return
    raw = (message.get("text") or update.get("callback_query", {}).get("data") or "").strip()
    if not raw:
        return
    command = raw.upper()
    logging.info("Telegram command: %s", command)
    selected = parse_strategy_command(command)
    if selected:
        select_strategy(selected)
        return
    if command in ("/START", "START AUTO"):
        if not AUTO_TRADING_ALLOWED:
            telegram_send("AUTO is disabled in this scanner.")
        elif not ensure_connection():
            set_auto(False, "Connection or PRACTICE verification failed")
            telegram_send("AUTO refused: connection or PRACTICE verification failed. Check STATUS; AUTO remains OFF.")
        else:
            if ACCOUNT.is_real and not AUTO_MODE:
                code = LIVE_ARMING.request()
                telegram_send(f"⚠️ REAL-MONEY MODE\nThis scanner is configured for a REAL account (stake {money(STAKE)}, max {money(ACCOUNT.max_stake)}, daily loss limit {money(ACCOUNT.daily_loss_limit)}).\nTo start placing REAL orders send exactly:\nCONFIRM LIVE {code}\n(valid 2 minutes, single use). Anything else keeps AUTO OFF.")
                return
            if not AUTO_MODE:
                if BATCH.error or BATCH.fenced:
                    telegram_send(f"AUTO refused: batch state is unavailable ({BATCH.error[:160]}). Trading stays blocked until it is healthy.")
                    return
                if BATCH.status() == "closing":
                    telegram_send(f"⏳ Batch {BATCH.number()} is still settling its open trades. Send START AUTO again after its report.")
                    return
                if BATCH.status() == "closed":
                    learning_status = BATCH.learning_status_of(BATCH.number())
                    if learning_status != "reviewed":
                        telegram_send(f"⏳ Batch {BATCH.number()} is closed. The learning review must finish before the next batch can start (status: {learning_status}).")
                        return
                    store = _remote_store("learning/overlay.json")
                    if store is None:
                        telegram_send("⏳ Cannot start the next batch: the learning overlay store is unavailable.")
                        return
                    try:
                        OVERLAY = strategy_overlay.parse_overlay(store.load(), ACTIVE_STRATEGY)
                    except Exception as exc:
                        telegram_send(f"⏳ Cannot start the next batch: learning overlay could not be loaded ({str(exc)[:120]}).")
                        return
                    if not BATCH.begin_next():
                        telegram_send("⏳ The previous batch is not ready to advance. Check its report, archive and learning status.")
                        return
                if not set_auto(True, "Manual START AUTO command"):
                    telegram_send("⏳ Previous AUTO session is still waiting for its broker result/report. Please wait before starting another session.")
                    return
                load_overlay()
            telegram_send(f"🟢 AUTO MODE ON — BATCH {BATCH.number()}\nSelected strategy: {strategy_label()}\nPRACTICE verified. Fixed {money(BATCH_STAKE)} stake; stakes never change after losses (no martingale).\nBatch stops at -{money(BATCH_LOSS_LIMIT)} loss, +{money(BATCH_PROFIT_TARGET)} profit or {BATCH_MAX_TRADES} accepted trades, then the next numbered batch starts automatically while AUTO stays on. A restart resumes the same batch.\nMax concurrent open trades: {MAX_CONCURRENT_TRADES}; one open trade per asset.")
    elif command.startswith("CONFIRM LIVE"):
        if not ACCOUNT.is_real:
            telegram_send("Not in REAL mode; nothing to confirm. This scanner is on PRACTICE.")
        elif not ensure_connection():
            telegram_send("Live confirmation refused: connection or account verification failed.")
        elif LIVE_ARMING.confirm(command[len("CONFIRM LIVE"):].strip()):
            if set_auto(True, "Owner confirmed REAL-money trading via Telegram"):
                logging.warning("REAL-MONEY AUTO ENABLED by owner confirmation.")
                telegram_send(f"🔴 REAL-MONEY AUTO IS ON\nStake {money(STAKE)} fixed | daily loss limit {money(ACCOUNT.daily_loss_limit)}.\nSend STOP AUTO to stop. This is not resumed after a restart.")
            else:
                telegram_send("Could not start AUTO (previous session report pending).")
        else:
            telegram_send("Live confirmation code was wrong or expired. AUTO stays OFF. Send START AUTO to get a new code.")
    elif command in ("/STOP", "STOP AUTO"):
        set_auto(False, "Stopped manually", persist=True)
        telegram_send("🔴 AUTO MODE OFF. Stop preference saved for future restarts. Pending signals were cleared." if not AUTO_STATE_PERSIST_ERROR else "🔴 AUTO MODE OFF for this run, but saving the stop preference failed: " + AUTO_STATE_PERSIST_ERROR)
    elif command in ("SCAN MARKET", "/SCAN"):
        if not MANUAL_SCAN_REQUESTED and not SCAN_IN_PROGRESS:
            MANUAL_SCAN_REQUESTED = True
            telegram_send("🔎 Manual market scan queued. It will send qualifying signals only; manual scans never place trades.")
        elif SCAN_IN_PROGRESS:
            telegram_send("🔎 A scan is already running. Wait for its signal or NO TRADE result.")
        else:
            telegram_send("🔎 Manual scan is already queued.")
    elif command in ("REGULAR PAIRS", "/MARKET REGULAR"):
        MARKET_MODE = "REGULAR"
        telegram_send("Market selection: REGULAR FX pairs only. AUTO setting unchanged.")
    elif command in ("OTC PAIRS", "/MARKET OTC"):
        MARKET_MODE = "OTC"
        telegram_send("Market selection: OTC FX pairs only. AUTO setting unchanged.")
    elif command in ("BOTH MARKETS", "/MARKET BOTH"):
        MARKET_MODE = "BOTH"
        telegram_send("Market selection: BOTH regular and OTC FX pairs. AUTO setting unchanged.")
    elif command in ("STATUS", "/STATUS"):
        telegram_send(status_message())
    elif command in ("/HELP", "HELP"):
        telegram_send("Strategy buttons: B — Breakout & Retest; M — Momentum 10; E — EMA 20/50 + ADX 14 + RSI 14; F — Precision Fusion X strict confluence\nSTART AUTO — enable PRACTICE trades for the selected strategy\nSTOP AUTO — stop new orders\nSCAN MARKET — report-only scan\nREGULAR PAIRS / OTC PAIRS / BOTH MARKETS — choose market\nSTATUS — scanner status\nSwitching strategy always turns AUTO OFF. One strategy can trade at a time. A broker-confirmed session P/L report is sent when AUTO ends.")
    else:
        telegram_send("Unknown command. Use B, M, E, F, START AUTO, STOP AUTO, SCAN MARKET, REGULAR PAIRS, OTC PAIRS, BOTH MARKETS, STATUS, or /HELP.")


def telegram_listener():
    global TELEGRAM_OFFSET
    if not TELEGRAM_TOKEN:
        logging.warning("TELEGRAM_TOKEN missing; Telegram listener disabled.")
        return
    base = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    # Skip old queued Telegram commands on startup; only process new messages.
    try:
        response = requests.get(base + "/getUpdates", params={"timeout":0}, timeout=5)
        data = response.json()
        if data.get("ok") and data.get("result"):
            TELEGRAM_OFFSET = max(int(item.get("update_id", 0)) for item in data["result"]) + 1
        elif TELEGRAM_OFFSET is None:
            TELEGRAM_OFFSET = 0
    except Exception:
        if TELEGRAM_OFFSET is None:
            TELEGRAM_OFFSET = 0
    while RUNNING:
        try:
            response = requests.get(base + "/getUpdates", params={"offset":TELEGRAM_OFFSET, "timeout":20},
                                    timeout=25)
            response.raise_for_status()
            data = response.json()
            if not data.get("ok"):
                time.sleep(3)
                continue
            for update in data.get("result", []):
                TELEGRAM_OFFSET = int(update.get("update_id", 0)) + 1
                try:
                    process_telegram_update(update)
                except Exception:
                    logging.exception("Telegram command handler failed")
                    telegram_send("⚠️ Command error. Check the GitHub Actions log.")
        except Exception as exc:
            logging.warning("Telegram listener error: %s", exc)
            time.sleep(5)


def build_status():
    """Secret-free snapshot of what the bot is doing (written to the bot-state branch)."""
    return {
        "updated_utc": utc_now().isoformat() if hasattr(utc_now(), "isoformat") else str(utc_now()),
        "account": ACCOUNT_LABEL, "practice_verified_by_broker": bool(IQ is not None and practice_mode_verified()),
        "order_execution": bool(AUTO_TRADING_ALLOWED),
        "strategy": ACTIVE_STRATEGY, "auto_mode": bool(AUTO_MODE), "auto_stop_reason": AUTO_STOP_REASON,
        "stake": STAKE, "batch": BATCH.summary(),
        "learned_filter": (OVERLAY or {}).get("version"),
        "daily_net_info_only": DAILY.net_today(),
        "last_scan": {"scanned": LAST_SCAN_SCANNED, "total": LAST_SCAN_TOTAL, "candidates": LAST_SCAN_CANDIDATES,
                      "timed_out": LAST_SCAN_TIMED_OUT, "error": LAST_SCAN_ERROR,
                      "seconds_ago": int(time.time() - LAST_SCAN_FINISHED) if LAST_SCAN_FINISHED else None,
                      "top_rejections": dict(list(LAST_REJECTIONS.items())[:5]),
                      "decisions": list(LAST_SCAN_DECISIONS)},
        "orders": {"attempts": ORDER_ATTEMPTS, "accepted": ORDER_ACCEPTED, "rejected": ORDER_REJECTED,
                   "unknown": ORDER_UNKNOWN, "session_accepted": BATCH.summary()["accepted"],
                   "open": TRADE_EXPOSURE.count(time.time())},
        "session_pnl": SESSION_LEDGER.net_profit,
        "session_wld": [SESSION_LEDGER.wins, SESSION_LEDGER.losses, SESSION_LEDGER.draws],
        "last_order": LAST_ORDER_STATUS,
        "adaptive_expiry": {"evidence_loaded": bool(EXPIRY_EVIDENCE), "journal_signals": len(JOURNAL.rows),
                            "journal_pending": len(JOURNAL.pending), "journal_remote_ready": JOURNAL_REMOTE_READY,
                            "journal_remote_error": JOURNAL_REMOTE_LOAD_ERROR},
    }


def publish_status():
    if STATUS_STORE is None:
        return
    def worker():
        try:
            _save_versioned(STATUS_STORE, build_status())
        except Exception as exc:
            logging.warning("Could not publish status: %s", exc)
    threading.Thread(target=worker, daemon=True, name="status-publisher").start()


def publish_journal():
    """Save the signal journal locally and (with a GitHub token) to per-day files on the bot-state branch."""
    JOURNAL.expire_stale()
    if remote_journal_configured() and (not GITHUB_TOKEN or not GITHUB_REPOSITORY or not JOURNAL_REMOTE_READY or JOURNAL_REMOTE_LOAD_ERROR):
        logging.warning("Journal publication deferred: remote shards have not been restored; refusing to overwrite them.")
        return
    if not JOURNAL.dirty:
        return
    def worker():
        try:
            with JOURNAL_PUBLISH_LOCK:
                if not JOURNAL.dirty:
                    return
                day_stores = []
                for offset in (0, 1):   # today's and yesterday's shard (late results can still arrive)
                    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - offset * 86400))
                    day_stores.append((day, _remote_store(f"journal/{day}.json")))
                journal_persistence.publish_shards(JOURNAL, day_stores)
        except Exception as exc:
            with JOURNAL._lock:
                JOURNAL._mark_dirty()
            logging.warning("Could not save signal journal: %s", exc)
    threading.Thread(target=worker, daemon=True, name="journal-publisher").start()


def _required_journal_days():
    """Include the dates of every trade in the active batch, even if a batch spans several days."""
    days = {
        time.strftime("%Y-%m-%d", time.gmtime(time.time())),
        time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400)),
    }
    for trade in BATCH.current.get("trades", []):
        raw = trade.get("reserved_at")
        if raw:
            try:
                stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                days.add(stamp.astimezone(timezone.utc).strftime("%Y-%m-%d"))
            except (TypeError, ValueError, OverflowError):
                pass
        journal_id = str(trade.get("journal_id") or "")
        prefix = journal_id.split("-", 1)[0]
        try:
            days.add(time.strftime("%Y-%m-%d", time.gmtime(int(prefix))))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return sorted(days)


def load_remote_journal():
    """Restore every journal shard needed by the active batch and reconcile it before AUTO."""
    global JOURNAL_REMOTE_READY, JOURNAL_REMOTE_LOAD_ERROR
    if bool(GITHUB_TOKEN) != bool(GITHUB_REPOSITORY):
        JOURNAL_REMOTE_READY = False
        JOURNAL_REMOTE_LOAD_ERROR = "incomplete remote journal credentials"
        logging.error("Remote journal configuration is incomplete; AUTO orders will remain blocked.")
        return False
    try:
        with JOURNAL_PUBLISH_LOCK:
            day_stores = []
            if GITHUB_TOKEN and GITHUB_REPOSITORY:
                for day in _required_journal_days():
                    store = _remote_store(f"journal/{day}.json")
                    if store is None:
                        raise RuntimeError(f"remote journal store unavailable for {day}")
                    JOURNAL.merge_remote(store.load())
                    day_stores.append((day, store))
            reconciliation = reconcile_batch_journal(BATCH.current.get("trades", []), JOURNAL)
            if day_stores:
                journal_persistence.publish_shards(JOURNAL, day_stores)
                # Re-check the merged latest remote state after publication; a concurrent
                # writer must not introduce a conflicting mapping between restore and AUTO.
                final_reconciliation = reconcile_batch_journal(BATCH.current.get("trades", []), JOURNAL)
                if final_reconciliation["repaired_order_links"] or final_reconciliation["repaired_results"]:
                    journal_persistence.publish_shards(JOURNAL, day_stores)
            else:
                JOURNAL.save()
        JOURNAL_REMOTE_READY = True
        JOURNAL_REMOTE_LOAD_ERROR = ""
        logging.info("Signal journal restored and reconciled with batch state: %s", reconciliation)
        return True
    except Exception as exc:
        JOURNAL_REMOTE_READY = False
        JOURNAL_REMOTE_LOAD_ERROR = str(exc)
        logging.error("Could not restore/reconcile the saved signal journal; AUTO order placement will fail closed: %s", exc)
        return False


def heartbeat():
    global LAST_HEARTBEAT
    if time.time() - LAST_HEARTBEAT < HEARTBEAT_SECONDS:
        return
    LAST_HEARTBEAT = time.time()
    publish_status()
    publish_journal()
    refresh_learning_status()
    telegram_send(f"💓 SCANNER HEARTBEAT — {strategy_label()}\nAccount: {ACCOUNT_LABEL}\n"
                  f"Connection: {'OK' if practice_mode_verified() else 'NOT VERIFIED'}\n"
                  f"AUTO MODE: {'ON' if AUTO_MODE else 'OFF'}\n"
                  f"Market selection: {MARKET_MODE}\n"
                  f"Discovered assets: {LAST_ASSET_COUNT}\nAsset discovery: {LAST_ASSET_DIAGNOSTIC}\n"
                  f"Last scan: {LAST_SCAN_SCANNED}/{LAST_SCAN_TOTAL}\nCandidates: {LAST_SCAN_CANDIDATES}\nScan in progress: {'YES' if SCAN_IN_PROGRESS else 'NO'}\n"
                  f"No valid first retest means NO TRADE.")


def main():
    global RUNNING, MANUAL_SCAN_REQUESTED
    load_active_strategy()
    load_auto_mode()
    journal_ready = load_remote_journal()
    if not journal_ready:
        telegram_send("⚠️ Saved signal journal could not be restored. AUTO orders are blocked until the journal is available; no untracked orders will be placed.")
    startup_auto_note = ("AUTO will resume after PRACTICE verification and journal restore." if journal_ready else
                         "AUTO remains saved ON but is blocked until journal restore succeeds.") if AUTO_START_REQUESTED else "AUTO is OFF; send START AUTO to enable PRACTICE execution."
    telegram_send(f"🚀 IQ OPTION SCANNER STARTING\nSelected strategy: {strategy_label()}\nPRACTICE-only scanner is connecting. {startup_auto_note}\nSend STOP AUTO at any time to stop trading persistently.\nChoose B, M, E, or F at any time; switching turns AUTO OFF.\nManual SCAN MARKET sends signals only and never places trades.\nMax open exposure: 3 trades total, 1 per pair. A broker-confirmed session P/L report is sent when AUTO ends.")
    if BATCH.error:
        logging.error("BATCH STATE: %s. New orders are blocked until it can be read and saved.", BATCH.error)
    s0 = BATCH.summary()
    logging.warning("BATCH %d RESUMED/STARTED: status=%s accepted=%d/%d net=%s limits=-%s/+%s fixed_stake=%s", s0["batch"], s0["status"],
                    s0["accepted"], BATCH_MAX_TRADES, money(s0["net"]), money(BATCH_LOSS_LIMIT), money(BATCH_PROFIT_TARGET), money(BATCH_STAKE))
    load_overlay()
    for warning in ACCOUNT.warnings:
        logging.error("ACCOUNT CONFIG: %s", warning)
    logging.warning("ACCOUNT MODE: %s | stake=%s | batch limits -%s/+%s/%d trades | daily loss limit: not used", ACCOUNT_LABEL, money(STAKE),
                    money(BATCH_LOSS_LIMIT), money(BATCH_PROFIT_TARGET), BATCH_MAX_TRADES)
    logging.info("SCANNER STARTING: strategy=%s order_execution=%s telegram_configured=%s iq_credentials_configured=%s",
                 ACTIVE_STRATEGY, "DEMO-ORDERS-ENABLED" if AUTO_TRADING_ALLOWED else "DISABLED (scan/alert only)",
                 bool(TELEGRAM_TOKEN and TELEGRAM_CHAT_ID), bool(IQ_EMAIL and IQ_PASSWORD))
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        logging.warning("Telegram token/chat ID missing: alerts and remote commands are disabled.")
    listener = threading.Thread(target=telegram_listener, daemon=True, name="telegram-listener")
    listener.start()
    connect_failures = 0
    consecutive_errors = 0
    while RUNNING:
        try:
            if not listener.is_alive() and TELEGRAM_TOKEN:
                logging.error("Telegram listener thread died; restarting it.")
                listener = threading.Thread(target=telegram_listener, daemon=True, name="telegram-listener")
                listener.start()
            if IQ is None and not ensure_connection():
                connect_failures += 1
                wait = reconnect_delay(connect_failures - 1, base=RECONNECT_SECONDS)
                logging.error("BROKER RECONNECT FAILED (attempt %d); retrying in %ds.", connect_failures, wait)
                if AUTO_MODE:
                    set_auto(False, "Connection lost", persist=False, resumable=True)
                    telegram_send("⚠️ AUTO MODE OFF: connection lost; reconnecting.")
                heartbeat()
                time.sleep(wait)
                continue
            if connect_failures:
                logging.info("BROKER RECONNECTED after %d failed attempt(s).", connect_failures)
                connect_failures = 0
            batch_housekeeping()
            if (AUTO_START_REQUESTED and not AUTO_MODE and AUTO_TRADING_ALLOWED and ACCOUNT_MODE == "PRACTICE"
                    and BATCH.status() == "running" and not BATCH.error and not BATCH.fenced
                    and not STRATEGY_SETTINGS.get(ACTIVE_STRATEGY, {}).get("signal_only")
                    and BATCH.can_open()[0]):
                if practice_mode_verified():
                    if set_auto(True, "Restored saved AUTO preference (same batch continues)", persist=False):
                        telegram_send(f"🟢 AUTO MODE RESUMED\nSelected strategy: {strategy_label()}\nPRACTICE account verified. Your saved START AUTO setting was restored after restart.")
                else:
                    logging.warning("Saved AUTO preference is ON, but PRACTICE mode is not verified; no orders will be placed.")
            while True:
                try:
                    fresh_signal = EXECUTION_QUEUE.get_nowait()
                except queue.Empty:
                    break
                if AUTO_MODE:
                    execute_signal(fresh_signal)
                send_session_report_if_ready()
            send_session_report_if_ready()
            while True:
                try:
                    completed = SCAN_RESULTS_QUEUE.get_nowait()
                except queue.Empty:
                    break
                if (completed.get("strategy", ACTIVE_STRATEGY) != ACTIVE_STRATEGY
                        or completed.get("generation", STRATEGY_GENERATION) != STRATEGY_GENERATION):
                    continue
                completed_results = completed.get("results", [])
                if completed_results and not completed.get("manual") and not completed.get("auto_eligible"):
                    strategy = completed.get("strategy", ACTIVE_STRATEGY)
                    if STRATEGY_SETTINGS.get(strategy, {}).get("signal_only"):
                        logging.info("%d %s signal(s) recorded in the journal (signal-only strategy; no order is ever placed).",
                                     len(completed_results), strategy)
                        continue
                    logging.warning("%d valid %s setup(s) found but AUTO_MODE was OFF when this scan started; no order submitted.",
                                    len(completed_results), strategy)
                    telegram_send(f"🔔 {len(completed_results)} VALID {strategy} SETUP(S) FOUND\nAUTO MODE is OFF, so no order was submitted.\nSend START AUTO to enable PRACTICE execution.")
                elif completed.get("auto_eligible") and completed_results:
                    logging.info("%d fresh %s setup(s) were handed to the execution queue during scanning.",
                                 len(completed_results), completed.get("strategy", ACTIVE_STRATEGY))
            if MANUAL_SCAN_REQUESTED and not SCAN_IN_PROGRESS:
                MANUAL_SCAN_REQUESTED = False
                if not start_scan(manual=True):
                    MANUAL_SCAN_REQUESTED = True
            elif (not SCAN_IN_PROGRESS
                  and time.time() - LAST_SCAN_STARTED >= STRATEGY_SETTINGS[ACTIVE_STRATEGY]["scan_interval_seconds"]):
                start_scan(manual=False)
            heartbeat()
            consecutive_errors = 0
            time.sleep(0.5)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            consecutive_errors += 1
            logging.exception("MAIN LOOP ERROR #%d: %s", consecutive_errors, exc)
            if consecutive_errors >= 20:
                logging.critical("20 consecutive main-loop errors; exiting so the supervisor restarts a clean process.")
                set_auto(False, "Repeated internal errors")
                raise SystemExit(1)
            time.sleep(2)
    set_auto(False, "Scanner stopped", persist=False)
    telegram_send("Scanner stopped. AUTO MODE OFF.")


if __name__ == "__main__":
    main()
