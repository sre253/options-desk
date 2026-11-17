from datetime import date

from desk import alerts
from desk.config import Settings
from desk.models import OptionQuote, SpreadIdea


def q(symbol, strike, bid, ask, delta):
    return OptionQuote(symbol=symbol, underlying="SPY", expiry=date(2026, 12, 11), strike=strike,
                       right="put", bid=bid, ask=ask, delta=delta, iv=0.2, open_interest=500)


def idea():
    return SpreadIdea(
        underlying="SPY", strategy="bull_put_spread", direction="bull",
        short=q("SPY261211P00640000", 640.0, 0.80, 0.84, -0.20),
        long=q("SPY261211P00639000", 639.0, 0.50, 0.54, -0.17),
        credit_mid=0.30, limit_price=0.29, dont_chase_price=0.27,
        max_loss=71.0, max_gain=29.0, rules_version="v0")


def test_entry_alert_has_everything():
    text = alerts.format_entry(idea(), 42)
    for s in ["#42", "SPY", "SELL 2026-12-11 640P", "BUY 2026-12-11 639P", "Qty 1",
              "Limit credit $0.29", "Don't chase below $0.27", "Max loss $71", "Max gain $29",
              "Take profit: buy back at $0.15", "Stop: buy back at $0.60",
              "Time exit: 2026-11-20", "Paper trade — rules v0"]:
        assert s in text, s


def test_format_exit_block_daily():
    pos = {"id": 3, "idea_id": 9, "underlying": "SPY", "entry_price": 0.30,
           "legs_json": '[{"symbol": "SPY261211P00640000", "side": "sell"},'
                        ' {"symbol": "SPY261211P00639000", "side": "buy"}]'}
    t = alerts.format_exit(pos, "stop", 0.63)
    for s in ["EXIT", "SPY", "stop", "#9", "BUY 2026-12-11 640P", "SELL 2026-12-11 639P",
              "Limit debit $0.63", "Paper trade"]:
        assert s in t, s
    b = alerts.format_block("QQQ", ["daily_loss_limit", "kill_switch"])
    assert "QQQ" in b and "daily_loss_limit" in b and "kill_switch" in b
    d = alerts.format_daily({"date": "2026-11-03", "equity": 512.5, "day_pnl": -3.0,
                             "open_risk": 71.0, "open_positions": 1,
                             "ideas": {"taken": 1, "blocked": 2, "skipped": 3}})
    for s in ["2026-11-03", "$512.50", "-3.00", "$71.00", "Open positions: 1",
              "taken 1", "blocked 2", "skipped 3"]:
        assert s in d, s


def _settings(**kw):
    return Settings(_env_file=None, ALPACA_API_KEY="k", ALPACA_API_SECRET="s", **kw)


def test_send_without_token_returns_false(monkeypatch):
    called = []
    monkeypatch.setattr(alerts.requests, "post", lambda *a, **k: called.append(1))
    assert alerts.send("hi", settings=_settings()) is False
    assert called == []


def test_send_posts_plain_text(monkeypatch):
    calls = []

    class R:
        status_code = 200
        ok = True

    def post(url, json, timeout):
        calls.append((url, json, timeout))
        return R()

    monkeypatch.setattr(alerts.requests, "post", post)
    s = _settings(TELEGRAM_BOT_TOKEN="SECRETTOKEN", TELEGRAM_CHAT_ID="123")
    assert alerts.send("hello", settings=s) is True
    url, body, timeout = calls[0]
    assert url == "https://api.telegram.org/botSECRETTOKEN/sendMessage"
    assert body == {"chat_id": "123", "text": "hello"} and timeout == 10


def test_send_failure_never_logs_token(monkeypatch, caplog):
    def post(url, json, timeout):
        raise ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(alerts.requests, "post", post)
    s = _settings(TELEGRAM_BOT_TOKEN="SECRETTOKEN", TELEGRAM_CHAT_ID="123")
    with caplog.at_level("DEBUG"):
        assert alerts.send("hello", settings=s) is False
    assert "SECRETTOKEN" not in caplog.text


def test_entry_alert_flags_earnings_play():
    from datetime import date
    text = alerts.format_entry(idea(), 42, earnings=date(2026, 12, 2))
    assert "EARNINGS PLAY: reports 2026-12-02, before expiry" in text
    assert "EARNINGS" not in alerts.format_entry(idea(), 42)
