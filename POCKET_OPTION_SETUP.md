# Pocket Option Demo Connector

This is an isolated, **read-only** Pocket Option connection check. It does not
modify or import the IQ Option scanner, and it does not place trades.

## Important limitations

- Pocket Option does not publish a supported public developer API. This
  connector uses an unofficial, reverse-engineered third-party Python client.
  The protocol can change, sessions can expire, and the connection can stop
  working without notice.
- Use this only with a Demo session. A full auth frame is checked for
  `isDemo: 1`; a raw SSID cookie is converted into an auth frame that explicitly
  sets `isDemo: 1`.
- Never add an SSID to source code, logs, repository variables, or chat. Keep
  it in GitHub Actions **Repository secrets** under the exact name `PO_SSID`.
- A browser session may expire. If authentication fails, refresh the demo
  session in the browser and update the secret. Do not share the token.

## Required GitHub secrets

- `PO_SSID`: either the full Socket.IO auth frame or the raw SSID cookie value.
- `PO_UID`: required only when `PO_SSID` is a raw cookie/session token. This
  must be your numeric Pocket Option account UID, not your email or password.
  If `PO_SSID` is already a complete auth frame containing `uid`, this
  additional secret is not needed.

For a complete frame, the format is similar to:

```text
42["auth",{"session":"...","isDemo":1,"uid":12345678,"platform":1}]
```

The values above are examples only. Never paste a real frame into this file.

## Run the check

1. Open the repository's **Actions** tab.
2. Select **Pocket Option Demo Connection Check**.
3. Choose **Run workflow** on the `main` branch after merging this PR.
4. Open the run and inspect the log.

A successful check should report that the WebSocket connected and, if the
server sends the initial data, that a demo balance and asset catalogue arrived.
A small EURUSD candle-history request is read-only. The script never calls
buy/sell/order methods.

## Troubleshooting

- **PO_SSID is missing**: confirm the repository secret is named exactly
  `PO_SSID`.
- **PO_UID required**: your stored `PO_SSID` is a raw cookie token. Add the
  numeric account UID as a repository secret named `PO_UID`.
- **Demo sessions only**: a full auth frame has `isDemo: 0`; switch the browser
  to Demo and capture a new frame.
- **Authentication timeout / connection failed**: the session may be expired,
  the unofficial client may be incompatible with the current platform
  protocol, or the connection may be blocked by network policy.
- **Dependency error**: the third-party package or one of its dependencies
  may have changed. Review the upstream package before updating it.

## Isolation guarantee

The Pocket Option workflow uses its own dependency file. The existing
`scanner.py`, `requirements.txt`, IQ Option workflows, and IQ Option strategy
modules are not changed by this integration.
