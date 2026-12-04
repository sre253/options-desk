"""The paper runner on synthetic dbs: fake clock, fake Telegram, no network."""
import logging
import time as _time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from desk.books import live
from desk.books.live import run_once
from desk.books.model import DailyBar, Quote
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from desk.books.sim import ET
from tests.books.test_followers import spread
from tests.books.test_own_rc_fade import BARS, CLOSE, OPEN, UP_TURN, chain, xsp_path

DAY = date(2026, 12, 4)
T1, RC = "T1test", "RCtest"
ENTRY = "Sell SPX 7410C n Buy 7430C n collect $730 for today"


def at(h, m, s=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


class FakeTelegram:
    def __init__(self, configured=True):
        self.configured = configured
        self.sent: list[str] = []
        self.fail = 0           # fail (retryably) this many next sends
        self.refuse = set()     # texts refused permanently (a 4xx)
        self.refuse_all = None  # "permanent" or "fault": every message
        self.calls = 0
        self.last_code = None

    def deliver(self, text):
        self.calls += 1
        if self.fail:
            self.fail -= 1
            return "retry"
        if self.refuse_all:
            self.last_code = 403 if self.refuse_all == "fault" else 400
            return self.refuse_all
        if text in self.refuse:
            return "permanent"
        self.sent.append(text)
        return "ok"

    def send(self, text):
        return self.deliver(text) == "ok"


def settings(tmp_path):
    return SimpleNamespace(FOLLOW_CHANNEL=T1, RC_CHANNEL=RC, BOOKS_DB_PATH=str(tmp_path / "books.db"),
                           CHANNELS_DB_PATH=str(tmp_path / "channels.db"),
                           SCREENSHOT_MODEL="m", SCREENSHOT_DAILY_MAX=10, PAPER_RUN_SECONDS=60,
                           PAPER_ALERT_ACCOUNTS=live.DEFAULT_ALERT_ACCOUNTS)


@pytest.fixture
def desk(tmp_path):
    """A T1 alert at 10:00 (SPX 7410/7430C, quotes 10:00-10:02, settles 7401) and an XSP up-turn
    that rc_fade fades at 10:25 (chain live all day)."""
    cfg = settings(tmp_path)
    cs = ChannelStore(cfg.CHANNELS_DB_PATH)
    t = at(10, 0).astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, ENTRY, read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 2), 7.20, 7.40), "schwab")
    store.add_quotes(xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE), "schwab")
    store.add_daily_bars("$XSP", BARS)
    store.add_settlement("SPX", DAY, 7401.0, "pm")
    store.add_settlement("XSP", DAY, 740.0, "pm")
    yield cfg, store
    store.conn.close()


def go(cfg, store, tg, t, sleep=lambda s: None):
    return run_once(t, cfg, store, cfg.CHANNELS_DB_PATH, tg, None, sleep=sleep)


def test_two_runs_with_unchanged_data_send_no_duplicates(desk):
    cfg, store = desk
    tg = FakeTelegram()
    n = go(cfg, store, tg, at(10, 30))
    assert n == len(tg.sent) > 0
    assert go(cfg, store, tg, at(10, 30)) == 0
    assert go(cfg, store, tg, at(10, 31)) == 0
    text = "\n".join(tg.sent)
    # follower fill: one short line (only the listed t1_follow/10k)
    assert "[t1_follow/10k] filled SPX 7410/7430C @7.20 (alert 7.30) 10:00 ET" in tg.sent
    assert "[t1_follow/unlimited]" not in text and "[t1_follow/1k]" not in text
    # rc_fade/1k's entry decision in the 6.7 format, with a Why line
    [entry] = [m for m in tg.sent if m.startswith("[rc_fade/1k] PAPER live-sized")]
    lines = entry.splitlines()
    assert lines[0] == ("[rc_fade/1k] PAPER live-sized  #rc_fade:20261204:0  XSP bear call  "
                        "exp 2026-12-04")
    assert lines[1] == "SELL 742C / BUY 743C   qty 1"
    assert lines[2].startswith("Limit credit $0.25")
    assert lines[3].startswith("Max loss $") and "collateral $75.00" in lines[3]
    assert lines[4] == ("Take profit: buy back at $0.15 · Stop: $0.50 · "
                        "Time exit: 12/04 11:25 ET")
    assert lines[5].startswith("Why: up move 2.10 from open 740.00 = 0.26x ATR 8.00")
    assert "retraced 0.40 = 0.05x ATR" in lines[5] and "short 742C >= spot" in lines[5]
    assert any(m.startswith("[rc_fade/1k] filled XSP 742/743C @0.25 10:25 ET · TP 0.15")
               for m in tg.sent)
    # unlisted accounts send nothing in real time
    for acct in ("rc_fade/10k", "rc_fade_tp30/1k", "rc_fade_hold/1k", "t1_disciplined/10k"):
        assert f"[{acct}]" not in text
    # own legs are watched with reason own:<account>, listed or not (the first account to
    # name a symbol keeps it: watch is keyed by symbol)
    rows = store.conn.execute("select symbol, reason from watch").fetchall()
    assert {r["reason"] for r in rows} == {"own:rc_fade/10k", "own:rc_fade/1k"}
    assert len(rows) == 3       # 742C, 743C, 744C
    keys = store.sent_keys("2026-12-04|")
    assert any(k.startswith("2026-12-04|rc_fade/1k|rc_fade:20261204:0|decision|") for k in keys)
    assert len(keys) == n


