import csv
from datetime import timezone

import pytest

from desk.books.report import make_books, main
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from tests.books.test_followers import at, spread

T1, RC = "T1test", "RCtest"


def test_make_books_names_each_channel():
    assert [b.account_name for b in make_books("t1")] == [
        "t1_follow/unlimited", "t1_follow/10k", "t1_follow/1k",
        "t1_disciplined/10k", "t1_disciplined/1k"]
    assert [b.account_name for b in make_books("rc")] == [
        "rc_follow/unlimited", "rc_follow/10k", "rc_follow/1k",
        "rc_disciplined/10k", "rc_disciplined/1k"]


def _dbs(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLLOW_CHANNEL", T1)
    monkeypatch.setenv("RC_CHANNEL", RC)
    cdb, bdb = str(tmp_path / "channels.db"), str(tmp_path / "books.db")
    cs = ChannelStore(cdb)
    t = at(10, 0).astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, "Sell SPX 7410C n Buy 7430C n collect $730 for today",
                  read_at=t.isoformat())
    t2 = at(10, 0, 30).astimezone(timezone.utc)
    cs.save_event(RC, 5, "new", t2, "Sell SPX 7410C n Buy 7430C n collect $750 for today",
                  read_at=t2.isoformat())
    cs.conn.close()
    store = BooksStore(bdb)
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 6), 7.30, 7.40), "schwab")
    store.add_settlement("SPX", at(10, 0).date(), 7401.0, "pm")
    store.conn.close()
    return cdb, bdb


def test_report_has_a_section_per_channel_with_alert_price_and_slippage(tmp_path, monkeypatch):
    cdb, bdb = _dbs(tmp_path, monkeypatch)
    out = tmp_path / "rep" / "b.md"
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(out)]) == 0
    text = out.read_text()
    assert "## Channel t1" in text and "## Channel rc" in text
    assert "### Attribution t1_follow/10k vs t1_disciplined/10k" in text
    assert "### Attribution rc_follow/10k vs rc_disciplined/10k" in text
    assert "Ruling (owner, 2026-12-06" in text and "limit at exactly the alert" in text
    # t1_follow filled at the posted 7.30; rc_follow's 7.50 never filled in the 5 min, so it
    # took the 7.30 market (within 0.25 of 7.50) after the wait
    assert "| t1_follow/unlimited | 1 | 0.00 | 0.00 |" in text
    assert "| rc_follow/unlimited | 1 | -0.20 | -20.00 |" in text
    assert "collect" not in text and "Sell SPX" not in text
    for acct in ("t1_follow-unlimited", "rc_follow-unlimited", "rc_disciplined-1k"):
        assert (tmp_path / "rep" / f"b-{acct}-trades.csv").exists()
        assert (tmp_path / "rep" / f"b-{acct}-equity.csv").exists()
    with (tmp_path / "rep" / "b-rc_follow-unlimited-trades.csv").open() as fh:
        [row] = list(csv.DictReader(fh))
    assert float(row["entry"]) == pytest.approx(7.30)
    assert float(row["alert_price"]) == pytest.approx(7.50)


def test_report_channels_option_selects_channels(tmp_path, monkeypatch):
    cdb, bdb = _dbs(tmp_path, monkeypatch)
    out = tmp_path / "rep" / "b.md"
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(out), "--channels", "rc"]) == 0
    text = out.read_text()
    assert "## Channel rc" in text and "## Channel t1" not in text
    assert not (tmp_path / "rep" / "b-t1_follow-unlimited-trades.csv").exists()


def test_report_releases_each_channels_quote_source_before_the_next(tmp_path, monkeypatch):
    import gc
    import weakref
    import desk.books.report as report
    cdb, bdb = _dbs(tmp_path, monkeypatch)
    refs, alive_at_load = [], []
    real = report.load_replay_input

    def spy(*a, **k):
        gc.collect()
        alive_at_load.append([r() is not None for r in refs])
        inp = real(*a, **k)
        refs.append(weakref.ref(inp.quotes))
        return inp
    monkeypatch.setattr(report, "load_replay_input", spy)
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(tmp_path / "b.md")]) == 0
    # each source is gone before the next loads (t1, rc, then the own books)
    assert alive_at_load == [[], [False], [False, False]]


def test_report_counts_follow_fills_at_a_non_positive_credit(tmp_path, monkeypatch):
    from desk.books.followers import FollowBook
    from desk.books.replay import ListQuoteSource, ReplayInput
    from desk.books.report import build_report
    from tests.books.test_followers import DAY, ev, run
    # the posted 0.10 never fills; after the wait the -0.05 market is within 0.25 of it
    quotes = spread(7410, 7430, at(10, 0), at(10, 6), -0.05, 0.10)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $10 for today", at(10, 0))]
    res = run(events, quotes, [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.entry == pytest.approx(-0.05)
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {})
    text = build_report(DAY, inp, res, True)
    assert "non-positive entries" in text
    r = res["t1_follow/unlimited"]
    stale = sum(1 for p in r.equity if p.stale)
    assert f"| t1_follow/unlimited | 1 | {stale} | {len(r.equity)} | 1 |" in text


def test_own_section_separates_marked_open_trades_from_realised_pnl():
    from datetime import date as _date

    from desk.books.account import DayRecord
    from desk.books.replay import BookResult, TradeRecord
    from desk.books.report import render
    day = _date(2026, 12, 4)
    closed = TradeRecord("rc_fade:20261204:0", at(10, 25), 0.50, at(11, 25), 0.30,
                         "take_profit", 17.40, False)
    still = TradeRecord("rc_fade:20261204:1", at(15, 0), 0.50, None, 0.70, "open", -21.30,
                        False)
    rec = DayRecord(day, 10000.0, 0, -21.30, -21.30, False)
    res = {"rc_fade/10k": BookResult("rc_fade/10k", [closed, still], [], [], rec)}
    text = render(day, [("own", [], res, True)])
    assert "| rc_fade/10k | 2 | 1 | 17.40 | 1 | -21.30 |" in text
    realised = text[text.index("### Trades (realised)"):text.index("### Open at replay end")]
    marked = text[text.index("### Open at replay end"):text.index("### Decisions")]
    assert "rc_fade:20261204:0" in realised and "rc_fade:20261204:1" not in realised
    assert "| rc_fade/10k | rc_fade:20261204:1 |" in marked and "-21.30" in marked


def test_premium_note_states_governor_effects_of_the_carry():
    from desk.books.report import PREMIUM_NOTE
    assert "position_open" in PREMIUM_NOTE and "open-risk cap" in PREMIUM_NOTE
    assert "daily-cap reserve" in PREMIUM_NOTE and "carried into the next session" in PREMIUM_NOTE
