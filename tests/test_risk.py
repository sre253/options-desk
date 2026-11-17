from datetime import date

from desk.models import OptionQuote, SpreadIdea
from desk.risk import ROUTINE, check, per_trade_cap


def make_idea(max_loss):
    exp = date(2026, 12, 11)
    s = OptionQuote("S", "SPY", exp, 95, "put", 1.8, 1.84, -0.2, 0.2, 500)
    l = OptionQuote("L", "SPY", exp, 90, "put", 0.9, 0.94, -0.12, 0.2, 500)
    return SpreadIdea("SPY", "credit_spread", "bull", s, l, 0.90, 0.89, 0.85,
                      max_loss, 500 - max_loss, "v0.2")


def kw(**o):
    d = dict(equity=25000.0, peak_equity=25000.0, open_risk=0.0, day_pnl=0.0,
             ticker_positions=0, ticker_risk=0.0, strike_overlap=False,
             kill_switch_reset=False)
    d.update(o)
    return d


def test_per_trade_cap():
    assert per_trade_cap(500) == 75.0
    assert per_trade_cap(25000) == 1250.0


def test_check_collects_all_reasons():
    d = check(make_idea(1300), **kw(open_risk=6500, day_pnl=-1300, peak_equity=34000))
    assert not d.allowed
    assert d.reasons == ["max_loss_over_cap", "open_risk_cap", "daily_loss_limit", "kill_switch"]


def test_check_passes_clean_idea():
    d = check(make_idea(411), **kw())
    assert d.allowed is True and d.reasons == []


def test_kill_switch_reset_allows():
    d = check(make_idea(411), **kw(peak_equity=34000, kill_switch_reset=True))
    assert "kill_switch" not in d.reasons and d.allowed


def test_daily_limit_is_five_percent_of_equity():
    assert "daily_loss_limit" in check(make_idea(411), **kw(day_pnl=-1250.0)).reasons
    assert check(make_idea(411), **kw(day_pnl=-1249.99)).allowed
    assert "daily_loss_limit" in check(make_idea(411), **kw(equity=20000.0, day_pnl=-1000.0)).reasons


def test_second_trade_on_a_ticker_is_allowed_third_is_not():
    assert check(make_idea(411), **kw(ticker_positions=1, ticker_risk=411)).allowed
    d = check(make_idea(411), **kw(ticker_positions=2, ticker_risk=822))
    assert d.reasons == ["ticker_limit"]


def test_second_trade_must_not_share_a_strike():
    d = check(make_idea(411), **kw(ticker_positions=1, ticker_risk=411, strike_overlap=True))
    assert d.reasons == ["strike_overlap"]


def test_ticker_risk_cap_is_ten_percent_of_equity():
    d = check(make_idea(1200), **kw(ticker_positions=1, ticker_risk=1301))
    assert d.reasons == ["ticker_risk_cap"]
    assert check(make_idea(1200), **kw(ticker_positions=1, ticker_risk=1300)).allowed


def test_routine_reasons_are_the_per_ticker_ones():
    assert ROUTINE == {"ticker_limit", "strike_overlap", "broker_unreachable"}
