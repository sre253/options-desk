# Books Milestone 2: our own books on paper before RC ends — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Get `rc_fade` and `premium` running on paper every session from about Dec 8, sending Telegram alerts and a daily scorecard against `t1_follow` and `rc_follow`. Fix the follow books' known replay errors first so the yardstick is honest.

**Architecture:**
- The recorder adds daily bars and the wider chains the own books need. The channel reader saves screenshots, and Claude reads them so exits can be linked.
- The replay loads quotes per symbol on demand, which fits the droplet's memory.
- A new `options-desk-paper` service re-runs today's replay up to "now" every 60 s. It is deterministic, using the same code as the report. It sends a Telegram message for every new decision, and at 16:20 ET writes the report and the scorecard.

**Tech Stack:**
- Python 3.12, sqlite3, pydantic-settings, Telethon (the channel reader only)
- `anthropic` SDK 2.16 (`llm` extra), used for screenshots
- `requests` for the Schwab and Telegram HTTP calls
- pytest

**Spec:** `docs/superpowers/specs/2026-12-02-multi-book-desk-design.md`, especially §6.2 (books), §6.3 (sizing), §6.4 (sim), §6.5 (governor), §6.7 (alerts) and §6.8 (scorecard). Owner decisions from Dec 3, which are recorded as rulings in Task 0, override the spec where they differ.

## Global Constraints

- **Paper only.** No order endpoint is called anywhere. The books never touch v0.2's Alpaca account, `desk.db`, or v0.2's `TELEGRAM_*` settings (§6.7).
- **Account variants** (§6.3) are fixed in `desk/books/account.py` `VARIANTS`:
  - 10k: per trade 200, daily 500, open risk 3000
  - 1k: per trade 100, daily 100, open risk 300
  - Always 1 contract, no multipliers.
- **Fills use `desk/books/sim.py` only.** A fill needs a live quote on every leg: seen within 5 s, and observed at least 2 s after submission. Entry deadlines are 10 minutes (§6.4).
- **Logging and storage of channel content:**
  - Never log message text.
  - No real channel text or screenshots in the repo, tests, commits or reports.
  - Test fixtures are synthetic.
- **Secrets:**
  - Secrets live only in `/opt/options-desk/.env` and are never read or printed by tooling.
  - Settings `BOOKS_TELEGRAM_BOT_TOKEN` and `BOOKS_TELEGRAM_CHAT_ID`. If either is missing: log and don't send.
- **Droplet limits:** 1 vCPU and about 1 GB RAM, of which about 150 MB is free. The paper service runs with `Nice=10` and `MemoryMax=300M`.
- **Deploys** go over ssh with `git archive` (never GitHub), after backups and `scripts/smoke.py`. Restart only the unit named in the task. Never restart v0.2's `options-desk`.
- **Parameter freeze (§7):** each own-book variant's parameters are frozen at its first forward session. Tuning means comparing the pre-registered variants in this plan side by side, never editing a running variant's numbers.
- **Commits** end with the session trailer lines. Tests run with `.venv/bin/python -m pytest -q`.

## Review Focus

1. **A full day of chain data replayed on the droplet must not run out of memory.** Lazy per-symbol loading: Task 5 has a test asserting that only requested symbols load.
2. **Overnight index "last" prices are stale.** Own books must never trigger or enter outside regular hours (Tasks 7 and 8).
3. **A missing or stale chain quote at decision time** means no entry, logged with its reason, never a fill at a made-up price (Tasks 7 and 8).
4. **The live re-run must never send the same Telegram message twice,** and a Telegram failure must never stop the runner (Task 9).
5. **Early-close days** (Dec 24, 13:00 ET close): the 0DTE cutoff, the time exits and the 16:20 report time must move with the close (Tasks 7, 8 and 9).

---

### Task 0: Record the owner's Dec 3 decisions in the spec

**Files:** Modify `docs/superpowers/specs/2026-12-02-multi-book-desk-design.md` (§6.2, §6.4, §8).

