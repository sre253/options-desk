# How RC picks direction, and whether the direction calls hold up (all of 2026)

Scripts in `direction/`:
- `fetch_spy.py`: SPY 1-min bars, Jan 2 – Dec 2 2026, via the desk's Alpaca client (run on the droplet)
- `year.py`: every 2026 SPX/SPY spread alert vs the price afterwards
- `trapyear.py`: bull/bear trap calls
- `dirtest.py`, `trap.py`: the earlier Sep–Dec pass on Yahoo 5-min SPX

Data: SPY minute bars scaled to SPX points by each day's SPX/SPY close ratio. Bars are stored in
`rc-archive/md/spy_1m_2026.csv`, outside the repo. Alerts come from the RC Premium and 2K archive.

## Where the direction comes from (his own words)

- **Indicators:**
  - T5: multi-timeframe overbought/oversold, with ±70 extremes and an "all-TF reversal" alert
  - T6: reversal triangles
  - RLM levels: prev close ± k·ATR
  - "far from fair value / base price"
- **Premarket "trap" scanner:** premarket price vs the prior day's high and low.
  - Above the high = "bull trap": a 5–10 min pop, then a drop.
  - Below the low = "bear trap": the opposite.
- **In practice he fades the day's move,** and usually posts after a small turn has started.

## All 2026 SPX/SPY spread alerts

- 1,001 parsed. 806 were posted in regular hours (9:35–15:45 ET) and had price data: 470 bear calls, 336
  bull puts.

**Before the call** (signed so + means price was already moving his way):
- **vs the day's open:** median −9 pts. 63% fade the day's move.
- **last 30 min:** median +2 pts. Only 39% fade it, so he usually posts after a small turn.
- **spot in the day's range so far:** median 0.59. Only 31% in the outer quarter.

**After the call** (+ = his direction; ±4% is the 95% noise band):

| Horizon | His calls right | Random time, coin-flip side |
|---|---|---|
| 5 min | 51% | 48% |
| 15 min | 49% | |
| 30 min | 48% | 49% |
| 60 min | 49% | |
| close | 48% | 50% |

- **Within 60 min:** median best move his way 9.2 pts, median worst against 9.4 pts. The random baseline's
  best move is 8.7 pts.
- **First to ±10 SPX pts:** his way 44%, against 47%. Random baseline: 45% / 47%.
- **By month,** the 30-min hit rate runs from 35% to 53%. September's 5-min 58% is the only month outside the
  noise band.
- **Fading the day's move** (504 calls): 51% right at the close.
- **Going with the day's move** (302 calls): 43% right at the close, median −4 pts.

## Trap calls, 2026

- **Pre-open trap calls about SPX/indices** (posted before 9:30): 3 of 8 right on the 9:40 → 11:00 direction.
  Many trap messages come after the open and describe a move already under way.
- **Base rates over 230 days:**
  - the first 10 minutes' direction reversed by 11:00 on 52% of days
  - premarket above the prior-day high → lower at 11:00 on 48% of 54 days
  - premarket below the prior-day low → higher at 11:00 on 53% of 45 days
- **No trap edge.** Sep–Dec's 64% (7 of 11 days) was small-sample noise.

## Why it looks right in the channel

1. **ATM spreads plus a 35–40% take.** Any 5–10 pt wiggle his way books a "win", and SPX moves about 9 pts
   each way within an hour.
2. **Running commentary.** Predictions and "as expected" messages are posted around moves as they happen.
3. **Both-way scripts.** For example: "bull trap: up 5–10 min, down 1–2 h, then bullish again".
4. **Losers drop out of the count.** They are rolled, held "for high-risk traders", or not mentioned. Tallies
   like "52 of 55" count booked gains.
