from datetime import date, timedelta

from desk.models import OptionQuote, SpreadIdea
from desk.rules import RULES_V0


def _q(symbol, strike, bid, ask):
    return OptionQuote(
        symbol=symbol, underlying="SPY", expiry=date(2026, 12, 18), strike=strike,
        right="put", bid=bid, ask=ask, delta=-0.2, iv=0.2, open_interest=500,
    )


def test_option_quote_mid():
    assert _q("S", 450, 0.60, 0.64).mid == 0.62


def test_spread_idea_derived_prices():
    short = _q("SPY450P", 450, 0.60, 0.64)
    long = _q("SPY449P", 449, 0.30, 0.34)
    idea = SpreadIdea(
        underlying="SPY", strategy="put_credit_spread", direction="bull",
        short=short, long=long, credit_mid=0.30, limit_price=0.29,
        dont_chase_price=0.27, max_loss=70.0, max_gain=30.0, rules_version="v0",
    )
    assert idea.width == 1.0
    assert idea.take_profit_debit == 0.15
    assert idea.stop_debit == 0.60
    assert idea.time_exit_date == short.expiry - timedelta(days=21)


def test_rules_v0_values():
    assert RULES_V0["take_profit_frac"] == 0.5
    assert RULES_V0["stop_multiple"] == 2.0
    assert RULES_V0["time_exit_dte"] == 21
