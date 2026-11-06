"""Fill model: real bid/ask when quotes exist, else slippage on the close; stale penalty and fees."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NamedTuple


class Quote(NamedTuple):
    """One leg's end-of-day price. bid/ask are the closing NBBO (None if unknown)."""
    close: float
    bid: float | None = None
    ask: float | None = None

    @property
    def usable(self) -> bool:
        return (self.bid is not None and self.ask is not None
                and self.ask > 0 and 0 <= self.bid <= self.ask)


@dataclass(frozen=True)
class FillModel:
    slip_abs: float = 0.02
    slip_frac: float = 0.05
    stale_penalty: float = 0.05
    fee_per_contract: float = 0.03

    def leg(self, price: float, side: Literal["buy", "sell"], stale: bool = False) -> float:
        """Fill price per share from a close: slippage (and a stale penalty) works against us."""
        adverse = max(self.slip_abs, self.slip_frac * price)
        if stale:
            adverse += self.stale_penalty
        fill = price + adverse if side == "buy" else price - adverse
        return max(0.0, fill)

    def quote_leg(self, quote: Quote, side: Literal["buy", "sell"], stale: bool = False) -> float:
        """Cross the spread: sell at the bid, buy at the ask (stale quotes get the penalty too).
        Falls back to `leg(close)` when the quote is missing or crossed."""
        if not quote.usable:
            return self.leg(quote.close, side, stale)
        adverse = self.stale_penalty if stale else 0.0
        fill = quote.ask + adverse if side == "buy" else quote.bid - adverse
        return max(0.0, fill)

    def fees(self, n_legs: int) -> float:
        return n_legs * self.fee_per_contract
