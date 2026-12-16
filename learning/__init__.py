"""Self-improving research loop for the IQ Option scanner.

Pure analysis and simulation: nothing in this package imports the broker client, places an order,
or can change the stake, the daily loss limit, the profit stop, the trade cap, or the account mode.
See learning/README.md for the architecture and the safety model.
"""
