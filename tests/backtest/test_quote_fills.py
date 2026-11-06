"""Real bid/ask fills (ThetaData EOD quotes): sell at the bid, buy at the ask."""
import pytest

from desk.backtest.fills import FillModel, Quote

F = FillModel()


def test_sell_at_bid_buy_at_ask():
    q = Quote(close=5.54, bid=5.52, ask=5.56)
    assert F.quote_leg(q, "sell") == pytest.approx(5.52)
    assert F.quote_leg(q, "buy") == pytest.approx(5.56)


def test_stale_quote_adds_the_penalty_against_us():
    q = Quote(close=1.0, bid=0.95, ask=1.05)
    assert F.quote_leg(q, "sell", stale=True) == pytest.approx(0.95 - F.stale_penalty)
    assert F.quote_leg(q, "buy", stale=True) == pytest.approx(1.05 + F.stale_penalty)


def test_zero_bid_sells_for_nothing():
    assert F.quote_leg(Quote(close=0.05, bid=0.0, ask=0.05), "sell") == 0.0


@pytest.mark.parametrize("q", [Quote(1.0, None, None), Quote(1.0, 1.2, 1.1), Quote(1.0, 0.0, 0.0)])
def test_unusable_quote_falls_back_to_close_slippage(q):
    assert F.quote_leg(q, "sell") == pytest.approx(F.leg(1.0, "sell"))
    assert F.quote_leg(q, "buy") == pytest.approx(F.leg(1.0, "buy"))
