# Deploying options-desk (Ubuntu droplet)

Run these as the owner (a sudo-capable user). Never paste API keys or tokens into chat or tickets;
type them into the `.env` file on the server yourself.

## 0. Prerequisites

- This bot needs its OWN Alpaca paper account (separate from the one TradeWise uses), so positions
  and orders never mix. Generate paper keys for that account.
- The GitHub repo `sre253/options-desk` must be created by the owner and this code pushed to it first.
- `UNIVERSE` in `.env` is a plain comma-separated list (`SPY,QQQ,IWM`); systemd strips quotes, so do not use JSON there.
- Python 3.11 or newer is required. Check:

  ```
  python3 --version
  ```

  If it is older than 3.11, install 3.12 from deadsnakes:

  ```
  sudo add-apt-repository ppa:deadsnakes/ppa
  sudo apt update
  sudo apt install python3.12 python3.12-venv
  ```

  and use `python3.12` instead of `python3` in step 3.

## 1. Install packages and create the service user (no login shell)

```
sudo apt update
sudo apt install -y python3-venv git
sudo useradd --system --create-home --home-dir /home/optionsdesk --shell /usr/sbin/nologin optionsdesk
```

## 2. Read-only GitHub deploy key and clone (as the service user)

```
sudo -u optionsdesk mkdir -p -m 700 /home/optionsdesk/.ssh
sudo -u optionsdesk ssh-keygen -t ed25519 -N "" -C "options-desk deploy" -f /home/optionsdesk/.ssh/id_ed25519
sudo cat /home/optionsdesk/.ssh/id_ed25519.pub
```

Add that public key in GitHub: repo `sre253/options-desk` > Settings > Deploy keys > Add deploy key
(leave "Allow write access" UNCHECKED). Then trust GitHub's host key and test:

```
sudo -u optionsdesk sh -c 'ssh-keyscan github.com >> /home/optionsdesk/.ssh/known_hosts'
sudo -u optionsdesk ssh -T git@github.com
```

(It should greet you by repo name, then say shell access is not provided.) Clone:

```
sudo mkdir /opt/options-desk
sudo chown optionsdesk:optionsdesk /opt/options-desk
sudo -u optionsdesk git clone git@github.com:sre253/options-desk.git /opt/options-desk
```

## 3. Create the virtualenv and install

```
sudo -u optionsdesk python3 -m venv /opt/options-desk/venv
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install --upgrade pip
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install /opt/options-desk
```

(Equivalent to `pip install .` from inside `/opt/options-desk`.)

## 4. Create `.env` and the data directory

```
sudo -u optionsdesk mkdir -p /opt/options-desk/data
sudo -u optionsdesk cp /opt/options-desk/.env.example /opt/options-desk/.env
sudo chown optionsdesk:optionsdesk /opt/options-desk/.env
sudo chmod 600 /opt/options-desk/.env
sudo -u optionsdesk nano /opt/options-desk/.env
```

Replace every `PASTE_..._HERE` placeholder with your real values. Make sure these are set:

```
ALPACA_TRADING_URL=https://paper-api.alpaca.markets
DB_PATH=/opt/options-desk/data/desk.db
```

## 5. Smoke test (read-only, as the service user, before enabling)

```
cd /opt/options-desk
sudo -u optionsdesk /opt/options-desk/venv/bin/python scripts/smoke.py
sudo -u optionsdesk /opt/options-desk/venv/bin/python scripts/smoke.py --send-test-alert
```

The first command prints, per underlying, the chain size and either a would-be idea or a skip reason.
It never places or cancels orders and works outside market hours (it reports `market open: False`).
The second also sends "options-desk test alert" to Telegram; confirm it arrives.

## 6. Install and start the service

```
sudo cp /opt/options-desk/deploy/options-desk.service /etc/systemd/system/options-desk.service
sudo systemctl daemon-reload
sudo systemctl enable --now options-desk
systemctl status options-desk
```

