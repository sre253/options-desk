import shutil
import subprocess
from datetime import date, time

import pytest

from desk.books.calendar import (early_close, events_on, is_session, load_events,
                                 next_session)
from desk.books.costs import commission
from desk.books.settings import BooksSettings


def test_settings_defaults(monkeypatch):
    for k in ("BOOKS_DB_PATH", "QUOTE_POLL_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    s = BooksSettings(_env_file=None)
    assert s.BOOKS_DB_PATH == "data/books.db"
    assert s.QUOTE_POLL_SECONDS == 3.0


def test_commission_spxw_two_legs():
    assert commission("SPXW", 1, 2) == round(2 * (0.65 + 0.60), 2) == 2.50


def test_commission_xsp():
    assert commission("XSP", 1, 2) == 1.30


def test_events_on_fomc_day(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("date,time_et,kind\n2026-12-16,14:00,FOMC\n")
    evs = events_on(date(2026, 12, 16), load_events(p))
    assert [(e.kind, e.time_et) for e in evs] == [("FOMC", time(14, 0))]


def test_commission_ndxp_and_rutw():
    assert commission("NDXP", 1, 2) == round(2 * (0.65 + 0.75), 2)
    assert commission("RUTW", 1, 2) == round(2 * (0.65 + 0.18), 2)


def test_default_events_file_ships():
    assert load_events()


@pytest.mark.skipif(shutil.which("git") is None, reason="git unavailable")
def test_events_csv_is_tracked():
    from desk.books.calendar import EVENTS_CSV
    r = subprocess.run(["git", "ls-files", "--error-unmatch", EVENTS_CSV.name],
                       cwd=EVENTS_CSV.parent, capture_output=True)
    assert r.returncode == 0, "events.csv is untracked/ignored; git archive deploys would miss it"


def test_is_session_christmas_and_weekend():
    assert is_session(date(2026, 12, 25)) is False
    assert is_session(date(2026, 12, 26)) is False
    assert is_session(date(2026, 12, 28)) is True


def test_next_session_skips_holiday():
    assert next_session(date(2026, 12, 24)) == date(2026, 12, 28)


def test_early_close_christmas_eve():
    assert early_close(date(2026, 12, 24)) == time(13, 0)
    assert early_close(date(2026, 12, 23)) is None
