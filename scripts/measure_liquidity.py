"""Measure option-chain liquidity for the backtest candidate tickers and write the watchlist.

Live and read-only: pulls one option-chain snapshot per ticker (puts and calls,
expiries 24-52 days out) via AlpacaClient.option_chain. Run during market hours so
quotes are live. Not unit-tested; the rules live in desk.backtest.watchlist.liquid.

Usage: python scripts/measure_liquidity.py [--out data/watchlist.json] [--tickers A,B]
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from desk.backtest.watchlist import CANDIDATES, TARGET_DTE, ChainRow, liquid
from desk.broker.alpaca import AlpacaClient
from desk.config import Settings

WINDOW = timedelta(days=14)  # fetch expiries TARGET_DTE +/- 14 days


def chain_rows(client, ticker: str, today: date) -> list[ChainRow] | None:
    lo, hi = today + timedelta(days=TARGET_DTE) - WINDOW, today + timedelta(days=TARGET_DTE) + WINDOW
    rows: list[ChainRow] = []
    for right in ("put", "call"):
        quotes = client.option_chain(ticker, right, lo, hi)
        if quotes is None:
            return None
        rows += [ChainRow(ticker, q.expiry, (q.expiry - today).days, q.bid, q.ask, q.delta,
                          q.open_interest) for q in quotes]
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="data/watchlist.json")
    ap.add_argument("--tickers", help="comma-separated; default: the 30 CANDIDATES")
    args = ap.parse_args(argv)
    tickers = ([t.strip().upper() for t in args.tickers.split(",") if t.strip()]
               if args.tickers else list(CANDIDATES))

    client = AlpacaClient(Settings())
    today = date.today()
    rows: list[ChainRow] = []
    failed = []
    for t in tickers:
        got = chain_rows(client, t, today)
        if got is None:
            print(f"{t}: chain unavailable", file=sys.stderr)
            failed.append(t)
            continue
        print(f"{t}: {len(got)} quotes")
        rows += got
    keep = liquid(rows, out=args.out, tickers=tickers)
    print(f"wrote {args.out}: {len(keep)} in -> {', '.join(keep) or '(none)'}")
    if failed:
        print(f"warning: no chain for {', '.join(failed)} (marked out: no_chain)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
