import pytest

from desk.config import Settings, get_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_settings_defaults(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_API_SECRET", "s")
    s = Settings(_env_file=None)
    assert s.ACCOUNT_SIZE == 25000.0
    assert s.RULES_VERSION == "v0.2"
    assert s.UNIVERSE == ["SPY", "QQQ", "IWM", "DIA", "GLD", "TLT", "XLF", "AAPL", "MSFT",
                          "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "AVGO", "NFLX",
                          "PLTR", "COIN", "MSTR"]
    assert s.EARNINGS_CSV == "data/earnings.csv"
    assert "paper-api" in s.ALPACA_TRADING_URL


def test_universe_from_env_json_and_cached(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_API_SECRET", "s")
    monkeypatch.setenv("UNIVERSE", '["AAPL","MSFT"]')
    assert Settings(_env_file=None).UNIVERSE == ["AAPL", "MSFT"]
    assert get_settings() is get_settings()


def test_universe_comma_separated(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_API_SECRET", "s")
    monkeypatch.setenv("UNIVERSE", "SPY, qqq ,IWM,")
    assert Settings(_env_file=None).UNIVERSE == ["SPY", "QQQ", "IWM"]
    monkeypatch.setenv("UNIVERSE", "spy")
    assert Settings(_env_file=None).UNIVERSE == ["SPY"]


def test_universe_comma_separated_from_dotenv(tmp_path):
    f = tmp_path / ".env"
    f.write_text("ALPACA_API_KEY=k\nALPACA_API_SECRET=s\nUNIVERSE=SPY,QQQ,IWM\n")
    assert Settings(_env_file=str(f)).UNIVERSE == ["SPY", "QQQ", "IWM"]


@pytest.mark.parametrize("raw", ["", " , ", ","])
def test_universe_empty_is_rejected(monkeypatch, raw):
    from pydantic import ValidationError
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_API_SECRET", "s")
    monkeypatch.setenv("UNIVERSE", raw)
    with pytest.raises(ValidationError, match="UNIVERSE"):
        Settings(_env_file=None)
    with pytest.raises(ValidationError, match="UNIVERSE"):
        Settings(_env_file=None, UNIVERSE=[])
