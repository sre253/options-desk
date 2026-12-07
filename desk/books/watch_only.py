"""Watch-only single-option alerts (owner, 2026-12-07): MK-style "buy TICKER 650C at 15 for 12/9
Targets $18/21/28 SL 8" alerts on the RC channel are RECORDED, never traded. The recorder watches the
named contract (and the stock) so its real bid/ask can be studied until RC access ends. Nothing in
the books reads these; desk.alerts_rc.parse does not return them."""
import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from desk.books.calendar import is_session

ET = ZoneInfo("America/New_York")
WATCH_ONLY_UNTIL = date(2026, 12, 17)       # last day an alert is added (RC access ends)

_RX = re.compile(
    r"\bbuy\W+([A-Z]{1,5})\s+(\d+(?:\.\d+)?)\s*([CP])\s+at\W+(\d*\.?\d+)\W+for\W+(\d{1,2})/(\d{1,2})"
    r"\W+targets?\W*\$?\s*([\d./\s$]+?)\s*SL\W*\$?\s*(\d*\.?\d+)", re.I)


@dataclass(frozen=True)
class SingleOption:
    ticker: str
    strike: float
    right: str
    price: float
    expiry: date
    targets: tuple[float, ...]
    stop: float


def parse_single_options(text: str, posted_at: datetime) -> list[SingleOption]:
    """Single-option buy alerts with targets and a stop. The written M/D is read in the posted
    year (next year if the month is earlier than the posting month); a date that is not a
    session day, or before the posted ET date, is dropped."""
    posted = posted_at.astimezone(ET).date()
    out = []
    for m in _RX.finditer((text or "")[:4000].replace("\xa0", " ")):
        month, day = int(m.group(5)), int(m.group(6))
        year = posted.year + (1 if month < posted.month else 0)
        try:
            expiry = date(year, month, day)
        except ValueError:
            continue
        if expiry < posted or not is_session(expiry):
            continue
        targets = tuple(float(x) for x in re.findall(r"\d*\.?\d+", m.group(7)))
        out.append(SingleOption(m.group(1).upper(), float(m.group(2)), m.group(3).upper(),
                                float(m.group(4)), expiry, targets, float(m.group(8))))
    return out
