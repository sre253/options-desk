"""Read alerts from Telegram channels. Read only: nothing here trades or sends a message.

Connects the way TradeWise's telegram-gap-analyzer does: a Telethon *user* login (bots can't
read channels they don't admin), channels matched against your dialog list by numeric id or
username, because get_entity() fails on admin-only broadcast channels.

    python -m desk.channels --auth          one-time login, writes the session file
    python -m desk.channels                 print and store alerts since 8:30 AM ET
    python -m desk.channels --hours 24      ... from the last 24 hours instead
    python -m desk.channels --listen        print and store new alerts as they arrive
"""
import argparse
import asyncio
import logging
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

log = logging.getLogger("desk.channels")

_SCHEMA = """
create table if not exists channel_alerts (
    id integer primary key autoincrement,
    channel text not null, message_id integer not null, ts text not null, text text not null,
    read_at text not null, unique (channel, message_id)
);
"""


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def default_start(now: datetime) -> datetime:
    """8:30 AM ET today (an hour before the open); before 8:30, yesterday's 8:30. UTC."""
    now_et = now.astimezone(ET)
    start = now_et.replace(hour=8, minute=30, second=0, microsecond=0)
    if now_et < start:
        start = (now_et - timedelta(days=1)).replace(hour=8, minute=30, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


def match_channels(dialogs, configured: list[str]) -> dict[int, str]:
    """{channel entity id: configured name} for configured channels found among dialogs.
    A name matches a channel's id (a leading '-' and '100' prefix allowed) or its username,
    case-insensitive."""
    keys = {}
    for name in configured:
        k = str(name).strip().lstrip("@").lower()
        keys[k] = name
        if k.startswith("-100"):  # Bot API style id
            keys[k[4:]] = name
        keys[k.lstrip("-")] = name
    found: dict[int, str] = {}
    for d in dialogs:
        if not getattr(d, "is_channel", False):
            continue
        ent = d.entity
        candidates = [str(abs(d.id)), str(ent.id), (getattr(ent, "username", None) or "").lower()]
        for c in candidates:
            if c and c in keys:
                found[ent.id] = keys[c]
                break
    return found


def format_alert(channel: str, ts: datetime, text: str) -> str:
    when = _utc(ts).astimezone(ET).strftime("%Y-%m-%d %H:%M ET")
    return f"[{channel}] {when}\n{text.strip()}\n"


class ChannelStore:
    def __init__(self, db_path: str):
        if os.path.dirname(db_path):
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.conn = sqlite3.connect(db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    def save(self, channel: str, message_id: int, ts: datetime, text: str) -> bool:
        """True if new; a message already stored (same channel and id) is left alone."""
        cur = self.conn.execute(
            "insert or ignore into channel_alerts (channel, message_id, ts, text, read_at)"
            " values (?, ?, ?, ?, ?)",
            (channel, message_id, _utc(ts).isoformat(), text,
             datetime.now(timezone.utc).isoformat()))
        self.conn.commit()
        return cur.rowcount == 1

    def all(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "select * from channel_alerts order by ts, id")]


async def read_since(client, channels: dict[int, str], start: datetime, store: ChannelStore,
                     out=print, entities=None) -> int:
    """Store and print, oldest first, each channel's non-empty messages at or after start.
    Returns how many were new."""
    new = 0
    for entity_id, name in channels.items():
        batch = []
        async for m in client.iter_messages((entities or {}).get(entity_id, entity_id)):  # newest first
            if m.date is None:
                continue
            if _utc(m.date) < start:
                break
            if (m.raw_text or "").strip():
                batch.append(m)
        out(f"== {name}: {len(batch)} alert(s) since "
            f"{start.astimezone(ET).strftime('%Y-%m-%d %H:%M ET')}")
        for m in reversed(batch):
            new += store.save(name, m.id, m.date, m.raw_text)
            out(format_alert(name, m.date, m.raw_text))
    return new


NOT_LOGGED_IN = 3  # exit code; the systemd unit doesn't restart on it


def _make_client(settings):
    from telethon import TelegramClient  # optional dependency: pip install '.[channels]'
    if os.path.dirname(settings.TELEGRAM_SESSION):
        os.makedirs(os.path.dirname(settings.TELEGRAM_SESSION), exist_ok=True)
    return TelegramClient(settings.TELEGRAM_SESSION, settings.TELEGRAM_API_ID,
                          settings.TELEGRAM_API_HASH)


async def _resolve(client, settings):
    dialogs = [d async for d in client.iter_dialogs()]
    channels = match_channels(dialogs, settings.TELEGRAM_CHANNELS)
    entities = {d.entity.id: d.entity for d in dialogs if d.entity.id in channels}
    missing = sorted(set(settings.TELEGRAM_CHANNELS) - set(channels.values()))
    for name in missing:
        log.warning("channel %s not found in this account's dialogs (join it first)", name)
    return channels, entities


async def run(settings, *, auth=False, hours=None, listen=False, client=None) -> int:
    client = client or _make_client(settings)
    try:
        if auth:
            await client.start()  # prompts for phone, login code and 2FA password
            log.info("login saved to %s.session", settings.TELEGRAM_SESSION)
            return 0
        # Never prompt outside --auth: under systemd a prompt hits EOF and crash-loops
        # (TradeWise's analyzer restarted ~1.1M times that way).
        await client.connect()
        if not await client.is_user_authorized():
            log.error("not logged in to Telegram; run: python -m desk.channels --auth")
            return NOT_LOGGED_IN
        channels, entities = await _resolve(client, settings)
        if not channels:
            log.error("no channels resolved; check TELEGRAM_CHANNELS")
            return 1
        store = ChannelStore(settings.CHANNELS_DB_PATH)
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=hours) if hours else default_start(now)
        new = await read_since(client, channels, start, store, entities=entities)
        log.info("%d new alert(s) stored in %s", new, settings.CHANNELS_DB_PATH)
        if listen:
            from telethon import events, utils

            @client.on(events.NewMessage(chats=list(entities.values())))
            async def _on_message(event):
                text = event.raw_text or ""
                if not text.strip():
                    return
                # chat_id is the marked id (-100...); the map is keyed by the bare channel id.
                name = channels.get(utils.resolve_id(event.chat_id)[0], str(event.chat_id))
                store.save(name, event.id, event.date, text)
                print(format_alert(name, event.date, text), flush=True)

            log.info("listening on %d channel(s); Ctrl-C to stop", len(channels))
            await client.run_until_disconnected()
        return 0
    finally:
        await client.disconnect()


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m desk.channels", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--auth", action="store_true", help="one-time Telegram login")
    p.add_argument("--hours", type=float, help="read this many hours back (default: since 8:30 ET)")
    p.add_argument("--listen", action="store_true", help="keep running and read new alerts")
    args = p.parse_args(argv)

    from pydantic import ValidationError

    from desk.config import ChannelSettings
    try:
        s = ChannelSettings()
    except ValidationError as e:  # field names only: pydantic echoes input values
        log.error("invalid settings, fix these fields: %s",
                  ", ".join(sorted({str(err["loc"][0]) for err in e.errors() if err["loc"]})))
        sys.exit(2)
    if not s.TELEGRAM_API_ID or not s.TELEGRAM_API_HASH:
        log.error("set TELEGRAM_API_ID and TELEGRAM_API_HASH (my.telegram.org)")
        sys.exit(2)
    if not args.auth and not s.TELEGRAM_CHANNELS:
        log.error("set TELEGRAM_CHANNELS (comma-separated usernames or ids)")
        sys.exit(2)
    sys.exit(asyncio.run(run(s, auth=args.auth, hours=args.hours, listen=args.listen)))


if __name__ == "__main__":
    main()
