# Books milestone 1: recorded day replayed through `t1_follow` and `t1_disciplined`

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record one full trading day of OptionT1 alerts and option quotes, then replay it deterministically
through the funded `t1_follow` and `t1_disciplined` accounts. The output is two reproducible equity curves and an
attribution that explains every dollar of difference between them.

**Architecture:**
- **Recording:** a recorder service (`options-desk-books`) stores alert events (new, edit, delete) and timestamped
  quotes in `data/books.db`. Quotes come from Schwab for index options and from Alpaca for ETF options.
- **Paper trading is an end-of-day replay,** not a live loop. A pure, deterministic engine merges the recorded
  streams in time order and runs each simulated account (book × variant) independently. Determinism is what makes
  "replay reproduces the curves" testable.
- **Isolation from v0.2:** new code lives in `desk/books/` and `desk/alerts_rc.py`. Nothing here imports
  `desk/runner.py`, `desk/journal.py` or `desk/risk.py`, or writes `desk.db`.

**Tech Stack:** Python ≥ 3.11, stdlib `sqlite3`, `requests`, `pydantic-settings`, `pytest`, and Telethon for the
reader (already an optional dependency). No pandas in `desk/books`.

**Spec:** `docs/superpowers/specs/2026-12-02-multi-book-desk-design.md` (approved 2026-12-03).

**Scope:**
- **In this plan:** the books recorder, the alert parser, the Schwab market-data client, the `sim` fill model, the
  simulated accounts with the daily-cap reservation, the governor, the two follower books, replay, attribution and
  the milestone report.
- **Later plans:**
  - `rc_fade`, `premium`, `santa`, `rc_follow`
  - the books Telegram bot and its commands
  - the scorecard and weekly reports
  - `schwab_live` and the restart/reconcile drill
  - `sim` calibration against v0.2 orders

## Global Constraints

- **Secrets:** keys and tokens only in `/opt/options-desk/.env` and `data/` on the droplet. Never log a token, key
  or full URL with query parameters. Errors log their type only, as in `desk/broker/alpaca.py`.
- **Separation from v0.2:** books code never writes `desk.db` and never places an order in this plan (no order
  endpoints are called at all).
- **Product times:** ET (`America/New_York`) for all trading-time rules. Stored timestamps are UTC ISO-8601.
- **Fill model** (spec 6.4):
  - submission delay 2 s
  - every leg's quote must be at most 5 s old
  - improvement fraction f = 0.5 to start
  - selling (credit) executes at bid + f × width; buying (debit) executes at ask − f × width
  - a limit fills at the limit price when the executable price satisfies it
  - entry deadline 10 minutes
- **Follower fills** (spec 6.2): the clock starts at `read_at` (receipt), never the posted time. The limit is the
  alert's credit, using the **lower** end of a quoted range; otherwise mid at the first eligible moment.
- **Account variants** (spec 6.3):

  | Variant | Balance | Per-trade cap | Daily cap | Open-risk cap |
  |---|---|---|---|---|
  | `/10k` | $10,000 | $200 | $500 | $3,000 |
  | `/1k` | $1,000 | $100 | $100 | $300 |
  | `t1_follow/unlimited` | no cash limit | n/a | n/a | n/a |

- **Daily cap** (spec 6.5):
  - **E0** = the previous session's final mark (16:00 ET for ETF options, 16:15 ET for index), adjusted for
    deposits and withdrawals
  - **marks** are at natural price (ask for short legs, bid for long legs)
  - **reserved** = Σ open (max_loss − current marked loss) + Σ working-entry max loss
  - **accept** only if current loss + reserved + new max loss ≤ cap
  - **breach** = any minute with E0 − marked equity > cap
- **`t1_disciplined` exits** (spec 6.2), first of:
  - cost to close ≤ 0.60 × entry credit
  - cost ≥ 2.0 × entry credit
  - 15:45 ET on expiry day (15:30 ET for American-style ETF options)
  - event exits
  - a channel close for that trade
- **Commission:** $0.65 per contract per leg, plus index-option exchange fees from a constant table (SPX/SPXW
  $0.60, XSP $0.00, NDX $0.75, RUT $0.18, per contract). These are starting values; Task 1 checks them against Schwab's published pricing page
  and records the source URL. They live in one module, `desk/books/costs.py`.
- **Style:** pure functions and frozen dataclasses for logic, I/O at the edges. Tests use fakes injected as keyword
  arguments, like `tests/test_channels.py`.

## Review Focus

1. **An SPX alert posted after 16:00 ET ("for Friday") whose receipt is outside regular hours.** The first eligible
   fill is the next regular-hours quote at or after receipt + 2 s, not a quote from before receipt.
   *Test: Task 6, `test_after_hours_alert_fills_on_next_session_quote`.*
2. **An exit message that names no strikes** ("Book gains", "Pl book gains") while two positions are open. It must
   link deterministically, and the link must be marked `inferred`.
   *Test: Task 2, `test_generic_exit_links_to_latest_entry_underlying_and_expiry`.*
3. **Quote gaps:** a contract with no quote for 40 s at the moment a stop is due. The stop waits for a fresh quote,
   the stale mark is recorded, and the equity ledger flags the minute as `stale`.
   *Test: Task 6, `test_stale_mark_is_flagged_not_filled_forward`.*