- [ ] Add these rulings, each one line, dated 2026-12-03:
  - **R50:** `t1_follow`/`rc_follow` sell at the market. The entry limit is the natural credit (combo bid) of the first leg-complete live quote observed at least 2 s after receipt. The alert's own credit is kept for reporting as `alert_price`.
  - **R51:** a generic exit ("take gains" with no strikes or side) links only to the spreads named in a screenshot from the same channel, posted within ±120 s. Otherwise it is `exit_unlinked`. The latest-trade inference is removed.
  - **R52:** a conditional exit ("when/if/once you see … in gains, book …") is not an exit.
  - **R53:** `rc_fade` trades XSP. An SPX 5-wide at-the-money spread exceeds the $200 per-trade cap. Width 2 on 10k, 1 on 1k.
  - **R54:** `premium` trades XSP and SPY, width 2 on 10k and 1 on 1k. It is evaluated every 30 min from 10:00 to 15:00 ET.
  - **R55:** the paper runner re-runs today's replay to "now" every 60 s, rather than keeping a long-lived incremental engine.
  - **R56:** the pre-registered tuning variants listed in Tasks 7 and 8.
- [ ] Update §8: milestone 2 dates are Dec 4–8, and own books start their forward sessions on Dec 8.
- [ ] Commit `docs(spec): owner decisions R50-R56 for milestone 2`.

### Task 1: Recorder: daily bars and chain sizes for the own books (deploy before the Dec 4 open)

**Files:**
- Modify `desk/books/recorder.py` (CHAIN), `desk/books/schwab.py`, `desk/books/store.py`, `desk/books/model.py`
- Test `tests/books/test_recorder.py`, `tests/books/test_schwab.py`, `tests/books/test_store.py`

**Interfaces:**
- Produces:
  - `model.DailyBar(day: date, open: float, high: float, low: float, close: float)` (frozen)
  - `SchwabData.daily_bars(symbol: str, years: int = 2) -> list[DailyBar] | None`
  - `BooksStore.add_daily_bars(symbol: str, bars: list[DailyBar]) -> int`
  - `BooksStore.daily_bars(symbol: str, before: date, n: int) -> list[DailyBar]` (oldest first, `day < before`)

Steps:
- [ ] **Chain sizes.** Change `CHAIN` to `{"SPX": (5, 150, 5), "XSP": (1, 20, 5), "SPY": (1, 20, 5)}`. Update the `chain_symbols` tests: XSP at 740.4 gives 41 strikes × 5 expiries × 2 = 410.
- [ ] **Store tests.** Test `test_daily_bars_roundtrip`: insert 3 bars, then `daily_bars("$XSP", date(2026,12,4), 2)` returns the 2 latest before Dec 4, oldest first. Re-inserting the same day doesn't duplicate.
- [ ] **Schwab daily bars.** Test `test_daily_bars_parses_candles`: a fake `GET /pricehistory` with params `{"symbol": "$XSP", "periodType": "year", "period": 2, "frequencyType": "daily", "frequency": 1}` returns `{"candles": [{"open":1,"high":2,"low":0.5,"close":1.5,"datetime": <ms of 2026-12-02 00:00 ET>}]}`. That gives `[DailyBar(date(2026,12,2),1,2,0.5,1.5)]`. An HTTP error gives None.
- [ ] **Store implementation.** Table `daily_bars(symbol text, day text, open real, high real, low real, close real, primary key(symbol, day))`. Create it in `_migrate`. Insert with `insert or replace`.
- [ ] **Recorder fetch.** For `$SPX`, `$XSP` and `SPY`, the recorder fetches daily bars:
  - on the first poll of a process
  - again once per session day after 16:20 ET
  - and records the event `daily_bars` with the count, or `daily_bars_gap` with `last_error`
- [ ] **Recorder tests.** Fetched once on start and once after 16:20, not every poll. A failure records `daily_bars_gap` and doesn't block quotes.
- [ ] Run the full suite, then commit `feat(books): daily bars and wider XSP/SPY chains`.
- [ ] **Deploy** (owner-authorised recorder change of 2026-12-03): back up, deploy, smoke test, restart `options-desk-books` only. Then verify the `daily_bars` rows for the 3 symbols and the chain row counts.