def test_replay_stops_15_s_before_now(desk, monkeypatch):
    cfg, store = desk
    seen = []
    real = live.replay_sections
    monkeypatch.setattr(live, "replay_sections",
                        lambda *a, **k: seen.append(k["until"]) or real(*a, **k))
    go(cfg, store, FakeTelegram(), at(10, 25, 10))
    assert seen == [at(10, 24, 55)]


def test_sends_are_spaced(desk):
    cfg, store = desk
    sleeps = []
    n = go(cfg, store, FakeTelegram(), at(10, 30), sleep=sleeps.append)
    assert n >= 3 and len(sleeps) == n - 1 and all(s >= 1.1 for s in sleeps)


def test_exits_are_sent_later_once(desk):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(10, 30))
    before = len(tg.sent)
    go(cfg, store, tg, at(11, 30))
    new = tg.sent[before:]
    assert new == ["[rc_fade/1k] time exit XSP 742/743C @0.35 11:25 ET, net P&L -$12.60"]
    assert go(cfg, store, tg, at(11, 31)) == 0


def test_a_failed_send_is_retried_and_not_marked(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 1
    assert go(cfg, store, tg, at(10, 30)) == 0       # the first send fails: stop the run
    assert store.sent_keys("2026-12-04|") == set()
    n = go(cfg, store, tg, at(10, 31))
    assert n > 0 and len(tg.sent) == n and len(store.sent_keys("2026-12-04|")) == n


def test_a_permanent_refusal_is_marked_failed_and_does_not_block(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] filled SPX 7410/7430C @7.20 (alert 7.30) 10:00 ET"}
    n = go(cfg, store, tg, at(10, 30))
    assert n > 0 and not any(m.startswith("[t1_follow/10k]") for m in tg.sent)
    failed = store.conn.execute("select key from alerts_sent where status='failed'").fetchall()
    assert len(failed) == 1 and "|t1_follow/10k|" in failed[0][0]
    assert "refused a message permanently" in caplog.text
    calls = tg.calls
    assert go(cfg, store, tg, at(10, 31)) == 0 and tg.calls == calls     # never retried


def test_unconfigured_telegram_sends_nothing_but_still_watches(desk):
    cfg, store = desk
    tg = FakeTelegram(configured=False)
    assert go(cfg, store, tg, at(10, 30)) == 0
    assert tg.sent == [] and store.sent_keys("2026-12-04|") == set()
    assert store.conn.execute("select count(*) from watch where reason like 'own:%'"
                              ).fetchone()[0] > 0


def test_final_report_and_scorecard_once(desk, tmp_path):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(16, 10))
    assert not any("scorecard" in m for m in tg.sent)
    assert go(cfg, store, tg, at(16, 17)) == 0           # between settlement and 16:20
    t0 = _time.perf_counter()
    go(cfg, store, tg, at(16, 20))
    print(f"final run_once took {_time.perf_counter() - t0:.2f}s")
    cards = [m for m in tg.sent if m.startswith("options-desk books scorecard 2026-12-04")]
    assert len(cards) == 1
    assert "[t1_follow/10k] settled SPX 7410/7430C" in "\n".join(tg.sent)  # before the card
    assert tg.sent.index(cards[0]) == len(tg.sent) - 1
    report = tmp_path / "reports" / "books-2026-12-04.md"
    assert report.exists() and "reproducible: yes" in report.read_text()
    assert (tmp_path / "reports" / "books-2026-12-04-rc_fade-10k-trades.csv").exists()
    days = {r["account"]: r for r in store.book_days(DAY)}
    assert days["t1_follow/10k"]["trades"] == 1 and days["rc_fade/10k"]["trades"] == 1
    assert days["t1_follow/10k"]["realised"] == days["t1_follow/10k"]["pnl"]
    # an unlisted account sent nothing in real time but is in the scorecard
    assert not any(m.startswith("[rc_fade/10k]") for m in tg.sent)
    assert "rc_fade/10k:" in cards[0] and "t1_follow/10k:" in cards[0]
    assert go(cfg, store, tg, at(16, 21)) == 0
    assert go(cfg, store, tg, at(18, 0)) == 0