4. **The same alert received twice** (reader restart re-reads the morning). It produces exactly one position.
   *Test: Task 9, `test_duplicate_alert_event_creates_one_position`.*
5. **An edit that changes the credit after price moved.** The original decision stands, and the edit creates a new,
   later decision only if the original never filled.
   *Test: Task 9, `test_later_edit_cannot_improve_original_fill`.*

---

### Task 1: Books settings, cost table, event calendar

**Files:**
- Create: `desk/books/__init__.py` (empty), `desk/books/settings.py`, `desk/books/costs.py`,
  `desk/books/calendar.py`, `desk/books/data/events.csv`
- Modify: `.env.example` (add the `BOOKS_*`, `SCHWAB_*` and `QUOTE_POLL_SECONDS` names with empty values)
- Test: `tests/books/__init__.py`, `tests/books/test_settings_costs_calendar.py`

**Interfaces:**
- Produces:
  - `BooksSettings(BaseSettings)` with `BOOKS_DB_PATH: str = "data/books.db"`,
    `CHANNELS_DB_PATH: str = "data/channels.db"`, `FOLLOW_CHANNEL: str = "OptionT1"`,
    `SCHWAB_APP_KEY: str = ""`, `SCHWAB_APP_SECRET: str = ""`,
    `SCHWAB_CALLBACK_URL: str = "https://127.0.0.1"`, `SCHWAB_TOKEN_PATH: str = "data/schwab_token.json"`,
    `ALPACA_API_KEY: str = ""`, `ALPACA_API_SECRET: str = ""`,
    `ALPACA_DATA_URL: str = "https://data.alpaca.markets"`, `QUOTE_POLL_SECONDS: float = 5.0`, `SCHWAB_MAX_REQ_PER_MIN: int = 60`.
    It uses the same env-source customisation as `desk.config.ChannelSettings`, and never reads `TELEGRAM_BOT_*`.
  - `commission(root: str, contracts: int, legs: int) -> float`.
  - `Event(day: date, time_et: time, kind: Literal["FOMC","CPI","NFP","PCE","GDP"])`;
    `load_events(path=None) -> list[Event]`; `events_on(day, events) -> list[Event]`.
- `events.csv` columns `date,time_et,kind`, filled with the Dec 2026 – Mar 2027 release dates from the official
  BLS/BEA/Fed calendars (the implementer looks them up and cites the source URL in a header comment line).

- [ ] **Step 1: Write the failing tests:**
  - `test_settings_defaults(monkeypatch)`: with no env, `BOOKS_DB_PATH == "data/books.db"` and
    `QUOTE_POLL_SECONDS == 5.0`.
  - `test_commission_spxw_two_legs()`: `commission("SPXW", 1, 2) == round(2*(0.65+0.60), 2) == 2.50`.
  - `test_commission_xsp()`: `commission("XSP", 1, 2) == 1.30`.
  - `test_events_on_fomc_day()`: with a temporary CSV row `2026-12-16,14:00,FOMC`, `events_on(date(2026,12,16))`
    returns one FOMC event at 14:00.