### Task 2: Channel reader saves screenshots

**Files:**
- Modify `desk/channels.py`, `desk/config.py` (`ChannelSettings`)
- Test `tests/test_channels.py`

**Interfaces:**
- Produces: table `channel_media(id integer primary key, channel text, message_id integer, posted_at text, read_at text, path text, sha256 text, unique(channel, message_id))` in `channels.db`, plus `ChannelStore.save_media(channel, message_id, posted_at, read_at, path, sha256) -> bool`.

Steps:
- [ ] Settings:
  - `MEDIA_CHANNELS: str = "OptionT1,-1001431432035"` (comma list matched against the stored channel value)
  - `MEDIA_DIR: str = "data/media"`
  - `MEDIA_MAX_BYTES: int = 5_000_000`
- [ ] **Tests, with a fake Telethon message that has `.photo` and `download_media(file=...)`:**
  - A photo in a media channel is saved to `{MEDIA_DIR}/{channel}/{message_id}.jpg` with its sha256, and one `channel_media` row.
  - A photo with no text still saves the media, and no `channel_events` row is created for it.
  - A photo in another channel is ignored.
  - A download error is logged without text and doesn't stop the handler.
  - A file over the size limit is deleted and not recorded.
  - The same message seen twice gives one row.
- [ ] Implement it in the NewMessage handler, keeping the existing text handling. The `MEDIA_DIR` folder is mode 0700.
- [ ] Commit `feat(channels): save screenshots from followed channels`.
- [ ] **Deploy only with the owner's go-ahead.** It restarts `options-desk-channels`, which uses the Telethon session.

### Task 3: Claude reads screenshots

**Files:**
- Create `desk/books/screenshots.py`
- Modify `desk/books/settings.py`, `desk/books/store.py`
- Test `tests/books/test_screenshots.py`

**Interfaces:**
- Consumes: `channel_media` (Task 2), read-only.
- Produces:
  - `ScreenSpread(underlying: str, right: str, short: float, long: float, expiry: date | None)` (frozen)
  - `read_pending(store: BooksStore, channels_db: str, client, model: str, limit: int = 50) -> int`
  - `BooksStore.screen_reads(channel: str) -> dict[int, tuple[datetime, list[ScreenSpread]]]` (message_id → (posted_at, spreads))
  - Settings `SCREENSHOT_MODEL: str = "claude-opus-5-5"` and `SCREENSHOT_DAILY_MAX: int = 200`

Steps:
- [ ] **Extraction.** Use pydantic `Extraction(kind: Literal["positions","fill","chart","other"], spreads: list[SpreadOut])`. Call `client.messages.parse(model=…, max_tokens=1024, system=[{"type":"text","text":SYSTEM,"cache_control":{"type":"ephemeral"}}], messages=[{"role":"user","content":[{"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":…}},{"type":"text","text":"Extract the option spreads shown."}]}], output_format=Extraction)`. Follow `desk/alerts_llm.py` for the same refusal/max_tokens/exception handling, where a failure becomes `failed`. Pin `PROMPT_VERSION = "ss-v1"` to sha256(SYSTEM), with a test as in alerts_llm.
- [ ] **Storage.** Table `screen_reads(sha256 text primary key, channel text, message_id integer, posted_at text, model text, prompt_version text, status text, spreads_json text, read_at text)`. Only `ok` rows are final; `failed` rows are retried at most 3 times.
- [ ] **Tests, using a fake client:**
  - parsed spreads are stored
  - a cached sha256 is not re-sent
  - refusal or exception gives `failed` and no spreads
  - the daily max stops sending
  - a two-spread screenshot gives 2 ScreenSpreads
  - a non-spread `chart` image gives no spreads
- [ ] **CLI** `python -m desk.books.screenshots --once`: reads pending images and prints counts only.
- [ ] Commit `feat(books): read channel screenshots with Claude`.

### Task 4: Parser and exit linking (R51, R52, "tomorrow's")

**Files:**
- Modify `desk/alerts_rc.py` (exit parse, `link_exit`), `desk/books/replay.py` (`_shared`, `ReplayInput.screens`)
- Test `tests/test_alerts_rc.py`, `tests/books/test_replay.py`

