"""Claude-model alert extractor: reads one Telegram alert into the same structured form as
desk.alerts_rc.parse (EntryAlert / ExitAlert), with the same post-checks.

Never logs or prints message text. Needs the optional `anthropic` extra only when a real client
is built; tests pass a fake client.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Union

from pydantic import BaseModel, Field, ValidationError

from desk.alerts_rc import (MAX_CHARS, EntryAlert, ExitAlert, _known, _norm_symbol, _plausible)

DEFAULT_MODEL = "claude-haiku-5-5"
PROMPT_VERSION = "x3-v1"
MAX_TOKENS = 4096
# USD per million tokens: (input, output). Cache reads bill at 0.1x input, cache writes 1.25x.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.00, 20.00)}

Status = Literal["ok", "llm_failed", "skipped"]


# --- schema (what the model returns) -------------------------------------------------------
class LlmEntry(BaseModel):
    kind: Literal["entry"]
    underlying: str
    right: Literal["C", "P"]
    short: float = Field(description="the strike that is SOLD")
    long: float = Field(description="the strike that is BOUGHT (further out of the money)")
    expiry_rule: str | None = Field(
        description="today | tomorrow | M/D as written | lowercase full weekday name | null")
    credit: float | None = Field(description="per-share credit, e.g. 0.55 for $55; null if none")
    flags: list[Literal["am_settled"]]


class LlmExit(BaseModel):
    kind: Literal["exit"]
    scope: Literal["strikes", "underlying_side", "generic"]
    underlying: str | None
    right: Literal["C", "P"] | None
    short: float | None
    long: float | None
    expiry_rule: str | None


class Extraction(BaseModel):
    alerts: list[Union[LlmEntry, LlmExit]]


SYSTEM = """You read one message from a Telegram channel that posts options trading alerts and \
extract the trading instructions in it. Return JSON matching the schema: {"alerts": [...]}, the \
instructions in the order they appear. Most messages contain no instruction: then return \
{"alerts": []}.

WHAT IS AN ENTRY (kind "entry")
The message instructs opening a NEW vertical credit spread now: sell one strike and buy a further \
out-of-the-money strike of the same right (both calls or both puts) and the same expiry.
- A bear call spread sells the LOWER call strike and buys a higher one (right "C"): short < long.
- A bull put spread sells the HIGHER put strike and buys a lower one (right "P"): short > long.
- "short" is always the strike that is SOLD, "long" the strike that is BOUGHT, whatever order \
the message writes them in. Strike numbers as written (668.5 stays 668.5).
- underlying: the ticker as written, upper case (SPX, XSP, NDX, RUT, SPY, QQQ, IWM, or any single \
stock). SPXW is SPX. If no symbol is written, use the one clearly meant: index-level strikes in \
the thousands on these channels mean SPX. If the spread is on a futures root (ES, MES, NQ, MNQ, \
RTY, YM, MYM), write that root as the underlying, never SPX.
- expiry_rule: "today", "tomorrow", a date as written "M/D" or "MM/DD" (no year; "Dec 5" is \
"12/5"), or a weekday as its lowercase full name ("friday"). 0DTE is "today", 1DTE is \
"tomorrow". If no expiry is stated, use "today". If an expiry is stated but cannot be written in \
this vocabulary, use null.
- credit: the credit per share as a decimal. Dollar amounts on these channels are per contract: \
"collect $55" means 0.55, "$620" means 6.20, "$109" means 1.09. An amount already written with a \
decimal point and under 50 ("$1.09", "credit 0.55") is per share as written. For a range \
("$620 to $610") use the LOWER end (6.10). If no credit is stated, null.
- flags: ["am_settled"] when the message says the option is AM-settled or monthly (an "AM" that is \
a time of day, like "10:15 AM", is not a flag); otherwise [].
- Debit spreads, butterflies, iron flies, condors, single-leg or "lotto" options, shares and \
futures contracts are NOT entries.

