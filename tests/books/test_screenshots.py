"""desk.books.screenshots with a fake client and synthetic bytes (no network, no real images)."""
import hashlib
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace

from desk.books import screenshots
from desk.books.screenshots import (SYSTEM, Extraction, ScreenSpread, SpreadOut, read_pending)
from desk.books.store import BooksStore
from desk.channels import ChannelStore

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


class FakeClient:
    def __init__(self, *outputs, stop_reason="end_turn", raises=None):
        self.outputs = list(outputs)
        self.stop_reason, self.raises, self.calls = stop_reason, raises, []
        self.messages = self

    def parse(self, **kw):
        self.calls.append(kw)
        if self.raises is not None:
            raise self.raises
        out = self.outputs.pop(0) if self.outputs else Extraction(kind="other", spreads=[])
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=out)


def _sp(und="spx", right="C", short=7410, long=7425, expiry="2026-12-04"):
    return SpreadOut(underlying=und, right=right, short=short, long=long, expiry=expiry)


def _setup(tmp_path, n=1):
    chans = ChannelStore(tmp_path / "ch.db")
    for i in range(n):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(b"\xff\xd8synthetic-%d" % i)
        chans.save_media("T1", 100 + i, NOW, NOW.isoformat(), str(p),
                         hashlib.sha256(p.read_bytes()).hexdigest())
    chans.conn.close()
    return BooksStore(tmp_path / "b.db"), str(tmp_path / "ch.db")


def _run(store, db, client, **kw):
    return read_pending(store, db, client, "m", now=NOW, **kw)