- [ ] **Step 2:** Run `pytest tests/books/test_settings_costs_calendar.py -v`. Expected: FAIL (module not found).
- [ ] **Step 3:** Implement the three modules and fill `events.csv`.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): settings, cost table and event calendar`.

### Task 2: RC/OptionT1 alert parser (`desk/alerts_rc.py`)

**Files:**
- Create: `desk/alerts_rc.py`
- Test: `tests/test_alerts_rc.py` (synthetic strings in the channel's wording; no archived message text is copied)

**Interfaces:**
- Produces:
  - `EntryAlert(underlying: str, right: Literal["C","P"], short: float, long: float, expiry_rule: str,
    credit: float | None, flags: frozenset[str])`.
    - `underlying` is one of SPX, XSP, NDX, RUT, SPY, QQQ, IWM.
    - `expiry_rule` is `"today"`, `"tomorrow"`, `"MM/DD"` or a weekday name.
    - `credit` is in points per share; "$620" → 6.20, and a range "$620 to $610" → 6.10, the lower end.
    - `flags` is a subset of `{"double_size","dont_miss","high_risk","low_risk"}`.
  - `ExitAlert(scope: Literal["strikes","underlying_side","generic"], underlying: str | None,
    right: str | None, short: float | None, long: float | None, expiry_rule: str | None)`.
  - `parse(text: str) -> list[EntryAlert | ExitAlert]`.
  - `resolve_expiry(rule: str, received_at: datetime, sessions: Callable[[date], bool]) -> date`.
    - "today" means the session in progress; if received at or after 16:00 ET, the next session.
    - "tomorrow" means the next session after the received date.
    - "MM/DD" is in the year of receipt, rolling to the next year if more than 30 days in the past.
    - A weekday name means the next session on that weekday, today included.
  - `link_exit(exit: ExitAlert, open_trades: list[OpenRef]) -> tuple[list[str], bool]`, returning (trade keys,
    inferred).
    - `OpenRef(key, underlying, right, short, long, expiry, opened_at)`.
    - Scope "strikes" closes the matching trades.
    - Scope "underlying_side" closes all open trades on that underlying and right, optionally filtered by expiry.
    - Scope "generic" closes all open trades sharing the underlying and expiry of the most recently opened trade,
      and returns `inferred=True`.
- Port the entry regex from `docs/research/r8s8/trades.py` (the sell…buy…collect pattern). The `underlying`
  inference rule is the one in `docs/research/direction/year.py`: strike > 2000 → SPX.

- [ ] **Step 1: Write the failing tests** (exact values):
  - `test_entry_spx_bear_call_range_credit()`: `parse("Sell SPX 7420C n Buy 7435C n collect $620 to $610 for today")`
    gives `[EntryAlert("SPX","C",7420.0,7435.0,"today",6.10,frozenset())]`.
  - `test_entry_friday_dont_miss()`: `"Sell SPX 7400C n Buy 7415C n collect $750 for Friday - Don't miss trade"`
    gives `expiry_rule="friday"`, `credit=7.50` and `"dont_miss" in flags`.
  - `test_entry_qqq_dated()`: `"Sell QQQ 668C n Buy 670C for 12/3 n collect $109"` gives QQQ, C, 668, 670, "12/3",
    1.09.
  - `test_entry_without_symbol_infers_spx()`: `"Sell 7410C n Buy 7430C n collect $730 to $750 for today"` gives SPX,
    credit 7.30.
  - `test_exit_strikes()`: `"40% on 7410/7425 Bear calls for those who are holding"` gives
    `ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)`.
  - `test_exit_underlying_side()`: `"Take gains on remaining QQQ Bear calls"` gives
    `ExitAlert("underlying_side","QQQ","C",None,None,None)`.
  - `test_exit_generic()`: `parse("Pl book gains")` gives `[ExitAlert("generic",None,None,None,None,None)]`.
  - `test_non_alert_chatter()`: `parse("52 out of last 55 trades made gains, let's continue")` gives `[]`.
  - `test_resolve_expiry_after_close_today_is_next_session()`: "today" received 2026-12-02 16:25 ET gives
    2026-12-03.
  - `test_resolve_expiry_friday_from_wednesday()`: received 2026-12-02 16:25 ET gives 2026-12-04.
  - `test_generic_exit_links_to_latest_entry_underlying_and_expiry()`:
    - open: A = SPX 7410/7425 C exp 12-02, opened 10:19; B = QQQ 668/670 C exp 12-03, opened 15:17
    - `link_exit(generic)` gives `(["B"], True)`
- [ ] **Step 2:** Run `pytest tests/test_alerts_rc.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Exit phrases: `book gains`, `take gains`, `take loss`, `close`, `exit`, plus a
  percentage-on-strikes form. A message may contain both an exit and an entry; return both, in text order.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: RC/OptionT1 alert parser with expiry resolution and exit linking`.

### Task 3: Channel reader stores edits and deletions as events

**Files:**
- Modify: `desk/channels.py`
  - `_SCHEMA`: add the table `channel_events`
  - `ChannelStore`: add `save_event`
  - `run()`: register edited and deleted handlers next to `NewMessage`
- Test: `tests/test_channels.py` (add tests)

**Interfaces:**
- Produces:
  - Table `channel_events(id integer primary key autoincrement, channel text not null, message_id integer not null,
    kind text not null check(kind in ('new','edit','delete')), posted_at text not null, text text not null,
    read_at text not null)`.
  - `ChannelStore.save_event(channel, message_id, kind, posted_at, text) -> int`. It always inserts a row: every edit
    is its own event. `kind='new'` is also written whenever `save()` inserts a new message.
  - `channel_alerts` is unchanged, so v0.2 tooling and earlier research keep working.
- In `run(listen=True)`, also subscribe to `events.MessageEdited` (kind `edit`, the new text) and
  `events.MessageDeleted` (kind `delete`, empty text, one row per deleted ID; the channel comes from the event's
  chat).

- [ ] **Step 1: Write the failing tests:**
  - `test_save_new_writes_event(tmp_path)`: `save()` of a new message adds one `channel_events` row with
    `kind='new'`; saving the same message again adds none.
  - `test_edit_is_separate_event(tmp_path)`: `save_event(..., 'edit', ...)` twice gives two rows. The original
    `channel_alerts.text` is unchanged.
  - `test_delete_event(tmp_path)`: kind `delete` with empty text is stored.
- [ ] **Step 2:** Run `pytest tests/test_channels.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest tests/test_channels.py -v`. Expected: all PASS.
- [ ] **Step 5:** Commit: `feat(channels): store edits and deletions as timestamped events`.

### Task 4: Schwab market-data client (read-only)

**Files:**
- Create: `desk/books/schwab.py`
- Test: `tests/books/test_schwab.py`

**Interfaces:**
- Produces:
  - `occ_schwab(root: str, expiry: date, right: str, strike: float) -> str`: the root padded to 6 characters, then
    YYMMDD, C/P and the strike × 1000 as 8 digits. Example: `occ_schwab("SPXW", date(2026,12,4), "C", 7400)` gives
    `"SPXW  261204C07400000"`.
  - `index_symbol(underlying) -> str`: SPX → `"$SPX"`, XSP → `"$XSP"`, NDX → `"$NDX"`, RUT → `"$RUT"`.
  - `option_root(underlying, expiry, sessions) -> str`:
    - SPX → `SPXW`, unless the expiry is the 3rd Friday, in which case `SPX` is AM-settled and gets flagged
    - NDX → `NDXP`, RUT → `RUTW`, XSP → `XSP`
  - `class SchwabData(settings, http=requests)`:
    - `login_url() -> str`
    - `exchange_code(redirected_url: str) -> None`: writes the token JSON to `SCHWAB_TOKEN_PATH` with mode 0600
    - `quotes(symbols: list[str]) -> dict[str, Quote] | None`: GET `/marketdata/v1/quotes?symbols=…`, at most 200
      symbols per request
    - `token_expires_at() -> datetime | None`: when the refresh token runs out
    - The access token is refreshed when under 60 s from expiry: POST `/v1/oauth/token` with basic auth of key and
      secret, `grant_type=refresh_token`.
  - `Quote(symbol: str, ts: datetime, bid: float, ask: float, last: float | None)` lives in
    `desk/books/model.py` (created here) and is shared by all tasks.
  - CLI: `python -m desk.books.schwab --login` prints `login_url()`, reads the pasted redirect URL from stdin and
    calls `exchange_code`. It never echoes the URL or the token.
- The base URL is `https://api.schwabapi.com`. On 401, refresh once and retry once; still failing returns `None`
  and logs `schwab auth failed` (type only).
