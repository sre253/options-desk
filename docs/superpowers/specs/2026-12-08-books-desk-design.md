# Options desk books: design doc (as built, 2026-12-08)

How the desk in `2026-12-08-books-desk-spec.md` is built: services, data, modules, the replay engine, the paper
runner and operations. Decisions and their reasons are in `docs/decisions-log.md`. The original design is in
`2026-12-02-multi-book-desk-design.md`, and the trade card design in `2026-12-07-eod-trade-card-design.md`.

## 1. Shape

```
 Telegram channels ──► options-desk-channels ──► channels.db (events: new / edit / delete, read_at; screenshots)
                                                     │ read-only
 Schwab market data ◄── options-desk-books (recorder) ┤
          │                 quotes, chains, daily bars, settlements, watch list
          ▼                                          ▼
                         books.db ◄──────────────────┘
                             │ read (+ outbox, alerts_sent, book_days, book_carry, screen_reads)
                             ▼
            options-desk-paper (paper runner, every 60 s)
              replay today to "now" ─► books ─► governor ─► sim fills ─► decisions / trades
                             │
                             ├─► Telegram: books group (follow books, pre-open, login reminder, scorecard)
                             ├─► Telegram: own alerts group (own books, scorecard)
                             └─► after the close: book_days, carry, report .md/.csv, scorecard, trade card PNG
```

- **v0.2 (`options-desk` unit, `desk.db`) runs untouched.** The books never send orders anywhere: there is no
  order endpoint in their Schwab client.
- **Pure core, thin shell.** Books, governor, sim, market features and attribution are pure functions (no I/O, no
  wall clock). Only the recorder, the paper runner, the stores, the Telegram sender and the screenshot reader do
  I/O.

## 2. Services (systemd, droplet, user `optionsdesk`, `/opt/options-desk`)

| Unit | Command / role | Writes | Notes |
|---|---|---|---|
| `options-desk` | v0.2 paper bot | `desk.db` | Never touched |
| `options-desk-channels` | Telethon reader (`desk.channels --listen`) | `channels.db`, `data/media/` | Own session file; only one program may use it at a time. Stores no row for a text-less post (a later edit carries the text) |
| `options-desk-books` | Recorder (`desk.books.recorder`) | `books.db` | Polls every 3 s, at most 60 Schwab requests a minute, from 20:00 ET the evening before a session to 17:00 ET |
| `options-desk-paper` | Paper runner (`desk.books.live`) | `books.db` (outbox, sent keys, results), `data/reports/` | `MemoryMax=300M`; normally the only unit restarted on deploy |

## 3. Data

**channels.db** (written by the reader; everything else opens it read-only):
- `channel_events`: `channel, message_id, kind (new|edit|delete), posted_at, text, read_at`. An edit is a new row,
  and the original is kept.
- `channel_media`: saved screenshots (files in `data/media/`).

**books.db** (rollback-journal mode, about 1.2 GB; quotes are most of it):

| Table | Holds |
|---|---|
| `quotes` | Distinct bid/ask/last per symbol with exchange time and observation times (`seen_first`, `seen_last`). Index `quotes_sym_last` is built by hand in the quiet window |
| `watch` | Contracts to record and why (`alert:*`, `own:<account>`, `watch_only:*`) |
| `settlements` | Settlement values per root and expiry |
| `daily_bars` | Daily OHLC for $SPX, $XSP and SPY, session days only |
| `alert_cursor`, `recorder_events` | Recorder progress and events (chain gaps, login lapses) |
| `screen_reads`, `screen_calls` | Spreads Claude read from screenshots (per message and hash); the daily call budget |
| `paper_outbox`, `alerts_sent` | Telegram messages to send and the keys already sent (`{day}\|{account}\|{key}\|{kind}`, `{day}\|scorecard`, `{day}\|scorecard\|card`, …). Outbox text is deleted after sending |
| `book_days` | Per account per day: P&L, realised, marked, trades, wins, losses, worst loss, breach |
| `book_carry` | Positions still open at a day's end (JSON), restored by the next day's replay |

