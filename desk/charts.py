"""Render a Signal as a PNG chart: candles, volume, moving averages and the signal's levels."""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import mplfinance as mpf  # noqa: E402
import pandas as pd  # noqa: E402

from desk.setups.signal import Signal  # noqa: E402

# Values of the horizontal levels drawn by the most recent render(), in draw order.
_last_hlines: list[float] = []


def render(df: pd.DataFrame, signal: Signal, path, lookback: int = 120) -> Path:
    """Write a PNG for `signal` to `path` and return the path.

    `df` is a tz-naive daily OHLCV frame (features() columns optional). Only bars
    up to and including `signal.day` are drawn, the last `lookback` of them.
    """
    global _last_hlines

    bars = df.loc[df.index <= pd.Timestamp(signal.day)].tail(lookback)
    ohlc = bars.rename(columns={
        "open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume",
    })[["Open", "High", "Low", "Close", "Volume"]]

    addplots = []
    for col, color in (("sma50", "orange"), ("sma200", "purple")):
        if col in bars.columns and bars[col].notna().any():
            addplots.append(mpf.make_addplot(bars[col], color=color, width=1.0))

    levels = [
        (signal.floor, "blue", "-"),
        (signal.ceiling, "blue", "-"),
        (signal.invalid_below, "red", "--"),
        (signal.invalid_above, "red", "--"),
        (signal.target, "green", "--"),
    ]
    levels = [(v, c, s) for v, c, s in levels if v is not None]
    hlines = None
    if levels:
        hlines = dict(
            hlines=[v for v, _, _ in levels],
            colors=[c for _, c, _ in levels],
            linestyle=[s for _, _, s in levels],
        )
    _last_hlines = [v for v, _, _ in levels]

    kwargs = {}
    if hlines is not None:
        kwargs["hlines"] = hlines
    if addplots:
        kwargs["addplot"] = addplots
    fig, _ = mpf.plot(
        ohlc,
        type="candle",
        volume=True,
        title=f"{signal.ticker} {signal.setup} {signal.day.isoformat()}",
        returnfig=True,
        **kwargs,
    )
    try:
        fig.text(0.5, 0.92, signal.note, ha="center", va="top", fontsize=9)
        out = Path(path)
        fig.savefig(out, dpi=100)
    finally:
        plt.close(fig)
    return out