- **The app is shared with TradeWise** (one app per individual). `SCHWAB_CALLBACK_URL` must equal the app's
  registered callback exactly. `SCHWAB_TOKEN_PATH` is the desk's own file and must never point at TradeWise's.
  A request limiter allows at most `SCHWAB_MAX_REQ_PER_MIN = 60`; on 429 it waits 2, 4, 8 … s, capped at 60 s.
- `python -m desk.books.schwab --check` makes one `$SPX` quote request and prints `ok` or the error type only.
  It is used by the login isolation test.

- [ ] **Step 1: Write the failing tests** with a fake `http`:
  - `test_occ_symbol()`: the example above.
  - `test_root_third_friday_is_am_settled()`: 2026-12-18 gives `("SPX", "AM")`; 2026-12-04 gives
    `("SPXW", "PM")`. Return type: `tuple[str, Literal["AM","PM"]]`.
  - `test_quotes_parses_bid_ask(tmp_path)`: a fake response for one symbol with `bidPrice` 6.1 and `askPrice` 6.4
    gives a `Quote` with those values, and `ts` from `quoteTime` (ms epoch, UTC).
  - `test_refresh_before_expiry(tmp_path)`: a token file with an access token expiring in 30 s triggers one POST to
    `/v1/oauth/token` before the GET.
  - `test_token_file_mode_0600(tmp_path)`: after `exchange_code`, `oct(stat.st_mode & 0o777) == "0o600"`.
  - `test_never_logs_token(caplog, tmp_path)`: after a 401-then-401 flow, no log record contains the access token
    string.
  - `test_401_after_other_login_recovers(tmp_path)`: the first GET returns 401 (TradeWise logged in), the refresh
    succeeds, the retry returns quotes.
  - `test_rate_limit_60_per_min()`: with a fake clock, the 61st request inside 60 s waits until the window frees.
  - `test_429_backs_off(tmp_path)`: two 429s, then 200 → sleeps of 2 s and 4 s, and the quotes are returned.
- [ ] **Step 2:** Run `pytest tests/books/test_schwab.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): read-only Schwab market-data client with token refresh`.

### Task 5: Recorder service (alerts → watched contracts → quotes)

**Files:**
- Create: `desk/books/store.py`, `desk/books/recorder.py`, `deploy/options-desk-books.service`
- Modify: `deploy/README.md` (books unit section: install, the Schwab `--login` step, weekly re-login)
- Test: `tests/books/test_store.py`, `tests/books/test_recorder.py`

**Interfaces:**
- Consumes:
  - `parse`, `resolve_expiry` (Task 2)
  - `channel_events` (Task 3)
  - `SchwabData.quotes`, `occ_schwab`, `option_root`, `index_symbol` (Task 4)
  - for ETF quotes, Alpaca snapshots by symbol (`/v1beta1/options/snapshots?symbols=`, feed `indicative`, via a
    small function `alpaca_quotes(settings, symbols) -> dict[str, Quote] | None` in `recorder.py`)
- Produces, in `books.db` (`desk/books/store.py`, `class BooksStore(path)`):
  - `quotes(symbol text, ts text, bid real, ask real, last real, source text, primary key(symbol, ts))`, and
    `add_quotes(list[Quote], source) -> int`
  - `watch(symbol text primary key, underlying text, expiry text, added_at text, reason text)`, with
    `add_watch(...)` and `active_watch(now) -> list[str]` (expiry ≥ today)
  - `settlements(underlying text, day text, value real, kind text, primary key(underlying, day))`
  - `alert_cursor(channel text primary key, last_event_id integer)`
- `Recorder(settings, store, channels_db, schwab, alpaca, clock)`, with
  `tick(now: datetime) -> None`:
  1. **New alerts:** read new `channel_events` rows for `FOLLOW_CHANNEL` (and `rc_follow`'s channel name, which
     is configurable) past the cursor. For each entry alert, add both legs' symbols to `watch`. Ladder strikes are
     added too: ±3 listed strikes around each leg, so exits and disciplined variants can be priced.
  2. **Quote polling:** poll quotes for all active watched symbols plus the underlying index or ETF quote.
  3. **Settlements:** at 16:00 ET store the ETF closes, and at 16:15 ET store the SPX, XSP, NDX and RUT close as
     the PM settlement value (`kind="pm_close"`).