Timestamps are stored as UTC ISO-8601 text; days and expiries as ISO dates. The decision clock is ET.

## 4. Modules (`desk/books/`)

| Module | Role |
|---|---|
| `settings.py` | `BooksSettings` from the droplet `.env` (channels, Schwab, Telegram chats, `PAPER_ALERT_ACCOUNTS`, models) |
| `calendar.py` | NYSE sessions and early closes (2026–27), the event calendar (`events.csv`) |
| `schwab.py` | Read-only Schwab client: OAuth refresh, batched quotes, chains, OCC symbols, `option_root` (SPX vs SPXW, AM/PM) |
| `recorder.py` | Watches alerted legs plus a strike ladder, near-the-money chains (`CHAIN`: SPX ±150/5 expiries, XSP and SPY ±20/5), daily bars after 16:20 ET, settlements |
| `store.py` | `BooksStore`: the books.db schema and queries (quotes, watch, bars, carry, outbox) |
| `model.py`, `sim.py` | Value types; the fill model (`try_fill`), natural marks, regular hours, the R42 `held_until` |
| `account.py` | `SimAccount`: cash, positions, working orders, the reserved daily cap, the breach ledger; `Limits` |
| `governor.py` | `check_entry` (reason codes), event exits |
| `market.py`, `vol.py` | ATR, realised vol, trend, `DayTracker`, expected move; Black-Scholes IV and delta in trading time |
| `followers.py` | `FollowBook`, `DisciplinedBook` (t1_ and rc_ names): entries, edits, exit linking, follow exits, held entries |
| `own.py` | `OwnBook`, `RcFadeBook`, `PremiumBook`: own triggers, TP/stop/time exits, `SPX_FADE_LIMITS` |
| `expiry.py` | Books-side expiry resolution (weekend or holiday dates roll to the next session) |
| `screenshots.py` | Claude vision reader (structured output) for channel screenshots, with a daily call cap |
| `watch_only.py` | MK single-option alerts: record only |
| `replay.py` | The deterministic one-day replay engine; caption edits counted as new; carry restore |
| `attribution.py` | Follow vs disciplined: follower-only / disciplined-only / both, summing to the difference |
| `report.py` | `make_books`, `make_own_books`, the day's written report and CSVs; local `--chain` backtests |
| `live.py` | The paper runner: passes, outbox, Telegram routing, pre-open note, login reminder, end-of-day |
| `scorecard.py`, `card.py` | The phone scorecard text; the trade card PNG (Pillow, bundled font) |
| `telegram.py` | The books bot: plain-text messages and photos, fault classification |

Outside the package: `desk/channels.py` (reader) and `desk/alerts_rc.py` (the RC/OptionT1 parser; its behaviour is
frozen) plus `desk/alerts_llm.py` (the LLM extractor used for parser checks).

## 5. The replay engine (`replay.py`)

**Input** (`load_replay_input`) for one day:
- that channel's events from the previous close to the settlement time
- the quotes of only the symbols the books need (watched legs and chains), loaded lazily
- daily bars (`DAILY_SYMBOLS`), settlements and calendar events
- the previous day's carry

**Preparation:**
- `caption_edits_as_new` relabels the first edit (within 5 min) of a picture-only post as "new".
- Expiries are resolved from `posted_at`.

**Clock:**
- Whole seconds from the earlier of 09:30 ET and the first alert to the settlement time (close + 15 min).
- Before 09:30, idle seconds are skipped to the next alert or wake time, so carried positions don't force
  per-second ticks.

**Each second:**
1. Apply the alerts read at that second (`on_alert`).
2. `try_fill` every working order.
3. Each book's `on_tick`: own triggers, exits, reprices, held-entry release.
4. Settle at the settlement time.
5. Mark on whole minutes into the equity ledger.

