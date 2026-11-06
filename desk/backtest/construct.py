"""Turn a chart Signal into a defined-risk option position at the chart levels.

Prices come from the entry day's option daily closes run through a FillModel.
Chart levels are adjusted units; they are converted to raw prices on the entry
day before they are compared with listed strikes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from desk.backtest.calendar import to_raw
from desk.backtest.fills import FillModel, Quote
from desk.broker.alpaca import parse_occ
from desk.backtest.limits import NOTIONAL_START, per_trade_limit

EXPIRY_TOLERANCE = timedelta(days=10)
# Alpaca has no option daily bars before early 2024, so a build there can only ever skip.
# Skip up front so de-dup warm-up detections from 2023 spend no API calls.
OPTION_HISTORY_START = date(2024, 1, 1)
MIN_CREDIT = 0.10
EPS = 1e-9


@dataclass(frozen=True)
class LegSpec:
    symbol: str
    side: str  # "buy" | "sell"
    right: str  # "call" | "put"
    strike: float


@dataclass(frozen=True)
class Position:
    ticker: str
    candidate_id: str
    structure: str
    legs: tuple[LegSpec, ...]
    expiry: date
    entry_day: date
    entry_net: float  # per share; credit received or debit paid, after slippage
    width: float
    max_loss: float  # dollars
    max_gain: float  # dollars
    invalid_below_raw: float | None
    invalid_above_raw: float | None
    target_raw: float | None
    entry_fees: float
    qty: int = 1  # contracts per leg; money fields above are per unit
    max_qty: int | None = None  # smallest entry-day leg volume: the liquidity cap on qty


@dataclass(frozen=True)
class Skip:
    reason: str


def _num(row, col) -> float | None:
    if col not in row.index:
        return None
    v = row[col]
    return None if pd.isna(v) else float(v)


class _Prices:
    """Entry-day option prices, fetched in batches and cached for one build. Frames may carry the
    closing bid/ask/sizes (ThetaData); then fills cross the spread and the quoted size counts as
    liquidity. Without them, fills use slippage on the close and liquidity is the day's volume."""

    def __init__(self, history, entry_day: date):
        self._history, self._entry = history, entry_day
        self._day = pd.Timestamp(entry_day)
        self._q: dict[str, Quote | None] = {}
        self._size: dict[str, dict[str, float]] = {}

    def load(self, symbols) -> None:
        todo = [s for s in dict.fromkeys(symbols) if s not in self._q]
        if not todo:
            return
        bars = self._history.option_bars(todo, self._entry, self._entry)
        for sym in todo:
            df = bars.get(sym)
            ok = df is not None and len(df) and self._day in df.index
            if not ok:
                self._q[sym] = None
                continue
            row = df.loc[self._day]
            close, bid, ask = _num(row, "close"), _num(row, "bid"), _num(row, "ask")
            quote = Quote(close if close is not None else ((bid or 0) + (ask or 0)) / 2, bid, ask)
            self._q[sym] = quote if (close is not None or quote.usable) else None
            vol = _num(row, "volume") or 0.0
            self._size[sym] = {"sell": max(vol, _num(row, "bid_size") or 0.0) if quote.usable else vol,
                               "buy": max(vol, _num(row, "ask_size") or 0.0) if quote.usable else vol}

    def get(self, symbol: str) -> float | None:
        self.load([symbol])
        q = self._q[symbol]
        return None if q is None else q.close

    def fill(self, symbol: str, side: str, fills: FillModel) -> float | None:
        self.load([symbol])
        q = self._q[symbol]
        return None if q is None else fills.quote_leg(q, side)

    def liquidity(self, symbol: str, side: str) -> float:
        """Contracts we could have traded on `side`: the day's volume, or the quoted size."""
        self.load([symbol])
        return self._size.get(symbol, {}).get(side, 0.0)


class _Ladder:
    """Listed contracts for one right at one expiry, with entry-day closes."""

    def __init__(self, history, prices: _Prices, ticker: str, expiry: date, right: str):
        self._prices = prices
        self.right = right
        self.by_strike: dict[float, str] = {}
        for c in history.contracts(ticker, expiry, right):
            if _root(c.symbol) != ticker:
                continue  # non-standard (post-split/adjusted) root, e.g. NVDA1, or unparseable
            self.by_strike[round(c.strike, 4)] = c.symbol
        self.strikes = sorted(self.by_strike)

    def load(self, strikes) -> None:
        self._prices.load(self.by_strike[k] for k in strikes)

    def price(self, strike: float) -> float | None:
        return self._prices.get(self.by_strike[strike])

    def fill(self, strike: float, side: str, fills: FillModel) -> float | None:
        return self._prices.fill(self.by_strike[strike], side, fills)

    def leg(self, strike: float, side: str) -> LegSpec:
        return LegSpec(self.by_strike[strike], side, self.right, strike)


