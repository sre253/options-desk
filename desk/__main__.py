"""python -m desk: build real dependencies once and start the scheduler."""
import functools
import logging
import sys

from pydantic import ValidationError

from desk import alerts, runner
from desk.broker.alpaca import AlpacaClient
from desk.config import get_settings
from desk.journal import Journal

log = logging.getLogger("desk")


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # urllib3 debug logs include request paths; the Telegram path contains the bot token.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    try:
        settings = get_settings()
    except ValidationError as e:
        # Field names only: pydantic's message echoes input values, which may be secrets.
        fields = sorted({".".join(str(p) for p in err.get("loc", ())) or "?"
                         for err in e.errors()})
        log.error("invalid settings, fix these fields: %s", ", ".join(fields))
        sys.exit(2)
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
    try:  # best effort: a Telegram outage must not stop the service
        deps["send"](f"options-desk started (rules {settings.RULES_VERSION}, "
                     f"universe {','.join(settings.UNIVERSE)})")
    except Exception as e:
        log.warning("startup alert failed: %s", type(e).__name__)
    log.info("scheduler starting (rules %s)", settings.RULES_VERSION)
    sched.start()


if __name__ == "__main__":
    main()
