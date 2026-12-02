import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from desk import channels
from desk.channels import ChannelStore, default_start, format_alert, match_channels, read_since
from desk.config import ChannelSettings

UTC = timezone.utc


def _dialog(id_, username=None, is_channel=True):
    # Telethon dialog.id is the marked id (-100...), dialog.entity.id the bare channel id.
    return NS(id=int(f"-100{id_}"), is_channel=is_channel, entity=NS(id=id_, username=username))


def test_match_by_username_and_ids():
    dialogs = [_dialog(111, "AlphaCalls"), _dialog(222), _dialog(333), _dialog(444, "x"),
               _dialog(555, "dm", is_channel=False)]
    got = match_channels(dialogs, ["@alphacalls", "222", "-100333", "dm", "nothere"])
    assert got == {111: "@alphacalls", 222: "222", 333: "-100333"}


def test_default_start_after_and_before_830():
    # 2026-12-01 10:00 ET (EST, UTC-5) -> 8:30 ET same day
    assert default_start(datetime(2026, 12, 1, 15, 0, tzinfo=UTC)) == \
        datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
    # Before 8:30 ET on the 1st -> previous day (TradeWise's day-1 crashed here)
    assert default_start(datetime(2026, 12, 1, 12, 0, tzinfo=UTC)) == \
        datetime(2026, 11, 30, 13, 30, tzinfo=UTC)


def test_format_alert_in_et():
    out = format_alert("ch", datetime(2026, 12, 1, 15, 5, tzinfo=UTC), "  SPY puts  \n")
    assert out == "[ch] 2026-12-01 10:05 ET\nSPY puts\n"


def test_store_dedupes(tmp_path):
    s = ChannelStore(str(tmp_path / "sub" / "c.db"))
    ts = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    assert s.save("ch", 7, ts, "hi") is True
    assert s.save("ch", 7, ts, "hi") is False
    assert s.save("other", 7, ts, "hi") is True
    assert [r["channel"] for r in s.all()] == ["ch", "other"]


class FakeClient:
    def __init__(self, msgs):
        self.msgs, self.asked = msgs, []

    async def iter_messages(self, target):
        self.asked.append(target)
        for m in self.msgs.get(getattr(target, "id", target), []):
            yield m


def _msg(id_, hour, text):
    return NS(id=id_, date=datetime(2026, 12, 1, hour, 0, tzinfo=UTC), raw_text=text)


def test_read_since_oldest_first_stops_at_start_skips_empty(tmp_path):
    newest_first = [_msg(4, 18, "late"), _msg(3, 17, ""), _msg(2, 16, "early"),
                    _msg(1, 12, "before start")]
    client = FakeClient({111: newest_first})
    store = ChannelStore(str(tmp_path / "c.db"))
    lines = []
    ent = NS(id=111)
    start = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
    new = asyncio.run(read_since(client, {111: "ch"}, start, store, out=lines.append,
                                 entities={111: ent}))
    assert new == 2
    assert client.asked == [ent]
    assert [r["text"] for r in store.all()] == ["early", "late"]
    assert lines[0].startswith("== ch: 2 alert(s)")
    assert "early" in lines[1] and "late" in lines[2]
    # Re-reading stores nothing new but still prints.
    assert asyncio.run(read_since(client, {111: "ch"}, start, store, out=lines.append)) == 0


def test_channel_settings_comma_list(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHANNELS", " alpha, -100123 ,")
    monkeypatch.setenv("TELEGRAM_API_ID", "42")
    s = ChannelSettings(_env_file=None)
    assert s.TELEGRAM_CHANNELS == ["alpha", "-100123"]
    assert s.TELEGRAM_API_ID == 42
    assert s.TELEGRAM_SESSION == "data/telegram"


@pytest.mark.parametrize("api_id", [None, "", "not-a-number"])
def test_main_needs_credentials(monkeypatch, tmp_path, caplog, api_id):
    for k in ("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_CHANNELS"):
        monkeypatch.delenv(k, raising=False)
    if api_id is not None:
        monkeypatch.setenv("TELEGRAM_API_ID", api_id)
    monkeypatch.chdir(tmp_path)  # no .env
    with pytest.raises(SystemExit) as e:
        channels.main([])
    assert e.value.code == 2
    assert "not-a-number" not in caplog.text


class _UnauthClient:
    def __init__(self):
        self.calls = []

    async def connect(self):
        self.calls.append("connect")

    async def is_user_authorized(self):
        return False

    async def start(self):  # would prompt for a phone number
        raise AssertionError("must not prompt outside --auth")

    async def disconnect(self):
        self.calls.append("disconnect")


def test_run_without_login_exits_instead_of_prompting():
    c = _UnauthClient()
    s = ChannelSettings(_env_file=None, TELEGRAM_CHANNELS=["x"])
    assert asyncio.run(channels.run(s, listen=True, client=c)) == channels.NOT_LOGGED_IN
    assert c.calls == ["connect", "disconnect"]