- `python -m desk.books.recorder` runs `tick` every `QUOTE_POLL_SECONDS` from 9:25 to 16:20 ET on sessions, and
  sleeps otherwise.
- The unit file mirrors `deploy/options-desk-channels.service`: `ExecStart=... -m desk.books.recorder`,
  `RestartPreventExitStatus=2`.

- [ ] **Step 1: Write the failing tests:**
  - `test_add_quotes_idempotent(tmp_path)`: adding the same `Quote` twice stores one row.
  - `test_entry_alert_adds_legs_and_ladder(tmp_path)`:
    - a fake `channel_events` row "Sell SPX 7400C n Buy 7415C n collect $750 for Friday", read 2026-12-02 16:25 ET
    - after `tick`, `watch` contains `SPXW  261204C07400000` and `SPXW  261204C07415000`, plus 3 strikes on each
      side at the 5-point step
  - `test_tick_polls_watch_and_index(tmp_path)`: the fake schwab is called with every active SPX symbol plus
    `"$SPX"`, and the returned quotes are stored with `source="schwab"`.
  - `test_settlement_at_1615(tmp_path)`: `tick` at 16:15:05 ET stores `settlements(SPX, 2026-12-04, last)`.
  - `test_schwab_down_records_gap(tmp_path)`: when `quotes` returns `None`, nothing is stored, an event
    `quote_gap` is logged, and no exception is raised.
- [ ] **Step 2:** Run `pytest tests/books/test_store.py tests/books/test_recorder.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. The strike step comes from a table in `recorder.py`: SPX 5, XSP 1, NDX 25, RUT 5,
  SPY/QQQ/IWM 1.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): recorder service for alert events, quotes and settlements`.

### Task 6: `sim` fill model and marks

**Files:**
- Create: `desk/books/sim.py`
- Test: `tests/books/test_sim.py`

**Interfaces:**
- Consumes: `Quote` (Task 4).
- Produces:
  - `Leg(symbol: str, side: Literal["sell","buy"], qty: int = 1)`.
  - `combo_quote(legs: list[Leg], quotes: dict[str, Quote]) -> tuple[float, float] | None`: (bid, ask) of the combo
    as a credit if the combo is net short.
  - `executable_credit(bid, ask, f=0.5) -> float` = bid + f × (ask − bid).
  - `executable_debit(bid, ask, f=0.5) -> float` = ask − f × (ask − bid).
  - `Order(id: str, account: str, legs: list[Leg], limit: float, is_credit: bool, created_at: datetime,
    deadline: datetime, purpose: Literal["open","close"], ref: str)`.
  - `try_fill(order, now, quotes, delay_s=2.0, max_age_s=5.0, f=0.5) -> float | None`: the fill price, or `None`.
  - `mark_to_close(legs, quotes, now, max_age_s=5.0) -> tuple[float | None, bool]`: (natural cost to close, stale).
- Fill eligibility:
  - `now ≥ created_at + delay`
  - every leg's quote `ts` is in `[created_at + delay − 0 s, now]` (observed after submission) and
    `now − ts ≤ max_age`
  - credit: `executable_credit ≥ limit`; debit: `executable_debit ≤ limit`
  - the fill price is the limit

- [ ] **Step 1: Write the failing tests** (exact values):
  - `test_fixture_f0_natural()`: `executable_credit(0.80, 1.20, 0) == 0.80`, `executable_debit(0.80, 1.20, 0) == 1.20`.
  - `test_fixture_f_half_mid()`: both give `1.00` at f = 0.5.
  - `test_sell_limit_at_bid_fills_at_f0()`: combo 0.80/1.20, a sell limit of 0.80 with f = 0 fills at 0.80.
  - `test_sell_limit_above_executable_does_not_fill()`: a sell limit of 1.05 with f = 0.5 gives `None`.
  - `test_quote_before_submission_cannot_fill()`: the only quotes are stamped 1 s before `created_at` → `None`.
  - `test_stale_leg_blocks_fill()`: one leg quote 6 s old → `None`.
  - `test_after_hours_alert_fills_on_next_session_quote()`:
    - order created 2026-12-02 21:25:59 UTC; quotes at 21:26 UTC exist but are stamped from the 16:15 ET close
      (stale)
    - fresh quotes at 2026-12-03 14:30:03 UTC
    - with `deadline=None` for after-hours orders, carried to 10 minutes after the next open, the order fills on the
      14:30:03 quotes, not earlier
  - `test_stale_mark_is_flagged_not_filled_forward()`: the latest quote is 40 s old → `mark_to_close` returns
    `(cost_from_that_quote, True)`.
- [ ] **Step 2:** Run `pytest tests/books/test_sim.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. After-hours rule: an entry received outside regular hours gets
  `deadline = next_open + 10 min`, with `created_at` unchanged.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): sim fill model with receipt-time eligibility and natural marks`.

### Task 7: Simulated account with daily-cap reservation

**Files:**
- Create: `desk/books/account.py`
- Test: `tests/books/test_account.py`