## 7. Logs

```
journalctl -u options-desk -f
```

## Changing configuration

`.env` is read once at startup. After changing ANY value (including `KILL_SWITCH_RESET=1` to clear
the kill switch), run:

```
sudo systemctl restart options-desk
```

Setting `KILL_SWITCH_RESET` back to `false` also needs another `sudo systemctl restart options-desk`.

## Upgrading to rules v0.2 (2026-11-17)

v0.2 trades $5-wide spreads on 20 tickers, sized against a $25k book, so the old v0.1 values in
`/opt/options-desk/.env` MUST be changed or they override the new defaults (a $500 book blocks
every $5 spread). Edit `.env` and set:

```
ACCOUNT_SIZE=25000
RULES_VERSION=v0.2
UNIVERSE=SPY,QQQ,IWM,DIA,GLD,TLT,XLF,AAPL,MSFT,NVDA,AMZN,META,GOOGL,TSLA,AMD,AVGO,NFLX,PLTR,COIN,MSTR
EARNINGS_CSV=/opt/options-desk/data/earnings.csv
```

Earnings dates (used only to tag "EARNINGS PLAY" entries, never to block) come from yfinance.
Install it once into the service venv and refresh the file weekly:

```
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install "yfinance>=0.2.40"
cd /opt/options-desk && sudo -u optionsdesk /opt/options-desk/venv/bin/python scripts/fetch_earnings.py \
  --symbols AAPL,MSFT,NVDA,AMZN,META,GOOGL,TSLA,AMD,AVGO,NFLX,PLTR,COIN,MSTR \
  --out /opt/options-desk/data/earnings.csv
```

(e.g. a Sunday cron entry for the `optionsdesk` user running the second command). Then follow
"Updating" below and run the smoke test before relying on it.

## Updating

```
sudo -u optionsdesk git -C /opt/options-desk pull
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install --upgrade --force-reinstall --no-deps /opt/options-desk
sudo systemctl restart options-desk
```

## Telegram channel reader (read only, 2026-12-02)

