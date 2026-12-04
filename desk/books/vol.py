"""Black-Scholes helpers. Pure; no numpy/scipy."""
from __future__ import annotations

import math
from datetime import date, datetime

from desk.books.recorder import settle_time

RISK_FREE = 0.04


def _cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _d1d2(S, K, T, r, sigma):
    sd = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r + sigma * sigma / 2) * T) / sd
    return d1, d1 - sd


def bs_price(right: str, S: float, K: float, T: float, r: float, sigma: float) -> float:
    if T <= 0 or sigma <= 0:
        intrinsic = S - K if right == "C" else K - S
        return max(intrinsic, 0.0)
    d1, d2 = _d1d2(S, K, T, r, sigma)
    if right == "C":
        return S * _cdf(d1) - K * math.exp(-r * T) * _cdf(d2)
    return K * math.exp(-r * T) * _cdf(-d2) - S * _cdf(-d1)


def delta(right: str, S: float, K: float, T: float, r: float, sigma: float) -> float:
    if T <= 0 or sigma <= 0:
        if right == "C":
            return 1.0 if S > K else 0.0
        return -1.0 if S < K else 0.0
    d1, _ = _d1d2(S, K, T, r, sigma)
    return _cdf(d1) if right == "C" else _cdf(d1) - 1.0


def implied_vol(price: float, right: str, S: float, K: float, T: float, r: float) -> float | None:
    lo, hi = 0.01, 5.0
    if T <= 0 or price <= 0:
        return None
    intrinsic = max((S - K) if right == "C" else (K - S), 0.0)
    if price < intrinsic + 0.005:   # a sub-half-cent time value carries no vol information
        return None
    if price < bs_price(right, S, K, T, r, lo) or price > bs_price(right, S, K, T, r, hi):
        return None
    while hi - lo > 1e-4:
        mid = (lo + hi) / 2
        if bs_price(right, S, K, T, r, mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def year_fraction(now: datetime, expiry: date, underlying: str) -> float:
    """Years to settlement; 0.0 means expired (callers must skip), never negative."""
    return max((settle_time(underlying, expiry) - now).total_seconds() / (365 * 86400), 0.0)
