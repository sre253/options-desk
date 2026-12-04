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
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 2), 7.20, 7.40), "schwab")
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
    assert "R50" in text
    # t1_follow sold at the bid 7.20 against the alert's 7.30; rc_follow 7.20 against 7.50
    assert "| t1_follow/unlimited | 1 | -0.10 | -10.00 |" in text
    assert "| rc_follow/unlimited | 1 | -0.30 | -30.00 |" in text
    assert "collect" not in text and "Sell SPX" not in text
    for acct in ("t1_follow-unlimited", "rc_follow-unlimited", "rc_disciplined-1k"):
        assert (tmp_path / "rep" / f"b-{acct}-trades.csv").exists()
        assert (tmp_path / "rep" / f"b-{acct}-equity.csv").exists()
    with (tmp_path / "rep" / "b-rc_follow-unlimited-trades.csv").open() as fh:
        [row] = list(csv.DictReader(fh))
    assert float(row["entry"]) == pytest.approx(7.20)
    assert float(row["alert_price"]) == pytest.approx(7.50)


def test_report_channels_option_selects_channels(tmp_path, monkeypatch):
    cdb, bdb = _dbs(tmp_path, monkeypatch)
    out = tmp_path / "rep" / "b.md"
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(out), "--channels", "rc"]) == 0
    text = out.read_text()
    assert "## Channel rc" in text and "## Channel t1" not in text
    assert not (tmp_path / "rep" / "b-t1_follow-unlimited-trades.csv").exists()
