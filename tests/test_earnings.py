from datetime import date

from desk.earnings import load, next_inside


def test_load_groups_dates_by_symbol(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("symbol,date\nAAPL,2026-10-30\naapl,2027-01-28\nNVDA,2026-11-19\nbad,row\n")
    assert load(str(p)) == {"AAPL": [date(2026, 10, 30), date(2027, 1, 28)],
                            "NVDA": [date(2026, 11, 19)]}


def test_missing_file_means_no_dates(tmp_path):
    assert load(str(tmp_path / "nope.csv")) == {}


def test_next_inside_is_first_report_from_today_through_expiry():
    days = [date(2026, 10, 30), date(2026, 11, 19), date(2027, 2, 1)]
    assert next_inside(days, date(2026, 11, 17), date(2026, 12, 24)) == date(2026, 11, 19)
    assert next_inside(days, date(2026, 11, 20), date(2026, 12, 24)) is None
    assert next_inside(days, date(2026, 11, 19), date(2026, 11, 19)) == date(2026, 11, 19)
    assert next_inside([], date(2026, 11, 17), date(2026, 12, 24)) is None
