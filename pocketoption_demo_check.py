"""Read-only Pocket Option demo connection check.

This module is intentionally separate from scanner.py and never places trades.
It requires a complete Socket.IO auth frame in PO_SSID and rejects real-account
sessions before importing or connecting the unofficial client.
"""
import json
import logging
import os
import re
import sys
import time
from typing import Any, Dict


def parse_demo_auth_frame(raw: str) -> Dict[str, Any]:
    """Parse a Pocket Option Socket.IO auth frame and enforce demo mode."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("PO_SSID is missing.")

    frame = raw.strip()
    # Accept a copied Socket.IO event frame, not a bare session token.
    if frame.startswith("42"):
        frame = frame[2:].strip()

    try:
        message = json.loads(frame)
    except json.JSONDecodeError as exc:
        raise ValueError(
            'PO_SSID must be the complete auth frame, beginning with '
            '42["auth",...]. A session token by itself is not enough.'
        ) from exc

    if not (
        isinstance(message, list)
        and len(message) == 2
        and message[0] == "auth"
        and isinstance(message[1], dict)
    ):
        raise ValueError('PO_SSID must contain the Socket.IO ["auth", {...}] message.')

    payload = message[1]
    if not payload.get("session") or not payload.get("uid"):
        raise ValueError("The auth frame must contain both session and uid.")

    demo_value = payload.get("isDemo")
    if str(demo_value).strip() not in {"1", "true", "True"}:
        raise ValueError(
            "Safety stop: this integration accepts Demo sessions only "
            "(isDemo must be 1). No connection was attempted."
        )

    # Reject alternate auth dialects rather than silently mis-handle them.
    if "sessionToken" in payload and "session" not in payload:
        raise ValueError("Unsupported auth frame format. Capture the session/isDemo auth frame.")

    return payload


def run_check() -> int:
    raw_ssid = os.environ.get("PO_SSID", "")
    try:
        parse_demo_auth_frame(raw_ssid)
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
        print("Pocket Option demo auth frame validated.")
        client = PocketOption(raw_ssid)
        connected, error = client.connect()
        if not connected:
            print(f"CONNECTION FAILED: {error or 'Authentication or WebSocket connection failed.'}")
            return 4

        print("WEBSOCKET CONNECTED: Pocket Option accepted the demo session.")
        # Give the server a moment to send initial account and asset updates.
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