WHAT IS AN EXIT (kind "exit")
The message instructs closing (taking profit or loss on, trimming, booking gains on) an EXISTING \
credit spread position now. Partial exits ("trim 50%", "take half off") are exits.
- scope "strikes": it names the strikes. Give short (the sold strike) and long; right from the \
wording ("bear calls"/"calls" = "C", "bull puts"/"puts" = "P"), null if unknown; underlying if \
written, else null.
- scope "underlying_side": it names an underlying and a side ("SPX bear calls") but no strikes. \
Give underlying and right; short and long null; expiry_rule if a specific expiry is named, else \
null.
- scope "generic": it names neither ("book gains now", "take profits"). All other exit fields \
null.
- "N% on K1/K2 bear calls" (a percentage on named strikes, with or without a verb) is an \
instruction to book that gain now: an exit with scope "strikes".
- Exits of debit spreads, butterflies, condors, futures, lottos, single options or shares are \
NOT exits.

WHAT IS NOTHING
Status updates ("now at 60% on 7410/7425"), results recaps, anything in the past tense \
("we booked 40% yesterday", "sold 7410/7425 earlier"), commentary, education, ads, questions, \
hypotheticals and conditionals ("if it pushes we would sell ..."), negations ("don't sell ..."), \
and plans for later are NOT instructions. If you are unsure whether something is an instruction \
to act now, return nothing for it.

