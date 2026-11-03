"""python -m desk: build real dependencies once and start the scheduler."""
import functools
import logging

from desk import alerts, runner
from desk.broker.alpaca import AlpacaClient
from desk.config import get_settings
from desk.journal import Journal


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # urllib3 debug logs include request paths; the Telegram path contains the bot token.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    settings = get_settings()
    deps = {
        "settings": settings,
        "client": AlpacaClient(settings),
        "journal": Journal(settings.DB_PATH),
        "send": functools.partial(alerts.send, settings=settings),
    }
    sched = runner.build_scheduler(
        lambda: runner.run_job("scan", runner.scan_once, **deps),
        lambda: runner.run_job("manage", runner.manage_once, **deps),
        lambda: runner.run_job("nightly", runner.nightly, **deps),
    )
    logging.getLogger("desk").info("scheduler starting (rules %s)", settings.RULES_VERSION)
    sched.start()


if __name__ == "__main__":
    main()
