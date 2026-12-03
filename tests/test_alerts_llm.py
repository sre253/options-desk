"""desk.alerts_llm and desk.alerts_agree with a fake client (no network)."""
import json
from types import SimpleNamespace

import pytest

from desk import alerts_llm
from desk.alerts_agree import entries_agree, exits_agree, parse_agreed
from desk.alerts_llm import (SYSTEM, Extraction, Extractor, LlmEntry, LlmExit, Usage, extract,
                             to_alert)
from desk.alerts_rc import MAX_CHARS, EntryAlert, ExitAlert


def _e(und="SPX", right="C", short=7410, long=7425, rule="today", credit=3.0, flags=()):
    return LlmEntry(kind="entry", underlying=und, right=right, short=short, long=long,
                    expiry_rule=rule, credit=credit, flags=list(flags))


def _x(scope="generic", und=None, right=None, short=None, long=None, rule=None):
    return LlmExit(kind="exit", scope=scope, underlying=und, right=right, short=short, long=long,
                   expiry_rule=rule)


class FakeClient:
    def __init__(self, *outputs, stop_reason="end_turn", raises=None):
        self.outputs = list(outputs)
        self.stop_reason = stop_reason
        self.raises = raises
        self.calls = []
        self.messages = self

    def parse(self, **kw):
        self.calls.append(kw)
        if self.raises is not None:
            raise self.raises
        out = self.outputs.pop(0) if self.outputs else Extraction(alerts=[])
        usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=900,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(stop_reason=self.stop_reason, usage=usage, parsed_output=out)


