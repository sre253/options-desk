from datetime import date, datetime, timezone

from desk.books.vol import bs_price, delta, implied_vol, year_fraction


def test_bs_call():
    assert abs(bs_price("C", 100, 100, 1, 0, 0.2) - 7.9656) < 1e-3


def test_put_call_parity():
    c = bs_price("C", 100, 105, 0.5, 0.04, 0.3)
    p = bs_price("P", 100, 105, 0.5, 0.04, 0.3)
    assert abs(c - p - (100 - 105 * 2.718281828459045 ** -0.02)) < 1e-6


def test_iv_roundtrip():
    px = bs_price("P", 100, 95, 0.25, 0.04, 0.25)
    assert abs(implied_vol(px, "P", 100, 95, 0.25, 0.04) - 0.25) < 1e-3


def test_iv_out_of_bounds():
    assert implied_vol(0.0001, "C", 100, 100, 1, 0.04) is None
    assert implied_vol(200, "C", 100, 100, 1, 0.04) is None


def test_delta():
    assert abs(delta("C", 100, 100, 1, 0, 0.2) - 0.5398) < 1e-3
    assert abs(delta("P", 100, 100, 1, 0, 0.2) - (0.5398 - 1)) < 1e-3


def test_year_fraction():
    now = datetime(2026, 12, 3, 21, 0, tzinfo=timezone.utc)  # 16:00 ET
    assert abs(year_fraction(now, date(2026, 12, 4), "SPY") - 1 / 365) < 1e-9


def test_iv_none_for_tiny_or_nonpositive_price():
    assert implied_vol(0.0, "C", 100, 100, 1, 0.04) is None
    assert implied_vol(0.001, "C", 150, 100, 1e-5, 0.04) is None
    assert implied_vol(0.001, "P", 100, 50, 0.5, 0.04) is None


def test_year_fraction_clamped():
    late = datetime(2026, 12, 5, 21, 0, tzinfo=timezone.utc)
    assert year_fraction(late, date(2026, 12, 4), "SPY") == 0.0
