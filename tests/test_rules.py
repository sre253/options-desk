from desk.rules import RULES_V0


def test_v02_spreads_are_five_wide_with_scaled_credit_floor():
    assert RULES_V0["width"] == 5.0
    assert RULES_V0["min_credit"] == 0.75  # 15% of width
    assert RULES_V0["dont_chase"] == 0.05


def test_v02_entry_ladder_and_take_profit_guards():
    assert RULES_V0["entry_step"] == 0.02
    assert RULES_V0["tp_confirm_cycles"] == 2
    assert RULES_V0["tp_cap_frac"] == 0.6
    assert RULES_V0["max_per_ticker"] == 2
