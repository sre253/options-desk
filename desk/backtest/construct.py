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
from desk.backtest.fills import FillModel
from desk.broker.alpaca import parse_occ
from desk.risk import per_trade_cap

EXPIRY_TOLERANCE = timedelta(days=10)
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


@dataclass(frozen=True)
class Skip:
    reason: str


class _Prices:
    """Entry-day option closes, fetched in batches and cached for one build."""

    def __init__(self, history, entry_day: date):
        self._history, self._entry = history, entry_day
        self._day = pd.Timestamp(entry_day)
        self._px: dict[str, float | None] = {}

    def load(self, symbols) -> None:
        todo = [s for s in dict.fromkeys(symbols) if s not in self._px]
        if not todo:
            return
        bars = self._history.option_bars(todo, self._entry, self._entry)
        for sym in todo:
            df = bars.get(sym)
            ok = df is not None and len(df) and self._day in df.index
            self._px[sym] = float(df.loc[self._day, "close"]) if ok else None

    def get(self, symbol: str) -> float | None:
        self.load([symbol])
        return self._px[symbol]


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

    def leg(self, strike: float, side: str) -> LegSpec:
        return LegSpec(self.by_strike[strike], side, self.right, strike)


def _root(symbol: str) -> str | None:
    try:
        return parse_occ(symbol)[0]
    except ValueError:
        return None


def _nearest_expiry(history, ticker: str, entry_day: date, dte: int) -> date | None:
    target = entry_day + timedelta(days=int(dte))
    cands = history.expiries(ticker, target - EXPIRY_TOLERANCE, target + EXPIRY_TOLERANCE)
    cands = [e for e in cands if abs(e - target) <= EXPIRY_TOLERANCE]
    return min(cands, key=lambda e: (abs(e - target), e)) if cands else None


def _credit_net(fills: FillModel, short: tuple[_Ladder, float], long: tuple[_Ladder, float]):
    sp, lp = short[0].price(short[1]), long[0].price(long[1])
    if sp is None or lp is None:
        return None
    return fills.leg(sp, "sell") - fills.leg(lp, "buy")


def _credit_reason(options: list[tuple[float, float | None]]) -> str:
    """Skip reason when no (width, net) candidate is acceptable; judged on the narrowest priced one."""
    priced = [(w, n) for w, n in options if n is not None]
    if not priced:
        return "no_leg_bar"
    w, n = priced[0]
    if n >= w:
        return "credit_ge_width"
    if n < MIN_CREDIT:
        return "credit_too_low"
    return "over_cap"


def _acceptable(width: float, net: float | None, cap: float) -> bool:
    return net is not None and MIN_CREDIT <= net < width and (width - net) * 100 <= cap + EPS


def _short_strike(strikes: list[float], level: float, below: bool) -> float | None:
    if below:
        ok = [k for k in strikes if k <= level + EPS]
        return max(ok) if ok else None
    ok = [k for k in strikes if k >= level - EPS]
    return min(ok) if ok else None


def _credit_spread(ladder: _Ladder, short: float, fills, cap):
    """Widest acceptable vertical off `short`. Returns (long_strike, width, net) or a reason."""
    puts = ladder.right == "put"
    wing = [k for k in ladder.strikes if (k < short - EPS if puts else k > short + EPS)]
    wing.sort(reverse=puts)  # nearest to the short first = ascending width
    if not wing:
        return "no_strike"
    # The long fill is >= 0, so max_loss >= (width - short sell fill) * 100.
    max_w = fills.leg(ladder.price(short), "sell") + cap / 100 + EPS
    wing = [k for k in wing if abs(short - k) <= max_w] or wing[:1]
    ladder.load(wing)
    options = [(abs(short - k), _credit_net(fills, (ladder, short), (ladder, k))) for k in wing]
    best = None
    for k, (w, n) in zip(wing, options):
        if _acceptable(w, n, cap):
            best = (k, w, n)
    return best if best else _credit_reason(options)


