"""Fill model: slippage, stale-quote penalty and per-leg fees."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FillModel:
    slip_abs: float = 0.02
    slip_frac: float = 0.05
    stale_penalty: float = 0.05
    fee_per_contract: float = 0.03

    def leg(self, price: float, side: Literal["buy", "sell"], stale: bool = False) -> float:
        """Fill price per share: slippage (and a stale penalty) always works against us."""
        adverse = max(self.slip_abs, self.slip_frac * price)
        if stale:
            adverse += self.stale_penalty
        fill = price + adverse if side == "buy" else price - adverse
        return max(0.0, fill)

    def fees(self, n_legs: int) -> float:
        return n_legs * self.fee_per_contract