def test_final_is_computed_once_and_retries_send_the_saved_text(desk, monkeypatch, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 10 ** 6           # Telegram down
    calls = []
    real = live.replay_sections
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: calls.append(1) or real(*a, **k))
    for m in range(20, 30):
        assert go(cfg, store, tg, at(16, m)) == 0
    assert len(calls) == 1 and store.was_sent("2026-12-04|final")
    tg.fail = 0
    n = go(cfg, store, tg, at(17, 0))
    assert len(calls) == 1 and n == len(tg.sent)
    assert tg.sent[-1].startswith("options-desk books scorecard 2026-12-04")
    assert go(cfg, store, tg, at(17, 1)) == 0


def test_final_retries_stop_at_2359_with_one_log_line(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 10 ** 6
    go(cfg, store, tg, at(16, 20))
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(23, 59)) == 0
        assert go(cfg, store, tg, at(23, 59, 30)) == 0
    tg.fail = 0
    assert go(cfg, store, tg, at(23, 59, 40)) == 0 and tg.sent == []
    assert caplog.text.count("scorecard 2026-12-04 not delivered") == 1


def test_early_close_scorecard_at_1320(tmp_path):
    cfg = settings(tmp_path)
    ChannelStore(cfg.CHANNELS_DB_PATH).conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    xmas = date(2026, 12, 24)
    assert go(cfg, store, tg, at(13, 19, day=xmas)) == 0
    assert go(cfg, store, tg, at(13, 20, day=xmas)) == 1
    assert tg.sent[0].startswith("options-desk books scorecard 2026-12-24")
    assert (tmp_path / "reports" / "books-2026-12-24.md").exists()
    assert go(cfg, store, tg, at(16, 20, day=xmas)) == 0


def test_preopen_note_once_spy_only(tmp_path):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    prev = date(2026, 12, 3)
    store.add_daily_bars("$SPX", [DailyBar(prev, 6800, 6860, 6790, 6840.0)])
    store.add_daily_bars("SPY", [DailyBar(prev, 680, 686, 679, 683.0)])
    store.add_quotes([Quote("$SPX", at(8, 59), 6850.5, 6850.5, last=6850.5),
                      Quote("SPY", at(8, 59), 684.0, 684.2)], "schwab")
    tg = FakeTelegram()
    assert go(cfg, store, tg, at(8, 59)) == 0
    assert go(cfg, store, tg, at(9, 0)) == 1
    assert go(cfg, store, tg, at(9, 1)) == 0
    assert tg.sent == ["options-desk books pre-open 2026-12-04\n"
                       "SPY 684.10 (as of 08:59 ET) vs prior close 683.00 (2026-12-03): "
                       "+1.10 (+0.16%)"]


# --- synthetic results: corrections, cap ordering, overflow ------------------------------
def _result(account, trades=(), entries=None):
    from desk.books.account import DayRecord
    from desk.books.replay import BookResult
    return BookResult(account, list(trades), [], [], DayRecord(DAY, 1000.0, 0, 0.0, 0.0, False),
                      entries=entries or {})