def _root(symbol: str) -> str | None:
    try:
        return parse_occ(symbol)[0]
    except ValueError:
        return None


def _is_monthly(d: date) -> bool:
    """Standard monthly expiry: the third Friday (listed many months ahead)."""
    return d.weekday() == 4 and 15 <= d.day <= 21


def _expiry_candidates(history, ticker: str, entry_day: date, dte: int) -> list[date]:
    """Listed expiries within the tolerance of entry + dte: monthlies first, then the rest, each
    by closeness. Short-dated expiries (dailies/weeklies) are listed only weeks ahead, so an
    expiry in the contract list may not have been tradable yet on the entry day."""
    target = entry_day + timedelta(days=int(dte))
    cands = history.expiries(ticker, target - EXPIRY_TOLERANCE, target + EXPIRY_TOLERANCE)
    cands = [e for e in cands if abs(e - target) <= EXPIRY_TOLERANCE]
    return sorted(cands, key=lambda e: (not _is_monthly(e), abs(e - target), e))


def _nearest_expiry(history, ticker: str, entry_day: date, dte: int) -> date | None:
    cands = _expiry_candidates(history, ticker, entry_day, dte)
    return cands[0] if cands else None


MAX_EXPIRY_TRIES = 3


def _credit_net(fills: FillModel, short: tuple[_Ladder, float], long: tuple[_Ladder, float]):
    sp, lp = short[0].fill(short[1], "sell", fills), long[0].fill(long[1], "buy", fills)
    if sp is None or lp is None:
        return None
    return sp - lp


def _short_strike(strikes: list[float], level: float, below: bool) -> float | None:
    if below:
        ok = [k for k in strikes if k <= level + EPS]
        return max(ok) if ok else None
    ok = [k for k in strikes if k >= level - EPS]
    return min(ok) if ok else None


def _wing_strike(ladder: _Ladder, short: float, atr_raw: float) -> float | None:
    """Listed strike on the wing side nearest 1 ATR from the short (ties narrower), >= 1 strike away."""
    puts = ladder.right == "put"
    wing = [k for k in ladder.strikes if (k < short - EPS if puts else k > short + EPS)]
    if not wing:
        return None
    return min(wing, key=lambda k: (abs(abs(short - k) - atr_raw), abs(short - k)))


