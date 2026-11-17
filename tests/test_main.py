import logging

import pytest

import desk.__main__ as entry
from desk import alerts, runner
from desk.config import Settings, get_settings

FAKE = "FAKE-KEY-VALUE-9f8e7d"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_invalid_settings_log_field_names_only_and_exit_nonzero(monkeypatch, caplog, capsys):
    monkeypatch.setenv("ALPACA_API_KEY", FAKE)
    monkeypatch.setenv("ACCOUNT_SIZE", FAKE)  # invalid float: pydantic echoes the input value
    with caplog.at_level(logging.DEBUG), pytest.raises(SystemExit) as ex:
        entry.main()
    assert ex.value.code not in (0, None)
    out = capsys.readouterr()
    text = caplog.text + out.out + out.err
    assert "ACCOUNT_SIZE" in text and "ALPACA_API_SECRET" in text
    assert FAKE not in text


class FakeSched:
    def __init__(self, events):
        self.events = events

    def start(self):
        self.events.append("start")


def _wire(monkeypatch, events, send):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_API_SECRET", "s")
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setattr(entry, "AlpacaClient", lambda s: object())
    monkeypatch.setattr(alerts, "send", send)
    monkeypatch.setattr(runner, "build_scheduler", lambda *a: FakeSched(events))


def test_startup_line_sent_before_scheduler_starts(monkeypatch):
    events = []
    _wire(monkeypatch, events, lambda text, settings=None: events.append(text) or True)
    monkeypatch.setenv("UNIVERSE", "SPY,QQQ,IWM")
    entry.main()
    assert events == ["options-desk started (rules v0.2, universe SPY,QQQ,IWM)", "start"]


def test_startup_line_failure_is_ignored(monkeypatch):
    events = []

    def boom(text, settings=None):
        raise RuntimeError("telegram down")

    _wire(monkeypatch, events, boom)
    entry.main()
    assert events == ["start"]
