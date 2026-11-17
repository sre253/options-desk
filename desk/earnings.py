"""Earnings report dates from a `symbol,date` CSV (scripts/fetch_earnings.py). Tags, never blocks."""
import csv
import logging
from datetime import date

log = logging.getLogger(__name__)


def load(path: str) -> dict[str, list[date]]:
    """Sorted report dates per symbol; {} when the file is missing (nothing gets tagged)."""
    out: dict[str, set[date]] = {}
    try:
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                try:
                    d = date.fromisoformat((row.get("date") or "").strip())
                except ValueError:
                    continue
                sym = (row.get("symbol") or "").strip().upper()
                if sym:
                    out.setdefault(sym, set()).add(d)
    except FileNotFoundError:
        log.warning("earnings file %s missing: no earnings-play tags", path)
        return {}
    return {s: sorted(ds) for s, ds in out.items()}


def next_inside(days: list[date], today: date, expiry: date) -> date | None:
    """First report date in [today, expiry], i.e. one the trade would be held through."""
    return next((d for d in days if today <= d <= expiry), None)