def _quantity(max_loss: float, cap: float) -> int:
    return int((cap + EPS) // max_loss) if max_loss > 0 else 0


def _credit_reason(width: float, net: float | None) -> str | None:
    if net is None:
        return "no_leg_bar"
    if net >= width:
        return "credit_ge_width"
    if net < MIN_CREDIT:
        return "credit_too_low"
    return None


def _credit_spread(ladder: _Ladder, short: float, atr_raw: float, fills):
    """Vertical off `short` with the long ~1 ATR away. Returns (long, width, net) or a reason."""
    long = _wing_strike(ladder, short, atr_raw)
    if long is None:
        return "no_strike"
    ladder.load([long])
    width = abs(short - long)
    net = _credit_net(fills, (ladder, short), (ladder, long))
    return _credit_reason(width, net) or (long, width, net)


def _build_condor(puts, calls, ps, cs, atr_raw, fills):
    """Each side gets its own ~1 ATR wing. Returns (width, net, put_long, call_long) or a reason."""
    pl, cl = _wing_strike(puts, ps, atr_raw), _wing_strike(calls, cs, atr_raw)
    if pl is None or cl is None:
        return "no_strike"
    puts.load([pl])
    calls.load([cl])
    pn = _credit_net(fills, (puts, ps), (puts, pl))
    cn = _credit_net(fills, (calls, cs), (calls, cl))
    width = max(ps - pl, cl - cs)
    net = None if pn is None or cn is None else pn + cn
    return _credit_reason(width, net) or (width, net, pl, cl)


def _debit_spread(ladder: _Ladder, close: float, target: float | None, fills):
    """Long at/just beyond the close, short at the target level (no shrinking)."""
    calls = ladder.right == "call"
    if target is None:
        return "no_strike"
    longs = [k for k in ladder.strikes if (k >= close - EPS if calls else k <= close + EPS)]
    if not longs:
        return "no_strike"
    long = min(longs) if calls else max(longs)
    short = _short_strike(ladder.strikes, target, below=calls)
    if short is None or not (short > long + EPS if calls else short < long - EPS):
        return "no_strike"
    ladder.load([long, short])
    lp, sp = ladder.fill(long, "buy", fills), ladder.fill(short, "sell", fills)
    if lp is None or sp is None:
        return "no_leg_bar"
    net = lp - sp
    width = abs(short - long)
    if not 0 < net < width:
        return "over_cap"
    return long, short, width, net


def build(signal, entry_day: date, raw_df: pd.DataFrame, history, factor: pd.Series,
          fills: FillModel, params: dict, equity: float = NOTIONAL_START,
          earnings=None) -> Position | Skip:
    if entry_day < OPTION_HISTORY_START:
        return Skip("no_option_history")
    cands = _expiry_candidates(history, signal.ticker, entry_day, params["dte"])
    if not cands:
        return Skip("no_expiry")
    tries = cands[:MAX_EXPIRY_TRIES]
    for i, expiry in enumerate(tries):
        res = _build_at(signal, entry_day, raw_df, history, factor, fills, params, equity,
                        earnings, expiry)
        # no quote on the entry day: that expiry was not tradable yet; try the next one
        if isinstance(res, Skip) and res.reason == "no_leg_bar" and i < len(tries) - 1:
            continue
        return res


def _build_at(signal, entry_day: date, raw_df: pd.DataFrame, history, factor: pd.Series,
              fills: FillModel, params: dict, equity: float, earnings,
              expiry: date) -> Position | Skip:
    ticker = signal.ticker
    cap = per_trade_limit(equity)
    if earnings is not None and earnings.blocks(ticker, entry_day, expiry):
        return Skip("earnings_blackout")

    def raw(level):
        return None if level is None else float(to_raw(level, factor, entry_day))

    try:
        close = float(raw_df.close.loc[pd.Timestamp(entry_day)])
        scale = float(factor.loc[pd.Timestamp(entry_day)])
    except KeyError:
        return Skip("no_strike")
    atr_raw = signal.atr * scale
    buffer = params["buffer_atr"] * atr_raw
    floor, ceiling = raw(signal.floor), raw(signal.ceiling)
    inv_below, inv_above, target = raw(signal.invalid_below), raw(signal.invalid_above), raw(signal.target)

    structure = signal.structure
    prices = _Prices(history, entry_day)
    puts = _Ladder(history, prices, ticker, expiry, "put")
    calls = _Ladder(history, prices, ticker, expiry, "call")

    def finish(legs, net, width, max_loss, max_gain):
        liquidity = min(prices.liquidity(leg.symbol, leg.side) for leg in legs)
        qty = min(_quantity(max_loss, cap), int(liquidity))
        if qty < 1:
            return Skip("over_cap")
        return Position(
            ticker=ticker, candidate_id=params.get("candidate_id", ""), structure=structure,
            legs=tuple(legs), expiry=expiry, entry_day=entry_day, entry_net=net, width=width,
            max_loss=max_loss, max_gain=max_gain, invalid_below_raw=inv_below,
            invalid_above_raw=inv_above, target_raw=target, entry_fees=fills.fees(len(legs)), qty=qty,
            max_qty=int(liquidity))

    if structure in ("put_credit", "call_credit"):
        ladder = puts if structure == "put_credit" else calls
        anchor = floor if structure == "put_credit" else ceiling
        if anchor is None:
            return Skip("no_strike")
        level = anchor - buffer if structure == "put_credit" else anchor + buffer
        short = _short_strike(ladder.strikes, level, below=structure == "put_credit")
        if short is None:
            return Skip("no_strike")
        if ladder.price(short) is None:
            return Skip("no_leg_bar")
        res = _credit_spread(ladder, short, atr_raw, fills)
        if isinstance(res, str):
            return Skip(res)
        long, width, net = res
        return finish([ladder.leg(short, "sell"), ladder.leg(long, "buy")],
                      net, width, (width - net) * 100, net * 100)

    if structure == "iron_condor":
        if floor is None or ceiling is None:
            return Skip("no_strike")
        ps = _short_strike(puts.strikes, floor - buffer, below=True)
        cs = _short_strike(calls.strikes, ceiling + buffer, below=False)
        if ps is None or cs is None:
            return Skip("no_strike")
        prices.load([puts.by_strike[ps], calls.by_strike[cs]])
        if puts.price(ps) is None or calls.price(cs) is None:
            return Skip("no_leg_bar")
        res = _build_condor(puts, calls, ps, cs, atr_raw, fills)
        if isinstance(res, str):
            return Skip(res)
        width, net, pl, cl = res
        legs = [puts.leg(ps, "sell"), puts.leg(pl, "buy"), calls.leg(cs, "sell"), calls.leg(cl, "buy")]
        return finish(legs, net, width, (width - net) * 100, net * 100)

    if structure in ("call_debit", "put_debit"):
        ladder = calls if structure == "call_debit" else puts
        res = _debit_spread(ladder, close, target, fills)
        if isinstance(res, str):
            return Skip(res)
        long, short, width, net = res
        return finish([ladder.leg(long, "buy"), ladder.leg(short, "sell")],
                      net, width, net * 100, (width - net) * 100)

    raise ValueError(f"unknown structure: {structure}")