def test_request_shape():
    c = FakeClient(Extraction(alerts=[_e()]))
    alerts, status = extract("Sell 7410C buy 7425C collect $300", client=c, model="claude-haiku-5-5")
    assert status == "ok" and alerts == [EntryAlert("SPX", "C", 7410.0, 7425.0, "today", 3.0, frozenset())]
    kw = c.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["output_format"] is Extraction
    assert kw["output_config"] == {"effort": "low"}
    assert kw["system"] == [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
    assert [m["role"] for m in kw["messages"]] == ["user"]     # no assistant prefill
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in kw


def test_schema_conversion_entries_and_exits():
    ex = Extraction(alerts=[
        _e(und="spxw", right="P", short=6900, long=6885, rule="Fri", credit=0.55, flags=["am_settled"]),
        _x("strikes", und="SPX", right="C", short=7425, long=7410),     # sold-first order restored
        _x("strikes", right=None, short=7425, long=7410),               # side unknown: as written
        _x("underlying_side", und="/spx", right="P", rule="12/03/2026"),
        _x("generic", und="SPX", right="C"),                            # generic drops targets
    ])
    assert alerts_llm.convert(ex) == [
        EntryAlert("SPX", "P", 6900.0, 6885.0, "friday", 0.55, frozenset({"am_settled"})),
        ExitAlert("strikes", "SPX", "C", 7410.0, 7425.0, None),
        ExitAlert("strikes", None, None, 7425.0, 7410.0, None),
        ExitAlert("underlying_side", "SPX", "P", None, None, "12/03"),
        ExitAlert("generic", None, None, None, None, None),
    ]


@pytest.mark.parametrize("rule,want", [
    ("today", "today"), ("0DTE", "today"), ("tmrw", "tomorrow"), ("12/3", "12/3"),
    ("12/03", "12/03"), ("13/40", None), ("next week", None), (None, None), ("wednesday", "wednesday"),
])
def test_expiry_vocabulary(rule, want):
    assert to_alert(_e(rule=rule)).expiry_rule == want


def test_credit_and_strike_post_checks():
    # credit >= width or < 0.10: dropped and flagged, like alerts_rc
    assert to_alert(_e(credit=15.0)).credit is None
    assert "credit_implausible" in to_alert(_e(credit=15.0)).flags
    assert "credit_implausible" in to_alert(_e(credit=0.05)).flags
    assert to_alert(_e(credit=0.10)).credit == 0.10
    assert to_alert(_e(credit=None)).flags == frozenset()
    # strikes: known index needs 3-5 digits; wrong-way spread or bad ticker -> nothing
    assert to_alert(_e(short=74, long=75)) is None
    assert to_alert(_e(short=741000, long=741500)) is None
    assert to_alert(_e(right="C", short=7425, long=7410)) is None
    assert to_alert(_e(right="P", short=6885, long=6900)) is None
    assert to_alert(_e(und="NOT A TICKER")) is None
    assert to_alert(_e(und="ON", short=50, long=52, credit=0.5)).underlying == "ON"  # single stock
    assert to_alert(_e(und="NDXP", short=21000, long=21050, credit=5)).underlying == "NDX"
    assert to_alert(_x("strikes", short=7410, long=7410, right="C")) is None
    assert to_alert(_x("underlying_side", und="SPX", right=None)) is None


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_refusal_and_max_tokens_fail(stop, tmp_path):
    c = FakeClient(Extraction(alerts=[_e()]), stop_reason=stop)
    cache = tmp_path / "c.jsonl"
    assert extract("Sell 7410C buy 7425C", client=c, cache_path=cache) == ([], "llm_failed")
    assert not cache.exists()        # a failure is never cached


@pytest.mark.parametrize("kind", ["rate_limit", "server", "connection"])
def test_api_errors_fail(kind):
    anthropic = pytest.importorskip("anthropic")
    httpx = pytest.importorskip("httpx2")
    req = httpx.Request("POST", "https://example.invalid/v1/messages")
    err = {
        "rate_limit": lambda: anthropic.RateLimitError(
            "slow", response=httpx.Response(429, request=req), body=None),
        "server": lambda: anthropic.InternalServerError(
            "boom", response=httpx.Response(500, request=req), body=None),
        "connection": lambda: anthropic.APIConnectionError(request=req),
    }[kind]()
    assert extract("Sell 7410C buy 7425C", client=FakeClient(raises=err)) == ([], "llm_failed")


def test_unparsed_output_fails():
    assert extract("x y", client=FakeClient(None)) == ([], "llm_failed")


def test_skipped():
    c = FakeClient()
    assert extract("", client=c) == ([], "skipped")
    assert extract("   ", client=c) == ([], "skipped")
    assert extract("a" * (MAX_CHARS + 1), client=c) == ([], "skipped")
    assert c.calls == []


def test_cache_hit_avoids_second_call(tmp_path):
    cache = tmp_path / "sub" / "c.jsonl"
    c = FakeClient(Extraction(alerts=[_e()]))
    u = Usage()
    first = extract("Sell 7410C", client=c, model="claude-haiku-5-5", cache_path=cache, usage=u)
    alerts_llm._CACHES.clear()      # a fresh process reads the file
    second = extract("Sell 7410C", client=c, model="claude-haiku-5-5", cache_path=cache, usage=u)
    assert first == second and first[1] == "ok" and len(c.calls) == 1
    assert (u.calls, u.cache_hits) == (1, 1)
    line = json.loads(cache.read_text().splitlines()[0])
    assert "Sell" not in cache.read_text() and len(line["key"]) == 64     # no message text stored
    # another model or text is a different key
    extract("Sell 7410C", client=c, model="claude-opus-5-5", cache_path=cache)
    assert len(c.calls) == 2


def test_usage_cost():
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_input_tokens=1_000_000)
    assert u.cost("claude-haiku-5-5") == pytest.approx(0.10 + 0.50 + 0.01)
    assert u.cost("claude-opus-5-5") == pytest.approx(4 + 20 + 0.4)
    assert u.cost("other") is None


def test_extractor_counts_statuses():
    ext = Extractor(client=FakeClient(Extraction(alerts=[])))
    ext("hello")
    ext("")
    assert ext.statuses == {"ok": 1, "skipped": 1} and ext.model == "claude-haiku-5-5"