def _entry(short, ts):
    from desk.books.schwab import occ_schwab
    legs = ((occ_schwab("XSP", DAY, "C", short), "sell", 1),
            (occ_schwab("XSP", DAY, "C", short + 1), "buy", 1))
    return dict(ts=ts, underlying="XSP", expiry=DAY, spreads=(("C", short, short + 1),),
                legs=legs, limit=0.25, deadline=ts + timedelta(minutes=10), max_loss=77.6,
                collateral=75.0, take_profit=0.15, stop=0.5, time_exit=ts + timedelta(hours=1),
                why="synthetic")


def _fill(key, short, ts, right="C"):
    from desk.books.replay import TradeRecord
    from desk.books.schwab import occ_schwab
    legs = ((occ_schwab("SPXW", DAY, right, short), "sell", 1),
            (occ_schwab("SPXW", DAY, right, short + 20), "buy", 1))
    return TradeRecord(key, ts, 5.0, None, 5.0, "open", 0.0, False, None, legs)


def _sections(monkeypatch, holder):
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: holder["sections"])


def test_a_changed_decision_sends_one_correction(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    holder = {}
    _sections(monkeypatch, holder)
    key = "rc_fade:20261204:0"
    holder["sections"] = [("own", [], {"rc_fade/1k": _result(
        "rc_fade/1k", entries={key: _entry(742.0, at(10, 25))})}, None)]
    assert go(cfg, store, tg, at(10, 30)) == 1
    assert go(cfg, store, tg, at(10, 31)) == 0          # unchanged: nothing
    holder["sections"] = [("own", [], {"rc_fade/1k": _result(
        "rc_fade/1k", entries={key: _entry(743.0, at(10, 25))})}, None)]
    assert go(cfg, store, tg, at(10, 32)) == 1
    assert tg.sent[-1] == ("[rc_fade/1k] correction: entry #rc_fade:20261204:0 XSP bear call "
                           "exp 2026-12-04: SELL 743C / BUY 744C limit $0.25")
    assert go(cfg, store, tg, at(10, 33)) == 0          # the correction is marked
    assert len(tg.sent) == 2


def test_cap_sends_the_oldest_first_and_carries_the_overflow(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    holder = {}
    _sections(monkeypatch, holder)
    # 25 fills, listed in reverse time order, plus an unlisted account's fills
    trades = [_fill(f"T1:{i}:{i}:0", 7000 + i, at(10, 0) + timedelta(seconds=i))
              for i in reversed(range(25))]
    holder["sections"] = [("t1", [], {"t1_follow/10k": _result("t1_follow/10k", trades),
                                      "t1_follow/1k": _result("t1_follow/1k", trades)}, None)]
    assert go(cfg, store, tg, at(10, 30)) == live.MAX_PER_RUN
    assert tg.sent == [f"[t1_follow/10k] filled SPX {7000 + i}/{7020 + i}C @5.00 10:00 ET"
                       for i in range(live.MAX_PER_RUN)]
    assert go(cfg, store, tg, at(10, 31)) == 25 - live.MAX_PER_RUN
    assert tg.sent[live.MAX_PER_RUN:] == [
        f"[t1_follow/10k] filled SPX {7000 + i}/{7020 + i}C @5.00 10:00 ET"
        for i in range(live.MAX_PER_RUN, 25)]
    assert go(cfg, store, tg, at(10, 32)) == 0


@pytest.mark.parametrize("day", [date(2026, 12, 5), date(2026, 12, 25)])
def test_nothing_runs_on_a_weekend_or_holiday(tmp_path, day, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    called = []
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: called.append(1) or [])
    tg = FakeTelegram()
    for h, m in ((9, 0), (10, 0), (16, 20)):
        assert go(cfg, store, tg, at(h, m, day=day)) == 0
    assert tg.sent == [] and called == []


def test_screenshots_read_after_the_sends_at_most_10(desk, monkeypatch):
    cfg, store = desk
    import desk.books.screenshots as shots
    calls = []
    tg = FakeTelegram()
    monkeypatch.setattr(shots, "read_pending",
                        lambda *a, **k: calls.append((k, len(tg.sent))) or 1)
    run_once(at(10, 30), cfg, store, cfg.CHANNELS_DB_PATH, tg, None, sleep=lambda s: None)
    assert calls == []
    store.conn.execute("delete from alerts_sent")
    store.conn.commit()
    tg.sent.clear()
    run_once(at(10, 31), cfg, store, cfg.CHANNELS_DB_PATH, tg, object(), sleep=lambda s: None)
    assert len(calls) == 10                          # at most 10 reads, one call each
    assert all(kw["limit"] == 1 and kw["daily_max"] == 10 for kw, _ in calls)
    assert all(n == len(tg.sent) > 0 for _, n in calls)  # every alert went before the reads


def test_make_client_has_a_short_timeout(monkeypatch):
    import sys
    import types
    got = {}
    fake = types.SimpleNamespace(Anthropic=lambda **kw: got.update(kw) or "client")
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert live.make_client() == "client" and got == {"timeout": 60, "max_retries": 1}


def test_make_client_without_key_is_none(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert live.make_client() is None


def test_an_exception_in_a_run_is_logged_and_the_loop_continues(tmp_path, monkeypatch, caplog):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    calls = []

    def boom(now, *a, **k):
        calls.append(now)
        if len(calls) == 1:
            raise ValueError("secret alert text")
        if len(calls) == 2:
            import sqlite3
            raise sqlite3.OperationalError("database is locked")
        return 0
    monkeypatch.setattr(live, "run_once", boom)
    sleeps = []
    clock = iter(at(10, i) for i in range(10))
    with caplog.at_level(logging.INFO):
        assert live.main(settings=cfg, store=store, telegram=FakeTelegram(), client=None,
                         clock=lambda: next(clock), sleep=sleeps.append, runs=3) == 0
    assert len(calls) == 3 and len(sleeps) == 2
    assert "run failed: ValueError" in caplog.text and "run skipped" in caplog.text
    assert "secret alert text" not in caplog.text


def test_main_exits_2_on_a_missing_db_or_bad_settings(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    assert live.main(settings=cfg, telegram=FakeTelegram(), client=None, runs=1) == 2
    assert not (tmp_path / "books.db").exists()         # no new empty db
    import desk.books.settings as bs

    def bad():
        raise ValueError("bad")
    monkeypatch.setattr(bs, "BooksSettings", bad)
    assert live.main(runs=1) == 2


def test_paper_service_unit():
    from pathlib import Path
    root = Path(__file__).parents[2] / "deploy"
    unit = (root / "options-desk-paper.service").read_text().splitlines()
    for line in ("NoNewPrivileges=yes", "ProtectSystem=strict",
                 "ReadWritePaths=/opt/options-desk/data", "ProtectHome=yes", "PrivateTmp=yes",
                 "EnvironmentFile=/opt/options-desk/.env", "User=optionsdesk", "Nice=10",
                 "MemoryMax=300M", "Restart=on-failure", "RestartPreventExitStatus=2",
                 "ExecStart=/opt/options-desk/venv/bin/python -m desk.books.live"):
        assert line in unit, line


def test_books_telegram_settings_never_fall_back(monkeypatch):
    from desk.books.settings import BooksSettings
    for k in ("BOOKS_TELEGRAM_BOT_TOKEN", "BOOKS_TELEGRAM_CHAT_ID", "PAPER_RUN_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "v02-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "v02-chat")
    s = BooksSettings(_env_file=None)
    assert s.BOOKS_TELEGRAM_BOT_TOKEN == "" and s.BOOKS_TELEGRAM_CHAT_ID == ""
    assert s.PAPER_RUN_SECONDS == 60
    assert s.PAPER_ALERT_ACCOUNTS == "rc_fade/1k,premium/1k,t1_follow/10k,rc_follow/10k"



# --- channel faults (round 2) ------------------------------------------------------------
def _errors(caplog):
    return [r for r in caplog.records if r.levelno == logging.ERROR]


def test_a_403_on_the_first_message_marks_nothing_and_logs_one_error(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(10, 30)) == 0
        assert go(cfg, store, tg, at(10, 31)) == 0
    assert tg.calls == 2                                 # one attempt a run, then stop
    assert store.sent_keys("2026-12-04|") == set()       # nothing marked, backlog kept
    [err] = _errors(caplog)
    assert "BOOKS_TELEGRAM_CHAT_ID" in err.getMessage() and "member" in err.getMessage()
    assert "filled" not in caplog.text and "PAPER" not in caplog.text
    tg.refuse_all = None
    n = go(cfg, store, tg, at(10, 32))
    assert n > 0 and any(m.startswith("[t1_follow/10k] filled") for m in tg.sent)


def test_two_permanent_refusals_in_a_row_are_a_channel_fault(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "permanent"
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(10, 30)) == 0
    assert tg.calls == 2 and store.sent_keys("2026-12-04|") == set()
    assert len(_errors(caplog)) == 1


def test_an_isolated_permanent_refusal_is_still_marked_failed(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] filled SPX 7410/7430C @7.20 (alert 7.30) 10:00 ET"}
    assert go(cfg, store, tg, at(10, 30)) > 0
    assert len(store.sent_keys("2026-12-04|", statuses=("failed",))) == 1


def test_a_fault_during_the_final_step_leaves_the_scorecard_undelivered(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        for t in (at(16, 20), at(16, 21), at(23, 59)):
            assert go(cfg, store, tg, t) == 0
    assert not store.was_sent("2026-12-04|scorecard")
    assert store.sent_keys("2026-12-04|", statuses=("failed",)) == set()
    assert caplog.text.count("scorecard 2026-12-04 not delivered") == 1
    assert len(_errors(caplog)) == 1


def test_a_failed_outbox_row_means_the_scorecard_was_not_delivered(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] settled SPX 7410/7430C @0.00 16:15 ET, net P&L +$717.50"}
    go(cfg, store, tg, at(16, 10))
    go(cfg, store, tg, at(16, 20))
    assert any(m.startswith("options-desk books scorecard") for m in tg.sent)
    assert not store.was_sent("2026-12-04|scorecard")
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(23, 59))
    assert "scorecard 2026-12-04 not delivered: 1 final messages unsent" in caplog.text


def test_screenshot_reads_stop_after_90_s_of_the_run(desk, monkeypatch):
    cfg, store = desk
    import desk.books.screenshots as shots
    clock = {"t": 1000.0}
    monkeypatch.setattr(live._time, "monotonic", lambda: clock["t"])
    calls = []

    def read(*a, **k):
        calls.append(k["limit"])
        k["counts"]["sent"] = 1
        clock["t"] += 40.0          # each read takes 40 s
        return 1
    monkeypatch.setattr(shots, "read_pending", read)
    run_once(at(10, 30), cfg, store, cfg.CHANNELS_DB_PATH, FakeTelegram(), object(),
             sleep=lambda s: None)
    assert calls == [1, 1, 1]       # starts at 0, 40, 80 s; none at 120 s


def test_unknown_alert_account_names_warn_at_startup(tmp_path, caplog):
    cfg = settings(tmp_path)
    cfg.PAPER_ALERT_ACCOUNTS = "rc_fade/1k,rc-fade/1k,t1_follow/10k"
    BooksStore(cfg.BOOKS_DB_PATH).conn.close()
    with caplog.at_level(logging.WARNING):
        assert live.main(settings=cfg, telegram=FakeTelegram(), client=None, runs=1,
                         clock=lambda: at(12, 0, day=date(2026, 12, 5))) == 0
    assert caplog.text.count("matches no account") == 1 and "'rc-fade/1k'" in caplog.text


def test_first_run_of_a_session_day_warns_when_the_previous_day_has_no_book_days(tmp_path, caplog):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(8, 0))
        go(cfg, store, tg, at(8, 1))
    assert caplog.text.count("no book_days rows for 2026-12-03") == 1
    caplog.clear()
    store.put_book_days([dict(account="t1_follow/10k", day=DAY, pnl=0.0, trades=0, wins=0,
                              losses=0, worst_loss=0.0, breach=0)])
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(8, 0, day=date(2026, 12, 7)))       # Monday: prev is Fri 12-04
    assert "no book_days rows" not in caplog.text
