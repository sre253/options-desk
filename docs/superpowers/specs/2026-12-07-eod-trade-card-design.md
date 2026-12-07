# End-of-day trade card (picture in Telegram) - short design

Approved by the owner 2026-12-07 ("EOD telegram will do for now", then "Yes" to the mockup).

**Why:** the owner wants to see the day's trades visually on the iPhone, "similar to Robinhood",
once each evening. A web page (any-time view) was offered and deferred.

**What:** one PNG sent right after the text scorecard, to the same chats (main; own when on).
- Header: "Books · Fri Dec 4".
- P&L chart: cumulative P&L (realised + marked, from book_days) of each 10k book since its first
  day, one coloured line per book, legend with the latest value. At most 6 books (most trades).
- Trade cards for the 10k books: trades closed today, trades opened today, positions carried
  overnight. Each card: spread (e.g. "SPX 7290/7275P"), book, "in 6.20 -> out 5.10", ET times,
  dollar P&L; green win, red loss, grey still open (marked). At most 12 cards; "+N more" below.
- No per-trade price chart (deferred: memory on the droplet).

**Constraints:** droplet ~55 MB free and no matplotlib: draw with Pillow only (already installed),
its bundled FreeType font. Paper runner MemoryMax 300M. Never block the text scorecard: if the
picture fails it is logged (exception type only) and skipped. Sent once (outbox key per chat).

**Approaches:** (1) Pillow drawing - chosen (no new dependency, small memory); (2) matplotlib -
not installed on the droplet, ~60-80 MB to import; (3) web page / Telegram Mini App - deferred.

**Left to the builder:** colours, exact sizes, how the PNG travels through the outbox.
