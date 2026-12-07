"""End-of-day trade card: one PNG for the phone (owner, 2026-12-07; design
docs/superpowers/specs/2026-12-07-eod-trade-card-design.md). Cumulative P&L lines of the 10k books
from book_days, then a card per trade of the day (closed today, opened today, carried overnight).
Pillow only (no matplotlib on the droplet); the bundled FreeType font."""
from __future__ import annotations

import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from desk.books.scorecard import MAIN, header, money

ET = ZoneInfo("America/New_York")
W = 1080
PAD = 48
MAX_LINES = 6
MAX_CARDS = 12
BG, FG, MUTED, GRID = (255, 255, 255), (20, 20, 20), (120, 120, 120), (230, 230, 230)
GREEN, RED, GREY = (0, 160, 90), (220, 50, 50), (140, 140, 140)
CARD_BG = {GREEN: (232, 247, 239), RED: (252, 235, 235), GREY: (242, 242, 242)}


def _font(size: int):
    return ImageFont.load_default(size=size)


def _book(account: str) -> str:
    return account.split("/")[0]


def series(store, day: date) -> dict[str, list[tuple[str, float]]]:
    """10k account -> [(day, cumulative realised + marked P&L)] up to `day`, for accounts with a
    row on `day`; at most MAX_LINES, those with the most trades first."""
    by: dict[str, list[dict]] = {}
    for r in store.book_days(day):
        if r["account"].endswith("/" + MAIN):
            by.setdefault(r["account"], []).append(r)
    by = {a: rs for a, rs in by.items() if rs[-1]["day"] == day.isoformat()}
    busy = sorted(by, key=lambda a: (-sum(r["trades"] or 0 for r in by[a]), a))
    out = {}
    for a in busy[:MAX_LINES]:
        cum, pts = 0.0, []
        for r in by[a]:
            cum += float(r.get("realised") if r.get("realised") is not None else r["pnl"] or 0.0)
            cum += float(r.get("marked") or 0.0)
            pts.append((r["day"], round(cum, 2)))
        out[a] = pts
    return out


def trades_of(sections, day: date) -> list[dict]:
    """The day's trades of the 10k books, as card rows: closed first (by close time), then open."""
    from desk.books.live import spread_text
    rows = []
    for _, _, res, _ in sections:
        for account, r in sorted(res.items()):
            if not account.endswith("/" + MAIN):
                continue
            for t in r.trades:
                rows.append(dict(account=account, spread=spread_text(t.legs, str(t.key)),
                                 entry=t.entry, exit=t.exit, opened=t.opened_at,
                                 closed=t.closed_at, pnl=t.pnl))
    far = datetime.max.replace(tzinfo=ET)
    rows.sort(key=lambda x: (x["closed"] is None, x["closed"] or far, x["opened"]))
    return rows


def _when(ts: datetime | None, day: date) -> str:
    if ts is None:
        return "open"
    t = ts.astimezone(ET)
    return f"{t:%H:%M}" if t.date() == day else f"{t:%a} {t:%H:%M}"


def _colour(row: dict):
    if row["closed"] is None or row["pnl"] is None:
        return GREY
    return GREEN if row["pnl"] >= 0 else RED


def _spark(d, vals: list[float], x: int, y: int, w: int, h: int, colour) -> None:
    """A small line on its own scale, with a dotted zero line when zero is in range."""
    vals = [0.0] + vals                  # every book starts at zero on its first day
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    def py(v):
        return y + h - h * (v - lo) / (hi - lo)
    if lo <= 0 <= hi:
        for xx in range(x, x + w, 16):
            d.line([(xx, py(0)), (xx + 8, py(0))], fill=GRID, width=3)
    xy = [(x + w * i / (len(vals) - 1), py(v)) for i, v in enumerate(vals)]
    d.line(xy, fill=colour, width=6, joint="curve")
    ex, ey = xy[-1]
    d.ellipse([ex - 8, ey - 8, ex + 8, ey + 8], fill=colour)


def render(day: date, lines: dict, trades: list[dict]) -> bytes:
    """The PNG bytes."""
    f_title, f_big, f_mid, f_small = _font(60), _font(46), _font(38), _font(32)
    shown = trades[:MAX_CARDS]
    row_h = 86
    card_h = 190
    h = (PAD + 90 + (row_h * len(lines) + 40 if lines else 0) + 70
         + max(1, len(shown)) * (card_h + 20) + (60 if len(trades) > len(shown) else 0) + PAD)
    img = Image.new("RGB", (W, h), BG)
    d = ImageDraw.Draw(img)
    y = PAD
    d.text((PAD, y), header(day).replace("📊 ", ""), font=f_title, fill=FG)
    y += 100
    for a, pts in lines.items():         # one row per book: name, own-scale sparkline, total
        v = pts[-1][1]
        c = GREEN if v >= 0 else RED
        d.text((PAD, y + 14), _book(a), font=f_mid, fill=FG)
        _spark(d, [x for _, x in pts], 470, y + 12, 250, row_h - 30, c)
        t = money(v)
        d.text((W - PAD - d.textlength(t, font=f_mid), y + 14), t, font=f_mid, fill=c)
        y += row_h
    if lines:
        y += 40
    d.text((PAD, y), "TRADES", font=f_mid, fill=MUTED)
    y += 70
    if not shown:
        d.text((PAD, y), "No trades today", font=f_mid, fill=MUTED)
    for row in shown:
        c = _colour(row)
        d.rounded_rectangle([PAD, y, W - PAD, y + card_h], radius=28, fill=CARD_BG[c])
        d.rectangle([PAD, y + 20, PAD + 10, y + card_h - 20], fill=c)
        lx = PAD + 40
        d.text((lx, y + 18), row["spread"], font=f_big, fill=FG)
        b = _book(row["account"])
        d.text((W - PAD - 30 - d.textlength(b, font=f_small), y + 28), b, font=f_small, fill=MUTED)
        out = "open" if row["closed"] is None else f"out {row['exit']:.2f}"
        d.text((lx, y + 80), f"in {row['entry']:.2f}  ·  {out}", font=f_mid, fill=FG)
        d.text((lx, y + 132), f"{_when(row['opened'], day)} - {_when(row['closed'], day)}",
               font=f_small, fill=MUTED)
        p = "no mark" if row["pnl"] is None else money(row["pnl"])
        if row["closed"] is None and row["pnl"] is not None:
            p += " open"
        d.text((W - PAD - 30 - d.textlength(p, font=f_big), y + 112), p, font=f_big, fill=c)
        y += card_h + 20
    if len(trades) > len(shown):
        d.text((PAD, y), f"+{len(trades) - len(shown)} more in the report", font=f_small,
               fill=MUTED)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def build_png(store, day: date, sections) -> bytes:
    return render(day, series(store, day), trades_of(sections, day))
