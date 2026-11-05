from datetime import date

from desk import charts
from desk.charts import render
from desk.setups.signal import Signal


def _signal(df, **overrides):
    fields = dict(
        ticker="SPY",
        day=df.index[-1].date(),
        setup="range_fade",
        direction="neutral",
        structure="iron_condor",
        floor=95.0,
        ceiling=105.0,
        invalid_below=93.0,
        invalid_above=107.0,
        target=None,
        atr=1.0,
        note="test note",
    )
    fields.update(overrides)
    return Signal(**fields)


def test_render_writes_png(make_df, tmp_path):
    df = make_df([100.0 + i * 0.1 for i in range(150)])
    out = render(df, _signal(df), tmp_path / "chart.png")
    assert out.exists()
    assert out.read_bytes().startswith(b"\x89PNG")


def test_render_short_history_ok(make_df, tmp_path):
    df = make_df([100.0 + i * 0.1 for i in range(30)])
    out = render(df, _signal(df), tmp_path / "short.png", lookback=120)
    assert out.exists()


def test_render_neutral_draws_both_levels(make_df, tmp_path):
    df = make_df([100.0 + i * 0.1 for i in range(150)])
    out = render(df, _signal(df), tmp_path / "neutral.png")
    assert out.exists()
    assert len(charts._last_hlines) == 4
    assert charts._last_hlines == [95.0, 105.0, 93.0, 107.0]


def test_render_skips_none_levels(make_df, tmp_path):
    df = make_df([100.0 + i * 0.1 for i in range(150)])
    sig = _signal(df, structure="call_debit", direction="bull", floor=None,
                  ceiling=None, invalid_above=None, invalid_below=99.0, target=110.0)
    render(df, sig, tmp_path / "debit.png")
    assert charts._last_hlines == [99.0, 110.0]
