"""Economic event calendar and NYSE session calendar."""
import csv
from dataclasses import dataclass
from datetime import date, time, timedelta
from pathlib import Path
from typing import Literal

EVENTS_CSV = Path(__file__).parent / "data" / "events.csv"

# NYSE full-day holidays and 1:00 p.m. ET early closes, from https://www.nyse.com/trade/hours-calendars
NYSE_HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
)}
NYSE_EARLY_CLOSES = {date.fromisoformat(d) for d in (
    "2026-11-27", "2026-12-24", "2027-11-26",
)}


@dataclass(frozen=True)
class Event:
    day: date
    time_et: time
    kind: Literal["FOMC", "CPI", "NFP", "PCE", "GDP"]


def load_events(path=None) -> list[Event]:
    p = Path(path) if path else EVENTS_CSV
    with open(p, newline="") as f:
        rows = csv.DictReader(r for r in f if r.strip() and not r.lstrip().startswith("#"))
        return [Event(date.fromisoformat(r["date"]), time.fromisoformat(r["time_et"]), r["kind"])
                for r in rows]


def events_on(day: date, events: list[Event]) -> list[Event]:
    return [e for e in events if e.day == day]


def is_session(day: date) -> bool:
    return day.weekday() < 5 and day not in NYSE_HOLIDAYS


def early_close(day: date) -> time | None:
    return time(13, 0) if day in NYSE_EARLY_CLOSES else None


def next_session(day: date) -> date:
    d = day + timedelta(days=1)
    while not is_session(d):
        d += timedelta(days=1)
    return d
