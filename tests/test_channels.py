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


def _events(store):
    return [dict(r) for r in store.conn.execute("select * from channel_events order by id")]


def test_save_new_writes_event(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    ts = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    assert s.save("ch", 7, ts, "hi") is True
    ev = _events(s)
    assert len(ev) == 1
    assert (ev[0]["channel"], ev[0]["message_id"], ev[0]["kind"], ev[0]["text"]) == ("ch", 7, "new", "hi")
    assert ev[0]["posted_at"] == ts.isoformat()
    assert s.save("ch", 7, ts, "hi") is False
    assert len(_events(s)) == 1


def test_edit_is_separate_event(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    ts = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    s.save("ch", 7, ts, "orig")
    a = s.save_event("ch", 7, "edit", ts, "v2", read_at="2026-12-01T15:01:00+00:00")
    b = s.save_event("ch", 7, "edit", ts, "v3")
    assert b > a
    ev = _events(s)
    assert [e["kind"] for e in ev] == ["new", "edit", "edit"]
    assert ev[1]["read_at"] == "2026-12-01T15:01:00+00:00"
    assert ev[2]["read_at"]  # defaulted to now
    assert [r["text"] for r in s.all()] == ["orig"]


def test_delete_event(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    ts = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    s.save_event("ch", 7, "delete", ts, "")
    ev = _events(s)
    assert (ev[0]["kind"], ev[0]["text"]) == ("delete", "")


def test_event_kind_is_constrained(tmp_path):
    import sqlite3
    s = ChannelStore(str(tmp_path / "c.db"))
    with pytest.raises(sqlite3.IntegrityError):
        s.save_event("ch", 7, "bogus", datetime(2026, 12, 1, tzinfo=UTC), "")


def test_store_opens_old_schema_db(tmp_path):
    import sqlite3
    p = str(tmp_path / "old.db")
    old = sqlite3.connect(p)
    old.executescript(
        "create table channel_alerts (id integer primary key autoincrement,"
        " channel text not null, message_id integer not null, ts text not null,"
        " text text not null, read_at text not null, unique (channel, message_id));"
        "insert into channel_alerts (channel, message_id, ts, text, read_at)"
        " values ('ch', 1, '2026-12-01T15:00:00+00:00', 'old', 'x');")
    old.commit()
    old.close()
    s = ChannelStore(p)
    assert s.save("ch", 2, datetime(2026, 12, 1, 16, 0, tzinfo=UTC), "new") is True
    assert [r["text"] for r in s.all()] == ["old", "new"]
    assert [(e["message_id"], e["kind"]) for e in _events(s)] == [(2, "new")]


def test_edit_and_delete_handlers(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    chans = {1234567890: "@alpha"}
    posted = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    edit = NS(id=7, chat_id=-1001234567890, date=posted, raw_text="v2")
    asyncio.run(channels.handle_edit(s, chans, edit))
    asyncio.run(channels.handle_edit(s, chans, NS(id=8, chat_id=-1001234567890, date=posted, raw_text="  ")))
    asyncio.run(channels.handle_delete(s, chans, NS(chat_id=-1001234567890, deleted_ids=[7, 9])))
    asyncio.run(channels.handle_delete(s, chans, NS(chat_id=None, deleted_ids=[1])))
    asyncio.run(channels.handle_delete(s, chans, NS(chat_id=-1009999999999, deleted_ids=[2])))
    ev = _events(s)
    # an unmapped (but subscribed) chat is recorded under str(chat_id), as handle_edit does
    assert [(e["channel"], e["message_id"], e["kind"], e["text"]) for e in ev] == [
        ("@alpha", 7, "edit", "v2"), ("@alpha", 7, "delete", ""), ("@alpha", 9, "delete", ""),
        ("-1009999999999", 2, "delete", "")]
    assert ev[0]["posted_at"] == posted.isoformat()


def test_same_text_edit_is_dropped(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    chans = {1234567890: "@alpha"}
    posted = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    s.save("@alpha", 7, posted, "v1")
    for text in ("v1", "v2", "v2", "v1"):
        asyncio.run(channels.handle_edit(s, chans, NS(id=7, chat_id=-1001234567890, date=posted,
                                                      raw_text=text)))
    assert [(e["kind"], e["text"]) for e in _events(s)] == [("new", "v1"), ("edit", "v2"),
                                                            ("edit", "v1")]


# --- screenshots (channel_media) ---

class _PhotoMsg:
    def __init__(self, id_=5, chat_id=-1001234567890, text="", payload=b"\xff\xd8synthetic",
                 fail=False):
        self.id, self.chat_id, self.raw_text = id_, chat_id, text
        self.date = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
        self.photo = object()
        self._payload, self._fail = payload, fail

    async def download_media(self, file=None):
        if self._fail:
            raise OSError("boom SECRET-TEXT")
        with open(file, "wb") as f:
            f.write(self._payload)
        return file


def _media_settings(tmp_path, **kw):
    return ChannelSettings(MEDIA_CHANNELS="@alpha,-1009", MEDIA_DIR=str(tmp_path / "media"),
                           _env_file=None, **kw)


def _media_rows(s):
    return [dict(r) for r in s.conn.execute("select * from channel_media")]


def test_media_settings_defaults():
    s = ChannelSettings(_env_file=None)
    assert s.MEDIA_CHANNELS == "OptionT1,-1001431432035"
    assert s.MEDIA_DIR == "data/media" and s.MEDIA_MAX_BYTES == 5_000_000


def test_photo_in_media_channel_saved(tmp_path):
    import hashlib
    s = ChannelStore(str(tmp_path / "c.db"))
    cfg = _media_settings(tmp_path)
    asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(), cfg))
    rows = _media_rows(s)
    assert len(rows) == 1
    path = tmp_path / "media" / "@alpha" / "5.jpg"
    assert rows[0]["path"] == str(path) and path.read_bytes() == b"\xff\xd8synthetic"
    assert rows[0]["sha256"] == hashlib.sha256(b"\xff\xd8synthetic").hexdigest()
    assert (rows[0]["channel"], rows[0]["message_id"]) == ("@alpha", 5)
    assert rows[0]["posted_at"] == datetime(2026, 12, 1, 15, 0, tzinfo=UTC).isoformat()
    assert (tmp_path / "media").stat().st_mode & 0o777 == 0o700


def test_photo_without_text_makes_no_event(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(text=""),
                                    _media_settings(tmp_path)))
    assert len(_media_rows(s)) == 1 and _events(s) == [] and s.all() == []


def test_photo_with_text_keeps_text_handling(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(text="caption"),
                                    _media_settings(tmp_path)))
    assert len(_media_rows(s)) == 1 and [e["text"] for e in _events(s)] == ["caption"]


def test_photo_in_other_channel_ignored(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    asyncio.run(channels.handle_new(s, {1234567890: "@beta"}, _PhotoMsg(), _media_settings(tmp_path)))
    assert _media_rows(s) == [] and not (tmp_path / "media").exists()


def test_download_error_logged_without_text(tmp_path, caplog):
    s = ChannelStore(str(tmp_path / "c.db"))
    asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(text="hello", fail=True),
                                    _media_settings(tmp_path)))
    assert _media_rows(s) == []
    assert "SECRET-TEXT" not in caplog.text and "hello" not in caplog.text
    assert [e["text"] for e in _events(s)] == ["hello"]  # text still handled


def test_oversize_file_deleted_not_recorded(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    cfg = _media_settings(tmp_path, MEDIA_MAX_BYTES=10)
    asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(payload=b"x" * 11), cfg))
    assert _media_rows(s) == [] and not (tmp_path / "media" / "@alpha" / "5.jpg").exists()


def test_same_photo_twice_one_row(tmp_path):
    s = ChannelStore(str(tmp_path / "c.db"))
    cfg = _media_settings(tmp_path)
    for _ in range(2):
        asyncio.run(channels.handle_new(s, {1234567890: "@alpha"}, _PhotoMsg(), cfg))
    assert len(_media_rows(s)) == 1
