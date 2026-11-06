from desk.backtest import limits


def test_limits_values_exact():
    assert (limits.PER_TRADE, limits.OPEN_RISK, limits.DAILY_LOSS,
            limits.KILL_FRAC, limits.PER_TICKER) == (0.05, 0.30, 0.05, 0.75, 0.10)
    assert limits.NOTIONAL_START == 25_000.0 and limits.OWNER_EQUITY == 2_000.0
    assert limits.per_trade_limit(25_000.0) == 1_250.0
