"""Exchange fee rates (dollars per share = rate * p * (1 - p)), as in the TEK engine (tekpro/fees.py).
polymarket_us: maker 0, taker 0.11 | kalshi: maker 0.0175, taker 0.07 (Kalshi rounds each order's total fee up to the cent)."""
RATES = {"polymarket_us": {"maker": 0.0, "taker": 0.11}, "kalshi": {"maker": 0.0175, "taker": 0.07}}


def taker_fee(book, p):
    return RATES[book]["taker"] * p * (1.0 - p) if book in RATES else 0.0