# --- agreement -----------------------------------------------------------------------------
ENTRY_TXT = "SPX Sell 7410C, buy 7425C, collect $300 exp today"
RX_ENTRY = EntryAlert("SPX", "C", 7410.0, 7425.0, "today", 3.0, frozenset())


def _llm(*alerts, status="ok"):
    return lambda text: (list(alerts), status)


def test_regex_reads_the_synthetic_entry():
    from desk.alerts_rc import parse
    assert parse(ENTRY_TXT) == [RX_ENTRY]


def test_agree_match_and_credit_tolerance():
    assert parse_agreed(ENTRY_TXT, llm=_llm(RX_ENTRY)) == ([RX_ENTRY], [])
    near = EntryAlert("SPX", "C", 7410.0, 7425.0, "today", 3.004, frozenset())
    assert parse_agreed(ENTRY_TXT, llm=_llm(near)) == ([RX_ENTRY], [])


def test_agree_credit_mismatch():
    off = EntryAlert("SPX", "C", 7410.0, 7425.0, "today", 3.10, frozenset())
    assert parse_agreed(ENTRY_TXT, llm=_llm(off)) == ([], ["disagree_entry"])
    none_credit = EntryAlert("SPX", "C", 7410.0, 7425.0, "today", None, frozenset())
    assert not entries_agree(RX_ENTRY, none_credit)
    am = EntryAlert("SPX", "C", 7410.0, 7425.0, "today", 3.0, frozenset({"am_settled"}))
    assert not entries_agree(RX_ENTRY, am)
    assert entries_agree(EntryAlert("SPX", "C", 1, 2, "12/03", None, frozenset()),
                         EntryAlert("SPX", "C", 1, 2, "12/3", None, frozenset({"dont_miss"})))


def test_agree_regex_only_entry_and_llm_only_exit():
    gx = ExitAlert("generic", None, None, None, None, None)
    assert parse_agreed(ENTRY_TXT, llm=_llm(gx)) == ([], ["regex_only_entry", "llm_only_exit"])


def test_agree_llm_only_entry_and_failures():
    assert parse_agreed("good morning", llm=_llm(RX_ENTRY)) == ([], ["llm_only_entry"])
    assert parse_agreed(ENTRY_TXT, llm=_llm(status="llm_failed")) == ([], ["llm_failed"])
    assert parse_agreed(ENTRY_TXT, llm=_llm(status="skipped")) == ([], ["llm_skipped"])
    assert parse_agreed("", llm=_llm(status="skipped")) == ([], [])


def test_exit_agreement_rules():
    s = ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)
    assert exits_agree(s, ExitAlert("strikes", "SPX", "C", 7410.0, 7425.0, None))
    assert not exits_agree(s, ExitAlert("strikes", None, "P", 7410.0, 7425.0, None))
    assert not exits_agree(ExitAlert("strikes", "SPX", "C", 7410.0, 7425.0, None),
                           ExitAlert("strikes", "NDX", "C", 7410.0, 7425.0, None))
    assert exits_agree(ExitAlert("strikes", None, None, 7425.0, 7410.0, None),
                       ExitAlert("strikes", None, None, 7410.0, 7425.0, None))
    us = ExitAlert("underlying_side", "SPX", "P", None, None, None)
    assert exits_agree(us, us)
    assert not exits_agree(us, ExitAlert("underlying_side", "SPX", "P", None, None, "friday"))
    assert not exits_agree(us, ExitAlert("generic", None, None, None, None, None))


def test_agree_exit_mismatch_is_disagree_exit():
    from desk.alerts_rc import parse
    txt = "Take profits on SPX bull puts now"
    rx = parse(txt)
    assert rx and rx[0].scope == "underlying_side"
    wrong = ExitAlert("underlying_side", "SPX", "C", None, None, None)
    assert parse_agreed(txt, llm=_llm(wrong)) == ([], ["disagree_exit"])
    assert parse_agreed(txt, llm=_llm(*rx)) == (rx, [])


