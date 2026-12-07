# Alert logic beyond the SPX credit spreads (2026-12-07)

Question from the owner: the books only follow index/ETF credit spreads. What is the logic behind the
other alerts (strike choice, targets, stops), and do they work? Research only: nothing new is enabled.

Sources: RC and OptionT1 archive (`rc-archive/alerts2026.json`, 2026-01-01 to 2026-12-02) plus the
recorder's channels.db (to 2026-12-07); public hourly/daily prices for the underlyings. Option prices
are NOT recorded for these symbols, so outcome checks are estimates (Black-Scholes with the implied vol
backed out of the alert price, hourly bars, no bid/ask spread). Treat results as rough. Scripts live in
the session scratchpad, not in the repo. No channel message text is reproduced here.

## What the books miss (RC, since 2026-09-01)

| Alert type | Count | Books today |
|---|---|---|
| Credit spreads on index/SPY/QQQ/IWM | 585 | traded |
| Credit spreads on other symbols (USO, DIA, TSLA, GLD, META, SNDK...) | 122 | skipped (skip message since 25b6562) |
| MK single calls/puts with 3 targets and a stop | 62 | not parsed |
| Iron flies, debit spreads, naked sells, adjustments | ~70 | not parsed |
| Spreads with no symbol written (ETF strikes, e.g. QQQ) | ~40 | not parsed |

## 1. MK single-option alerts (250 in 2026, ~1 per trading day)

- **When / what:** posted 09:30-10:00 ET (94%); 95% calls; any liquid name moving that morning
  (SPY 29, MU, AMD, INTC, COIN, META...). 92% of alerts were on a stock that gapped at the open in the
  trade's direction (median gap 3.6%): a gap-and-go momentum entry. MK also posts Nasdaq futures
  S1-S3/R1-R3 levels with a bias ~15 min before.
- **Strike:** the listed strike nearest the price (median 0.04% from the open; 71% within 2%).
- **Expiry:** 0-4 days (median 2).
- **Targets and stop are fixed percentages of the premium, not chart levels:** T1 1.22x (+20%),
  T2 1.57x (+50%), T3 2.05x (+100%), stop 0.50x (-50%); spread across alerts p10-p90 is only a few %.
  In stock terms T1 needs ~0.27 ATR(14) of favourable move, T2 ~0.64, T3 ~1.1; the stop ~0.8 ATR adverse.
- **Self-reported results:** monthly "target hits" 75-90%. A "hit" is T1 (+20%) while a stop is -50%,
  so the break-even hit rate is ~71%. Follow-ups announce targets but almost never stops (2 posted vs
  37 in the monthly reports).
- **Independent estimate (250 alerts):** T1 reached ~76% (matches the claim). Average per $1 premium:
  all out at T1 else stop/expiry +3.5%; one third at each target -2.7%. Before the bid/ask spread,
  which on 0-2 DTE options of gappers can easily cost more than that. Verdict: high hit rate by
  construction, roughly zero expectancy.

## 2. Credit spreads on stocks/ETFs (323 scored, 2026)

- Short strike at or slightly in the money at posting (median -0.34%; i.e. ~50-delta), credit ~47% of
  the width, mostly 0-1 DTE. Economically a directional coin-flip bet, not a high-probability spread.
- Held to expiry: win rate 51%, +1.1% of width per trade (RC often exits earlier; not modelled).
  By symbol the samples are small (DIA 33, TSLA 24, USO 22...); nothing stands out reliably.

## 3. SPX same-day iron flies (55 scored)

- Centre at the current SPX price (median offset 0.1 pt), wings 20 pt, credit ~50% of the wing,
  70% posted in the last hour (15:00 ET): a "pin" bet that SPX closes near the price at 3 pm.
- Held to the close: win rate 62%, average +$92 per fly against ~$985 max risk. Positive but a small,
  rough sample.

## 4. 5K-to-10K challenge group (recorded since 2026-12-03 only)

No "10K to 50K" group is recorded; this is the closest (cash Webull account; account target since
raised to $33K). Four days only, so this is a description, not a verdict.
- Buys single puts (one strangle), 1-2 contracts, 1.4-6% out of the money, 1-12 days to expiry,
  usually late afternoon, held overnight and sold at the 07:30 ET extended-hours open.
- Posted closes: NVDA put +112%, SPY puts +19%, +20%, +11%; one SPY put from before the recording
  was closed "recovering" (entry unknown, likely a loss); one NVDA put closed without a price.
- "400% up" posts referred to prices after the alert had already been closed.
- The thesis is directional (bearish all week, "puts regardless of the trend"); SPY fell ~2.5% and
  NVDA ~13% over these days, which explains the wins.
- 28 older messages were deleted at once on 2026-12-04 22:54 ET, just before a free-pass intake;
  their content was never recorded, so the pre-Dec-3 record can't be checked.
- 2026-12-07: SPY FOMC strangle (put ~2% OTM, call ~1.6% OTM, 12/11), open.
