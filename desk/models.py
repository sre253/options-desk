"""Domain models: frozen dataclasses, no I/O."""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from desk.rules import STOP_MULTIPLE, TAKE_PROFIT_FRAC, TIME_EXIT_DTE


@dataclass(frozen=True)
class OptionQuote:
    symbol: str
    underlying: str
    expiry: date
    strike: float
    right: Literal["call", "put"]
    bid: float
    ask: float
    delta: float | None
    iv: float | None
    open_interest: int

    @property
    def mid(self) -> float:
        return round((self.bid + self.ask) / 2, 2)


@dataclass(frozen=True)
class Leg:
    symbol: str
    side: Literal["buy", "sell"]
    strike: float
    right: str
    expiry: date


@dataclass(frozen=True)
class SpreadIdea:
    underlying: str
    strategy: str
    direction: Literal["bull", "bear"]
    short: OptionQuote
    long: OptionQuote
    credit_mid: float
    limit_price: float
    dont_chase_price: float
    max_loss: float
    max_gain: float
    rules_version: str

    @property
    def width(self) -> float:
        return abs(self.short.strike - self.long.strike)

    @property
    def take_profit_debit(self) -> float:
        return round(self.credit_mid * TAKE_PROFIT_FRAC, 2)

    @property
    def stop_debit(self) -> float:
        return round(self.credit_mid * STOP_MULTIPLE, 2)

    @property
    def time_exit_date(self) -> date:
        return self.short.expiry - timedelta(days=TIME_EXIT_DTE)


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reasons: list[str]