# --- review round 1 ------------------------------------------------------------------------
def test_prompt_pinned_to_version():
    import hashlib
    # editing SYSTEM must come with a PROMPT_VERSION bump (it keys the cache): update both here
    assert (alerts_llm.PROMPT_VERSION, hashlib.sha256(SYSTEM.encode()).hexdigest()) == (
        "x3-v1", "71f1013b68238247d8ee8921d98fc8e427022bcd20803da35dea7cc5ccc8432c")


def test_cache_torn_last_line(tmp_path):
    cache = tmp_path / "c.jsonl"
    cache.write_text('{"key": "abc", "output": {"alerts"')        # torn, no newline
    c = FakeClient(Extraction(alerts=[_e()]))
    assert extract("Sell 7410C", client=c, cache_path=cache)[1] == "ok"
    lines = cache.read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[1])["key"] == alerts_llm.cache_key(
        alerts_llm.DEFAULT_MODEL, "Sell 7410C")
    alerts_llm._CACHES.clear()
    assert extract("Sell 7410C", client=c, cache_path=cache)[1] == "ok" and len(c.calls) == 1


def test_any_exception_is_llm_failed_and_usage_counted():
    u = Usage()
    assert extract("x y", client=FakeClient(raises=RuntimeError("boom")), usage=u) == ([], "llm_failed")
    assert u.calls == 1

    class ErrWithUsage(Exception):
        body = {"usage": {"input_tokens": 7, "output_tokens": 3}}

    u = Usage()
    assert extract("x y", client=FakeClient(raises=ErrWithUsage()), usage=u)[1] == "llm_failed"
    assert (u.calls, u.input_tokens, u.output_tokens) == (1, 7, 3)
    u = Usage()                         # a refusal still bills its tokens
    assert extract("x y", client=FakeClient(stop_reason="refusal"), usage=u)[1] == "llm_failed"
    assert (u.calls, u.input_tokens, u.output_tokens) == (1, 100, 20)

    class BadParsed:
        stop_reason, usage = "end_turn", SimpleNamespace(input_tokens=5, output_tokens=1)

        @property
        def parsed_output(self):
            raise KeyError("odd")

    class C:
        messages = None

        def parse(self, **kw):
            return BadParsed()
    c = C()
    c.messages = c
    u = Usage()
    assert extract("x y", client=c, usage=u)[1] == "llm_failed" and u.input_tokens == 5


def test_max_cost_guard_stops_before_overspend(tmp_path):
    ext = Extractor(client=FakeClient(), max_cost=0.0)
    with pytest.raises(alerts_llm.BudgetExceeded):
        ext("Sell 7410C")
    assert ext.client.calls == []
    # cache hits cost nothing and are never blocked
    cache = tmp_path / "c.jsonl"
    extract("Sell 7410C", client=FakeClient(), cache_path=cache)
    ext = Extractor(client=FakeClient(), cache_path=cache, max_cost=0.0)
    assert ext("Sell 7410C")[1] == "ok"
    # a generous budget lets calls through, a tight one stops once the worst case would pass it
    ext = Extractor(client=FakeClient(), model="claude-opus-5-5", max_cost=0.2)
    n = 0
    with pytest.raises(alerts_llm.BudgetExceeded):
        for i in range(100):
            ext(f"msg {i}")
            n += 1
    assert 0 < n < 100 and ext.usage.cost(ext.model) <= 0.2
    with pytest.raises(ValueError):
        Extractor(client=FakeClient(), model="unknown-model", max_cost=1.0)


def test_agree_strikes_exit_fills_underlying_from_llm():
    from desk.alerts_rc import parse
    txt = "80% on 7410/7425 bear calls"
    rx = parse(txt)
    assert rx == [ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)]
    ll = ExitAlert("strikes", "SPX", "C", 7410.0, 7425.0, None)
    assert parse_agreed(txt, llm=_llm(ll)) == ([ll], [])
