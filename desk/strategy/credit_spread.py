"""Credit-spread strategy v0: pure functions, no I/O."""
from datetime import date
from typing import Literal

from desk.models import OptionQuote, SpreadIdea


def trend(closes: list[float], rules: dict) -> Literal["bull", "bear"] | None:
    fast, slow = rules["sma_fast"], rules["sma_slow"]
    if len(closes) < slow:
        return None
    sma_fast = sum(closes[-fast:]) / fast
    sma_slow = sum(closes[-slow:]) / slow
    last = closes[-1]
    if last > sma_fast > sma_slow:
        return "bull"
    if last < sma_fast < sma_slow:
        return "bear"
    return None


def _liquid(c: OptionQuote, rules: dict) -> bool:
    if c.bid <= 0 or c.open_interest < rules["min_open_interest"]:
        return False
    max_spread = max(rules["max_spread_abs"], rules["max_spread_frac"] * c.mid)
    return round(c.ask - c.bid, 4) <= round(max_spread, 4)


def _try_short(short: OptionQuote, by_strike: dict, direction: str, rules: dict,
               rules_version: str) -> tuple[SpreadIdea | None, str]:
    if not _liquid(short, rules):
        return None, "short_leg_illiquid"
    width = rules["width"]
    long_strike = round(short.strike - width if direction == "bull" else short.strike + width, 4)
    long = by_strike.get(long_strike)
    if long is None:
        return None, "no_long_leg"
    if not _liquid(long, rules):
        return None, "long_leg_illiquid"
    credit = round(short.mid - long.mid, 2)
    if credit < rules["min_credit"]:
        return None, f"credit_too_low_{credit:.2f}"
    limit = round(credit - rules["entry_concession"], 2)
    if credit >= width or round((width - limit) * 100, 2) <= 0:
        return None, "credit_ge_width"  # bad quotes: a real spread can't pay its width
    return SpreadIdea(
        underlying=short.underlying,
        strategy="bull_put_spread" if direction == "bull" else "bear_call_spread",
        direction=direction,
        short=short,
        long=long,
        credit_mid=credit,
        limit_price=limit,
        dont_chase_price=round(credit - rules["dont_chase"], 2),
        max_loss=round((width - limit) * 100, 2),
        max_gain=round(limit * 100, 2),
        rules_version=rules_version,
    ), ""


def select_spread(chain: list[OptionQuote], direction: str, today: date, rules: dict,
                  rules_version: str) -> tuple[SpreadIdea | None, str]:
    right = "put" if direction == "bull" else "call"
    in_window = [
        c for c in chain
        if c.right == right and rules["dte_min"] <= (c.expiry - today).days <= rules["dte_max"]
    ]
    if not in_window:
        return None, "no_expiry_in_window"
    mid_dte = round((rules["dte_min"] + rules["dte_max"]) / 2)
    expiry = min({c.expiry for c in in_window},
                 key=lambda e: (abs((e - today).days - mid_dte), e))
    contracts = [c for c in in_window if c.expiry == expiry]
    by_strike = {round(c.strike, 4): c for c in contracts}

    lo, hi, target = (rules["short_delta_min"], rules["short_delta_max"],
                      rules["short_delta_target"])
    candidates = [c for c in contracts
                  if c.delta is not None and lo <= abs(c.delta) <= hi]
    if not candidates:
        return None, "no_short_in_delta_band"
    candidates.sort(key=lambda c: (abs(abs(c.delta) - target), c.strike))

    # Report the reason from the candidate that got furthest through the checks, so the log says
    # what actually stopped the trade (ties keep the best-delta candidate's reason).
    best_reason, best_stage = "", -1
    for short in candidates:
        idea, reason = _try_short(short, by_strike, direction, rules, rules_version)
        if idea is not None:
            return idea, ""
        stage = _stage(reason)
        if stage > best_stage:
            best_reason, best_stage = reason, stage
    return None, best_reason


_STAGES = ("short_leg_illiquid", "no_long_leg", "long_leg_illiquid", "credit_too_low",
           "credit_ge_width")


def _stage(reason: str) -> int:
    for i, prefix in enumerate(_STAGES):
        if reason.startswith(prefix):
            return i
    return -1


def exit_reason(credit_mid_entry: float, close_debit_mid: float, short_expiry: date,
                today: date, rules: dict) -> Literal["take_profit", "stop", "time_exit"] | None:
    if close_debit_mid >= rules["stop_multiple"] * credit_mid_entry:
        return "stop"
    if close_debit_mid <= rules["take_profit_frac"] * credit_mid_entry:
        return "take_profit"
    if (short_expiry - today).days <= rules["time_exit_dte"]:
        return "time_exit"
    return None