**Isolation:**
- Every (book, variant) has a fresh `SimAccount` and `BookCtx`. Books share only read-only inputs.
- The order of the books doesn't matter (tested).

**Output:** per account, a `BookResult`:
- trades (entry, exit, reason, P&L, alert price)
- decisions (reason codes)
- the equity ledger
- carry rows

The same engine runs the live paper runner, the end-of-day report and local multi-day backtests. Backtests run on a
copied database only.

## 6. Books in code

- **`_Book`:** the shared base. Its hooks are `on_alert`, `on_tick` and `gate`; `ctx.log(now, key, code)` records a
  decision.
- **`FollowBook`:**
  - entry: a limit at the posted credit for 5 min (fills at mid), then one market look (natural ≥ posted − 0.25)
  - exit: market if worth more than $10, else a limit at entry − 0.10
  - `any_hours` orders, so it can fill out of hours
- **`DisciplinedBook`:**
  - holds alerts from before the open in `ctx.held` until 09:30 (`held_until_open`), then calls
    `check_entry`
  - desk exits; urgent closes at the natural price
- **`OwnBook`:**
  - the shared own-book base: a per-day state dict, per-product `DayTracker`s (prints at or after 09:30 by exchange
    time)
  - entries go through `check_entry` with the account's `Limits`
  - the take profit is priced at mid and steps 0.05 toward natural every 60 s; the stop and time exit close at the
    natural price
- **`RcFadeBook(variant, name, tp_keep, stop_mult, max_hold_min, limits, product, atr_days)`:**
  - evaluates at second 0 of each minute from `START` = 09:30
  - a trigger fixes its strikes and expiry from that second's spot, then waits up to second 59 for a leg-complete
    live chain quote (the chain is polled about once a minute), else `no_live_chain`
  - a trigger is identified by direction and extreme time; a traded trigger is never re-traded
  - `MAX_ENTRIES = 3`; one open position per underlying (`position_open`)
- **`PremiumBook(variant, name, iv_ratio, products)`:** slots every 30 min. The plan is fixed at second 0; the
  chain-dependent parts (IV, deltas, strikes) are read at the first second up to :59 with a live chain.
- **The book list:**
  - `make_books("t1")` / `make_books("rc")`: follow unlimited/10k/1k plus disciplined 10k/1k
  - `make_own_books()`: 4 rc_fade versions × (10k on SPX, uncapped; 1k on XSP) plus 2 premium versions × (10k, 1k),
    12 accounts in all

## 7. Fill model (`sim.py`)

- **When an order can fill:** at or after its creation + 2 s, with every leg's quote observed within 5 s. Fills
  happen in regular hours unless the order is `any_hours`.
- **Combo prices:** for a combo at bid B / ask A, the natural credit is B and the natural debit is A.
  - Follow-book limits fill when the combo midpoint reaches the limit.
  - The disciplined and own books' urgent closes use the natural price.
- **Deadlines:** an entry deadline passes unfilled → `entry_unfilled`.
- **Costs:** `$0.65` per contract commission, plus index fees (SPX $0.60; NDX $0.75; RUT $0.18). These are
  unverified against Schwab's site.
- **Marks:** the cost to close at the natural price. A stale mark is flagged, never invented.
- **Settlement:** at the official value, or at intrinsic from the close for ETFs. Index results are flagged
  uncalibrated until real index fills exist.

## 8. Paper runner (`live.py`)

**Every 60 s (R55):**
1. Re-run today's replay to "now" for every book (follow and disciplined for OptionT1 and RC, plus the own books).
2. Diff the new decisions, fills and exits against the keys already sent.
3. Queue one message per new event in `paper_outbox`, for the accounts in `PAPER_ALERT_ACCOUNTS`.
4. Add the own books' new legs to `watch` (`own:<account>`) so the recorder quotes them.

