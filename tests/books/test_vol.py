from datetime import date, datetime, timezone

from desk.books.vol import bs_price, delta, implied_vol, trading_year_fraction, year_fraction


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


def test_trading_year_fraction_counts_session_minutes():
    from desk.books.sim import ET
    y = 252 * 390
    mon10 = datetime(2026, 12, 7, 10, 0, tzinfo=ET)
    # Mon 10:00 -> Fri XSP (16:15): 360 today + 3 x 390 + 405 on Friday
    assert trading_year_fraction(mon10, date(2026, 12, 11), "XSP") == (360 + 3 * 390 + 405) / y
    # SPY settles at the close: 390 on expiry day
    assert trading_year_fraction(mon10, date(2026, 12, 11), "SPY") == (360 + 3 * 390 + 390) / y
    # the weekend counts nothing: Fri 10:00 -> Mon
    fri = datetime(2026, 12, 4, 10, 0, tzinfo=ET)
    assert trading_year_fraction(fri, date(2026, 12, 7), "SPY") == (360 + 390) / y
    # an early close inside (Dec 24, 210 min) and the Christmas holiday
    wed = datetime(2026, 12, 23, 15, 0, tzinfo=ET)
    assert trading_year_fraction(wed, date(2026, 12, 28), "SPY") == (60 + 210 + 390) / y
    # before the open today counts from the open; expired is 0
    pre = datetime(2026, 12, 7, 8, 0, tzinfo=ET)
    assert trading_year_fraction(pre, date(2026, 12, 8), "SPY") == (390 + 390) / y
    assert trading_year_fraction(mon10, date(2026, 12, 7), "SPY") == 360 / y
    assert trading_year_fraction(datetime(2026, 12, 7, 16, 1, tzinfo=ET), date(2026, 12, 7),
                                 "SPY") == 0.0
    assert trading_year_fraction(mon10, date(2026, 12, 4), "SPY") == 0.0