`python -m desk.channels` reads alerts from Telegram channels with a Telethon *user* login (the
same approach as TradeWise's gap analyzer) and stores them in `data/channels.db`. It never trades
or sends anything, and runs as its own service so it can't affect the trading bot.

1. In `/opt/options-desk/.env` set `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` (my.telegram.org),
   `TELEGRAM_CHANNELS` (comma-separated usernames or ids),
   `TELEGRAM_SESSION=/opt/options-desk/data/telegram` and
   `CHANNELS_DB_PATH=/opt/options-desk/data/channels.db`.
2. Install Telethon: `sudo /opt/options-desk/venv/bin/pip install 'telethon>=1.36,<2'`
3. Log in once, interactively (phone, the code Telegram sends to the app, 2FA password):
   ```
   cd /opt/options-desk
   sudo -u optionsdesk /opt/options-desk/venv/bin/python -m desk.channels --auth
   ```
   This is options-desk's own session. Never copy TradeWise's `telegram.session`: one session
   used by two programs at once can get the login revoked.
4. Read once: `sudo -u optionsdesk /opt/options-desk/venv/bin/python -m desk.channels --hours 24`
5. Run continuously:
   ```
   sudo cp /opt/options-desk/deploy/options-desk-channels.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now options-desk-channels
   journalctl -u options-desk-channels -f
   ```
   If the login is ever lost the service exits with status 3 and stays stopped (no crash loop):
   repeat step 3, then `sudo systemctl start options-desk-channels`.

## Books recorder (Schwab quotes, read only)

`python -m desk.books.recorder` follows the alert channels in `data/channels.db`, watches the
contracts the alerts name, and records Schwab quotes and settlements into `data/books.db`. It never
trades. It needs `SCHWAB_APP_KEY` and `SCHWAB_APP_SECRET` in `/opt/options-desk/.env`.

1. Log in to Schwab once, interactively (writes its own token file, separate from TradeWise's):
   ```
   cd /opt/options-desk
   sudo -u optionsdesk venv/bin/python -m desk.books.schwab --login
   ```
2. Check it: `sudo -u optionsdesk venv/bin/python -m desk.books.schwab --check`
3. Restart the channel reader first, so it runs the deployed code (same-text edits dropped,
   deletes recorded for every subscribed channel) before the recorder reads its events:
   ```
   sudo systemctl restart options-desk-channels
   ```
4. Install and run:
   ```
   sudo cp /opt/options-desk/deploy/options-desk-books.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now options-desk-books
   journalctl -u options-desk-books -f
   ```
   The unit is sandboxed (`ProtectSystem=strict`, `ProtectHome=yes`): it can write only
   `/opt/options-desk/data`, so keep `SCHWAB_TOKEN_PATH` and `BOOKS_DB_PATH` under `data/`.
5. Repeat step 1 weekly: the Schwab login lasts 7 days. When it lapses the service exits with
   status 3 (also if the token lapses while running) and stays stopped (no crash loop); re-login, then
   `sudo systemctl start options-desk-books`. Exit 2 means the Schwab keys are missing.
   A TradeWise (or any other) Schwab login with the shared app can invalidate this token before the
   7 days: the recorder then sees auth refused on every poll and also exits 3 after 5 polls in a row
   (network errors and Schwab 5xx never stop it; they show as `quote_gap` rows in
   `recorder_events`). Re-login and start it the same way.

### channel_events coverage (milestone 1 note)

`channel_events` (the books' alert stream, with edits and deletes) exists only from the milestone 1
deploy of the channel reader. Messages stored before it are in `channel_alerts` only and are not
backfilled, so the books cannot replay days before then. A catch-up read
(`python -m desk.channels --hours N`) after a reader outage inserts the missed messages with
`read_at` = the catch-up time: the books treat them as received then (late), which is the honest
paper result, not the time they were posted.

## Paper runner and Telegram alerts (books, milestone 2)

`python -m desk.books.live` re-runs today's replay to "now - 15 s" every `PAPER_RUN_SECONDS`
(60) for every book. It sends the owner's private group one message per new entry decision,
fill, exit or correction of the `PAPER_ALERT_ACCOUNTS` accounts (default
`rc_fade/1k,premium/1k,t1_follow/10k,rc_follow/10k`; every other account is only in the
scorecard), at most 18 a run, 1.1 s apart, and a 09:00 ET pre-open note (SPY). At 16:20 ET (13:20
on early closes) it writes, once, `data/reports/books-YYYY-MM-DD.md` (with CSVs) and the
`book_days` rows, and saves the scorecard; sending is retried each minute until 23:59 ET.
Carry (owner ruling 2026-12-06): the same 16:20 step writes the day's `book_carry` rows, the
positions still open (overnight, weekend, 1-7 DTE premium) with their working closes. Every
pass of the next session day (the 20:15 overnight pass included) replays with them, so they keep
their exit rules until they exit or expire; `book_days` counts a carried trade's P&L per day
(its P&L less its P&L at the previous day's end). When the previous day's final step has not
run, the pass replays without them and logs `carry missing for YYYY-MM-DD` once a day.
`python -m desk.books.report --day D` uses the stored carry of the previous session
(`--no-carry` to replay the day alone). For a local multi-day backtest,
`python -m desk.books.report --chain FROM TO --books-db copy.db --out dir/x.md` replays each
session day in order and writes `book_carry` after each day (and `dir/books-YYYY-MM-DD.md`): it
WRITES the db, so run it only on a copied books.db on your machine, never by hand on the
droplet (it would replace the live runner's carry rows).
Optional second group for the desk's own books (rc_fade*, premium*): create it, add the same
bot, find its id with `--find-chat`, and set `BOOKS_TELEGRAM_OWN_CHAT_ID=<chat_id>` in `.env`
(restart the unit). Then own-book entries, fills, exits and corrections go to that group, the
follow books (t1_follow*, rc_follow*) stay in the main one, the 16:20 scorecard goes to both,
and the pre-open note and Schwab login reminder go to the main group only. Each group fails
on its own: a channel fault logs one ERROR a day naming `BOOKS_TELEGRAM_CHAT_ID` or
`BOOKS_TELEGRAM_OWN_CHAT_ID` while the other group keeps getting messages; the 18-a-run cap
is shared. Unset, everything goes to the main group. `--test` sends to both ("sent main",
"sent own"); the startup log says whether own routing is on.
It uses its own bot and group, never v0.2's `TELEGRAM_*` settings; with them missing it logs
and does not send (it still replays, watches own-book legs and writes the report).

1. Bot (owner): in Telegram, talk to @BotFather, `/newbot`, keep the token. Create a private
   group with only you and the bot (a group, not a channel: replies must reach the bot), and
   send one message in it.
2. In `/opt/options-desk/.env` set `BOOKS_TELEGRAM_BOT_TOKEN=<token>`.
3. Find the chat id (calls `getUpdates`; prints only id, type and title of the groups the bot
   is in, never the token):
   ```
   cd /opt/options-desk
   sudo -u optionsdesk venv/bin/python -m desk.books.telegram --find-chat
   ```
   Set `BOOKS_TELEGRAM_CHAT_ID=<chat_id>` (a negative number) in `.env`, then
   `sudo -u optionsdesk venv/bin/python -m desk.books.telegram --test`.
4. Screenshots: install the `llm` extra and set `ANTHROPIC_API_KEY` in `.env`; without either
   the runner logs once and skips screenshots:
   ```
   sudo -u optionsdesk /opt/options-desk/venv/bin/pip install 'anthropic>=2.16'
   ```
5. Once, before enabling the unit, reinstall the venv from this commit (the script imports
   `desk.books.store` from the installed package:
   `sudo -u optionsdesk /opt/options-desk/venv/bin/pip install --upgrade --force-reinstall --no-deps /opt/options-desk`),
   then build the quote index between 17:00 and 20:00 ET (the
   recorder is idle; the build holds books.db's write lock and needs free disk of 2x the db). It
   prints the time taken; without the index the runner works, only slower:
   ```
   cd /opt/options-desk
   sudo -u optionsdesk venv/bin/python scripts/build_quote_index.py --db data/books.db
   ```
6. Install and run:
   ```
   sudo cp /opt/options-desk/deploy/options-desk-paper.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now options-desk-paper
   journalctl -u options-desk-paper -f
   ```
   Same sandbox as the recorder (writes only `data/`), `Nice=10`, `MemoryMax=300M`. Logs hold
   counts only. Sent messages are keyed in `books.db` `alerts_sent`, so a restart never re-sends.
   A Telegram channel fault (401/403/404, chat not found, group migrated, or two refusals in a
   row) logs one ERROR a day naming `BOOKS_TELEGRAM_CHAT_ID`: nothing is discarded; fix the chat
   id (`--find-chat`) or re-add the bot and the backlog is sent.
   Overnight: the live alerts also run 20:15 ET to 09:30 ET for the next session day (Cboe's
   overnight session, where RC posts; Sunday evening covers Monday), after that evening's
   scorecard retries. Login reminder: once a day, at the first run from 16:30 ET, one message
   when the books' Schwab login is missing, expired or expires within 48 hours; log in again on
   the droplet with `sudo -u optionsdesk venv/bin/python -m desk.books.schwab --login`.
   Exit 2 (no restart) means bad settings or a missing `BOOKS_DB_PATH`: start the recorder
   first (it creates books.db) or fix the path, then `sudo systemctl start options-desk-paper`.