SYNTHETIC EXAMPLES (not real channel text)
"Sell SPX 7410C, buy 7425C, collect $300, exp today" -> entry SPX C short 7410 long 7425 today \
credit 3.00
"Bull puts: sell 6900P / buy 6885P for friday, collect $55" -> entry SPX P short 6900 long 6885 \
friday credit 0.55
"80% on 7410/7425 bear calls" -> exit strikes short 7410 long 7425 right C
"Take profits on SPX bull puts" -> exit underlying_side SPX P
"Book gains now" -> exit generic
"Book gains now. New trade: sell 7400C buy 7415C collect $750" -> exit generic, then entry SPX C \
short 7400 long 7415 today credit 7.50
"We closed the 7410/7425 calls yesterday for 40%" -> nothing
"""

_DATE_RX = re.compile(r"(\d{1,2})/(\d{1,2})(?:/\d{2,4})?")
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_TICKER_RX = re.compile(r"[A-Z]{1,5}")


# --- usage / cost ------------------------------------------------------------------------
@dataclass
class Usage:
    calls: int = 0
    cache_hits: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def add(self, u: Any) -> None:
        """Add a usage object or mapping; missing or malformed counts add nothing."""
        def n(name: str) -> int:
            v = u.get(name) if isinstance(u, dict) else getattr(u, name, 0)
            return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
        self.input_tokens += n("input_tokens")
        self.output_tokens += n("output_tokens")
        self.cache_read_input_tokens += n("cache_read_input_tokens")
        self.cache_creation_input_tokens += n("cache_creation_input_tokens")

    def cost(self, model: str) -> float | None:
        if model not in PRICES:
            return None
        pin, pout = PRICES[model]
        return (self.input_tokens * pin + self.cache_creation_input_tokens * pin * 1.25
                + self.cache_read_input_tokens * pin * 0.1 + self.output_tokens * pout) / 1e6


# --- post-checks: the same rules alerts_rc applies ---------------------------------------
def _norm_rule(rule: str | None) -> str | None:
    """Keep only the alerts_rc expiry vocabulary; anything else is 'written but not understood'."""
    if rule is None:
        return None
    r = rule.strip().lower()
    if r in ("today", "0dte"):
        return "today"
    if r in ("tomorrow", "tmrw", "1dte"):
        return "tomorrow"
    m = _DATE_RX.fullmatch(r)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        return f"{m.group(1)}/{m.group(2)}" if 1 <= mo <= 12 and 1 <= d <= 31 else None
    if len(r) >= 3:
        for name in _WEEKDAYS[:5]:
            if name.startswith(r):
                return name
    return None


def _norm_und(sym: str | None) -> str | None:
    if sym is None:
        return None
    s = sym.strip().lstrip("/$").upper()
    if not _TICKER_RX.fullmatch(s):
        return None
    return _norm_symbol(s)


def _strike_ok(k: float | None, und: str | None) -> bool:
    """Positive, at most 5 integer digits; a known index/ETF strike has 3-5 digits."""
    if k is None or not (k > 0):
        return False
    digits = len(str(int(k)))
    lo = 3 if und is not None and _known(und) else 1
    return lo <= digits <= 5


def to_alert(a: LlmEntry | LlmExit) -> EntryAlert | ExitAlert | None:
    """Convert one model alert to the alerts_rc dataclass; None if it fails a post-check."""
    if isinstance(a, LlmEntry):
        und = _norm_und(a.underlying)
        if und is None or not (_strike_ok(a.short, und) and _strike_ok(a.long, und)):
            return None
        short, long_ = float(a.short), float(a.long)
        if (a.right == "C" and long_ <= short) or (a.right == "P" and long_ >= short):
            return None
        flags = set(a.flags) & {"am_settled"}
        credit = None if a.credit is None else round(float(a.credit), 4)
        if not _plausible(credit, abs(long_ - short)):
            credit = None
            flags.add("credit_implausible")
        return EntryAlert(und, a.right, short, long_, _norm_rule(a.expiry_rule), credit,
                          frozenset(flags))
    if a.scope == "generic":
        return ExitAlert("generic", None, None, None, None, None)
    if a.scope == "underlying_side":
        und = _norm_und(a.underlying)
        if und is None or a.right is None:
            return None
        return ExitAlert("underlying_side", und, a.right, None, None, _norm_rule(a.expiry_rule))
    und = _norm_und(a.underlying)
    if not (_strike_ok(a.short, und) and _strike_ok(a.long, und)) or a.short == a.long:
        return None
    s, lg = float(a.short), float(a.long)
    if a.right == "C":
        s, lg = min(s, lg), max(s, lg)
    elif a.right == "P":
        s, lg = max(s, lg), min(s, lg)
    return ExitAlert("strikes", und, a.right, s, lg, None)


def convert(ex: Extraction) -> list[EntryAlert | ExitAlert]:
    out = []
    for a in ex.alerts:
        al = to_alert(a)
        if al is not None and al not in out:
            out.append(al)
    return out


# --- disk cache --------------------------------------------------------------------------
_CACHES: dict[Path, dict[str, dict]] = {}


def cache_key(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{PROMPT_VERSION}\n{text}".encode()).hexdigest()


def _cache(path: Path) -> dict[str, dict]:
    path = Path(path)
    if path not in _CACHES:
        d: dict[str, dict] = {}
        if path.exists():
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        d[rec["key"]] = rec["output"]
                    except (ValueError, KeyError, TypeError):
                        continue        # a torn last line: ignore, it will be re-fetched
        _CACHES[path] = d
    return _CACHES[path]


def _ends_in_newline(path: Path) -> bool:
    with open(path, "rb") as f:
        f.seek(-1, 2)
        return f.read(1) == b"\n"


def _cache_put(path: Path, key: str, output: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    torn = path.exists() and path.stat().st_size > 0 and not _ends_in_newline(path)
    with open(path, "a") as f:
        if torn:
            f.write("\n")              # never glue a record onto a torn last line
        f.write(json.dumps({"key": key, "output": output}, sort_keys=True) + "\n")
    _cache(path)[key] = output


# --- the call ----------------------------------------------------------------------------
def _error_usage(err: BaseException) -> Any:
    """Usage reported with an error, if any (an attribute, or the error body's "usage")."""
    u = getattr(err, "usage", None)
    if u is None:
        body = getattr(err, "body", None)
        u = body.get("usage") if isinstance(body, dict) else None
    return u


def _call(text: str, client: Any, model: str, usage: Usage | None) -> Extraction | None:
    """One model call. Any exception, refusal, cut-off or unparseable output is None (llm_failed);
    tokens are counted whenever the response or the error reports them."""
    if usage is not None:
        usage.calls += 1
    try:
        resp = client.messages.parse(
            model=model,
            max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": f"<message>\n{text}\n</message>"}],
            output_format=Extraction,
            output_config={"effort": "low"},
        )
    except Exception as err:            # noqa: BLE001 - every failure is llm_failed, never a guess
        if usage is not None:
            usage.add(_error_usage(err))
        return None
    try:
        if usage is not None:
            usage.add(getattr(resp, "usage", None))
        if getattr(resp, "stop_reason", None) in ("refusal", "max_tokens"):
            return None
        parsed = resp.parsed_output
        if parsed is None:
            return None
        if not isinstance(parsed, Extraction):
            parsed = Extraction.model_validate(parsed)
        return parsed
    except Exception:                   # noqa: BLE001
        return None


def extract(text: str, *, client: Any, model: str = DEFAULT_MODEL,
            cache_path: str | Path | None = None,
            usage: Usage | None = None) -> tuple[list[EntryAlert | ExitAlert], Status]:
    """Alerts in one message, and a status: ok, llm_failed (API error, refusal, cut off,
    unparseable output; never guessed) or skipped (empty text or longer than MAX_CHARS)."""
    if not text or not text.strip() or len(text) > MAX_CHARS:
        return [], "skipped"
    key = cache_key(model, text)
    if cache_path is not None:
        hit = _cache(Path(cache_path)).get(key)
        if hit is not None:
            try:
                ex = Extraction.model_validate(hit)
            except ValidationError:
                ex = None
            if ex is not None:
                if usage is not None:
                    usage.cache_hits += 1
                return convert(ex), "ok"
    ex = _call(text, client, model, usage)
    if ex is None:
        return [], "llm_failed"
    if cache_path is not None:
        _cache_put(Path(cache_path), key, ex.model_dump(mode="json"))
    return convert(ex), "ok"


class BudgetExceeded(RuntimeError):
    """The next model call could take the estimated spend over max_cost."""


def worst_case_cost(text: str, model: str) -> float:
    """An upper bound on one uncached call: every prompt byte a token, written to the prompt
    cache (1.25x), plus schema/framing overhead and a full MAX_TOKENS of output."""
    pin, pout = PRICES[model]
    tokens_in = len(SYSTEM.encode()) + len(text.encode()) + _OVERHEAD_TOKENS
    return (tokens_in * pin * 1.25 + MAX_TOKENS * pout) / 1e6


_OVERHEAD_TOKENS = 2000


@dataclass
class Extractor:
    """extract() bound to a client, model and cache, with running usage and status counts.
    With max_cost set, a call is refused (BudgetExceeded) before it is made if its worst case
    could take the estimated spend over max_cost; cache hits are free and always allowed."""
    client: Any
    model: str = DEFAULT_MODEL
    cache_path: str | Path | None = None
    max_cost: float | None = None
    usage: Usage = field(default_factory=Usage)
    statuses: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.max_cost is not None and self.model not in PRICES:
            raise ValueError(f"no price for model {self.model!r}; cannot enforce max_cost")

    def _needs_call(self, text: str) -> bool:
        if not text or not text.strip() or len(text) > MAX_CHARS:
            return False
        if self.cache_path is None:
            return True
        return cache_key(self.model, text) not in _cache(Path(self.cache_path))

    def __call__(self, text: str) -> tuple[list[EntryAlert | ExitAlert], Status]:
        if self.max_cost is not None and self._needs_call(text):
            spent = self.usage.cost(self.model) or 0.0
            if spent + worst_case_cost(text, self.model) > self.max_cost + 1e-12:
                raise BudgetExceeded(
                    f"estimated spend ${spent:.4f}; the next call could pass max_cost ${self.max_cost:.2f}")
        alerts, status = extract(text, client=self.client, model=self.model,
                                 cache_path=self.cache_path, usage=self.usage)
        self.statuses[status] = self.statuses.get(status, 0) + 1
        return alerts, status
