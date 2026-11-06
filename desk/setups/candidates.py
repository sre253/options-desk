"""Candidate enumeration (setup x filter set x grid) and the per-ticker scan."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from itertools import product
from typing import Literal

import pandas as pd

from desk.setups.filters import FILTER_SETS, FILTERS
from desk.setups.registry import SETUPS
from desk.setups.signal import Signal


@dataclass(frozen=True)
class Candidate:
    setup: str
    filters: tuple[str, ...]
    params: tuple[tuple[str, object], ...]
    # option: the setup's own structure; stock: buy shares; call_spread / put_wide: option
    # mirrors of a passing stock setup (see mirror_candidates).
    vehicle: Literal["option", "stock", "call_spread", "put_wide"] = "option"

    @property
    def id(self) -> str:
        blob = json.dumps({"setup": self.setup, "filters": list(self.filters), "vehicle": self.vehicle,
                           "params": sorted([k, v] for k, v in self.params)},
                          sort_keys=True, separators=(",", ":"))
        return hashlib.sha1(blob.encode()).hexdigest()[:10]


STOCK_SETUPS = ("double_bottom", "triple_bottom", "range_floor", "hammer_support",
                "bb_lower", "golden_cross", "breakout_up", "cup_handle")
_CONSTRUCTION = ("buffer_atr", "dte", "candidate_id")


def enumerate_candidates(max_candidates: int = 400) -> list[Candidate]:
    out: list[Candidate] = []
    for name, spec in SETUPS.items():
        keys = sorted(spec.grid)
        for fs in FILTER_SETS:
            for vals in product(*(spec.grid[k] for k in keys)):
                out.append(Candidate(name, tuple(fs), tuple(zip(keys, vals))))
    for name in STOCK_SETUPS:
        grid = {k: v for k, v in SETUPS[name].grid.items() if k not in _CONSTRUCTION}
        keys = sorted(grid)
        for fs in FILTER_SETS:
            for vals in product(*(grid[k] for k in keys)):
                out.append(Candidate(name, tuple(fs), tuple(zip(keys, vals)), "stock"))
    if len(out) > max_candidates:
        raise ValueError(f"{len(out)} candidates exceeds max_candidates={max_candidates}")
    return out


PUT_WIDE_BUFFERS = (1.0, 1.5)  # ATRs below the floor for the short put
NO_FLOOR_SETUPS = {"cup_handle"}  # signals carry no floor, so put_wide could never trade


def mirror_candidates(stock_passers: list[Candidate]) -> list[Candidate]:
    """Option versions of passing stock setups (spec §8.4), same signals and detector params:
    - call_spread: buy a call spread toward the stock trade's target (30 DTE);
    - put_wide: sell a put spread 1.0 or 1.5 ATR below the floor (38 DTE), no 2x money stop.
    Only stock candidates are mirrored; order is deterministic."""
    out: list[Candidate] = []
    for c in stock_passers:
        if c.vehicle != "stock":
            continue
        base = dict(c.params)
        out.append(Candidate(c.setup, c.filters,
                             tuple((base | {"dte": 30, "buffer_atr": 0}).items()), "call_spread"))
        for b in (() if c.setup in NO_FLOOR_SETUPS else PUT_WIDE_BUFFERS):
            out.append(Candidate(c.setup, c.filters,
                                 tuple((base | {"dte": 38, "buffer_atr": b}).items()), "put_wide"))
    return out


def scan(df: pd.DataFrame, ticker: str, candidate: Candidate, start: int = 0) -> list[Signal]:
    """Signals at every bar i >= start where the detector fires and all filters pass.

    `start` only skips bars (used to check a single bar cheaply); detectors read
    bars <= i regardless.
    """
    spec = SETUPS[candidate.setup]
    params = dict(candidate.params)
    out: list[Signal] = []
    for i in range(max(start, 0), len(df)):
        sig = spec.detect(df, i, ticker, params)
        if sig is not None and all(FILTERS[f](df, i, sig.direction) for f in candidate.filters):
            out.append(sig)
    return out
