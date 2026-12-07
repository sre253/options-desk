"""The books' own Telegram bot (spec 6.7): plain-text messages to the owner's private group.

Never v0.2's TELEGRAM_* settings. Never logs or prints the token, message text or payloads.

    python -m desk.books.telegram --find-chat   # chat id, type and title of the groups the bot is in
    python -m desk.books.telegram --test        # sends "options-desk books: test message" (main chat, and the own chat if set)
"""
from __future__ import annotations

import argparse
import logging

import requests

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
TIMEOUT = 10
MAX_CHARS = 4000        # Telegram's limit is 4,096; keep a margin
TEST_TEXT = "options-desk books: test message"
OK, RETRY, PERMANENT, FAULT = "ok", "retry", "permanent", "fault"


class BooksTelegram:
    def __init__(self, token: str, chat_id: str, http=requests):
        self.token, self.chat_id, self.http = token, str(chat_id or ""), http
        self.last_code = None

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str) -> bool:
        """POST sendMessage as plain text (no parse_mode). False on a missing token or chat,
        an HTTP error, a Telegram error or any exception; never raises."""
        return self.deliver(text) == OK

    def deliver(self, text: str) -> str:
        """OK; RETRY (not configured, 429, 5xx, network error, timeout); FAULT (the channel
        itself is broken: 401, 403, 404, or a 400 about the chat - "chat not found" or a group
        migrated to a supergroup; no message can be delivered until the operator fixes
        BOOKS_TELEGRAM_CHAT_ID or the bot's membership); or PERMANENT (any other 4xx, e.g. a
        message too long: this message cannot be delivered). Never raises; logs the status
        code only (never the description, the token or the text). last_code: the last HTTP
        or Telegram error code."""
        return self._post("sendMessage", dict(json={"chat_id": self.chat_id, "text": text[:MAX_CHARS],
                                                    "disable_web_page_preview": True}))

    def deliver_photo(self, png: bytes, caption: str = "") -> str:
        """sendPhoto (multipart); same statuses as deliver."""
        return self._post("sendPhoto", dict(data={"chat_id": self.chat_id, "caption": caption[:1000]},
                                            files={"photo": ("card.png", png, "image/png")}))

    def _post(self, method: str, kw: dict) -> str:
        self.last_code = None
        if not self.configured:
            return RETRY
        try:
            r = self.http.post(API.format(token=self.token, method=method), timeout=TIMEOUT, **kw)
            code = r.status_code
            try:
                body = r.json() or {}
            except Exception:       # noqa: BLE001 - a non-JSON error page
                body = {}
            if code == 200:
                if body.get("ok"):
                    return OK
                code = body.get("error_code") or 0
            self.last_code = code
            log.warning("telegram send failed: http %s", code)
            if code == 429 or code >= 500 or not 400 <= code < 500:
                return RETRY
            desc = str(body.get("description", "")).lower()
            params = body.get("parameters") or {}
            if code in (401, 403, 404) or (code == 400 and (
                    "chat not found" in desc or "migrat" in desc or "group" in desc
                    and "upgraded" in desc or "migrate_to_chat_id" in params)):
                return FAULT
            return PERMANENT
        except Exception as e:      # noqa: BLE001 - the exception text can hold the URL (token)
            log.warning("telegram send failed: %s", type(e).__name__)
            return RETRY

    def groups(self) -> list[tuple[str, str, str]]:
        """(chat id, type, title) of the groups seen in getUpdates, in first-seen order."""
        r = self.http.get(API.format(token=self.token, method="getUpdates"), timeout=TIMEOUT)
        if r.status_code != 200:
            raise RuntimeError(f"getUpdates failed: http {r.status_code}")
        out: dict[str, tuple] = {}
        for u in r.json().get("result", []):
            for k in ("message", "edited_message", "my_chat_member", "chat_member",
                      "channel_post"):
                chat = (u.get(k) or {}).get("chat") or {}
                if chat.get("type") in ("group", "supergroup") and "id" in chat:
                    out.setdefault(str(chat["id"]), (str(chat["id"]), chat["type"],
                                                     chat.get("title", "")))
        return list(out.values())


def split(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split on line boundaries into chunks of at most limit chars (a longer line is cut)."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        cand = line if not cur else cur + "\n" + line
        if len(cand) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def main(argv=None, settings=None, http=requests) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.books.telegram")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--find-chat", action="store_true")
    g.add_argument("--test", action="store_true")
    args = ap.parse_args(argv)
    if settings is None:
        from desk.books.settings import BooksSettings
        settings = BooksSettings()
    tg = BooksTelegram(settings.BOOKS_TELEGRAM_BOT_TOKEN, settings.BOOKS_TELEGRAM_CHAT_ID, http)
    if not tg.token:
        print("BOOKS_TELEGRAM_BOT_TOKEN is not set")
        return 2
    if args.find_chat:
        try:
            found = tg.groups()
        except Exception as e:      # noqa: BLE001 - never print the exception (URL has the token)
            print(f"getUpdates failed: {type(e).__name__}")
            return 1
        if not found:
            print("no groups found: add the bot to the group and send a message there first")
        for cid, kind, title in found:
            print(f"chat_id={cid} type={kind} title={title}")
        return 0
    if not tg.chat_id:
        print("BOOKS_TELEGRAM_CHAT_ID is not set")
        return 2
    ok = tg.send(TEST_TEXT)
    print("sent main" if ok else "send failed main")
    own_id = str(getattr(settings, "BOOKS_TELEGRAM_OWN_CHAT_ID", "") or "")
    if own_id:
        own_ok = BooksTelegram(tg.token, own_id, http).send(TEST_TEXT)
        print("sent own" if own_ok else "send failed own")
        ok = ok and own_ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