**Hours:** passes also run overnight from 20:15 ET the evening before a session, and from 00:00 to 09:30.

**Routing:**
- Own books go to the own group; everything else goes to the main group.
- The scorecard and trade card go to both.
- The pre-open note (09:00–09:30) and the login reminder (16:30 ET, when the login expires within 48 h) go to the
  main group only.

**Delivery:**
- At most a fixed number of messages per run.
- A channel fault (401/403/404, chat migration, or 2 refusals in a row) stops the run and marks nothing as sent.
- Corrections go out as "[account] correction: …".

**End of day (after the settlement time, ≈16:20 ET):**
1. A final replay.
2. Write `book_days` and `book_carry`.
3. Write the report (`data/reports/books-<day>.md` and per-account trade and equity CSVs).
4. Send the scorecard, then the trade card PNG (if the card fails, the error type is logged and the card skipped).

**Restarts are safe:** the runner rebuilds the day from recorded data, and the sent-keys table prevents repeats.

**Memory:** peak about 110–145 MB on a full chain day (cap 300 MB).

## 9. Screenshots (`screenshots.py`)

- **Reading:** new screenshots from the followed channels are sent to Claude (`SCREENSHOT_MODEL`, structured
  output), capped at `SCREENSHOT_DAILY_MAX` calls per ET day, with retries on transient errors.
- **Storage:** the result is the list of spreads shown in the picture (no prices), stored in `screen_reads` per
  message.
- **Use:** a bare "take gains" exit links to those spreads when the screenshot came from the same channel within
  ±120 s. The link acts at the screenshot's arrival time.
- **Entries:** the books do not enter trades from screenshots (decisions-log O1).

## 10. Deploy and operations

**Deploy** (owner approval required each time):
1. `git archive <commit> | ssh deployer@<droplet> 'sudo -u optionsdesk tar -x -C /opt/options-desk'`
2. Write `DEPLOYED_COMMIT`.
3. `venv/bin/pip install -q --no-deps --force-reinstall .`
4. Run a smoke check.
5. `sudo systemctl restart options-desk-paper` (restart the other units only when their code changed).

**Never:** push to GitHub to deploy, read or print `.env`, or log the bot token.

**Backups:**
- `books.db`: only between 17:00 and 20:00 ET. The CLI `.backup` restarts on every recorder write.
- `channels.db` and `.env`: before deploys that touch them.

**Heavy work runs locally:**
- Full-day replays and `report --chain FROM TO` run on a local copy of the databases, never by hand on the droplet
  (it has ~1 GB RAM shared with TradeWise).
- Build the quote index (`scripts/build_quote_index.py`) only in the quiet window.

**Weekly:** the Schwab re-login (`python -m desk.books.schwab --login`), prompted by the 16:30 reminder.

## 11. Testing

- **Unit tests:**
  - parser
  - sim fixtures
  - governor reason codes and their order
  - account cap reservation and breaches
  - each book's triggers and exits on synthetic paths and chains
- **Replay tests:**
  - order invariance
  - no look-ahead (quotes before receipt, later edits, screenshot links)
  - carry across days and weekends
  - caption edits
  - held entries
- **Runner tests:** outbox keys, routing, faults, end-of-day, the trade card renders.
- **Size:** 1,194 tests pass (Dec 8). Tests use synthetic messages only, never real channel text.

## 12. Known limits

- **Expected move for event exits** is a placeholder (a fixed fraction of spot), not the ATM straddle.
- **Index fills are uncalibrated** until real fills exist (paperMoney or live).
- **The chain is polled about once a minute,** so own-book entries wait up to the end of the minute for a live
  quote.
- **Picture-only alerts are not traded.** The channel reader stores no row for a text-less post.
- **The live executor (`schwab_live`), entry confirmation and reconciliation** (original spec 6.5) are not built
  yet. Target: Dec 18–22.
