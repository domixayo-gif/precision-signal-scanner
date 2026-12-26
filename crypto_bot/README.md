# Crypto paper bot (separate from the IQ Option scanner)

Simulated spot trading of BTC and ETH on public prices. **There is no real-money code in this package**: no API keys, no order endpoints.
It cannot touch the IQ Option scanner; it lives in its own folder and its own workflow.

- Strategy: 4h EMA 50/200 trend following, long-only (see `research/crypto_spot/RESULTS.md`). Unproven.
- Costs simulated: 0.1% fee + 0.02% slippage per side.
- Limits: $100 fixed size per trade (no martingale), $1,000 paper start, $50 daily loss stop, $100 daily profit stop, 10 trades/day.
- State and a readable `STATUS.md` are committed by the workflow to the `crypto-bot-state` branch.

Run locally: `python -m crypto_bot.run --state state/paper.json`. Tests: `python -m unittest test_crypto_bot`.
Real money, deposits or an exchange key are only for Dominion to enable, as a separate decision after months of paper results.
