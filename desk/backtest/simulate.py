"""Walk an opened Position forward day by day and apply the exit rules in priority order.

Exit checks per trading day after entry: expiry, chart invalidation, money stop,
profit target, time exit. Prices come from option daily closes through a FillModel;
the underlying is the raw (unadjusted) close.

The per-share close value is clamped to [0, width]: a defined-risk spread can never
cost more than its width to close, or be worth less than nothing. A leg with no bar
on a day is priced at its last close (stale); on such a day the profit target is not
taken, because a stale wing can fake a profit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from desk.backtest.construct import Position
from desk.backtest.fills import FillModel, Quote

DEFAULT_EXIT_PARAMS = {"tp_frac": 0.5, "stop_mult": 2.0, "debit_stop_frac": 0.5, "time_exit_days": 7}
CREDIT = ("put_credit", "call_credit", "iron_condor")
BEAR_DEBIT = "put_debit"
DIRECTION = {"put_credit": "bull", "call_debit": "bull", "stock_long": "bull",
             "call_credit": "bear", "put_debit": "bear", "iron_condor": "neutral"}


@dataclass(frozen=True)
class TradeResult:
    ticker: str
    candidate_id: str
    structure: str
    entry_day: date
    exit_day: date
    exit_reason: str
    pnl: float  # net dollars after all fees
    max_loss: float  # unit_max_loss * qty
    marks: tuple[tuple[date, float], ...]  # unrealised $ P&L before fees, each day incl. exit day
    exit_stale: bool = False  # a leg had no bar on the exit day (priced at its last close)
    qty: int = 1
    unit_max_loss: float = 0.0  # dollars per unit (contract set or share)
    direction: str = "bull"  # "bull" | "bear" | "neutral"
    unit_cost: float = 0.0  # stock entry price per share; 0 for options
    max_qty: int | None = None  # liquidity cap on units (options); None = uncapped (stocks)


def _day_quotes(df) -> dict:
    """Per-day Quote from an option_bars frame: close plus closing bid/ask when the source has
    them (ThetaData). A day counts if it has a close or a usable two-sided quote."""
    out: dict = {}
    if df is None or not len(df):
        return out
    has_q = "bid" in df.columns and "ask" in df.columns
    for ts, row in df.iterrows():
        close = row.get("close")
        close = None if close is None or pd.isna(close) else float(close)
        bid = ask = None
        if has_q:
            bid = None if pd.isna(row["bid"]) else float(row["bid"])
            ask = None if pd.isna(row["ask"]) else float(row["ask"])
        q = Quote(close if close is not None else ((bid or 0.0) + (ask or 0.0)) / 2, bid, ask)
        if close is not None or q.usable:
            out[ts] = q
    return out


class MissingEntryBar(ValueError):
    """A position leg has no option close on the entry day."""


def _intrinsic(right: str, strike: float, spot: float) -> float:
    return max(0.0, spot - strike) if right == "call" else max(0.0, strike - spot)


def _net_close_cost(pos: Position, price_of) -> float:
    """Per-share cost to close (credit) or sale value (debit) of the whole position.

    price_of(leg, closing_side) -> per-share price paid/received for that leg.
    Credit: sells are bought back, buys are sold. Debit: the reverse sign.
    """
    cost = 0.0
    for leg in pos.legs:
        closing = "buy" if leg.side == "sell" else "sell"
        px = price_of(leg, closing)
        cost += px if leg.side == "sell" else -px
    return cost


def simulate(pos: Position, history, raw_df: pd.DataFrame, fills: FillModel,
             exit_params: dict | None = None) -> TradeResult:
    p = {**DEFAULT_EXIT_PARAMS, **(exit_params or {})}
    is_credit = pos.structure in CREDIT
    symbols = [leg.symbol for leg in pos.legs]
    bars = history.option_bars(symbols, pos.entry_day, pos.expiry)

    quotes: dict[str, dict[pd.Timestamp, Quote]] = {}
    last: dict[str, Quote] = {}
    for sym in symbols:
        quotes[sym] = _day_quotes(bars.get(sym))
        entry_q = quotes[sym].get(pd.Timestamp(pos.entry_day))
        if entry_q is None:
            raise MissingEntryBar(f"{sym} has no price on entry day {pos.entry_day}")
        last[sym] = entry_q

    days = [ts for ts in raw_df.index if pos.entry_day < ts.date()]
    if not days:
        raise ValueError("raw_df has no trading days after entry")
    # Last trading day on or before expiry; unknown if the data ends before expiry has passed.
    on_or_before = [ts for ts in days if ts.date() <= pos.expiry]
    expiry_day = on_or_before[-1] if on_or_before and (
        on_or_before[-1].date() == pos.expiry or days[-1].date() > pos.expiry) else None
    n_legs = len(pos.legs)
    closing_fees = fills.fees(n_legs)
    marks: list[tuple[date, float]] = []

    def unrealised(net_close: float) -> float:
        diff = pos.entry_net - net_close if is_credit else net_close - pos.entry_net
        return diff * 100

    def bounded(net_close: float) -> float:
        return min(max(net_close, 0.0), pos.width)

    def finish(ts, reason, net_close, fees, stale_exit=False):
        mark = unrealised(net_close) * pos.qty
        marks.append((ts.date(), mark))
        return TradeResult(pos.ticker, pos.candidate_id, pos.structure, pos.entry_day, ts.date(),
                           reason, mark - (pos.entry_fees + fees) * pos.qty,
                           pos.max_loss * pos.qty, tuple(marks), stale_exit, pos.qty,
                           pos.max_loss, DIRECTION[pos.structure], max_qty=pos.max_qty)

    for ts in days:
        spot = float(raw_df.close.loc[ts])
        stale: dict[str, bool] = {}
        for sym in symbols:
            q = quotes[sym].get(ts)
            if q is not None:
                last[sym] = q
                stale[sym] = False
            else:
                stale[sym] = True

        def priced(leg, closing):
            return fills.quote_leg(last[leg.symbol], closing, stale[leg.symbol])

        if ts == expiry_day:
            intrinsic = _net_close_cost(pos, lambda leg, _c: _intrinsic(leg.right, leg.strike, spot))
            net = intrinsic if is_credit else -intrinsic
            return finish(ts, "expiry", bounded(net), 0.0)

        cost = _net_close_cost(pos, priced)  # sells bought back minus buys sold
        # credit: cost to close; debit: spread value. Either way within [0, width].
        net_close = bounded(cost if is_credit else -cost)
        any_stale = any(stale.values())
        marks_now = unrealised(net_close)

        reason = None
        if ((pos.invalid_below_raw is not None and spot < pos.invalid_below_raw)
                or (pos.invalid_above_raw is not None and spot > pos.invalid_above_raw)):
            reason = "invalidation"
        elif is_credit and net_close >= p["stop_mult"] * pos.entry_net:
            reason = "stop"
        elif not is_credit and net_close <= p["debit_stop_frac"] * pos.entry_net:
            reason = "stop"
        elif not any_stale and is_credit and net_close <= p["tp_frac"] * pos.entry_net:
            reason = "target"
        elif (not any_stale and not is_credit and pos.target_raw is not None
              and (spot <= pos.target_raw if pos.structure == BEAR_DEBIT else spot >= pos.target_raw)):
            reason = "target"
        elif (pos.expiry - ts.date()).days <= p["time_exit_days"]:
            reason = "time_exit"

        if reason:
            return finish(ts, reason, net_close, closing_fees, any_stale)
        marks.append((ts.date(), marks_now * pos.qty))

    # Data ran out before any exit fired: close at the last day's prices.
    ts = days[-1]
    marks.pop()
    return finish(ts, "data_end", net_close, closing_fees, any_stale)
