"""Read-only smoke test against the Alpaca paper account. Never submits or cancels orders.

Usage: python scripts/smoke.py [--send-test-alert]
"""
import argparse
import functools
import sys
from datetime import date, timedelta

from desk import alerts
from desk.broker.alpaca import AlpacaClient
from desk.config import get_settings
from desk.rules import RULES_V0
from desk.strategy.credit_spread import select_spread, trend


def _smoke_one(u: str, today: date, client, rules_version: str) -> bool:
    """Print the analysis for one underlying. Returns False on a data failure."""
    closes = client.daily_closes(u, days=80)
    if not closes:
        print(f"{u}: closes unavailable")
        return False
    direction = trend(closes, RULES_V0)
    right = "call" if direction == "bear" else "put"
    chain = client.option_chain(u, right, today + timedelta(days=RULES_V0["dte_min"]),
                                today + timedelta(days=RULES_V0["dte_max"]))
    if chain is None:
        print(f"{u}: chain unavailable")
        return False
    print(f"{u}: {len(closes)} closes, trend={direction}, {len(chain)} {right} quotes")
    if direction is None:
        print(f"{u}: SKIP no_trend")
        return True
    idea, reason = select_spread(chain, direction, today, RULES_V0, rules_version)
    if idea is None:
        print(f"{u}: SKIP {reason}")
        return True
    print(f"{u}: IDEA (smoke preview, not stored)\n{alerts.format_entry(idea, 0)}")
    return True


def main(argv=None, *, client=None, settings=None, send=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--send-test-alert", action="store_true")
    args = ap.parse_args(argv)
    settings = settings or get_settings()
    client = client or AlpacaClient(settings)
    send = send or functools.partial(alerts.send, settings=settings)

    ok = True
    clock = client.clock()
    if clock is None:
        print("clock unavailable")
        ok = False
    else:
        print(f"market open: {bool(clock.get('is_open'))}")
    today = date.today()
    for u in settings.UNIVERSE:
        if not _smoke_one(u, today, client, settings.RULES_VERSION):
            ok = False
    if args.send_test_alert:
        if send("options-desk test alert"):
            print("test alert sent")
        else:
            print("test alert NOT sent")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