def test_parsed_spreads_stored_and_request_shape(tmp_path):
    store, db = _setup(tmp_path)
    c = FakeClient(Extraction(kind="positions", spreads=[_sp()]))
    assert _run(store, db, c) == 1
    got = store.screen_reads("T1")
    assert got == {100: (NOW, [ScreenSpread("SPX", "C", 7410.0, 7425.0, date(2026, 12, 4))], NOW)}
    kw = c.calls[0]
    assert kw["max_tokens"] == 1024 and kw["output_format"] is Extraction
    assert kw["system"] == [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
    block = kw["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"


def test_cached_sha_not_resent(tmp_path):
    store, db = _setup(tmp_path)
    c = FakeClient(Extraction(kind="positions", spreads=[_sp()]))
    _run(store, db, c)
    assert _run(store, db, c) == 0 and len(c.calls) == 1


def test_refusal_and_exception_fail_with_no_spreads(tmp_path):
    store, db = _setup(tmp_path, 2)
    ex = Extraction(kind="positions", spreads=[_sp()])
    _run(store, db, FakeClient(ex, stop_reason="refusal"))
    _run(store, db, FakeClient(raises=RuntimeError("boom SECRET")))
    assert store.screen_reads("T1") == {}
    rows = store.conn.execute("select status, spreads_json from screen_reads").fetchall()
    assert [(r[0], r[1]) for r in rows] == [("failed", "[]")] * 2


def test_failed_retried_at_most_three_times(tmp_path):
    store, db = _setup(tmp_path)
    c = FakeClient(raises=RuntimeError("x"))
    for _ in range(5):
        _run(store, db, c)
    assert len(c.calls) == 3
    ok = FakeClient(Extraction(kind="positions", spreads=[_sp()]))
    assert _run(store, db, ok) == 0


def test_failed_then_ok(tmp_path):
    store, db = _setup(tmp_path)
    _run(store, db, FakeClient(raises=RuntimeError("x")))
    _run(store, db, FakeClient(Extraction(kind="fill", spreads=[_sp()])))
    assert len(store.screen_reads("T1")[100][1]) == 1


def test_daily_max_stops_sending(tmp_path):
    store, db = _setup(tmp_path, 3)
    c = FakeClient()
    assert _run(store, db, c, daily_max=2) == 2
    assert _run(store, db, c, daily_max=2) == 0 and len(c.calls) == 2
    later = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)      # next ET day
    assert read_pending(store, db, c, "m", now=later, daily_max=2) == 1


def test_two_spreads(tmp_path):
    store, db = _setup(tmp_path)
    c = FakeClient(Extraction(kind="positions", spreads=[
        _sp(), _sp(und="XSP", right="P", short=690, long=685, expiry=None)]))
    _run(store, db, c)
    s = store.screen_reads("T1")[100][1]
    assert s == [ScreenSpread("SPX", "C", 7410.0, 7425.0, date(2026, 12, 4)),
                 ScreenSpread("XSP", "P", 690.0, 685.0, None)]


def test_chart_gives_no_spreads(tmp_path):
    store, db = _setup(tmp_path)
    _run(store, db, FakeClient(Extraction(kind="chart", spreads=[_sp()])))
    assert store.screen_reads("T1") == {100: (NOW, [], NOW)}


class _Err(Exception):
    def __init__(self, code):
        self.status_code = code


def test_transient_errors_do_not_burn_attempts(tmp_path):
    store, db = _setup(tmp_path)
    for err in (_Err(429), _Err(503), _Err(500)):
        _run(store, db, FakeClient(raises=err))
    _run(store, db, FakeClient(raises=_Err(529)))
    row = store.screen_read_row("T1", 100)
    assert row["attempts"] == 0 and row["status"] == "failed"
    assert store.screen_calls_between(*screenshots._et_day_bounds(NOW)) == 4   # still counted
    c = FakeClient(Extraction(kind="positions", spreads=[_sp()]))
    assert _run(store, db, c) == 1 and 100 in store.screen_reads("T1")


def test_sdk_transient_classes(tmp_path):
    import pytest
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    store, db = _setup(tmp_path)
    for _ in range(4):
        _run(store, db, FakeClient(raises=anthropic.APIConnectionError(
            request=httpx2.Request("POST", "http://x"))))
    assert store.screen_read_row("T1", 100)["attempts"] == 0


def test_non_transient_errors_count(tmp_path):
    store, db = _setup(tmp_path)
    _run(store, db, FakeClient(raises=_Err(400)))
    _run(store, db, FakeClient(raises=_Err(401)))
    assert store.screen_read_row("T1", 100)["attempts"] == 2


def test_repost_across_channels_one_call_two_rows(tmp_path):
    chans = ChannelStore(tmp_path / "ch.db")
    p = tmp_path / "a.jpg"
    p.write_bytes(b"\xff\xd8same-bytes")
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    chans.save_media("RC", 10, NOW, NOW.isoformat(), str(p), sha)
    chans.save_media("T1", 20, NOW, NOW.isoformat(), str(p), sha)
    chans.conn.close()
    store = BooksStore(tmp_path / "b.db")
    c = FakeClient(Extraction(kind="positions", spreads=[_sp()]))
    assert _run(store, str(tmp_path / "ch.db"), c) == 1 and len(c.calls) == 1
    want = [ScreenSpread("SPX", "C", 7410.0, 7425.0, date(2026, 12, 4))]
    assert store.screen_reads("RC") == {10: (NOW, want, NOW)}
    assert store.screen_reads("T1") == {20: (NOW, want, NOW)}
    assert store.conn.execute("select count(*) from screen_reads").fetchone()[0] == 2


def test_cap_holds_across_retries(tmp_path):
    store, db = _setup(tmp_path, 199)           # message 100 fails three times
    for i in range(3):
        _run(store, db, FakeClient(raises=RuntimeError("x")), limit=1, daily_max=200)
    assert store.screen_read_row("T1", 100)["attempts"] == 3
    c = FakeClient()
    _run(store, db, c, limit=1000, daily_max=200)
    assert len(c.calls) == 197
    assert store.screen_calls_between(*screenshots._et_day_bounds(NOW)) == 200
    assert _run(store, db, c, limit=1000, daily_max=200) == 0


def test_old_sha_keyed_table_migrates(tmp_path):
    conn = sqlite3.connect(tmp_path / "b.db")
    conn.execute("create table screen_reads (sha256 text primary key, channel text, message_id"
                 " integer, posted_at text, model text, prompt_version text, status text,"
                 " spreads_json text, read_at text, attempts integer not null default 1)")
    conn.execute("insert into screen_reads values ('h','T1',5,?, 'm','ss-v1','ok','[]',?,1)",
                 (NOW.isoformat(), NOW.isoformat()))
    conn.commit()
    conn.close()
    store = BooksStore(tmp_path / "b.db")
    assert store.screen_reads("T1") == {5: (NOW, [], NOW)}
    assert store.screen_calls_between(*screenshots._et_day_bounds(NOW)) == 1


def test_missing_file_skipped(tmp_path):
    store, db = _setup(tmp_path)
    (tmp_path / "0.jpg").unlink()
    c = FakeClient()
    assert _run(store, db, c) == 0 and c.calls == []


def test_channels_db_opened_read_only(tmp_path):
    store, db = _setup(tmp_path)
    before = open(db, "rb").read()
    _run(store, db, FakeClient())
    assert open(db, "rb").read() == before
    assert sqlite3.connect(db).execute("select count(*) from channel_media").fetchone()[0] == 1


def test_prompt_pinned_to_version():
    assert (screenshots.PROMPT_VERSION, hashlib.sha256(SYSTEM.encode()).hexdigest()) == (
        "ss-v1", "845e66c750a7e8e2926f0b81d673d13c3edb9d0e0b9a015b67681170e767f64b")


def test_settings_defaults():
    from desk.books.settings import BooksSettings
    s = BooksSettings(_env_file=None)
    assert s.SCREENSHOT_MODEL == "claude-opus-5-5" and s.SCREENSHOT_DAILY_MAX == 200


def test_screen_reads_carry_the_media_receipt_time(tmp_path):
    # the follower sees the image when it arrives: channel_media.read_at, not Claude's read
    from datetime import timedelta
    chans = ChannelStore(tmp_path / "ch.db")
    p = tmp_path / "x.jpg"
    p.write_bytes(b"\xff\xd8synthetic-r")
    got = NOW + timedelta(seconds=2)
    chans.save_media("T1", 100, NOW, got.isoformat(), str(p),
                     hashlib.sha256(p.read_bytes()).hexdigest())
    chans.conn.close()
    store = BooksStore(tmp_path / "b.db")
    later = NOW + timedelta(hours=5)
    read_pending(store, str(tmp_path / "ch.db"), FakeClient(Extraction(kind="other", spreads=[])),
                 "m", now=later)
    assert store.screen_reads("T1") == {100: (NOW, [], got)}


def test_round_1_table_gains_media_read_at(tmp_path):
    conn = sqlite3.connect(tmp_path / "b.db")
    conn.execute("create table screen_reads (channel text not null, message_id integer not null,"
                 " sha256 text not null, posted_at text, model text, prompt_version text,"
                 " status text, spreads_json text, read_at text, attempts integer not null"
                 " default 0, primary key (channel, message_id))")
    conn.execute("insert into screen_reads values ('T1',5,'h',?,'m','ss-v1','ok','[]',?,1)",
                 (NOW.isoformat(), NOW.isoformat()))
    conn.commit()
    conn.close()
    store = BooksStore(tmp_path / "b.db")
    assert store.screen_reads("T1") == {5: (NOW, [], NOW)}    # receipt falls back to posted_at
