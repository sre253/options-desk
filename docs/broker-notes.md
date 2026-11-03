# Alpaca broker notes

## Multi-leg (mleg) limit price sign — verified 2026-11-03 (Task 0)
- Rule (Alpaca SDK reference; corroborated by QuantConnect's Alpaca integration): **positive `limit_price` = net debit (we pay), negative = net credit (we receive).**
- Paper test, market closed: SPY 2026-12-18 450P sold / 445P bought (bull put credit spread), qty 1, `type=limit`, `time_in_force=day`.
  Both `limit_price="-4.5"` and `limit_price="4.5"` were **accepted** (status `accepted`), then cancelled (`canceled`). No fill.
- **Alpaca does not validate the sign.** A credit spread sent with a positive price is a debit order and would fill at a terrible price.
  Therefore `mleg_limit_price(net, is_credit)` returns `-abs(net)` for credits and `+abs(net)` for debits, and `submit_spread` refuses
  (returns None, logs error) if a credit order would carry a positive price.
- `filled_avg_price` on a credit fill is expected negative; the journal stores `abs()` as the credit received. Re-check on the first real fill.
- Strikes far from the money are $5 apart (e.g. SPY 449P does not exist); near the money they are $1 apart. Leg selection must use strikes that exist in the chain.
- `time_in_force=day` is accepted for mleg.
