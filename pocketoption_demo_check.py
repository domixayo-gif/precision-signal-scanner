"""Read-only Pocket Option demo connection check.

This module is intentionally separate from scanner.py and never places trades.
PO_SSID may be either a full Socket.IO auth frame or a raw SSID cookie token.
If it is a raw token, PO_UID must also be supplied as a GitHub Actions secret.
"""
import json
import logging
import os
import sys
import time
from typing import Any, Dict, Tuple


def parse_demo_auth_frame(raw: str, uid: str = "") -> Tuple[Dict[str, Any], str]:
    """Return a validated demo auth payload and complete Socket.IO frame."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("PO_SSID is missing.")

    supplied = raw.strip()
    if supplied.startswith("SSID="):
        supplied = supplied.split("=", 1)[1].strip().strip('"').strip("'")

    if supplied.startswith("42"):
        try:
            message = json.loads(supplied[2:].strip())
        except json.JSONDecodeError as exc:
            raise ValueError("PO_SSID contains an invalid Socket.IO auth frame.") from exc
        if not (
            isinstance(message, list)
            and len(message) == 2
            and message[0] == "auth"
            and isinstance(message[1], dict)
        ):
            raise ValueError('PO_SSID must contain the Socket.IO ["auth", {...}] message.')
        payload = message[1]
        if str(payload.get("isDemo", "")).strip() not in {"1", "true", "True"}:
            raise ValueError(
                "Safety stop: this integration accepts Demo sessions only "
                "(isDemo must be 1). No connection was attempted."
            )
        if not payload.get("session") or not payload.get("uid"):
            raise ValueError("The auth frame must contain both session and uid.")
        return payload, supplied

    # A cookie copied from browser storage is often just the session token.
    # It has no account UID or account-mode metadata, so require UID separately
    # and explicitly construct a demo-only auth payload.
    if any(ch.isspace() for ch in supplied) or ";" in supplied:
        raise ValueError("PO_SSID must be a raw SSID cookie value or a full 42[\"auth\", ...] frame.")
    if not uid.strip():
        raise ValueError(
            "PO_SSID is a raw session token. Add your numeric Pocket Option account UID "
            "as a separate GitHub Repository secret named PO_UID."
        )
    try:
        numeric_uid = int(uid.strip())
    except ValueError as exc:
        raise ValueError("PO_UID must contain the numeric account UID, not your email or password.") from exc
    if numeric_uid <= 0:
        raise ValueError("PO_UID must be a positive numeric account UID.")

    payload = {
        "session": supplied,
        "isDemo": 1,
        "uid": numeric_uid,
        "platform": 1,
    }
    frame = "42" + json.dumps(["auth", payload], separators=(",", ":"))
    return payload, frame


def run_check() -> int:
    raw_ssid = os.environ.get("PO_SSID", "")
    uid = os.environ.get("PO_UID", "")
    try:
        _, auth_frame = parse_demo_auth_frame(raw_ssid, uid)
    except ValueError as exc:
        print(f"CONFIGURATION ERROR: {exc}")
        return 2

    # Do not print, log, or otherwise expose the credential.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    try:
        from pocketoptionapi.stable_api import PocketOption
    except Exception as exc:
        print(f"DEPENDENCY ERROR: Could not import the Pocket Option client ({type(exc).__name__}).")
        return 3

    client = None
    try:
        print("Pocket Option demo authentication configuration validated.")
        client = PocketOption(auth_frame)
        connected, error = client.connect()
        if not connected:
            print(f"CONNECTION FAILED: {error or 'Authentication or WebSocket connection failed.'}")
            return 4

        print("WEBSOCKET CONNECTED: Pocket Option accepted the demo session.")
        deadline = time.time() + 12
        balance = None
        assets = {}
        while time.time() < deadline:
            try:
                balance = client.get_balance()
                assets = client.get_assets() or {}
            except Exception:
                pass
            if balance is not None or assets:
                break
            time.sleep(1)

        if balance is not None:
            print(f"DEMO BALANCE RECEIVED: {balance}")
        else:
            print("DEMO BALANCE: not received yet (session is connected).")

        if assets:
            print(f"ASSET CATALOG RECEIVED: {len(assets)} instruments.")
            preferred = next(
                (name for name in assets if str(name).upper().startswith("EURUSD")),
                None,
            )
            if preferred:
                print(f"MARKET DATA CHECK: requesting a small read-only candle sample for {preferred}.")
                candles = client.get_historical_candles(preferred, 60, offset=20)
                if candles:
                    print(f"CANDLE DATA RECEIVED: {len(candles)} candles.")
                else:
                    print("CANDLE DATA: not available yet; connection and auth still succeeded.")
            else:
                print("MARKET DATA: no EURUSD instrument in the current catalog; no trade was placed.")
        else:
            print("ASSET CATALOG: not received during the check.")

        print("READ-ONLY CHECK COMPLETE. No orders were submitted.")
        return 0
    except Exception as exc:
        print(f"CONNECTION ERROR: {type(exc).__name__}: {exc}")
        return 5
    finally:
        if client is not None:
            try:
                client.disconnect_websocket()
            except Exception:
                try:
                    client.api.websocket.close()
                except Exception:
                    pass


if __name__ == "__main__":
    sys.exit(run_check())
