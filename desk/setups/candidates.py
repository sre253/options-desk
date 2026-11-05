"""Candidate enumeration (setup x filter set x grid) and the per-ticker scan."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from itertools import product

import pandas as pd

from desk.setups.filters import FILTER_SETS, FILTERS
from desk.setups.registry import SETUPS
from desk.setups.signal import Signal


@dataclass(frozen=True)
class Candidate:
    setup: str
    filters: tuple[str, ...]
    params: tuple[tuple[str, object], ...]

    @property
    def id(self) -> str:
        blob = json.dumps({"setup": self.setup, "filters": list(self.filters),
                           "params": sorted([k, v] for k, v in self.params)},
                          sort_keys=True, separators=(",", ":"))
        return hashlib.sha1(blob.encode()).hexdigest()[:10]


def enumerate_candidates(max_candidates: int = 400) -> list[Candidate]:
    out: list[Candidate] = []
    for name, spec in SETUPS.items():
        keys = sorted(spec.grid)
        for fs in FILTER_SETS:
            for vals in product(*(spec.grid[k] for k in keys)):
                out.append(Candidate(name, tuple(fs), tuple(zip(keys, vals))))
    if len(out) > max_candidates:
        raise ValueError(f"{len(out)} candidates exceeds max_candidates={max_candidates}")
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
