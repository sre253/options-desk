"""Percentage risk limits (all fractions of current equity) and notional constants."""
from __future__ import annotations

PER_TRADE = 0.05
OPEN_RISK = 0.30
DAILY_LOSS = 0.05
KILL_FRAC = 0.75
PER_TICKER = 0.10
NOTIONAL_START = 25_000.0
OWNER_EQUITY = 2_000.0


def per_trade_limit(equity: float) -> float:
    return PER_TRADE * equity
