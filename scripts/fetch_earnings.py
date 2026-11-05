"""Fetch historical earnings report dates from yfinance into a `symbol,date` CSV.

Network script: not unit-tested. Usage:
    python scripts/fetch_earnings.py --symbols AAPL,MSFT NVDA --out data/earnings.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import date
from pathlib import Path

SINCE = date(2024, 1, 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", required=True, help="space- or comma-separated")
    parser.add_argument("--out", required=True, help="output CSV path")
    args = parser.parse_args(argv)

    import yfinance as yf

    symbols = [s.strip().upper() for raw in args.symbols for s in raw.split(",") if s.strip()]
    rows: list[tuple[str, date]] = []
    for symbol in symbols:
        try:
            df = yf.Ticker(symbol).get_earnings_dates(limit=24)
            if df is None:
                continue
            for ts in df.index:
                report_day = ts.date()
                if report_day >= SINCE:
                    rows.append((symbol, report_day))
        except Exception as exc:  # network/parse errors: skip this symbol
            print(f"warning: skipping {symbol}: {exc}", file=sys.stderr)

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
