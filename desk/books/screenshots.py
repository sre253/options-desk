"""Read saved channel screenshots with Claude (vision, structured output) and store the option
spreads they show, so a later exit message ("take gains") can be linked to the spread pictured.

A prompt_version or model bump does not re-read existing `ok` rows.

Never logs or prints message text or image content. The anthropic SDK is only needed when a real
client is built (CLI); tests pass a fake client.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel

ET = ZoneInfo("America/New_York")
PROMPT_VERSION = "ss-v1"
MAX_TOKENS = 1024
MAX_ATTEMPTS = 3

SYSTEM = """You read one screenshot from an options trading alert channel. The image is a \
screenshot from a trading app showing option positions or fills. Extract each vertical option \
spread it shows and return JSON matching the schema: {"kind": ..., "spreads": [...]}.

kind:
- "positions": the screenshot lists open option positions.
- "fill": the screenshot shows an order fill or confirmation.
- "chart": a price chart, or anything else without explicit option strikes.
- "other": anything that is not one of the above.

For each vertical spread (one short and one long option of the same right and expiry) give:
- underlying: the ticker as shown, upper case (SPX, XSP, SPY, ...).
- right: "C" for calls, "P" for puts.
- short: the strike that is SOLD.
- long: the strike that is BOUGHT.
- expiry: the expiry as YYYY-MM-DD if it is visible, else null.

Rules:
- Never guess strikes. Only report strikes that are explicitly written in the image.
- A chart, or any image without explicit option strikes, is kind "chart" or "other" with no \
spreads: return an empty list.
- Single options, condors and butterflies that do not split into a vertical spread are not \
reported.
"""


class SpreadOut(BaseModel):
    underlying: str
    right: Literal["C", "P"]
    short: float
    long: float
    expiry: str | None


class Extraction(BaseModel):
    kind: Literal["positions", "fill", "chart", "other"]
    spreads: list[SpreadOut]


@dataclass(frozen=True)
class ScreenSpread:
    underlying: str
    right: str
    short: float
    long: float
    expiry: date | None


def _expiry(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def _to_spreads(ex: Extraction) -> list[ScreenSpread]:
    if ex.kind in ("chart", "other"):
        return []
    return [ScreenSpread(s.underlying.strip().lstrip("/$").upper(), s.right, float(s.short),
                         float(s.long), _expiry(s.expiry)) for s in ex.spreads]


def spreads_to_json(spreads: list[ScreenSpread]) -> str:
    return json.dumps([{"underlying": s.underlying, "right": s.right, "short": s.short,
                        "long": s.long, "expiry": s.expiry.isoformat() if s.expiry else None}
                       for s in spreads])


def spreads_from_json(text: str) -> list[ScreenSpread]:
    return [ScreenSpread(d["underlying"], d["right"], d["short"], d["long"], _expiry(d["expiry"]))
            for d in json.loads(text or "[]")]


def _is_transient(err: BaseException) -> bool:
    """429, 5xx, connection errors and timeouts: retry on a later run, not a failed attempt."""
    try:
        import anthropic
        if isinstance(err, (anthropic.RateLimitError, anthropic.InternalServerError,
                            anthropic.APIConnectionError, anthropic.APITimeoutError)):
            return True
    except ImportError:
        pass
    code = getattr(err, "status_code", None)
    return isinstance(code, int) and (code == 429 or code >= 500)


def _call(client: Any, model: str, image: bytes) -> tuple[Extraction | None, bool]:
    """One vision call: (extraction, transient). A refusal, cut-off, unparseable output or other
    exception is (None, False); a transient API error is (None, True)."""
    try:
        resp = client.messages.parse(
            model=model,
            max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.standard_b64encode(image).decode()}},
                {"type": "text", "text": "Extract the option spreads shown."}]}],
            output_format=Extraction,
        )
        if getattr(resp, "stop_reason", None) in ("refusal", "max_tokens"):
            return None, False
        parsed = resp.parsed_output
        if parsed is None:
            return None, False
        return (parsed if isinstance(parsed, Extraction)
                else Extraction.model_validate(parsed)), False
    except Exception as err:    # noqa: BLE001 - every failure is "failed", never a guess
        return None, _is_transient(err)


def _et_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    d = now.astimezone(ET).date()
    start = datetime(d.year, d.month, d.day, tzinfo=ET)
    end = datetime.fromordinal(d.toordinal() + 1)
    return start.astimezone(timezone.utc), datetime(end.year, end.month, end.day,
                                                    tzinfo=ET).astimezone(timezone.utc)


def read_pending(store, channels_db: str, client, model: str, limit: int = 50, *,
                 daily_max: int = 200, now: datetime | None = None,
                 counts: dict | None = None) -> int:
    """Send up to `limit` unread saved images to the model; returns how many calls were made.
    Skips images already read ok, failed ones after MAX_ATTEMPTS, and missing files (counted in
    counts["missing"]). Stops at daily_max calls today (ET)."""
    now = now or datetime.now(timezone.utc)
    counts = counts if counts is not None else {}
    for k in ("sent", "ok", "failed", "transient", "cached", "missing"):
        counts.setdefault(k, 0)
    uri = f"file:{Path(channels_db).resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = conn.execute("select channel, message_id, posted_at, path, sha256, read_at from"
                            " channel_media order by id").fetchall()
    finally:
        conn.close()
    start, end = _et_day_bounds(now)
    used = store.screen_calls_between(start, end)
    for channel, message_id, posted_at, path, sha, media_read_at in rows:
        if counts["sent"] >= limit or used >= daily_max:
            break
        prior = store.screen_read_row(channel, message_id)
        if prior is not None and (prior["status"] == "ok" or prior["attempts"] >= MAX_ATTEMPTS):
            continue
        copy = store.screen_ok_copy(sha, model, PROMPT_VERSION)
        if copy is not None:        # same image already read: no API call
            store.put_screen_read(channel, message_id, sha, posted_at, model, PROMPT_VERSION,
                                  "ok", copy, now, media_read_at=media_read_at)
            counts["cached"] += 1
            continue
        try:
            image = Path(path).read_bytes()
        except OSError:
            counts["missing"] += 1
            continue
        store.add_screen_call(now)
        used += 1
        counts["sent"] += 1
        ex, transient = _call(client, model, image)
        spreads = _to_spreads(ex) if ex is not None else []
        status = "ok" if ex is not None else "failed"
        counts["transient" if transient else status] += 1
        store.put_screen_read(channel, message_id, sha, posted_at, model, PROMPT_VERSION, status,
                              spreads_to_json(spreads), now, counts_attempt=not transient,
                              media_read_at=media_read_at)
    return counts["sent"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.books.screenshots")
    ap.add_argument("--once", action="store_true", required=True)
    ap.parse_args(argv)
    from desk.books.settings import BooksSettings
    from desk.books.store import BooksStore
    cfg = BooksSettings()
    import anthropic            # lazy: only the CLI needs the SDK
    store = BooksStore(cfg.BOOKS_DB_PATH)
    counts: dict = {}
    read_pending(store, cfg.CHANNELS_DB_PATH, anthropic.Anthropic(), cfg.SCREENSHOT_MODEL,
                 daily_max=cfg.SCREENSHOT_DAILY_MAX, counts=counts)
    print(" ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
