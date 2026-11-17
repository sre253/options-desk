import importlib.util
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from desk.models import OptionQuote

_spec = importlib.util.spec_from_file_location(
    "smoke", Path(__file__).resolve().parent.parent / "scripts" / "smoke.py")
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

SETTINGS = SimpleNamespace(UNIVERSE=["SPY", "QQQ"], RULES_VERSION="v0")


def _q(strike, delta, bid, ask, expiry):
    return OptionQuote(symbol=f"SPY{expiry:%y%m%d}P{int(strike * 1000):08d}", underlying="SPY",
                       expiry=expiry, strike=strike, right="put", bid=bid, ask=ask,
                       delta=delta, iv=0.2, open_interest=1000)


class FakeClient:
    def __init__(self, is_open=True):
        self.is_open = is_open
        self.calls = []

    def clock(self):
        return {"is_open": self.is_open}

    def daily_closes(self, symbol, days=80):
        # SPY: steady uptrend (bull). QQQ: flat (no trend).
        if symbol == "SPY":
            return [100.0 + i for i in range(80)]
        return [100.0] * 80

    def option_chain(self, underlying, right, exp_from, exp_to):
        exp = date.today() + timedelta(days=38)
        if underlying != "SPY":
            return []
        return [_q(100, -0.20, 1.58, 1.62, exp), _q(95, -0.10, 0.63, 0.67, exp)]  # 5 wide

    def submit_spread(self, *a, **k):
        raise AssertionError("smoke must never submit")

    def cancel_order(self, *a, **k):
        raise AssertionError("smoke must never cancel")


def test_prints_idea_or_skip_per_underlying_and_never_trades(capsys):
    rc = smoke.main([], client=FakeClient(), settings=SETTINGS, send=lambda t: True)
    out = capsys.readouterr().out
    assert rc == 0
    assert "SPY:" in out and "QQQ: SKIP no_trend" in out
    assert "IDEA" in out and "ENTRY #0 SPY" in out  # this chain yields a real idea


def test_send_test_alert_once_exact_text():
    sent = []
    rc = smoke.main(["--send-test-alert"], client=FakeClient(), settings=SETTINGS,
                    send=lambda t: sent.append(t) or True)
    assert rc == 0 and sent == ["options-desk test alert"]


def test_no_alert_without_flag():
    sent = []
    smoke.main([], client=FakeClient(), settings=SETTINGS, send=lambda t: sent.append(t))
    assert sent == []


def test_failed_alert_returns_nonzero():
    assert smoke.main(["--send-test-alert"], client=FakeClient(), settings=SETTINGS,
                      send=lambda t: False) == 1


def test_closed_market_still_analyses(capsys):
    rc = smoke.main([], client=FakeClient(is_open=False), settings=SETTINGS, send=lambda t: True)
    out = capsys.readouterr().out
    assert rc == 0
    assert "market open: False" in out
    assert "SPY:" in out and "quotes" in out


def test_data_failure_returns_nonzero(capsys):
    c = FakeClient()
    c.option_chain = lambda *a, **k: None
    assert smoke.main([], client=c, settings=SETTINGS, send=lambda t: True) == 1
    assert "chain unavailable" in capsys.readouterr().out
