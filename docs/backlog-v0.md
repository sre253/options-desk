# Paper bot v0 — follow-up backlog (from final review, 2026-11-03)

Week 1 (not blocking paper trading):
1. Lost entry reply: write the pending row before submit, keyed by client_order_id, and let sync resolve it by client id (an entry that 404s and then fills is currently unmanaged until nightly reconcile alerts).
2. Exit attempt 404: require two 404s on separate cycles before marking an attempt dead.
3. systemd: add `RestartPreventExitStatus=2` so a config error stops cleanly instead of restart-looping.
4. Skip `update_mark` when quotes are suspect (keep last good mark).
5. Scope the full exit alert and the price ladder to the current exit episode.
6. Kill switch: re-base peak equity when KILL_SWITCH_RESET is used.

Later:
- Nightly what-if tracking of untaken ideas; backtest engine (Plan 2).
- AI second opinion (week 2), earnings and day-trade strategies.
- Minor cleanups listed in the build ledger (test gaps, private imports, OCC roots with digits).
