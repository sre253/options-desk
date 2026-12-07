import io
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from PIL import Image

from desk.books import card
from desk.books.store import BooksStore
from desk.books.telegram import OK, BooksTelegram

ET = ZoneInfo("America/New_York")
D1, D2 = date(2026, 12, 3), date(2026, 12, 4)


def row(account, day, realised, trades, marked=0.0):
    return dict(account=account, day=day, pnl=realised + marked, realised=realised, marked=marked,
                trades=trades, wins=0, losses=0, worst_loss=0.0, breach=0)


def trade(entry, exit_, pnl, closed=True):
    leg = "SPXW  261204P07300000"
    return SimpleNamespace(key="k", entry=entry, exit=exit_ if closed else None, pnl=pnl,
                           opened_at=datetime(2026, 12, 4, 10, 0, tzinfo=ET),
                           closed_at=datetime(2026, 12, 4, 12, 0, tzinfo=ET) if closed else None,
                           legs=((leg, "sell", 1), ("SPXW  261204P07285000", "buy", 1)))


def test_series_10k_only_cumulative():
    st = BooksStore(":memory:")
    st.put_book_days([row("rc_follow/10k", D1, -100.0, 2), row("rc_follow/10k", D2, 50.0, 1, -5.0),
                      row("rc_follow/1k", D2, 9.0, 1), row("old/10k", D1, 1.0, 1)])
    assert card.series(st, D2) == {"rc_follow/10k": [("2026-12-03", -100.0), ("2026-12-04", -55.0)]}


def test_render_png_with_more_than_twelve_trades():
    sections = [(None, None, {"rc_follow/10k": SimpleNamespace(trades=[trade(6.2, 5.1, 110.0)] * 13
                                                              + [trade(5.0, None, -20.0, False)]),
                              "rc_follow/1k": SimpleNamespace(trades=[trade(1, 1, 1)])}, None)]
    rows = card.trades_of(sections, D2)
    assert len(rows) == 14 and rows[0]["spread"] == "SPX 7300/7285P" and rows[-1]["closed"] is None
    png = card.render(D2, {"rc_follow/10k": [("2026-12-04", 90.0)]}, rows)
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG" and img.width == card.W
    assert card.render(D2, {}, [])          # an empty day still draws


class Http:
    def __init__(self):
        self.calls = []

    def post(self, url, timeout=None, **kw):
        self.calls.append((url, kw))
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True})


def test_deliver_photo_is_multipart_send_photo():
    h = Http()
    assert BooksTelegram("T", "-5", h).deliver_photo(b"png") == OK
    url, kw = h.calls[0]
    assert url.endswith("/sendPhoto") and kw["data"]["chat_id"] == "-5"
    assert kw["files"]["photo"][1] == b"png"
