"""Logging, secret redaction and crash reporting helpers.

No broker, network or order access. Nothing here can place a trade.
"""
import logging
import logging.handlers
import os
import re
import sys
import threading

# Environment variables whose VALUES must never appear in logs.
SECRET_ENV_NAMES = (
    "IQ_EMAIL", "IQ_PASSWORD", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID",
    "GITHUB_TOKEN", "GDRIVE_WEB_APP_URL", "GDRIVE_UPLOAD_TOKEN",
    "PO_SSID", "PO_UID",
)
_MIN_SECRET_LEN = 4
_PATTERNS = (
    (re.compile(r"bot\d{5,}:[A-Za-z0-9_\-]{20,}"), "bot<REDACTED>"),
    (re.compile(r"(?i)(password|passwd|token|secret|ssid|session|cookie|authorization|api[_-]?key)"
                r"(\"?\s*[:=]\s*\"?)(Bearer\s+)?[^\s\",;&]{4,}"), r"\1\2<REDACTED>"),
    (re.compile(r"(?i)Bearer\s+[A-Za-z0-9_\-\.]{10,}"), "Bearer <REDACTED>"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"), "<REDACTED>"),
)


def redact(text, env=None):
    """Return text with known secret values and secret-looking patterns removed."""
    text = str(text)
    source = os.environ if env is None else env
    for name in SECRET_ENV_NAMES:
        value = source.get(name, "")
        if value and len(value) >= _MIN_SECRET_LEN:
            text = text.replace(value, f"<{name}>")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFormatter(logging.Formatter):
    """Formats the whole record (message and traceback) then redacts it."""

    def format(self, record):
        return redact(super().format(record))


def setup_logging(log_dir=None, level=None):
    """Console plus rotating-file logging, with secrets redacted and crash hooks."""
    level_name = str(level or os.getenv("LOG_LEVEL", "INFO")).upper()
    root = logging.getLogger()
    root.setLevel(getattr(logging, level_name, logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
    formatter = RedactingFormatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)
    directory = log_dir if log_dir is not None else os.getenv("LOG_DIR", "")
    if directory:
        try:
            os.makedirs(directory, exist_ok=True)
            rotating = logging.handlers.RotatingFileHandler(
                os.path.join(directory, "scanner.log"),
                maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
            rotating.setFormatter(formatter)
            root.addHandler(rotating)
        except OSError as exc:
            root.warning("File logging unavailable (%s); console logging only.", exc)
    install_crash_hooks()
    return root


def install_crash_hooks():
    """Make uncaught exceptions (main or worker threads) appear in the log."""
    def _main_hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.critical("UNCAUGHT EXCEPTION — process will exit and be restarted by the supervisor",
                         exc_info=(exc_type, exc, tb))

    def _thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "unknown"
        logging.error("THREAD CRASHED: %s", name,
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _main_hook
    threading.excepthook = _thread_hook


def order_execution_enabled(env=None):
    """DEMO order execution is ON by default; ORDER_EXECUTION=off disables it.

    Fail closed: any other value (for example "live") disables orders. There is
    no setting that enables real-money trading; the scanner also verifies the
    PRACTICE account before every order.
    """
    source = os.environ if env is None else env
    value = str(source.get("ORDER_EXECUTION", "")).strip().lower()
    return value in ("", "demo")


def reconnect_delay(failures, base=30, cap=300):
    """Exponential backoff for broker reconnects: 30, 60, 120, 240, 300, 300 ..."""
    failures = max(0, int(failures))
    return min(cap, base * (2 ** min(failures, 10)))
