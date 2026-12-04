"""BooksTelegram with a fake http: no real network."""
from types import SimpleNamespace

import requests

from desk.books.telegram import TEST_TEXT, BooksTelegram, main, split

TOKEN = "123:FAKE-TOKEN"


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {"ok": True}

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp or FakeResp(), exc, []

    def post(self, url, json=None, timeout=None):
        self.calls.append(("post", url, json, timeout))
        if self.exc:
            raise self.exc
        return self.resp

    def get(self, url, timeout=None):
        self.calls.append(("get", url, None, timeout))
        if self.exc:
            raise self.exc
        return self.resp


def test_missing_token_or_chat_gives_false_without_http():
    for tok, chat in (("", "-100"), (TOKEN, "")):
        http = FakeHttp()
        assert BooksTelegram(tok, chat, http).send("hi") is False
        assert http.calls == []


def test_http_500_and_timeout_give_false_without_raising(caplog):
    assert BooksTelegram(TOKEN, "-100", FakeHttp(FakeResp(500))).send("hi") is False
    http = FakeHttp(exc=requests.Timeout(f"https://api.telegram.org/bot{TOKEN}/sendMessage"))
    assert BooksTelegram(TOKEN, "-100", http).send("secret text") is False
    assert BooksTelegram(TOKEN, "-100", FakeHttp(FakeResp(200, {"ok": False}))).send("x") is False
    assert TOKEN not in caplog.text and "secret text" not in caplog.text


def test_sends_plain_text_to_the_configured_chat():
    http = FakeHttp()
    assert BooksTelegram(TOKEN, "-100777", http).send("hello") is True
    [(kind, url, body, timeout)] = http.calls
    assert kind == "post" and url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert body["chat_id"] == "-100777" and body["text"] == "hello"
    assert "parse_mode" not in body and timeout == 10


def test_split_keeps_chunks_under_the_limit_on_line_boundaries():
    text = "\n".join(f"line {i:03d} " + "x" * 50 for i in range(200))
    chunks = split(text, 1000)
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == text
    assert split("a" * 2500, 1000) == ["a" * 1000, "a" * 1000, "a" * 500]


def _settings(token=TOKEN, chat="-100777"):
    return SimpleNamespace(BOOKS_TELEGRAM_BOT_TOKEN=token, BOOKS_TELEGRAM_CHAT_ID=chat)


def test_find_chat_prints_groups_only_never_the_token(capsys):
    body = {"ok": True, "result": [
        {"message": {"chat": {"id": -100777, "type": "supergroup", "title": "desk books"},
                     "text": "hello bot"}},
        {"message": {"chat": {"id": 42, "type": "private", "first_name": "Owner"}}},
        {"my_chat_member": {"chat": {"id": -555, "type": "group", "title": "other"}}},
        {"message": {"chat": {"id": -100777, "type": "supergroup", "title": "desk books"}}},
    ]}
    http = FakeHttp(FakeResp(200, body))
    assert main(["--find-chat"], settings=_settings(chat=""), http=http) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == ["chat_id=-100777 type=supergroup title=desk books",
                                "chat_id=-555 type=group title=other"]
    assert TOKEN not in out and "hello bot" not in out and "Owner" not in out
    assert http.calls[0][1].endswith("/getUpdates")


def test_find_chat_error_does_not_print_the_token(capsys):
    http = FakeHttp(exc=requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/x"))
    assert main(["--find-chat"], settings=_settings(), http=http) == 1
    assert TOKEN not in capsys.readouterr().out


def test_test_sends_the_test_message(capsys):
    http = FakeHttp()
    assert main(["--test"], settings=_settings(), http=http) == 0
    assert http.calls[0][2]["text"] == TEST_TEXT == "options-desk books: test message"
    assert main(["--test"], settings=_settings(token=""), http=FakeHttp()) == 2


def test_test_with_an_own_chat_sends_to_both_chats(capsys):
    http = FakeHttp()
    st = _settings()
    st.BOOKS_TELEGRAM_OWN_CHAT_ID = "-100999"
    assert main(["--test"], settings=st, http=http) == 0
    posts = [c for c in http.calls if c[0] == "post"]
    assert [c[2]["chat_id"] for c in posts] == [st.BOOKS_TELEGRAM_CHAT_ID, "-100999"]
    assert all(c[2]["text"] == TEST_TEXT for c in posts)
    out = capsys.readouterr().out
    assert out.splitlines() == ["sent main", "sent own"] and TOKEN not in out
    bad = FakeHttp(FakeResp(403, {"ok": False}))
    assert main(["--test"], settings=st, http=bad) == 1
    assert capsys.readouterr().out.splitlines() == ["send failed main", "send failed own"]


def test_deliver_tells_permanent_4xx_from_retryable_failures():
    from desk.books.telegram import FAULT, OK, PERMANENT, RETRY
    def d(resp=None, exc=None, tok=TOKEN):
        return BooksTelegram(tok, "-100", FakeHttp(resp, exc)).deliver("x")
    assert d(FakeResp(200)) == OK
    assert d(FakeResp(400, {"ok": False, "error_code": 400,
                            "description": "Bad Request: message is too long"})) == PERMANENT
    for code in (401, 403, 404):
        assert d(FakeResp(code, {"ok": False})) == FAULT
    assert d(FakeResp(400, {"ok": False, "description": "Bad Request: chat not found"})) == FAULT
    assert d(FakeResp(400, {"ok": False, "description": "Bad Request: group chat was upgraded "
                            "to a supergroup chat", "parameters": {"migrate_to_chat_id": -1}})) \
        == FAULT
    assert d(FakeResp(429)) == RETRY
    assert d(FakeResp(502)) == RETRY
    assert d(exc=requests.Timeout("t")) == RETRY
    assert d(tok="") == RETRY
