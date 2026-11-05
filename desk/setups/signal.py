from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

Direction = Literal["bull", "bear", "neutral"]
Structure = Literal["put_credit", "call_credit", "iron_condor", "call_debit", "put_debit"]


@dataclass(frozen=True)
class Signal:
    ticker: str
    day: date  # the bar whose close confirmed the signal
    setup: str
    direction: Direction
    structure: Structure
    floor: float | None
    ceiling: float | None
    invalid_below: float | None
    invalid_above: float | None
    target: float | None
    atr: float  # atr14 at the signal bar, in the frame's price units
    note: str