**Interfaces:**
- Consumes: `Leg`, `Order`, `mark_to_close` (Task 6); `commission` (Task 1).
- Produces:
  - `Limits(balance: float | None, per_trade: float | None, daily_cap: float | None, open_risk: float | None)`, with
    `VARIANTS = {"10k": Limits(10000,200,500,3000), "1k": Limits(1000,100,100,300),
    "unlimited": Limits(None,None,None,None)}`.
  - `Position(ref, legs, width, entry_credit, opened_at, expiry, root, style)` with
    `max_loss = (width − entry_credit) × 100 + commissions`.
  - `class SimAccount(name: str, limits: Limits)`:
    - `available_cash() -> float | None`: balance + realised − collateral of open positions − collateral of working
      entries
    - `can_afford(collateral) -> bool`
    - `reserve_ok(new_max_loss, now, quotes) -> bool`: the spec's formula
    - `open(order, fill_price, ts)`, `close(ref, price, ts, reason)`, `settle(ref, value, ts)`
    - `mark(now, quotes) -> EquityPoint`
    - `start_day(prev_close_equity: float, deposits: float = 0.0)`
    - `equity_ledger: list[EquityPoint]`
    - `day_record(day) -> DayRecord`
  - `EquityPoint(ts, equity, stale: bool)`.
  - `DayRecord(day, e0, entry_halts: int, worst_marked_loss: float, worst_with_working: float, breach: bool)`.
- Settlement: European cash = intrinsic at the settlement value. American ETF = intrinsic at the close, assignment
  assumed.

- [ ] **Step 1: Write the failing tests:**
  - `test_reservation_blocks_second_trade_at_1k()`: an open position with max loss $100 and current loss $0 means a
    new $40 trade gives `reserve_ok == False` (0 + 100 + 40 > 100).
  - `test_reservation_allows_two_small()`: two $40 trades under a $100 cap → the second is accepted (0 + 40 + 40 ≤
    100); a third $40 is refused.
  - `test_working_exit_releases_only_after_fill()`: an open $100 position with a working close order → still
    reserved until `close()` runs.
  - `test_e0_is_prior_close_so_overnight_gap_counts()`: `start_day(1000)`, then the first mark shows a $120 loss →
    `day_record.breach is True` under the 1k cap.
  - `test_breach_not_erased_by_halt()`: a minute with a $105 loss followed by recovery still gives
    `breach True` and `worst_marked_loss == 105`.
  - `test_unlimited_never_blocks()`: `VARIANTS["unlimited"]` → `can_afford(1e9)` and `reserve_ok(1e9, ...)` are both
    `True`.
  - `test_settle_spx_bear_call_itm()`: short 7400/7415 C for 7.50, settlement 7410 → P&L = (7.50 − 10.00) × 100 −
    commissions.
- [ ] **Step 2:** Run `pytest tests/books/test_account.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): simulated account with reserved daily cap and breach ledger`.

### Task 8: Governor (pure)

**Files:**
- Create: `desk/books/governor.py`
- Test: `tests/books/test_governor.py`

**Interfaces:**
- Consumes: `SimAccount` (Task 7), `Event`/`events_on` (Task 1).
- Produces:
  - `Decision(ok: bool, reasons: tuple[str, ...])`.
  - `check_entry(account, proposal, now, quotes, events, losses_today: dict[tuple[str,str], int]) -> Decision`.
    - `proposal` is a `Proposal(ref, underlying, right, short, long, expiry, legs, max_loss, collateral, is_0dte)`.
  - `event_exit_due(position, now, events, expected_move) -> bool`.
- Reason codes are exact strings, all collected rather than returning on the first:

  | Code | Rule |
  |---|---|
  | `first_15_min` | 09:30–09:45 ET |
  | `event_window` | from 10 min before to 15 min after an event time |
  | `fomc_after_1345` | FOMC day, new entry after 13:45 ET |
  | `0dte_after_1500` | new 0DTE entry after 15:00 ET |
  | `overlap_short_strike` | a short strike already short on the same underlying/expiry/side |
  | `widens_position` | the combined position on that expiry would widen a spread |
  | `per_trade_cap` | max loss over the variant's per-trade cap |
  | `open_risk_cap` | open risk would exceed the variant's cap |
  | `daily_cap` | `reserve_ok` fails |
  | `side_closed_two_losses` | two losses on that underlying and side today |
  | `unaffordable` | not enough cash for the collateral |

- `event_exit_due` is True:
  - at or after 15:45 ET on the session before an 8:30 ET release, when the short strike is within 1.0 ×
    `expected_move` of spot
  - on FOMC days at or after 14:00 ET for 0DTE positions

- [ ] **Step 1: Write the failing tests**, one per reason code with a minimal setup, plus:
  - `test_clean_entry_ok()`: 10:30 ET, no events, empty 10k account, $150 max loss → `Decision(True, ())`.
  - `test_spx_15_wide_over_per_trade_cap_10k()`: max loss $750 → `per_trade_cap` in reasons.
  - `test_event_exit_before_nfp()`: a position with its short 20 points from spot and EM 60, at 15:45 ET on the
    session before an NFP day → True. With the short 90 points away → False.
- [ ] **Step 2:** Run `pytest tests/books/test_governor.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): pure governor with exact reason codes`.

