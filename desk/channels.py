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
create table if not exists channel_events (
    id integer primary key autoincrement,
    channel text not null, message_id integer not null,
    kind text not null check (kind in ('new', 'edit', 'delete')),
    posted_at text not null, text text not null, read_at text not null
);
create table if not exists channel_media (
    id integer primary key,
    channel text not null, message_id integer not null, posted_at text not null,
    read_at text not null, path text not null, sha256 text not null,
    unique (channel, message_id)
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
        read_at = datetime.now(timezone.utc).isoformat()
        with self.conn:  # one transaction: the alert and its 'new' event land together
            cur = self.conn.execute(
                "insert or ignore into channel_alerts (channel, message_id, ts, text, read_at)"
                " values (?, ?, ?, ?, ?)",
                (channel, message_id, _utc(ts).isoformat(), text, read_at))
            inserted = cur.rowcount == 1
            if inserted:
                self.conn.execute(
                    "insert into channel_events (channel, message_id, kind, posted_at, text, read_at)"
                    " values (?, ?, 'new', ?, ?, ?)",
                    (channel, message_id, _utc(ts).isoformat(), text, read_at))
        return inserted

    def save_event(self, channel: str, message_id: int, kind: str, posted_at: datetime,
                   text: str, *, read_at: str | None = None) -> int:
        """Append a new/edit/delete event (always inserts; every edit is its own row).
        posted_at is the message's original post time. Returns the new row id."""
        with self.conn:
            cur = self.conn.execute(
                "insert into channel_events (channel, message_id, kind, posted_at, text, read_at)"
                " values (?, ?, ?, ?, ?, ?)",
                (channel, message_id, kind, _utc(posted_at).isoformat(), text,
                 read_at or datetime.now(timezone.utc).isoformat()))
        return cur.lastrowid

    def save_media(self, channel: str, message_id: int, posted_at: datetime, read_at: str,
                   path: str, sha256: str) -> bool:
        """True if new; a photo already stored (same channel and message) is left alone."""
        with self.conn:
            cur = self.conn.execute(
                "insert or ignore into channel_media"
                " (channel, message_id, posted_at, read_at, path, sha256) values (?, ?, ?, ?, ?, ?)",
                (channel, message_id, _utc(posted_at).isoformat(), read_at, path, sha256))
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


def _media_wanted(name: str, media_channels: str) -> bool:
    keys = {c.strip().lstrip("@").lower() for c in media_channels.split(",") if c.strip()}
    return name.strip().lstrip("@").lower() in keys


async def save_photo(store: ChannelStore, name: str, event, settings) -> None:
    """Download a followed channel's photo to MEDIA_DIR/<channel>/<message_id>.jpg and record it.
    Failures are logged without any message content and never raise."""
    import hashlib
    import re
    path = None
    try:
        folder = os.path.join(settings.MEDIA_DIR, re.sub(r"[^\w@.-]", "_", name))
        os.makedirs(settings.MEDIA_DIR, mode=0o700, exist_ok=True)
        os.chmod(settings.MEDIA_DIR, 0o700)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, f"{event.id}.jpg")
        await event.download_media(file=path)
        size = os.path.getsize(path)
        if size > settings.MEDIA_MAX_BYTES:
            os.remove(path)
            log.warning("photo %s/%s is %d bytes, over the limit; discarded", name, event.id, size)
            return
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        store.save_media(name, event.id, event.date, datetime.now(timezone.utc).isoformat(),
                         path, digest)
    except Exception as e:  # noqa: BLE001 - keep the listener alive; type only, never text
        log.warning("photo download failed for %s/%s: %s", name, getattr(event, "id", "?"),
                    type(e).__name__)
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


async def handle_new(store: ChannelStore, channels: dict[int, str], event, settings) -> None:
    """NewMessage handler: store non-empty text as before, and save photos from media channels."""
    from telethon import utils
    # chat_id is the marked id (-100...); the map is keyed by the bare channel id.
    name = channels.get(utils.resolve_id(event.chat_id)[0], str(event.chat_id))
    text = event.raw_text or ""
    if text.strip():
        store.save(name, event.id, event.date, text)
        print(format_alert(name, event.date, text), flush=True)
    if getattr(event, "photo", None) and _media_wanted(name, settings.MEDIA_CHANNELS):
        await save_photo(store, name, event, settings)


async def handle_edit(store: ChannelStore, channels: dict[int, str], event) -> None:
    """Record an edited message as an 'edit' event with its new text and original post date."""
    from telethon import utils
    text = event.raw_text or ""
    if not text.strip():
        return
    # Same channel value the NewMessage handler passes to save().
    name = channels.get(utils.resolve_id(event.chat_id)[0], str(event.chat_id))
    # Telegram also sends edit events for unchanged text (reactions, link previews): skip those
    row = store.conn.execute(
        "select text from channel_events where channel = ? and message_id = ?"
        " and kind in ('new', 'edit') order by id desc limit 1", (name, event.id)).fetchone()
    if row is not None and row["text"] == text:
        return
    store.save_event(name, event.id, "edit", event.date, text)


async def handle_delete(store: ChannelStore, channels: dict[int, str], event) -> None:
    """Record one 'delete' event per deleted id; skip chats that aren't a subscribed channel."""
    from telethon import utils
    chat_id = getattr(event, "chat_id", None)
    # Same channel value as handle_edit and the NewMessage handler (the handler is registered
    # for subscribed chats only, so an unmapped id is still one of ours).
    name = channels.get(utils.resolve_id(chat_id)[0], str(chat_id)) if chat_id is not None else None
    if name is None:
        log.debug("ignoring deletion of %s in unresolved chat %s", event.deleted_ids, chat_id)
        return
    now = datetime.now(timezone.utc)
    for mid in event.deleted_ids:
        # Deletions carry no post date: use the stored alert's, else the time we saw the delete.
        row = store.conn.execute(
            "select ts from channel_alerts where channel = ? and message_id = ?",
            (name, mid)).fetchone()
        store.save_event(name, mid, "delete", datetime.fromisoformat(row["ts"]) if row else now, "")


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
            from telethon import events

            @client.on(events.NewMessage(chats=list(entities.values())))
            async def _on_message(event):
                await handle_new(store, channels, event, settings)

            @client.on(events.MessageEdited(chats=list(entities.values())))
            async def _on_edit(event):
                await handle_edit(store, channels, event)

            @client.on(events.MessageDeleted(chats=list(entities.values())))
            async def _on_delete(event):
                await handle_delete(store, channels, event)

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