**Interfaces:**
- Consumes: `BooksStore.screen_reads` (Task 3).
- Produces:
  - `link_exit(exit, open_trades, received_at=None, sessions=is_session, named: list[ScreenSpread] | None = None) -> tuple[list[str], bool]`
  - `ReplayInput.screens: dict[int, tuple[datetime, list[ScreenSpread]]]`, defaulting to `{}`

Steps:
- [ ] **Parser tests (synthetic):**
  - `"When you see 7380/7400 bear calls in gains, book gains"`, `"if you see gains on bull puts, take them"` and `"once it's in gains book it"` give **no** ExitAlert.
  - `"Nice gains on tomorrows Bear calls, Pl book gains"` gives `ExitAlert(scope="underlying_side", underlying=None, right="C", expiry_rule="tomorrow")`, and the same with "tomorrow's".
  - `"Take gains"` gives scope `generic`.
- [ ] **Linking tests:**
  - A generic exit with `named=None` returns `([], False)`.
  - With `named=[ScreenSpread("SPX","C",7380,7400,None)]` it returns the keys of open trades with those strikes, and `inferred=True`.
  - `underlying_side` with `underlying=None` matches any underlying of that right.
  - Expiry `tomorrow` read on Dec 3 matches only Dec 4 trades.
- [ ] **Replay test.** An exit message at 13:45 with a screenshot from the same channel at 13:46 naming the spread closes it. A screenshot at 13:48 (over 120 s) doesn't.
- [ ] Implement it: `load_replay_input` fills `screens` for the channel, and `_shared` passes `named` for generic exits.
- [ ] Re-run the parser scoring on the seed-8/9/10 labels locally. Record false/missed/linked in the research doc, as counts only.
- [ ] Commit `fix(alerts): conditional exits, tomorrow's exits, screenshot-linked generic exits`.

### Task 5: Replay at chain scale, market-price follower, both channels

**Files:**
- Modify `desk/books/replay.py`, `desk/books/followers.py`, `desk/books/report.py`, `desk/books/store.py` (index)
- Test `tests/books/test_replay.py`, `tests/books/test_followers.py`, `tests/books/test_report.py`