### Task 9: Follower books and the replay engine

**Files:**
- Create: `desk/books/followers.py`, `desk/books/replay.py`
- Test: `tests/books/test_followers.py`, `tests/books/test_replay.py`

**Interfaces:**
- Consumes:
  - `parse`, `resolve_expiry`, `link_exit` (Task 2)
  - `BooksStore` (Task 5)
  - `try_fill`, `mark_to_close` (Task 6)
  - `SimAccount`, `VARIANTS` (Task 7)
  - `check_entry`, `event_exit_due` (Task 8)
- Produces:
  - `AlertKey = str`, formatted `"{channel}:{message_id}:{event_id}:{n}"`, where n is the entry's index within the
    message.
  - `class FollowBook(name="t1_follow", variant)` and `class DisciplinedBook(name="t1_disciplined", variant)`.
    Both implement `on_alert(event, parsed, now, ctx) -> list[Order]` and `on_tick(now, ctx) -> list[Order]`.
  - `ReplayInput(day: date, events: list[ChannelEventRow], quotes: QuoteSource, settlements: dict, prev_close:
    dict[str, float])`.
  - `run_replay(inp, books: list[Book]) -> dict[str, BookResult]`.
    - `BookResult(account: str, trades: list[TradeRecord], equity: list[EquityPoint], decisions: list[DecisionRow],
      day: DayRecord)`.
    - `TradeRecord(key: AlertKey, opened_at, entry, closed_at, exit, reason, pnl, inferred_link: bool)`.
    - `DecisionRow(ts, key, accepted: bool, reasons)`.
  - `load_replay_input(store, channels_db, day) -> ReplayInput`.
- Engine rules:
  - **The event stream** is alert events (ordered by `read_at`, then id) merged with 1-second clock ticks over the
    union of quote timestamps.
  - **Each tick** calls `try_fill` on every working order, then `on_tick` for every book (disciplined exits and
    event exits), then a mark every whole minute.
  - **Books are processed in the given list order, but each book only sees its own account and the shared read-only
    inputs.**
  - **A duplicate `new` event** (same channel + message_id) is ignored by both books.
  - **An `edit` event** is parsed again. If it yields an entry whose original order never filled and has expired,
    it becomes a new entry with a new key; otherwise it is logged `edit_ignored`.
  - **A `delete`** is logged only.
  - **Settlement** runs at the session end for positions expiring that day.
- `FollowBook`:
  - opens every `EntryAlert` at 1 contract, limit = credit, else mid
  - `unaffordable` is checked only for `10k`/`1k`
  - closes on linked exits with a debit limit at mid, re-pricing every 60 s by +0.05 up to natural, deadline
    15 minutes
  - otherwise holds to settlement
- `DisciplinedBook`: `check_entry` first (rejections recorded), then the disciplined exits from Global Constraints.
  It ignores a channel exit for a trade it has already closed (`exit_after_close_ignored`).

- [ ] **Step 1: Write the failing tests** (a small fake `QuoteSource` with hand-set quotes; times in ET):
  - `test_follow_takes_overlap_literally()`: two entry alerts 7410/7430 C and 7410/7425 C → `t1_follow/unlimited`
    holds both; `t1_disciplined/10k` rejects the second with `overlap_short_strike`.
  - `test_follow_holds_to_settlement_without_exit()`: an entry filled at 7.30, no exit, settlement 7401 on
    7410/7430 C → P&L = +730 − commissions.
  - `test_disciplined_take_profit_at_60pct()`: entry 7.30, close quotes falling to 4.30 bid/4.40 ask → closed with
    a debit limit at the first tick where `executable_debit ≤ 0.60 × 7.30 = 4.38`, reason `take_profit`.
  - `test_disciplined_stop_2x()`: close cost rises to 14.60 executable → reason `stop`.
  - `test_duplicate_alert_event_creates_one_position()`: the same `new` event twice → one `TradeRecord`.
  - `test_later_edit_cannot_improve_original_fill()`: the original filled at 6.10; an edit to "collect $700"
    received later leaves the trade's entry at 6.10 and logs `edit_ignored`.
  - `test_reverse_book_order_identical()`: `run_replay(inp, [A,B,C,D])` and `run_replay(inp, [D,C,B,A])` give equal
    `BookResult` per account (dataclass equality).
  - `test_replay_is_reproducible()`: running twice gives identical results.
- [ ] **Step 2:** Run `pytest tests/books/test_followers.py tests/books/test_replay.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): t1_follow and t1_disciplined books on a deterministic replay engine`.

### Task 10: Attribution, coverage funnel and the milestone report

**Files:**
- Create: `desk/books/attribution.py`, `desk/books/report.py`
- Test: `tests/books/test_attribution.py`

