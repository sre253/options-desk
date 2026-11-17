from datetime import date, timedelta

from desk.models import OptionQuote
from desk import rules
from desk.strategy.credit_spread import exit_reason, select_spread, trend

# Selection logic is exercised on the v0.1 1-wide shape; v0.2's values are pinned in test_rules.
RULES_V0 = {**rules.RULES_V0, "width": 1.0, "min_credit": 0.25, "dont_chase": 0.03}

TODAY = date(2026, 11, 3)
EXP38 = TODAY + timedelta(days=38)


def q(strike, bid, ask, delta, right="put", expiry=EXP38, oi=500):
    return OptionQuote(
        symbol=f"X{expiry:%y%m%d}{right[0].upper()}{int(strike * 1000):08d}",
        underlying="SPY", expiry=expiry, strike=strike, right=right,
        bid=bid, ask=ask, delta=delta, iv=0.2, open_interest=oi,
    )


def test_trend_bull_bear_none():
    assert trend([float(i) for i in range(1, 61)], RULES_V0) == "bull"
    assert trend([float(i) for i in range(60, 0, -1)], RULES_V0) == "bear"
    assert trend([10.0] * 60, RULES_V0) is None
    assert trend([float(i) for i in range(1, 31)], RULES_V0) is None


def test_select_bull_put_spread_picks_nearest_delta():
    chain = [
        q(100, 0.50, 0.54, -0.10), q(99, 0.20, 0.24, -0.08),
        q(95, 0.80, 0.84, -0.19), q(94, 0.50, 0.54, -0.15),
        q(90, 1.20, 1.24, -0.27), q(89, 0.90, 0.94, -0.22),
    ]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is not None, reason
    assert idea.short.strike == 95 and idea.long.strike == 94
    assert idea.limit_price == round(idea.credit_mid - 0.01, 2)
    assert idea.max_loss == round((1 - idea.limit_price) * 100, 2)
    assert idea.rules_version == "v0" and idea.direction == "bull"


def test_select_bear_uses_calls():
    chain = [q(105, 0.80, 0.84, 0.19, "call"), q(106, 0.50, 0.54, 0.15, "call"),
             q(95, 0.80, 0.84, -0.19), q(94, 0.50, 0.54, -0.15)]
    idea, _ = select_spread(chain, "bear", TODAY, RULES_V0, "v0")
    assert idea.short.right == "call" and idea.long.strike == 106


def test_select_spread_rejects_low_credit():
    chain = [q(95, 0.60, 0.64, -0.19), q(94, 0.40, 0.44, -0.15)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and "credit" in reason


def test_credit_float_hygiene_and_boundary():
    chain = [q(95, 0.55, 0.59, -0.19), q(94, 0.24, 0.28, -0.15)]  # mids 0.57, 0.26
    idea, _ = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea.credit_mid == 0.31 and idea.limit_price == 0.30
    assert idea.dont_chase_price == 0.28
    assert idea.max_loss == 70.0 and idea.max_gain == 30.0
    chain = [q(95, 0.49, 0.53, -0.19), q(94, 0.25, 0.27, -0.15)]  # 0.51-0.26 = 0.25
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is not None and idea.credit_mid == 0.25
    chain = [q(95, 0.48, 0.52, -0.19), q(94, 0.25, 0.27, -0.15)]  # 0.50-0.26 = 0.24
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and "credit" in reason


def test_select_spread_rejects_wide_market():
    chain = [q(95, 0.40, 0.70, -0.19), q(94, 0.10, 0.12, -0.15)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason


def test_select_spread_skips_contract_without_greeks():
    chain = [q(95, 0.80, 0.84, None), q(94, 0.50, 0.54, None)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason


def test_long_leg_delta_may_be_none():
    chain = [q(95, 0.80, 0.84, -0.19), q(94, 0.50, 0.54, None)]
    idea, _ = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is not None


def test_missing_or_illiquid_long_leg():
    idea, reason = select_spread([q(95, 0.80, 0.84, -0.19), q(93, 0.5, 0.54, -0.1)],
                                 "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason == "no_long_leg"
    idea, reason = select_spread([q(95, 0.80, 0.84, -0.19), q(94, 0.5, 0.54, -0.1, oi=5)],
                                 "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason == "long_leg_illiquid"


def test_fallback_to_next_candidate():
    chain = [q(95, 0.80, 0.84, -0.20),  # best, but no long leg
             q(90, 0.80, 0.84, -0.25), q(89, 0.50, 0.54, -0.2)]
    idea, _ = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea.short.strike == 90


def test_select_spread_rejects_out_of_window_expiry():
    chain = [q(95, 0.80, 0.84, -0.19, expiry=TODAY + timedelta(days=d)) for d in (20, 60)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason


def test_expiry_nearest_midpoint_tie_earlier():
    e32, e44 = TODAY + timedelta(days=32), TODAY + timedelta(days=44)  # 6 away each
    chain = []
    for e in (e32, e44):
        chain += [q(95, 0.80, 0.84, -0.19, expiry=e), q(94, 0.50, 0.54, -0.15, expiry=e)]
    idea, _ = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea.short.expiry == e32


def test_exit_reason_priority():
    exp = TODAY + timedelta(days=21)
    far = TODAY + timedelta(days=30)
    assert exit_reason(0.30, 0.60, far, TODAY, RULES_V0) == "stop"
    assert exit_reason(0.30, 0.15, far, TODAY, RULES_V0) == "take_profit"
    assert exit_reason(0.30, 0.25, exp, TODAY, RULES_V0) == "time_exit"
    assert exit_reason(0.30, 0.25, far, TODAY, RULES_V0) is None


def test_select_spread_rejects_credit_ge_width():
    # mids 1.50 - 0.40 = 1.10 credit on a $1-wide spread: max loss would be negative.
    chain = [q(95, 1.48, 1.52, -0.20), q(94, 0.38, 0.42, -0.15)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0")
    assert idea is None and reason == "credit_ge_width"


def test_open_interest_floor_is_10():
    # v0.1: adjacent $1 strikes on SPY/QQQ often carry 10-100 OI while quoting tight.
    assert RULES_V0["min_open_interest"] == 10
    ok = [q(95, 0.80, 0.84, -0.19, oi=10), q(94, 0.50, 0.54, -0.15, oi=10)]
    assert select_spread(ok, "bull", TODAY, RULES_V0, "v0.1")[0] is not None
    thin = [q(95, 0.80, 0.84, -0.19, oi=9), q(94, 0.50, 0.54, -0.10, oi=10)]
    assert select_spread(thin, "bull", TODAY, RULES_V0, "v0.1") == (None, "short_leg_illiquid")


def test_skip_reason_is_furthest_check_reached():
    # Best-delta short is illiquid, but the next candidate got as far as the credit check:
    # the log must say credit, not illiquid.
    chain = [q(95, 0.80, 0.84, -0.20, oi=1), q(94, 0.50, 0.54, -0.15),
             q(90, 0.60, 0.64, -0.25), q(89, 0.40, 0.44, -0.2)]
    idea, reason = select_spread(chain, "bull", TODAY, RULES_V0, "v0.1")
    assert idea is None and reason.startswith("credit_too_low")