**Interfaces:**
- Produces:
  - `SqliteQuoteSource(conn, lo: datetime, hi: datetime)` (QuoteSource; loads a symbol's rows on its first `latest()` and caches them; `loaded() -> set[str]`)
  - `load_replay_input(store, channels_db, day, channel)` uses it
  - `run_replay(inp, books, until: datetime | None = None)`
  - `TradeRecord.alert_price: float | None`
  - `make_books(channel_label: str) -> list` (labels `"t1"` → `t1_follow`/`t1_disciplined`, `"rc"` → `rc_follow`/`rc_disciplined`)

Steps:
- [ ] **Quote source tests:**
  - Only requested symbols load: after `latest(["A"])`, `loaded() == {"A"}`.
  - `latest()` results equal `ListQuoteSource` on the same rows.
  - Index rows (`$XSP`, bid/ask null) are returned with `bid = ask = last` so the spot is readable. They are never used in combos, because combos request option symbols only.
- [ ] **Store.** Migration adds `create index if not exists quotes_sym_seen on quotes(symbol, seen_first)`.
- [ ] **R50 follower tests:**
  - An alert with credit 7.45, read at 13:19:18, with live combo bid 5.10 at 13:19:21: it fills at 5.10. The TradeRecord has `entry == 5.10` and `alert_price == 7.45`.
  - No live quote in the 10 min: `entry_unfilled`, and the R43 second window still applies.
  - Affordability still uses the alert credit, or mid if there is none.
- [ ] **`until` test.** `run_replay(inp, books, until=t)` equals the full replay's decisions with `ts <= t`.
- [ ] **Report.** Add `--channels t1,rc` (default both), giving one section per channel, each with its own attribution. Add an `alert_price` column and a total slippage line per follow book.
- [ ] **Memory check.** A synthetic `books.db` with 400k chain rows across 1,400 symbols plus 20 watched symbols: replaying the follow books loads at most 40 symbols, and peak `tracemalloc` stays under 100 MB.
- [ ] Commit `feat(books): lazy quotes, market-price follower (R50), RC books in the report`.

### Task 6: Market features and option maths

**Files:**
- Create `desk/books/market.py`, `desk/books/vol.py`
- Test `tests/books/test_market.py`, `tests/books/test_vol.py`

**Interfaces:**
- Produces:
  - `vol.bs_price(right: str, S: float, K: float, T: float, r: float, sigma: float) -> float`
  - `vol.implied_vol(price, right, S, K, T, r) -> float | None` (bisection on 0.01–5.0, tolerance 1e-4; None if the price is outside the no-arbitrage bounds)
  - `vol.delta(right, S, K, T, r, sigma) -> float`
  - `vol.RISK_FREE = 0.04`
  - `vol.year_fraction(now: datetime, expiry: date, underlying: str) -> float` (to `settle_time`, divided by 365 days)
  - `market.atr(bars: list[DailyBar], n: int = 14) -> float | None` (simple mean of the last n true ranges)
  - `market.realised_vol(closes: list[float], n: int = 10) -> float | None` (annualised: stdev of log returns × √252)
  - `market.trend_of(closes) -> "bull" | "bear" | None` (reuses `desk.strategy.credit_spread.trend` with `{"sma_fast": 20, "sma_slow": 50}`)
  - `market.DayTracker` with `update(ts, price)`, `open`, `high`, `low`, `high_at` and `low_at`. The open is the first price at or after 09:30:00 ET.
  - `market.expected_move(quotes: dict[str, Quote], spot, root, expiry, step) -> float | None` (mid of the ATM call plus mid of the ATM put at the strike nearest spot; None if either is missing or not live)

Steps:
- [ ] **Tests:**
  - `bs_price("C",100,100,1,0,0.2) ≈ 7.9656` (±1e-3).
  - Put-call parity holds.
  - `implied_vol` round-trips σ=0.25 within 1e-3.
  - `delta("C",100,100,1,0,0.2) ≈ 0.5398`.
  - `atr` on a 3-bar fixture with a gap uses the true range, giving the hand-computed value.
  - `realised_vol` of constant closes is 0.
  - DayTracker ignores 09:29:59 and tracks high/low with their times.
  - `expected_move` gives None when a leg is stale.
- [ ] Commit `feat(books): market features and Black-Scholes helpers`.

### Task 7: `rc_fade` book

**Files:**
- Create `desk/books/own.py` (an `OwnBook` base plus `RcFadeBook`)
- Modify `desk/books/report.py` (`make_own_books`)
- Test `tests/books/test_own_rc_fade.py`

**Interfaces:**
- Consumes:
  - `BookCtx` and `_Book` order plumbing (`ctx.new_order`, `ctx.place`, `ctx.fresh_combo`)
  - `governor.check_entry` and `Proposal`
  - Task 6 features
  - `ReplayInput.daily: dict[str, list[DailyBar]]`, added by this task and loaded by `load_replay_input` for `$XSP` (60 bars before the day)
- Produces:
  - `RcFadeBook(variant: str, *, name="rc_fade", tp_keep: float = 0.40, stop_mult: float = 2.0, max_hold_min: int | None = 60)`. `on_alert` ignores channel events; `on_tick` decides.
  - `make_own_books() -> list`

Rules, from spec §6.2 and R53:
- **Trigger:** XSP regular hours only, after 09:45 ET.
  - The move from the open is at least 0.25 × ATR(14).
  - A new day extreme in that direction was made within the last 30 min.
  - The price has since retraced at least 0.05 × ATR from that extreme.
- **Side:** fade. A bear call after an up-move, a bull put after a down-move.
- **Strikes:**
  - Bear call: short = the smallest listed strike ≥ spot, long = short + width.
  - Bull put: short = the largest strike ≤ spot, long = short − width.
  - Width 2 on 10k, 1 on 1k.
- **Expiry:** 0DTE before 13:00 ET, else the next session. On early-close days the cutoff is close − 3 h.
- **Entry:**
  - Limit = combo mid at decision, rounded down to $0.01. Requires a credit of at least 0.10 and a live quote on both legs; otherwise log `no_live_chain` or `credit_too_small`.
  - Deadline 10 min.
  - Passes through `check_entry` with the day's events and `ctx.losses_today()`.
- **Exits, checked every tick on live quotes:**
  - take profit when the cost to close ≤ (1 − tp_keep) × credit
  - stop when the cost to close ≥ stop_mult × credit
  - time exit at min(15:45 ET on expiry day, entry + max_hold_min)
  - Closes are priced at mid and step 0.05 toward natural every 60 s, as in `FollowBook.manage`.
- **Frequency:** at most 3 entries per day, never two open at once.
- **Variants (R56):**
  - `rc_fade` (0.40, 2.0, 60)
  - `rc_fade_tp30` (0.30, 2.0, 60)
  - `rc_fade_hold` (0.40, 2.0, None)
  - Each in 10k and 1k.

Steps:
- [ ] **Tests on a synthetic day** (XSP open 740.00, ATR 8.0):
  - Up to 742.10 at 10:20, a high of 742.10, then back to 741.70 at 10:25. That is a move of 2.10 ≥ 2.0 and a retrace of 0.40 ≥ 0.40, so a bear call 742/744 is proposed at 10:25, 0DTE.
  - A retrace of 0.39 gives no trade.
  - The same pattern at 09:40 gives no trade.
  - An overnight (03:00) price gives no trade.
  - At 13:05 the expiry is the next session.
  - On 2026-12-24 at 10:05 the expiry is 0DTE, and the time exit is ≤ 12:45.
  - A stale short leg logs `no_live_chain`.
  - TP at a cost of ≤ 0.60 × credit; stop at ≥ 2×; time exit at entry + 60 min.
  - No fourth entry. No second entry while one is open.
  - A governor rejection is logged with its reason.
- [ ] Commit `feat(books): rc_fade book with pre-registered variants`.

### Task 8: `premium` book

**Files:**
- Modify `desk/books/own.py` (`PremiumBook`)
- Test `tests/books/test_own_premium.py`

**Interfaces:**
- Produces: `PremiumBook(variant: str, *, name="premium", iv_ratio: float = 1.2, products=("XSP", "SPY"))`

Rules, from spec §6.2 and R54:
- **When it runs:** at 10:00, 10:30 … 15:00 ET, regular hours only.
- **Expiry:** the farthest recorded expiry within 1–7 calendar DTE.
- **Filter:** ATM implied vol (mean of the ATM call and put IV) ≥ iv_ratio × realised vol (10). No calendar event between now and expiry settlement.
- **Side:** `trend_of(closes)` bull gives a bull put, bear gives a bear call, None gives an iron condor (both spreads, one 4-leg order).
- **Strikes:**
  - EM = `expected_move` at that expiry.
  - Put short ≤ min(spot − EM, day low); call short ≥ max(spot + EM, day high).
  - |delta| ≤ 0.20, from each strike's own IV.
  - Choose the eligible strike nearest the bound. Width 2 on 10k, 1 on 1k. Credit ≥ 0.10.
- **Exits:** TP 50%, stop 2× credit, close by 15:30 ET on the session before expiry.
- **Frequency:** at most 1 new position per underlying per day.
- **Variants (R56):** `premium` (1.2) and `premium_iv11` (1.1), each in 10k and 1k.

Steps:
- [ ] **Test the four worked fixtures from §6.7:**
  - put: spot 680, EM 7, day low 675 gives bound 673
  - call mirror: bound 687
  - put: spot 686.2, EM 12.8, day low 682.0 gives bound 673.4, so the highest short strike is 673
  - call: spot 686.2, EM 12.8, day high 689.5 gives bound 699.0, so the lowest short strike is 699
- [ ] **Other tests:**
  - A strike that passes the bound but has |delta| 0.22 is skipped for the next one out.
  - IV ratio 1.19 gives no trade under `premium` but a trade under `premium_iv11`.
  - A CPI event inside the trade's life gives no trade.
  - No trend gives one 4-leg order.
  - TP, stop and the day-before-expiry close.
  - A stale ATM quote gives `no_live_chain`.
- [ ] Commit `feat(books): premium book with pre-registered variants`.

### Task 9: Paper runner, Telegram alerts and the daily scorecard

**Files:**
- Create `desk/books/telegram.py`, `desk/books/live.py`, `desk/books/scorecard.py`, `deploy/options-desk-paper.service`
- Modify `desk/books/settings.py`, `desk/books/store.py`, `deploy/README.md`, `.env.example`
- Test `tests/books/test_telegram.py`, `tests/books/test_live.py`, `tests/books/test_scorecard.py`

**Interfaces:**
- Produces:
  - `BooksTelegram(token: str, chat_id: str, http=requests).send(text: str) -> bool` (POST `https://api.telegram.org/bot{token}/sendMessage`, timeout 10 s; never raises)
  - `live.run_once(now, settings, store, channels_db, telegram, client) -> int` (messages sent)
  - `live.main()`
  - tables `alerts_sent(key text primary key, sent_at text)` and `book_days(account text, day text, pnl real, trades int, wins int, losses int, worst_loss real, breach int, primary key(account, day))`
  - `scorecard.build(store, day) -> str`

Behaviour, on session days:
- **09:00 ET pre-open note.** `$SPX` and `SPY` overnight move against the prior close, from recorded quotes.
- **09:30 to settlement: every `PAPER_RUN_SECONDS` = 60:**
  - `read_pending` screenshots (Task 3)
  - re-run today's replay to now for all books: t1, rc and own (R55)
  - for every new key, send one message:
    - an own-book entry decision, in the §6.7 format with a "Why" line
    - fills, TP/stop/time exits and channel-exit fills for every book (follow books: one short line)
  - Add each own-book order's legs to the recorder's `watch` table with reason `own:<account>`, so they get 3 s quotes.
- **16:20 ET (13:20 on early closes):**
  - final replay, the report written to `data/reports/books-YYYY-MM-DD.md`
  - `book_days` rows upserted
  - send the scorecard: each account's day P&L, cumulative since its first day, trades and breaches, plus each own book's day P&L against `t1_follow/10k` and `rc_follow/10k`

Steps:
- [ ] **Telegram tests:**
  - missing token gives False with no HTTP call
  - HTTP 500 or timeout gives False, no raise
  - the configured chat ID is used
- [ ] **Live tests (fake clock, fake telegram, synthetic dbs):**
  - Two `run_once` calls with unchanged data send no duplicates.
  - A failed send is retried on the next run, and is not marked sent.
  - The 09:00 note is sent once.
  - The 16:20 report and scorecard are sent once. On 2026-12-24 they are sent at 13:20.
  - Nothing runs on a weekend or holiday.
  - An exception inside a run is logged and the loop continues.
- [ ] **Scorecard test.** Two days of `book_days` give the cumulative P&L and trade counts.
- [ ] **Unit `options-desk-paper.service`:**
  - same hardening as `options-desk-books`
  - `Nice=10`, `MemoryMax=300M`
  - `ExecStart=/opt/options-desk/venv/bin/python -m desk.books.live`
  - `Restart=on-failure`
- [ ] Update deploy/README: Telegram bot setup (owner: BotFather, private group, token in `.env`; chat ID via `getUpdates`), and the channel_events backfill note from milestone 1.
- [ ] Commit `feat(books): paper runner with Telegram alerts and daily scorecard`.
- [ ] **Deploy with the owner's go-ahead.** This is a new unit: install the `llm` extra in the venv, then enable `options-desk-paper`.

### Task 10: First forward session and handoff

- [ ] On the first session after Task 9 deploys:
  - check the runner's memory and CPU (`systemctl status`, `journalctl`)
  - check the alert count and the report
- [ ] Tell the owner:
  - the first day's scorecard
  - the parameter-freeze date of each variant
  - what 9 sessions can and can't show: they catch bugs and gross failure, but they can't prove an edge (§7 needs 4 weeks and 30 trades)
