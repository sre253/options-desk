"""Fetch historical earnings report dates from yfinance into a `symbol,date` CSV.

Network script: not unit-tested. Usage:
    python scripts/fetch_earnings.py --symbols AAPL,MSFT NVDA --out data/earnings.csv

Prints a per-symbol date count, and warns on stderr for a symbol that returned
nothing, or for a stock (not an ETF) with fewer than 4 dates in any full year
since 2024: a gap there silently lets a trade be held through earnings.
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import date
from pathlib import Path

from desk.backtest.calendar import ETFS

SINCE = date(2024, 1, 1)
MIN_PER_YEAR = 4


def coverage_warnings(symbol: str, days: list[date], today: date) -> list[str]:
    if not days:
        return [f"{symbol}: no earnings dates returned"]
    if symbol in ETFS:
        return []
    out = []
    for year in range(SINCE.year, today.year):  # full years only
        n = sum(d.year == year for d in days)
        if n < MIN_PER_YEAR:
            out.append(f"{symbol}: only {n} earnings dates in {year} (expected >= {MIN_PER_YEAR})")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", required=True, help="space- or comma-separated")
    parser.add_argument("--out", required=True, help="output CSV path")
    args = parser.parse_args(argv)

    import yfinance as yf

    symbols = [s.strip().upper() for raw in args.symbols for s in raw.split(",") if s.strip()]
    rows: list[tuple[str, date]] = []
    for symbol in symbols:
        days: list[date] = []
        try:
            df = yf.Ticker(symbol).get_earnings_dates(limit=24)
            if df is not None:
                days = sorted({ts.date() for ts in df.index if ts.date() >= SINCE})
        except Exception as exc:  # network/parse errors: skip this symbol
            print(f"warning: skipping {symbol}: {exc}", file=sys.stderr)
        rows += [(symbol, d) for d in days]
        print(f"{symbol}: {len(days)} dates")
        for w in coverage_warnings(symbol, days, date.today()):
            print(f"WARNING: {w}", file=sys.stderr)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["symbol", "date"])
        for symbol, day in rows:
            writer.writerow([symbol, day.isoformat()])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