**Interfaces:**
- Consumes: `BookResult`, `TradeRecord` (Task 9).
- Produces:
  - `attribute(follow: BookResult, disc: BookResult, cutoff_marks: dict[AlertKey, float]) -> Attribution`.
    - `Attribution(follower_only: float, disciplined_only: float, both_filled: float, total_diff: float,
      per_alert: list[AlertDiff])`.
    - It covers only alerts filled by at least one book. Open positions use `cutoff_marks`, the same mark as the
      final `EquityPoint`.
  - `funnel(result, events) -> Funnel(received, supported, affordable, filled, closed)`.
  - CLI: `python -m desk.books.report --day YYYY-MM-DD [--out path.md]` runs `load_replay_input` and `run_replay`
    with `t1_follow/{unlimited,10k,1k}` and `t1_disciplined/{10k,1k}`. It writes a Markdown report with:
    - the per-account trades and minute equity (CSV beside the report)
    - `DayRecord`
    - the funnel per account
    - the 10k and 1k attribution tables
    - a `reproducible: yes/no` line from running the replay twice and comparing

- [ ] **Step 1: Write the failing tests:**
  - `test_three_groups_sum_to_total()`:
    - alerts A (both filled; follower +200, disciplined +120), B (follower only, −300) and C (disciplined only,
      +90)
    - the follower's equity diff vs disciplined is checked: `follower_only == -300`, `disciplined_only == 90`,
      `both_filled == -80` (disciplined − follower on A), and
      `follower_only*-1 + disciplined_only + both_filled == total_diff` with `total_diff` = disciplined − follower
      = (120 + 90) − (200 − 300) = 310
  - `test_unfilled_by_both_excluded()`: alert D, unfilled by both, is absent from `per_alert` and present in
    `funnel.received`.
  - `test_open_position_uses_cutoff_mark()`: an open trade marked at its cutoff value contributes
    (entry − cutoff_mark) × 100 to its group.
- [ ] **Step 2:** Run `pytest tests/books/test_attribution.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Sign convention, written in the report header: differences are disciplined minus
  follower; the follower-only group enters as −(follower P&L).
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(books): attribution, coverage funnel and milestone report`.

### Task 11: Parser blind-label check (roadmap Phase 0 gate)

**Files:**
- Create: `scripts/label_days.py`, `scripts/score_parser.py`; labels in `~/Documents/Personal_Projects/rc-archive/labels/`
  (outside the repo, because they contain message text)
- Test: `tests/test_score_parser.py`

**Interfaces:**
- `label_days.py --n 20 --seed 7` picks 20 random 2026 days from `channels_full_history.json` across `rc`, `2k` and
  `optiont1`. It writes one CSV per day: `message_id,text,label`, with the label column empty.
  - Labels are `entry:<UND> <short>/<long><C|P> <expiry_rule> <credit>`, `exit:<scope> <target>`, `none` or
    `image`.
- `score_parser.py` compares `parse()` against the labels and prints:
  - false entries %
  - missed entries %
  - duplicate bookings
  - exit linkage %
  - image count
  - PASS/FAIL against the roadmap bar: ≤ 2% false, ≤ 5% missed, ≥ 95% exits linked
- **Labelling is done by a fresh subagent that has not seen `desk/alerts_rc.py` or its tests.** It reads only the
  CSVs and the label format above.

- [ ] **Step 1: Write the failing test:** `test_score_counts()` with three hand-made label rows (one entry matched,
  one missed, one false) asserts `missed == 1`, `false == 1`, `matched == 1`.
- [ ] **Step 2:** Run `pytest tests/test_score_parser.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement both scripts.
- [ ] **Step 4:** Run the same command. Expected: PASS. Then dispatch the labelling subagent, run
  `python scripts/score_parser.py`, and record the result in `docs/research/2026-12-03-parser-blind-check.md`
  (counts only, no message text). If it FAILS, fix the parser (Task 2 tests plus new cases) and re-score once on a
  fresh sample (`--seed 8`).
- [ ] **Step 5:** Commit: `test: blind-label parser check and result`.

### Task 12: Deploy the recorder and run milestone 1

**Files:** no new code; `deploy/README.md` from Task 5.

- [ ] **Step 1:** Run the full suite: `pytest -q`. Expected: all pass, with the v0.2 tests unchanged.
- [ ] **Step 2: Ask the owner for deploy authorisation.** Then deploy per memory: back up `.env`, `desk.db` and
  `channels.db`; `git archive` over ssh; `pip install --no-deps --force-reinstall .`; restart
  `options-desk-channels` (new edit and delete handlers); install and start `options-desk-books`.
  - Owner prerequisites:
    - TradeWise's `SCHWAB_APP_KEY` / `SCHWAB_APP_SECRET` and its exact callback URL copied into the desk's `.env`
    - the login isolation test passed (see the early deploy below)
- **Early deploy, before Task 5:** once Tasks 1 and 4 pass, and with the owner's authorisation, deploy only the
  code (no new service). Then the owner runs `--login` outside market hours, and `--check` plus a TradeWise check
  right after, after TradeWise's next refresh, and the next morning.
- [ ] **Step 3:** The next full session, verify in `books.db`:
  - quotes for watched symbols at ≤ 5 s spacing
  - a settlement row at 16:15
  - `channel_events` rows for that day's OptionT1 messages
- [ ] **Step 4:** Copy `books.db` and `channels.db` locally (scratch, outside the repo). Run
  `python -m desk.books.report --day <that day>` twice. Expected: `reproducible: yes`, and the attribution's three
  groups summing exactly to the equity difference for both 10k and 1k.
- [ ] **Step 5:** Commit the milestone write-up `docs/research/<date>-milestone-1.md`: summary numbers and the
  report's tables, with no alert text.