def _build_condor(puts, calls, ps, cs, fills, cap):
    pw = {round(ps - k, 4): k for k in puts.strikes if k < ps - EPS}
    cw = {round(k - cs, 4): k for k in calls.strikes if k > cs + EPS}
    widths = sorted(set(pw) & set(cw))
    if not widths:
        return "no_strike"
    max_w = (fills.leg(puts.price(ps), "sell") + fills.leg(calls.price(cs), "sell")
             + cap / 100 + EPS)
    widths = [w for w in widths if w <= max_w] or widths[:1]
    puts.load(pw[w] for w in widths)
    calls.load(cw[w] for w in widths)
    options, best = [], None
    for w in widths:
        pn = _credit_net(fills, (puts, ps), (puts, pw[w]))
        cn = _credit_net(fills, (calls, cs), (calls, cw[w]))
        net = None if pn is None or cn is None else pn + cn
        options.append((w, net))
        if _acceptable(w, net, cap):
            best = (w, net, pw[w], cw[w])
    return best if best else _credit_reason(options)


def _debit_spread(ladder: _Ladder, close: float, target: float | None, fills, cap):
    """Long at/just beyond the close, short at the target level, pulled toward the long until it fits."""
    calls = ladder.right == "call"
    if target is None:
        return "no_strike"
    longs = [k for k in ladder.strikes if (k >= close - EPS if calls else k <= close + EPS)]
    if not longs:
        return "no_strike"
    long = min(longs) if calls else max(longs)
    shorts = [k for k in ladder.strikes
              if (long + EPS < k <= target + EPS if calls else target - EPS <= k < long - EPS)]
    if not shorts:
        return "no_strike"
    shorts.sort(reverse=calls)  # furthest from the long first, then toward it
    ladder.load([long, *shorts])
    lp = ladder.price(long)
    if lp is None:
        return "no_leg_bar"
    saw_bar = False
    for short in shorts:
        sp = ladder.price(short)
        if sp is None:
            continue
        saw_bar = True
        net = fills.leg(lp, "buy") - fills.leg(sp, "sell")
        width = abs(short - long)
        if 0 < net < width and net * 100 <= cap + EPS:
            return long, short, width, net
    return "over_cap" if saw_bar else "no_leg_bar"


def build(signal, entry_day: date, raw_df: pd.DataFrame, history, factor: pd.Series,
          fills: FillModel, params: dict, equity: float = 500.0,
          earnings=None) -> Position | Skip:
    ticker = signal.ticker
    cap = per_trade_cap(equity)

    expiry = _nearest_expiry(history, ticker, entry_day, params["dte"])
    if expiry is None:
        return Skip("no_expiry")
    if earnings is not None and earnings.blocks(ticker, entry_day, expiry):
        return Skip("earnings_blackout")

    def raw(level):
        return None if level is None else float(to_raw(level, factor, entry_day))

    try:
        close = float(raw_df.close.loc[pd.Timestamp(entry_day)])
        scale = float(factor.loc[pd.Timestamp(entry_day)])
    except KeyError:
        return Skip("no_strike")
    buffer = params["buffer_atr"] * signal.atr * scale
    floor, ceiling = raw(signal.floor), raw(signal.ceiling)
    inv_below, inv_above, target = raw(signal.invalid_below), raw(signal.invalid_above), raw(signal.target)

    structure = signal.structure
    prices = _Prices(history, entry_day)
    puts = _Ladder(history, prices, ticker, expiry, "put")
    calls = _Ladder(history, prices, ticker, expiry, "call")

    def finish(legs, net, width, max_loss, max_gain):
        return Position(
            ticker=ticker, candidate_id=params.get("candidate_id", ""), structure=structure,
            legs=tuple(legs), expiry=expiry, entry_day=entry_day, entry_net=net, width=width,
            max_loss=max_loss, max_gain=max_gain, invalid_below_raw=inv_below,
            invalid_above_raw=inv_above, target_raw=target, entry_fees=fills.fees(len(legs)))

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
        res = _credit_spread(ladder, short, fills, cap)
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
        res = _build_condor(puts, calls, ps, cs, fills, cap)
        if isinstance(res, str):
            return Skip(res)
        width, net, pl, cl = res
        legs = [puts.leg(ps, "sell"), puts.leg(pl, "buy"), calls.leg(cs, "sell"), calls.leg(cl, "buy")]
        return finish(legs, net, width, (width - net) * 100, net * 100)

    if structure in ("call_debit", "put_debit"):
        ladder = calls if structure == "call_debit" else puts
        res = _debit_spread(ladder, close, target, fills, cap)
        if isinstance(res, str):
            return Skip(res)
        long, short, width, net = res
        return finish([ladder.leg(long, "buy"), ladder.leg(short, "sell")],
                      net, width, net * 100, (width - net) * 100)

    raise ValueError(f"unknown structure: {structure}")
