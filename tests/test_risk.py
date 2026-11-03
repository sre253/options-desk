from datetime import date, timedelta

from desk.models import OptionQuote, SpreadIdea
from desk.risk import check, per_trade_cap


def make_idea(max_loss):
    exp = date(2026, 12, 11)
    s = OptionQuote("S", "SPY", exp, 95, "put", 0.8, 0.84, -0.2, 0.2, 500)
    l = OptionQuote("L", "SPY", exp, 94, "put", 0.5, 0.54, -0.15, 0.2, 500)
    return SpreadIdea("SPY", "credit_spread", "bull", s, l, 0.30, 0.29, 0.26,
                      max_loss, 100 - max_loss, "v0")


def kw(**o):
    d = dict(equity=500.0, peak_equity=500.0, open_risk=0.0, day_pnl=0.0,
             has_position_on_underlying=False, kill_switch_reset=False)
    d.update(o)
    return d


def test_per_trade_cap():
    assert per_trade_cap(500) == 75.0
    assert per_trade_cap(1000) == 75.0
    assert per_trade_cap(2000) == 100.0
    assert per_trade_cap(300) == 45.0


def test_check_collects_all_reasons():
    d = check(make_idea(80), **kw(open_risk=120, day_pnl=-80, peak_equity=700))
    assert not d.allowed
    assert d.reasons == ["max_loss_over_cap", "open_risk_cap", "daily_loss_limit", "kill_switch"]


def test_check_passes_clean_idea():
    d = check(make_idea(70), **kw())
    assert d.allowed is True and d.reasons == []


def test_kill_switch_reset_allows():
    d = check(make_idea(70), **kw(peak_equity=700, kill_switch_reset=True))
    assert "kill_switch" not in d.reasons and d.allowed


def test_duplicate_underlying():
    d = check(make_idea(70), **kw(has_position_on_underlying=True))
    assert d.reasons == ["duplicate_underlying"]


def test_daily_limit_boundary():
    assert "daily_loss_limit" in check(make_idea(70), **kw(day_pnl=-75.0)).reasons
    assert check(make_idea(70), **kw(day_pnl=-74.99)).allowed
