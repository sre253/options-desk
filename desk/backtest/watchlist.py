"""Watchlist liquidity check: which candidate tickers have tradeable option chains.

Row shape passed to `liquid` (one per listed option quote, built by
`scripts/measure_liquidity.py` from `AlpacaClient.option_chain`):

    ChainRow(ticker, expiry, dte, bid, ask, delta, open_interest)

`dte` is calendar days from the measurement day to `expiry`; `delta` may be None
(such quotes are ignored). A ticker is kept when, over the strikes with
|delta| in [0.15, 0.50] at its expiry nearest 38 DTE, the median (ask - bid) is
<= max(0.05, 0.10 * median mid) and the median open interest is >= 50.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import median

CANDIDATES = ["SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "GLD", "SLV", "TLT",
              "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AMD", "TSLA", "JPM", "BAC",
              "NFLX", "AVGO", "COST", "WMT", "XOM", "UBER", "PLTR", "MU", "DIS", "INTC"]

TARGET_DTE = 38
DELTA_BAND = (0.15, 0.50)
MIN_SPREAD_ABS = 0.05
MAX_SPREAD_FRAC = 0.10
MIN_OI = 50
EPS = 1e-9  # quotes are cents: 0.23 - 0.18 must count as 0.05


@dataclass(frozen=True)
class ChainRow:
    ticker: str
    expiry: date
    dte: int
    bid: float
    ask: float
    delta: float | None
    open_interest: int


def _measure(rows: list[ChainRow]) -> dict:
    if not rows:
        return {"in": False, "reasons": ["no_chain"]}
    expiry, dte = min({(r.expiry, r.dte) for r in rows},
                      key=lambda e: (abs(e[1] - TARGET_DTE), e[1]))
    band = [r for r in rows if r.expiry == expiry and r.delta is not None
            and DELTA_BAND[0] <= abs(r.delta) <= DELTA_BAND[1]]
    info: dict = {"expiry": expiry.isoformat(), "dte": dte, "n_strikes": len(band)}
    if not band:
        return {**info, "in": False, "reasons": ["no_strikes_in_delta_band"]}
    spread = median(r.ask - r.bid for r in band)
    mid = median((r.ask + r.bid) / 2 for r in band)
    limit = max(MIN_SPREAD_ABS, MAX_SPREAD_FRAC * mid)
    oi = median(r.open_interest for r in band)
    reasons = []
    if spread > limit + EPS:
        reasons.append("wide_spread")
    if oi < MIN_OI:
        reasons.append("low_oi")
    return {**info, "median_spread": round(spread, 4), "median_mid": round(mid, 4),
            "spread_limit": round(limit, 4), "median_oi": oi,
            "in": not reasons, "reasons": reasons or ["ok"]}


def liquid(rows: list[ChainRow], out=None, tickers: list[str] | None = None) -> list[str]:
    """Tickers passing the liquidity rules, in `tickers` order (default: order seen in rows).

    If `out` is given, writes the per-ticker numbers and in/out reasons there as JSON:
    {"in": [...], "out": [...], "tickers": {T: {...}}}.
    """
    by_ticker: dict[str, list[ChainRow]] = {}
    for r in rows:
        by_ticker.setdefault(r.ticker, []).append(r)
    order = list(tickers) if tickers is not None else list(by_ticker)
    detail = {t: _measure(by_ticker.get(t, [])) for t in order}
    keep = [t for t in order if detail[t]["in"]]
    if out is not None:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"in": keep, "out": [t for t in order if t not in keep],
                                    "tickers": detail}, indent=2) + "\n")
    return keep
