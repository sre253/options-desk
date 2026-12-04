"""Parser for RC / OptionT1 Telegram alerts: entries, exits, expiry resolution, exit linking.

Pure functions and frozen dataclasses; no I/O.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from desk.books.calendar import early_close, is_session

if TYPE_CHECKING:
    from desk.books.screenshots import ScreenSpread

ET = ZoneInfo("America/New_York")
_SYMS = r"spxw?|xsp|ndxp?|rutw?|spy|qqq|iwm"
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD = r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?"


@dataclass(frozen=True)
class EntryAlert:
    underlying: str
    right: Literal["C", "P"]
    short: float
    long: float
    expiry_rule: str | None     # None: an expiry was written but not understood (unresolvable)
    credit: float | None
    flags: frozenset[str]


@dataclass(frozen=True)
class ExitAlert:
    scope: Literal["strikes", "underlying_side", "generic"]
    underlying: str | None
    right: str | None
    short: float | None
    long: float | None
    expiry_rule: str | None


@dataclass(frozen=True)
class OpenRef:
    key: str
    underlying: str
    right: str
    short: float
    long: float
    expiry: date
    opened_at: datetime


MAX_CHARS = 4000            # parse() reads at most this much of a message (bounded run time)
SPX_MIN, SPX_MAX = 3000, 15000  # strikes read as SPX when no symbol is written

# A ticker: a 1-5 letter ALL-CAPS word, or a known index/ETF symbol in any case. Atomic, so a
# known symbol in capitals cannot match both ways (no backtracking blow-up on ticker lists).
_TICK = rf"(?>(?-i:[A-Z]{{1,5}})(?![A-Za-z])|(?:{_SYMS})(?![A-Za-z]))"
# All-caps words that are not tickers (futures roots, jargon, connectives, headline words).
_NOT_TICKER = frozenset({
    "A", "I", "N", "AND", "OR", "THE", "ON", "OF", "TO", "ALL", "PL", "EOD", "ATM", "OTM", "ITM",
    "DTE", "FOMC", "CPI", "PPI", "ET", "EST", "PM", "AM", "ES", "MES", "NQ", "MNQ", "YM", "MYM",
    "RTY", "M2K", "IBKR", "OK", "NOW", "BUY", "SELL", "R", "S", "C", "P", "KC",
    "ALERT", "NEW", "NOTE", "NEWS", "NEVER", "FAQ", "WOW", "USA", "US", "RISK", "MISS", "HIGH",
    "LOW", "DONT", "DO", "NOT", "NO", "YES", "TRADE", "UPDATE", "LIVE", "ENTRY", "EXIT", "BONUS",
    "LOTTO", "SWING", "SCALP", "HOT", "TOP", "BEST", "FREE", "ONLY", "JUST", "WIN", "BIG",
    "URGENT", "NEXT", "INFO", "TIP", "VIP", "HEDGE", "IF", "IT", "IS", "WE", "MY", "AT", "IN",
    "FOR", "BY", "AS", "SO", "UP", "GO", "TODAY", "WOW", "OMG", "LOL", "PS", "FYI", "BE", "AN",
    "CALL", "PUT", "PUTS", "CALLS", "BULL", "BEAR", "HEY", "OUT", "GET", "PLAY", "WATCH", "EASY",
    "SAFE", "QUICK", "SMALL", "SIZE", "IDEA", "MORE", "ADD", "HALF", "ONE", "BACK", "OPEN", "OKAY",
    "PLS", "ME", "YOU", "THIS", "THAT", "WHAT", "BUT", "THEN", "ALSO", "WAIT", "LET", "GOOD", "NICE",
    "GREAT", "HUGE", "MAX", "SL", "TP",
    # chat slang and acronyms that are not tickers
    "LFG", "IMO", "IMHO", "TBH", "BTW", "LMAO", "ROFL", "GG", "YOLO", "FOMO", "BOOM", "BAM",
    "ATH", "NFP", "GDP", "PCE", "JOLTS", "FED", "VIX", "OMW", "ICYMI", "AKA", "ASAP", "TLDR",
})
# real tickers that read as words elsewhere; accepted only directly before "Sell"
_PREFIX_OK = frozenset({"BE", "AN"})
_K = r"\d{1,5}(?:\.\d+)?"
_ENTRY = re.compile(
    rf"(?:\b({_TICK})\s+(?:(bear\s+calls?|bull\s+puts?)\b[\s:,-]{{0,4}})?)?\bsell\s+(?:/?({_TICK})\s*)?\$?({_K})\s*([cp])?\b.{{0,15}}?"
    rf"buy\s*(?:/?({_TICK})\s*)?\$?({_K})\s*([cp])?\b(?:\s*(calls?|puts?)\b)?",
    re.I | re.S,
)
# one sell verb and a strike pair: "Sell SPX 7410-7425C, collect $300" (a credit must be written;
# a hyphen pair also needs 3-5 digit strikes of the same magnitude, see _hyphen_pair_ok)
_ENTRY_PAIR = re.compile(
    rf"(?:\b({_TICK})\s+(?:(bear\s+calls?|bull\s+puts?)\b[\s:,-]{{0,4}})?)?\bsell\s+(?:/?({_TICK})\s*)?"
    rf"({_K})\s*([cp])?\s*([/-])\s*({_K})(?:\s*([cp])\b|\s*(bear\s+calls?|bull\s+puts?|calls?|puts?)\b)",
    re.I,
)
# stop-listed words that are real listed tickers: read as a ticker only directly after "Sell" in
# a full "Sell <T> K1 / Buy (<T>) K2" entry with a credit or the same ticker on both legs
_SELL_OK = frozenset({"ON", "ALL", "IT", "NOW", "LOW", "SO", "PM", "ET"})
# futures roots: an entry on one is unsupported (its root is the underlying), never SPX
_FUTURES = frozenset({"ES", "MES", "NQ", "MNQ", "RTY", "YM", "MYM"})
_FUT_RX = re.compile(r"(?<![A-Za-z0-9])(?:/?(?-i:(M?ES|M?NQ|RTY|M?YM))|/(es|nq|rty|ym))(?![A-Za-z0-9])", re.I)
# entry guards: a negated, hypothetical, conditional, past or questioned "Sell" is not an entry
_SELL_AT = re.compile(r"\bsell\b", re.I)
# a negation within the 4 words before a verb ("no need to stop out", "I wouldn't trim");
# "don't miss" is a headline flag, not a negation; a comma or other punctuation ends the reach
_NEG4 = re.compile(
    r"\b(?:not|no|never|don['’]?t|dont|won['’]?t|wouldn['’]?t|shouldn['’]?t|can['’]?t|cannot)\b"
    r"(?!\s+miss\b)(?:\s+[\w'’]+){0,3}\s+$", re.I)
_NEG_LOOK = 50
# a sentence that opens like a question is one, with or without "?"
_QUESTION_START = re.compile(
    r"^\W*(?:should|shall|do|does|did|could|would|is\s+it|are\s+we|can\s+(?:we|i)"
    r"|will\s+(?:we|i|you|u|they|it|this|that))\b", re.I)
# order and reader conditions ("if filled", "when you can"): still an instruction now
_ORDER_COND = r"(?!\s+(?:filled|fills?|it\s+fills|any\s*one|you|u)\b)"
_ENTRY_WOULD = re.compile(r"\b(?:would|\w+['’]d)\s+(?:\w+\s+)?$", re.I)
_ENTRY_COND = re.compile(rf"\b(?:when|once|if)\b{_ORDER_COND}", re.I)
_ENTRY_PAST = re.compile(
    r"\b(?:yesterday|earlier|ago|said|was|were|recap|last\s+(?:week|night|time|session|trade"
    r"|mon\w*|tue\w*|wed\w*|thu\w*|fri\w*))\b", re.I)
_FUT_PREFIX = re.compile(r"(?<![A-Za-z0-9])/?(m?es|m?nq|rty|m?ym)[\s:,-]*$", re.I)
_AFTER_WORD = re.compile(r"[A-Za-z'’] $")       # "HIGH RISK Sell": the prefix follows a word
# a range ("$620 to $610"), but not a trailing contract count ("collect $55 - 2 contracts")
_CREDIT_TAIL = (r"(?:\s*(?:to|-)\s*\$?(\d+(?:\.\d+)?)(?![\d.])"
                r"(?!\s*(?:x\b|contracts?|cons?\b|cts?\b|lots?|qty|spreads?|units?)))?")
_CREDIT = re.compile(
    r"collect\s*(?:(?:around|about|approx(?:imately|\.)?|~)\s*)?\$?\s*(\d+(?:\.\d+)?)"
    + _CREDIT_TAIL, re.I)
# "credit 0.55": read only when no "collect" is written, and only just after the entry
_CREDIT_WORD = re.compile(r"\bcredit\s*[:=]?\s*\$?\s*(\d+(?:\.\d+)?)" + _CREDIT_TAIL, re.I)
_CREDIT_WORD_LOOK = 60
_DATE = r"\d{1,2}/\d{1,2}(?:/\d{2,4})?"
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MON = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
        r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
# an expiry rule we understand: "for|exp|expiring|expires|expiry (is) (for) <rule>"
_EXPIRY = re.compile(
    rf"\b(?:for|exp(?:iry|iring|ires|iration)?|expires?)\b[\s:]*(?:is\s+|on\s+)?(?:for\s+)?"
    rf"(?:(today|tomorrow|tmrw|{_DATE}|{_WD})\b(?!/)|([01])\s?dte\b"
    rf"|({_MON})\.?\s*(\d{{1,2}})(?:st|nd|rd|th)?\b(?![/\d]))", re.I)
_DTE = re.compile(r"\b([01])\s?dte\b", re.I)
# anything that looks like an expiry: if one is present but no rule was understood, the entry's
# expiry is unknown (None), never silently "today". Credit phrases ("for $3 credit", "for a
# credit") and the modal "may" are not hints.
_EXP_HINT_STRONG = (rf"\bexp\w*|\btomorrow\b|\btmrw\b|\b\d*\s?dte\b|\b(?:{_WD})\b"
                    rf"|\b(?:{_MON.replace('|may|', '|')})\b|\bmay\s*\d"
                    r"|(?<![\d.$/])\d{1,2}/\d{1,2}(?![\d.%])(?!\s*(?:size|position|qty|lot))")
_EXP_HINT = re.compile(
    rf"{_EXP_HINT_STRONG}|\bnext\b"
    r"|\bfor\b(?!\s+(?:an?\s+|the\s+)?(?:\$|\d+(?:\.\d+)?\s*(?:credit|premium)|\d*\.\d"
    r"|(?:net\s+)?credit|premium))", re.I)
_EXP_HINT_PRE = re.compile(_EXP_HINT_STRONG, re.I)
_PRE_LOOK = 120             # chars before an entry searched for its expiry (the headline line)
# "AM" written as a settlement word, not a time of day ("10:15 AM")
_AM = re.compile(r"(?-i:\bAM\b)|\bmonthly\b|\bam[\s-]+settled?\b", re.I)
_TIME_BEFORE = re.compile(r"\d(?::\d\d)?\s*$")
_FLAGS = {
    "double_size": re.compile(r"double\s+size", re.I),
    "dont_miss": re.compile(r"don['’]?t\s+miss", re.I),
    "high_risk": re.compile(r"high[\s-]+risk", re.I),
    "low_risk": re.compile(r"low[\s-]+risk", re.I),
}

# --- exits ---------------------------------------------------------------------------------
_SIDEW = r"(?:be?ar\s+calls?|bull\s+puts?|calls?|puts?)"
_SIDE = r"(bear\s+call|bull\s+put)s?"
# "N% on 7410/7425 Bear calls" (a strikes exit even without a verb); also "remaining/rest 50%",
# "70%+", the side before the strikes ("80% on bear calls 7410/7425") or no side at all
_PCT_K = r"\d{3,5}(?:\.\d)?"
_STRIKES_PCT = re.compile(
    rf"(?<![\d.])\d{{1,3}}%\+?\s+(?:(?:of\s+)?(?:the\s+)?(?:remaining|rest)\s+)?on\s+(?:the\s+)?"
    rf"(?:({_SYMS})\s+)?(?:{_SIDE}\s+)?({_PCT_K})\s*[cp]?\s*[/-]\s*({_PCT_K})(?:\s*[cp]\b)?(?![\d/])"
    rf"(?:\s+{_SIDE}\b)?",
    re.I,
)
# a "N% on strikes" line that is a status or a recap, not an instruction: "now at 60% on ...",
# "we were up 40% on ... yesterday", "... holding"
_PCT_STATUS_BEFORE = re.compile(
    r"\b(?:at|up|down|is|are|was|were|now|currently|sitting)\s+(?:(?:about|around|over|nearly|almost)\s+|~\s*)?$",
    re.I)
_PCT_NARRATIVE = re.compile(
    r"\b(?:was|were|had|has\s+been|have\s+been|yesterday|earlier|ago|recap|did|went|booked|took"
    r"|closed|made|got|last\s+(?:week|night|time|session|trade)"
    r"|target|aim|would|so\s+far|already|hit|reached)\b", re.I)
_HOLDING = re.compile(r"\b(?:holding|still\s+hold\w*|we\s+hold)\b", re.I)
_HOLDER_BEFORE = re.compile(r"\b(?:who|those|anyone|anybody|you|u)\b[\w\s'’]{0,12}$", re.I)
_PK = r"(?:\d{3,5}(?:\.\d+)?|\d{1,4}\.\d+)"
_PAIR = re.compile(
    rf"(?<![\d/.])({_PK})(?:\s*([cp])\b)?\s*([/-])\s*({_PK})(?:\s*([cp])\b)?(?![\d/])", re.I)
_SEP = r"\s*(?:/|,|&|\band\b|\bn\b)\s*"
# what a close/roll verb must act on: a position, not "the gap" or "to Q1 planning"
_SPREAD = r"(?:be?ar\s+calls?|bull\s+puts?|calls\b|puts\b|(?:call|put)\s+spreads?\b|positions?\b)"
# a ticker in a close/roll object: stop-list words ("Close 30% of ME") are not positions
_STOP = "|".join(sorted(_NOT_TICKER - _PREFIX_OK, key=len, reverse=True))
_POS_TICK = rf"(?!(?-i:(?:{_STOP}))(?![A-Za-z])){_TICK}"
_POSITION = (rf"(?:(?:the|all|both|our|your|my|of|(?:today|tomorrow|yesterday)['’]?s?)\s+)*"
             rf"(?:{_POS_TICK}(?:{_SEP}{_POS_TICK})*+(?:\s+(?:\d|{_SPREAD})|\s*(?:$|[,.;!]))"
             rf"|\d{{3,5}}(?:\.\d+)?\s*(?:/|-\s*\d|[cp]\b|be?ar\b|bull\b|calls\b|puts\b)"
             rf"|{_SPREAD}|trades?\b|contracts?\b|each\b|it\b|them\b"
             rf"|remaining\b|rest\b|others?\b|here\b|at\s+(?:the\s+)?market\b)")
# a strike pair as the object of close/took: "7410/7425", or a hyphen pair with a side word or C/P
_OBJ_PAIR = (rf"(?:(?:{_TICK}\s+)?(?:{_SIDEW}\s+)?\d{{3,5}}(?:\.\d+)?\s*[cp]?\s*/"
             rf"|(?:{_TICK}\s+)?{_SIDEW}\s+\d{{3,5}}(?:\.\d+)?\s*[cp]?\s*-\s*\d"
             rf"|(?:{_TICK}\s+)?\d{{3,5}}(?:\.\d+)?\s*[cp]?\s*-\s*\d{{3,5}}(?:\.\d+)?\s*(?:[cp]\b|{_SIDEW}))")
_TRIGGER = re.compile(
    r"\b(?:(?:take|taking)\s+(?:all\s+|full\s+|small\s+|partial\s+|some\s+|the\s+)?(?:\d{1,3}%\s+)?"
    r"(?:gai+ns?|prof+i+ts?|loss(?:es)?)"
    r"|book(?:ing)?\s+(?:all\s+|small\s+|partial\s+|some\s+|the\s+)?(?:gai+ns?|prof+i+ts?)"
    r"|trim(?:ming)?\s+(?:another\s+)?(?:\d{1,3}%|all)"
    r"(?!\s+(?:is|are|was|were|would|will|works?|makes?|means?)\b)"
    rf"|clos(?:e|ing)\s+(?:another\s+)?\d{{1,3}}%(?=\s*(?:$|[,.;!]|now\b|and\b|n\b|here\b|at\s+(?:the\s+)?market\b|(?:of|on|with)\s+{_POSITION}))"
    rf"|clos(?:e|ing)\s+(?:all|remaining|it|them|the\s+trade|positions?|at\s+break[\s-]*even"
    rf"|(?:the\s+)?{_OBJ_PAIR})"
    r"|exit\s+(?:all|now|the\s+trade|positions?)"
    # "took gains on SPX 7410/7425 bear calls": past tense counts only with a strike pair (R38)
    rf"|took\s+(?:\w+\s+)?(?:gai+ns?|prof+i+ts?)\s+(?:on|with|from|in)\s+(?:the\s+)?{_OBJ_PAIR}"
    rf"|roll(?:ing)?\s+over(?=\s+(?:to\s+\w+(?:\s+\w+){{0,2}}\s+)?{_POSITION})"
    # stop-loss wording; "stop loss at 7450 if it breaks" / "SL is 7450" are levels, not exits
    r"|(?P<stop>(?:take|taking|book)\s+(?:the\s+)?stop[\s-]*loss(?:es)?|sl\s+hit|stop[\s-]*loss\s+hit"
    r"|stop(?:ping)?\s+out|hit\s+(?:the\s+|our\s+)?(?:stop(?:[\s-]*loss)?|sl)\b)"
    # "trim 2 out of 3 on 7410/7425": only with a target
    r"|(?P<count>trim(?:ming)?\s+\d{1,2}\s+(?:out\s+)?of\s+\d{1,2}\b)"
    # a bare "Trim": an exit alone in a message of at most 3 words, otherwise only with a target
    r"|(?P<bare>trim(?:ming)?\b(?!\s*(?:\d|%|all\b|another\b))"
    r"(?!\s+(?:is|are|was|were|would|will|works?|makes?|means?)\b)))",
    re.I,
)
# after a stop-loss verb: a level or a condition, not an exit now
_STOP_LEVEL_AFTER = re.compile(r"^\s*(?:(?:is|at|if|when|once|above|below|near|of|=|@)\b|[=@:]|\$?\d)", re.I)
# after a verb, in the same sentence: a price condition ("if it hits 7400", "once it drops")
_COND_AFTER = re.compile(rf"\b(?:if|when|once|after|until)\b{_ORDER_COND}", re.I)
# after a verb or a "N% on strikes", in the same clause: later talk ("soon", "maybe tomorrow"),
# unless "now"/"here" anchors the action first ("trim 80% here and hold the rest for later")
_LATER_AFTER = re.compile(
    r"^(?:(?!\b(?:and|n|but|hold\w*|keep\w*|now|here)\b)[^,;.!?\n]){0,60}?"
    r"\b(?:soon|later|tomorrow|tmrw|maybe|next\s+week|coming|eventually|tonight)\b", re.I)
_BARE_MAX_WORDS = 3
# a bare "Trim" is a generic exit only as the whole message, with at most now/here/it/them/please
_BARE_ALONE = re.compile(
    r"^\W*(?:(?:pl|pls|please|ok|okay)\s+)?trim(?:ming)?(?:\s+(?:now|here|it|them|please|pls))*[\s.!]*$", re.I)
# after any trim: future or hedge talk in the same clause is not an exit now
_TRIM_LATER = re.compile(
    r"^(?:(?!\b(?:and|n|but|hold\w*|keep\w*)\b)[^,;.!?\n]){0,40}?"
    r"\b(?:soon|later|tomorrow|tmrw|maybe|coming|next|eventually|probably|tonight)\b"
    r"|^\s+the\s+fat\b", re.I)
_TARGET_HINT = re.compile(r"\d|call|put", re.I)
_PAST_TIME = re.compile(r"\b(?:yesterday|earlier|ago|last\s+(?:week|night|time|session|trade))\b", re.I)
_NEEDS_TARGET = re.compile(r"took\b|.*\d\s*[cp]?\s*-\s*\d", re.I | re.S)
# "be ready to book gains", "we'll take gains tomorrow": not an instruction to act now
_NOT_NOW_BEFORE = re.compile(
    r"\b(?:(?:ready|plan(?:ning)?|wait(?:ing)?)\s+to|missed|after|before|without|(?<=\w )will"
    r"|\w+['’]ll)\s+$", re.I)
# a clause that is conditional or names a target level: "once it makes 90% we can close it",
# "7725 is target where we can trim 80%"
# ("if anyone/if you ..." conditions on the reader's account, not the price: still an instruction)
_CONDITIONAL_CLAUSE = re.compile(
    r"\b(?:once|when|until|target|if\b(?!\s+(?:any\s*one|you|u)\b))\b", re.I)
# R52: an exit conditioned on the position's state is not an exit now: "when you see 7380/7400
# in gains, book gains", "take gains if you see 40%", "if we see a pop", "once it's in gains".
# A condition with no state ("when you see this, book gains", "once you see the fill", "if you
# can") is still an instruction.
_STATE = (r"(?:\bin\s+(?:the\s+)?(?:gai+ns?|prof+i+ts?|green)\b|\bgreen\b|\bprofitable\b"
          r"|\bup\s+\$?\d|(?<![\d.])\d{1,3}(?:\.\d+)?\s*%|\bhit(?:s|ting)?\b|\breach(?:es|ing)?\b"
          r"|\bat\s+\$?\d|\b(?:pop|spike|dip|drop|rally|bounce)\b)")
_STATE_COND = re.compile(
    r"\b(?:when|once|if)\s+(?:(?:you|u|we)\s+(?:see|notice)"
    r"|it|they|this|that|these|those|its|it['’]s|they['’]re|we['’]re|you['’]re|u\s+are"
    r"|you\s+are)(?![\w'’])[^.!?\n,;]{0,60}?" + _STATE, re.I)
_CLAUSE_SEP = re.compile(r"[,;]")
# exit talk after the verb stops at new-entry, keep-holding or future talk
_CUT = re.compile(
    r"\b(?:enter|entry|re-?enter|open\s+again|wait|hold(?:ing)?|will|in\s+(?:a\s+)?(?:few|some|next))\b",
    re.I)
# positions a credit-spread book never holds: debit spreads, flies, futures, long options, stock
_NON_CREDIT = re.compile(
    r"\b(?:debit|iron\s+fl\w*|short\s+fl\w*|butterfl\w*|fl(?:y|ys|ies)|condors?|futures"
    r"|lottos?|long\b(?!\s+(?:as|time|term))|stock\s*holders?|shares)\b"
    r"|(?-i:\b/?M?(?:ES|NQ|YM)\b)",
    re.I,
)
_TLIST = rf"{_TICK}(?:{_SEP}{_TICK})*+"
_SLIST = rf"{_SIDEW}(?:\s+(?:and|n|&)\s+{_SIDEW})*+"
_US_TICK_SIDE = re.compile(rf"\b({_TLIST})\s+(?:remaining\s+|all\s+)?({_SLIST})\b", re.I)
_US_SIDE_OF = re.compile(rf"\b({_SLIST})\s+of\s+({_TLIST})", re.I)
_US_LEG = re.compile(rf"\b({_TICK})\s+\d{{1,5}}(?:\.\d+)?\s*([cp])\b", re.I)
_SIDE_ONE = re.compile(_SIDEW, re.I)
_CREDIT_SIDE = re.compile(r"\b(?:be?ar\s+calls?|bull\s+puts?)\b", re.I)
_CAPS = re.compile(rf"\b(?:(?-i:[A-Z]{{2,5}})|{_SYMS})\b", re.I)
_SIDE_NEAR = re.compile(r"\b(?:be?ar\s+calls?|bull\s+puts?|calls|puts)\b", re.I)  # not "put a limit"
_DEBIT_BEFORE = re.compile(r"\b(?:debit|long)\s+$", re.I)
_TICK_BEFORE_PAIR = re.compile(rf"\b({_TICK})\s+(?:{_SIDEW}\s+)?$", re.I)
_SIDE_AFTER_PAIR = re.compile(rf"^\s*({_SIDEW})\b", re.I)
_SIDE_BEFORE_PAIR = re.compile(rf"\b({_SIDEW})\s+$", re.I)
# month 1-12 so strike shorthand like "80/85" is not read as a date
_EXP_TOKEN = rf"(?:today|tomorrow|tmrw|(?:1[0-2]|0?[1-9])/\d{{1,2}}(?:/\d{{2,4}})?(?![\d/])|{_WD})"
_EXP_BEFORE = re.compile(
    rf"\b({_EXP_TOKEN})(?:['’]s|s['’]?|['’])?\s+(?:remaining\s+|all\s+)?$", re.I)
_EXP_AFTER = re.compile(
    rf"^\W{{0,3}}(?:(?:of|for|exp(?:iry|iring)?)\s+)?({_EXP_TOKEN})\b(?:['’]s)?"
    rf"(?!\s*(?:,|and|n|&)\s*(?:(?:of|for)\s+)?{_EXP_TOKEN}\b)", re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_WINDOW = 300               # max chars of a sentence looked at on each side of an exit verb
_LOOK = 40                  # max chars looked back from a target for its ticker/side/"debit"


_KNOWN = re.compile(rf"(?:{_SYMS})", re.I)
_SEP_RX = re.compile(_SEP, re.I)


def _known(tok: str) -> bool:
    return bool(_KNOWN.fullmatch(tok))


def _is_ticker(tok: str) -> bool:
    return _known(tok) or tok.upper() not in _NOT_TICKER


def _norm_symbol(sym: str) -> str:
    sym = sym.upper()
    if sym.startswith("SPX"):
        return "SPX"
    return {"NDXP": "NDX", "RUTW": "RUT"}.get(sym, sym)


def _rule_of(m: re.Match) -> str | None:
    """Expiry rule from an _EXPIRY match; None if it names an impossible date."""
    word, dte, mon, day = m.groups()
    if word:
        return _norm_expiry(word)
    if dte:
        return "today" if dte == "0" else "tomorrow"
    mo = next(i for i, name in enumerate(_MONTHS, 1) if mon.lower().startswith(name))
    return f"{mo}/{int(day)}" if 1 <= int(day) <= 31 else None


def _expiry_rule(seg: str, pre: str) -> str | None:
    """The entry's expiry rule: from the text after the entry, else the headline just before it.
    "today" only when neither has anything that looks like an expiry."""
    for text in (seg, pre):
        m = _EXPIRY.search(text)
        if m:
            return _rule_of(m)
        d = _DTE.search(text)
        if d:
            return "today" if d.group(1) == "0" else "tomorrow"
    if _EXP_HINT.search(seg) or _EXP_HINT_PRE.search(pre):
        return None
    return "today"


def _am_settled(text: str) -> bool:
    return any(not (m.group(0) == "AM" and _TIME_BEFORE.search(text[max(0, m.start() - 8):m.start()]))
               for m in _AM.finditer(text))


def _norm_expiry(raw: str) -> str:
    raw = raw.lower()
    if raw == "tmrw":
        return "tomorrow"
    if raw in ("today", "tomorrow"):
        return raw
    if "/" in raw:
        return "/".join(raw.split("/")[:2])
    for name in _WEEKDAYS:
        if name.startswith(raw[:3]):
            return name
    return raw


def _right(side: str) -> str:
    s = side.lower()
    return "P" if s.startswith(("bull", "put")) else "C"


def _credit(text: str) -> float | None:
    m = _CREDIT.search(text) or _CREDIT_WORD.search(re.split(r"[\n.!?](?!\d)", text[:_CREDIT_WORD_LOOK])[0])
    if not m:
        return None
    vals = []
    for g in (m.group(1), m.group(2)):
        if g is None:
            continue
        v = float(g)
        vals.append(v if ("." in g and v < 50) else v / 100.0)
    return round(min(vals), 4)


MIN_CREDIT = 0.10


def _plausible(credit: float | None, width: float) -> bool:
    """A per-share credit is plausible only if MIN_CREDIT <= credit < width."""
    return credit is None or MIN_CREDIT - 1e-9 <= credit < width - 1e-9


def _hyphen_pair_ok(k1: str, k2: str) -> bool:
    """A hyphen joins two strikes only when both are 3-5 digits and of the same magnitude
    ("7410-7425"), so ranges like "between 7400-7450" or "10-12" are not pairs. The caller also
    needs a side word or a C/P suffix."""
    if not (re.fullmatch(r"\d{3,5}(?:\.\d+)?", k1) and re.fullmatch(r"\d{3,5}(?:\.\d+)?", k2)):
        return False
    a, b = float(k1), float(k2)
    return a > 0 and 0.8 <= b / a <= 1.25


_TIME_AFTER = re.compile(r"^\s*(?:et|est|edt|ct|cst|am|pm|a\.m|p\.m)\b", re.I)


def _hyphen_time(k1: str, k2: str, after: str, cp: bool, tick: bool) -> bool:
    """Does a hyphen pair read as a time span? "1030-1100 ET", "10:30-11:00 am", or two valid
    HHMM times with no C/P suffix and no ticker in front ("bear calls 1030-1100")."""
    if _TIME_AFTER.match(after):
        return True
    def hhmm(k):
        return re.fullmatch(r"\d{4}", k) is not None and int(k[:2]) <= 23 and int(k[2:]) <= 59
    return hhmm(k1) and hhmm(k2) and not cp and not tick


def _entry_matches(text: str) -> list[tuple[int, int, int, int, tuple]]:
    """(start, end, symbol-or-strike start, first-strike start, groups) of every entry match, in
    text order. Groups: pre, pre_side, sym, buy_sym, k1, r1, k2, r2, word, kind ("legs"/"pair")."""
    legs = []
    for m in _ENTRY.finditer(text):
        pre, pre_side, sym, k1, r1, buy_sym, k2, r2, word = m.groups()
        legs.append((m.start(), m.end(), m.start(3) if sym else m.start(4), m.start(4),
                     (pre, pre_side, sym, buy_sym, k1, r1, k2, r2, word, "legs")))
    starts, ends = [x[0] for x in legs], [x[1] - 1 for x in legs]
    pairs = []
    for m in _ENTRY_PAIR.finditer(text):
        pre, pre_side, sym, k1, c1, sep, k2, c2, word = m.groups()
        if legs and _covered(starts, ends, m.start(), m.end() - 1):
            continue
        if sep == "-" and not (_hyphen_pair_ok(k1, k2) and not _hyphen_time(
                k1, k2, text[m.end():m.end() + 8], bool(c1 or c2), bool(sym or pre))):
            continue
        r = c1 or c2
        if r is None and word:
            r = _right(word)
        if c1 and c2 and c1.upper() != c2.upper():
            continue
        a, b = float(k1), float(k2)
        if a == b or r is None:
            continue
        lo, hi = (a, b) if a < b else (b, a)
        short, long_ = (lo, hi) if r.upper() == "C" else (hi, lo)
        pairs.append((m.start(), m.end(), m.start(3) if sym else m.start(4), m.start(4),
                      (pre, pre_side, sym, None, f"{short:g}", r, f"{long_:g}", r, None, "pair")))
    return sorted(legs + pairs, key=lambda x: x[0])


def _futures_root(pre: str | None, sym: str | None, buy_sym: str | None, line: str,
                  before_sell: str) -> str | None:
    """A futures root written as the symbol of either leg or just before "Sell" (any case), or
    (when no ticker is written) on the entry's line before the first strike."""
    for tok in (pre, sym, buy_sym):
        if tok and tok.isupper() and tok in _FUTURES:
            return tok
    p = _FUT_PREFIX.search(before_sell)
    if p:
        return p.group(1).upper()
    if (sym and _is_ticker(sym)) or (pre and _is_ticker(pre)):
        return None
    m = _FUT_RX.search(line)
    return (m.group(1) or m.group(2)).upper() if m else None


def _entries(text: str) -> list[tuple[int, int, EntryAlert]]:
    out = []
    matches = _entry_matches(text)
    prev_end = 0
    bounds = [0] + [x.end() for x in _SENTENCE_END.finditer(text)]     # sentence starts
    seps = [x.start() for x in _SENTENCE_END.finditer(text)] + [len(text)]  # sentence ends
    for i, (m_start, m_end, sym_start, k1_start, groups) in enumerate(matches):
        pre, pre_side, sym, buy_sym, k1, r1, k2, r2, word, kind = groups
        end = matches[i + 1][0] if i + 1 < len(matches) else len(text)
        seg = text[m_end:end]
        flag_text = text[prev_end:sym_start] + seg
        prev_end = m_end
        if r1 and r2 and r1.upper() != r2.upper():
            continue
        r = r1 or r2 or (word[0] if word else None) or (_right(pre_side) if pre_side else None)
        if r is None:
            continue
        right = r.upper()
        short, long_ = float(k1), float(k2)
        if (right == "C" and long_ <= short) or (right == "P" and long_ >= short):
            continue
        sell = _SELL_AT.search(text, m_start)
        sell_start = sell.start() if sell else m_start
        sent_start = bounds[bisect_right(bounds, sell_start) - 1]
        sent_end = seps[bisect_left(seps, m_end)]
        lo, hi = max(sent_start, m_start - _WINDOW), min(sent_end, m_end + _WINDOW)
        sentence = text[lo:hi]
        before_sell = text[max(sent_start, sell_start - _NEG_LOOK):sell_start]
        whole = text[sent_start:sent_end]
        if (_NEG4.search(before_sell) or _ENTRY_WOULD.search(before_sell)
                or _ENTRY_COND.search(sentence) or _ENTRY_PAST.search(sentence)
                or whole.rstrip().endswith("?") or _QUESTION_START.match(whole)):
            continue                # "Don't sell ...", "we'd sell ... if ...", "Yesterday: Sell ...?"
        if kind == "pair":
            # one verb and a pair: only with a plausible credit written in the same sentence
            c = _credit(text[m_end:hi])
            if c is None or not _plausible(c, abs(long_ - short)):
                continue
        prev_m_end = matches[i - 1][1] if i else 0
        line = text[max(prev_m_end, m_start - _PRE_LOOK, text.rfind("\n", 0, m_start) + 1):k1_start]
        # a ticker written before "Sell": a known symbol always; an unknown ALL-CAPS word only
        # when it is not a headline/flag word and does not follow another word ("HIGH RISK Sell")
        pre_ok = pre is not None and (_known(pre) or (
            (_is_ticker(pre) or pre in _PREFIX_OK) and not _AFTER_WORD.search(text[max(0, m_start - 2):m_start])))
        root = _futures_root(pre, sym, buy_sym, line,
                             text[max(prev_m_end, m_start - 12, text.rfind("\n", 0, m_start) + 1):sell_start])
        if root:
            und = root              # unsupported underlying, reported as such (never SPX)
        elif sym and _is_ticker(sym):
            und = _norm_symbol(sym)
        elif pre is not None and _known(pre):
            und = _norm_symbol(pre)
        elif short > 2000 or long_ > 2000:
            # no symbol: SPX-sized strikes are SPX; NDX/RUT-sized ones are not guessed
            if not (SPX_MIN <= min(short, long_) and max(short, long_) <= SPX_MAX):
                continue
            und = "SPX"
        elif pre_ok:
            und = _norm_symbol(pre)
        elif (kind == "legs" and sym in _SELL_OK and (buy_sym == sym or (
                buy_sym is None and _credit(seg) is not None))):
            und = sym               # "Sell ON 50C / Buy ON 52C": a real ticker on the stop list
        else:
            continue
        pre_text = text[max(prev_m_end, m_start - _PRE_LOOK):m_start]
        out.append((m_start, m_end, _entry(und, right, short, long_, seg, pre_text, flag_text)))
    return out


def _entry(und, right, short, long_, seg, pre_text, flag_text) -> EntryAlert:
    flags = {f for f, rx in _FLAGS.items() if rx.search(flag_text)}
    credit = _credit(seg)
    if not _plausible(credit, abs(long_ - short)):
        credit = None
        flags.add("credit_implausible")
    if _am_settled(flag_text):
        flags.add("am_settled")
    return EntryAlert(und, right, short, long_, _expiry_rule(seg, pre_text), credit,
                      frozenset(flags))


def _tickers(tlist: str) -> list[str]:
    toks = _SEP_RX.split(tlist)
    return [_norm_symbol(t) for t in toks if t and _is_ticker(t)]


def _side_expiry(scope: str, s: int, e: int) -> str | None:
    b = _EXP_BEFORE.search(scope[max(0, s - 30):s])
    a = _EXP_AFTER.search(scope[e:e + 40])
    m = b or a
    return _norm_expiry(m.group(1)) if m else None


def _debit_before(scope: str, s: int) -> bool:
    return bool(_DEBIT_BEFORE.search(scope[max(0, s - 12):s]))


def _covered(starts: list[int], ends: list[int], s: int, e: int, slack: int = 0) -> bool:
    """Does [s, e] touch (within slack) any span? Spans sorted, non-overlapping."""
    i = bisect_right(starts, e + slack) - 1
    return i >= 0 and ends[i] + slack >= s


def _targets(scope: str, base: int) -> list[tuple[int, ExitAlert]]:
    """Strike pairs and underlying+side mentions in scope (offset base into the text)."""
    out: list[tuple[int, ExitAlert]] = []
    ps, pe = [], []                                 # pair spans (sorted)
    sides = [x for x in _SIDE_NEAR.finditer(scope) if not _debit_before(scope, x.start())]
    side_pos = [x.start() for x in sides]
    for m in _PAIR.finditer(scope):
        k1, c1, sep, k2, c2 = m.groups()
        before = scope[max(0, m.start() - _LOOK):m.start()]
        sa = _SIDE_AFTER_PAIR.search(scope[m.end():m.end() + _LOOK])
        sb = _SIDE_BEFORE_PAIR.search(before)
        tb = _TICK_BEFORE_PAIR.search(before)
        if sep == "-" and not (_hyphen_pair_ok(k1, k2) and (sa or sb or c1 or c2)
                               and not _hyphen_time(k1, k2, scope[m.end():m.end() + 8], bool(c1 or c2),
                                                    bool(tb and _is_ticker(tb.group(1))))):
            continue                # "7410-7425 range", "between 7400-7450", "1030-1100 ET": not a pair
        if sa or sb:
            right = _right((sa or sb).group(1))
        elif c1 or c2:
            right = (c1 or c2).upper()
        elif sides:
            i = bisect_right(side_pos, m.start())
            near = [x for x in sides[max(0, i - 1):i + 1]]
            right = _right(min(near, key=lambda x: abs(x.start() - m.start())).group(0))
        else:
            right = None
        und = _norm_symbol(tb.group(1)) if tb and _is_ticker(tb.group(1)) else None
        if und is None and out and ps and re.fullmatch(
                r"\s*(?:,|and|n|&)\s*", scope[pe[-1]:m.start()], re.I):
            und = out[-1][1].underlying     # "SPX Bear calls 6740/6750 and 6745/6755"
        a, b = float(k1), float(k2)
        if right == "C":
            a, b = min(a, b), max(a, b)
        elif right == "P":
            a, b = max(a, b), min(a, b)
        out.append((base + m.start(), ExitAlert("strikes", und, right, a, b, None)))
        ps.append(m.start())
        pe.append(m.end())

    taken: list[tuple[int, int]] = []
    for rx, tick_first in ((_US_TICK_SIDE, True), (_US_SIDE_OF, False), (_US_LEG, True)):
        for m in rx.finditer(scope):
            if _covered(ps, pe, m.start(), m.end(), 3):
                continue
            taken.append((m.start(), m.end()))
            if _debit_before(scope, m.start()):
                continue
            tlist, sds = (m.group(1), m.group(2)) if tick_first else (m.group(2), m.group(1))
            unds = _tickers(tlist)
            if not unds:
                taken.pop()         # "ALL bear calls": no ticker, so a bare side (below)
                continue
            rights = ([sds.upper()] if rx is _US_LEG
                      else [_right(x.group(0)) for x in _SIDE_ONE.finditer(sds)])
            rule = _side_expiry(scope, m.start(), m.end())
            for u in unds:
                for r in rights:
                    out.append((base + m.start(), ExitAlert("underlying_side", u, r, None, None, rule)))
    # "Huge drop on XYZ, book gains on today's Bear calls": a credit side with no ticker of its
    # own takes every ticker the scope names; with none named, any underlying (R51: a side
    # is not a generic exit)
    if not ps:
        merged: list[list[int]] = []
        for s, e in sorted(taken):
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        ts, te = [s for s, _ in merged], [e - 1 for _, e in merged]
        bare = [m for m in _CREDIT_SIDE.finditer(scope)
                if not _covered(ts, te, m.start(), m.start()) and not _debit_before(scope, m.start())]
        if bare:
            # what the entry parser accepts as a ticker counts as named; chat slang ("LFG!")
            # is on the stop list, so it is not
            unds = {_norm_symbol(t.group(0)) for t in _CAPS.finditer(scope) if _is_ticker(t.group(0))}
            for u in sorted(unds) or [None]:
                for m in bare:
                    out.append((base + m.start(), ExitAlert(
                        "underlying_side", u, _right(m.group(0)), None, None,
                        _side_expiry(scope, m.start(), m.end()))))
    return out


def _any_in(pos: list[int], a: int, b: int) -> bool:
    i = bisect_left(pos, a)
    return i < len(pos) and pos[i] < b


# a condition's own consequence: re-entry, hold, add or later talk ("when you see the bounce we
# re-enter", "if you see a pop, we add"); the condition is about that, not the exit
_CONSEQ = re.compile(rf"{_CUT.pattern}|\badd(?:ing)?\b", re.I)


def _cond_after(rx: re.Pattern, text: str, b: int, end: int) -> bool:
    """A condition in text[b:end] after an exit verb, unless its own clause carries its own
    consequence ("take gains now, once it's green we look for a new entry")."""
    for m in rx.finditer(text, b, end):
        sep = _CLAUSE_SEP.search(text, m.end(), end)
        if not _CONSEQ.search(text, m.end(), sep.start() if sep else end):
            return True
    return False


def _state_cond(text: str, s0: int, s1: int, a: int, b: int) -> bool:
    """R52 around an exit at [a, b) in the sentence [s0, s1): a state condition anywhere in the
    sentence before the exit ("If you see X in gains, honestly, book gains"), unless its own
    consequence follows it before the exit ("If you see a pop, we add; take gains ..."); or
    after the exit (see _cond_after)."""
    for m in _STATE_COND.finditer(text, s0, a):
        if not _CONSEQ.search(text, m.end(), a):
            return True
    return _cond_after(_STATE_COND, text, b, min(s1, b + _WINDOW))


def _any_side(targets) -> bool:
    """Are all targets a side with no underlying ("book gains on the Bear calls")?"""
    return all(x.scope == "underlying_side" and x.underlying is None for _, x in targets)


def _exits(text: str) -> list[tuple[int, ExitAlert]]:
    found: dict[ExitAlert, int] = {}

    def add(targets):
        for pos, x in targets:
            if x not in found or pos < found[x]:
                found[x] = pos

    generic: list[int] = []
    sent_starts, sent_ends, start = [], [], 0
    for m in _SENTENCE_END.finditer(text):
        sent_starts.append(start)
        sent_ends.append(m.start())
        start = m.end()
    sent_starts.append(start)
    sent_ends.append(len(text))
    cuts = [m.start() for m in _CUT.finditer(text)]
    non_credit = [m.start() for m in _NON_CREDIT.finditer(text)]
    credit_side = [m.start() for m in _CREDIT_SIDE.finditer(text)]
    memo: dict[tuple[int, int], list] = {}
    # every target needs a digit or a call/put word: a window with neither has none (fast path)
    hints = [x.start() for x in _TARGET_HINT.finditer(text)]

    def targets_in(a: int, b: int) -> list:
        if (a, b) not in memo:
            memo[(a, b)] = _targets(text[a:b], a) if _any_in(hints, a, b) else []
        return memo[(a, b)]

    # status/recap words, found once: a "N% on strikes" or stop-loss line near one is not an exit
    narrative = [x.start() for x in _PCT_NARRATIVE.finditer(text)]
    holding = [x.start() for x in _HOLDING.finditer(text)
               if not _HOLDER_BEFORE.search(text[max(0, x.start() - 20):x.start()])]
    past = [x.start() for x in _PAST_TIME.finditer(text)]
    conditional = [x.start() for x in _CONDITIONAL_CLAUSE.finditer(text)]
    question = [text[a:b].rstrip().endswith("?") or bool(_QUESTION_START.match(text[a:b]))
                for a, b in zip(sent_starts, sent_ends)]
    for m in _STRIKES_PCT.finditer(text):
        i = bisect_right(sent_starts, m.start()) - 1
        lo, hi = max(sent_starts[i], m.start() - _WINDOW), min(max(sent_ends[i], m.end()), m.end() + _WINDOW)
        if (question[i] or _state_cond(text, sent_starts[i], sent_ends[i], m.start(), m.end())
                or _PCT_STATUS_BEFORE.search(text[max(sent_starts[i], m.start() - 25):m.start()])
                or _any_in(narrative, lo, hi) or _any_in(holding, lo, hi)
                or _any_in(conditional, lo, hi) or _LATER_AFTER.search(text[m.end():m.end() + 70])
                or _NEG4.search(text[max(sent_starts[i], m.start() - _NEG_LOOK):m.start()])):
            continue                # a status, recap, target, later talk or question: not an instruction
        add(_targets(text[m.start():m.end()], m.start()))
    few_words = (len(text.split()) <= _BARE_MAX_WORDS and "?" not in text
                 and bool(_BARE_ALONE.match(text)))
    for t in _TRIGGER.finditer(text):
        if _NOT_NOW_BEFORE.search(text[max(0, t.start() - 25):t.start()]):
            continue
        roll = t.group(0)[:4].lower() == "roll"
        i = bisect_right(sent_starts, t.start()) - 1
        s0, s1 = sent_starts[i], sent_ends[i]
        if _NEG4.search(text[max(s0, t.start() - _NEG_LOOK):t.start()]):
            continue                # "don't stop out ...", "no need to take loss ..."
        if not roll and _LATER_AFTER.search(text[t.end():t.end() + 70]):
            continue                # "trim 50% on 7410/7425 soon" (rolling "into next week" is the point)
        if _cond_after(_COND_AFTER, text, t.end(), min(s1, t.end() + _WINDOW)):
            continue                # "take gains ... if it hits 7400"
        if t.group("stop") and _STOP_LEVEL_AFTER.search(text[t.end():t.end() + 12]):
            continue
        if t.group(0)[:4].lower() == "trim" and _TRIM_LATER.search(text[t.end():t.end() + 60]):
            continue                # "Trim coming soon", "trim 50% later", "trim the fat"
        # a count trim, a long-message bare trim, "took" (R38) and a hyphen-pair object never
        # fall back to a generic exit
        needs_target = bool(t.group("count") or (t.group("bare") and not few_words)
                            or _NEEDS_TARGET.match(t.group(0)))
        if question[i] or _state_cond(text, s0, s1, t.start(), t.end()):
            continue                # "SL hit?", "should I trim 2 of 3 ...?", R52 "when you see ..."
        if ((t.group("stop") or t.group(0)[:4].lower() == "took")
                and _any_in(past, max(s0, t.start() - _WINDOW), min(s1, t.end() + _WINDOW))):
            continue                # "SL hit yesterday on ...", "took profits ... yesterday": a recap
        lo = max(s0, t.start() - _WINDOW)
        clause_start = max([lo] + [text.rfind(c, lo, t.start()) + 1 for c in ",;-"])
        if _CONDITIONAL_CLAUSE.search(text[lo if t.group("stop") else clause_start:t.start()]):
            continue                # (a stop-loss verb: a condition anywhere before it in the sentence)
        j = bisect_left(cuts, t.end())
        cut = cuts[j] if j < len(cuts) else None
        end = min(cut, s1) if cut is not None else s1
        end = min(end, t.end() + _WINDOW)
        targets = targets_in(lo, end)
        if ((not targets or _any_side(targets)) and not _any_in(non_credit, lo, end)
                and (s0, s1) != (0, len(text))):
            # target (or the ticker of a bare side) named in a neighbouring sentence
            wlo = max(0, t.start() - _WINDOW)
            wend = min(cut if cut is not None else len(text), t.end() + _WINDOW)
            wide = targets_in(wlo, wend)
            if not targets or (wide and not _any_side(wide)):
                lo, end, targets = wlo, wend, wide
        if needs_target and targets and _any_side(targets):
            continue                # a bare side is not the target a count/took/hyphen verb needs
        if targets:
            add(targets)
        elif needs_target:
            continue
        elif not _any_in(non_credit, lo, end) or _any_in(credit_side, lo, end):
            generic.append(t.start())
    if not found and generic:
        found[ExitAlert("generic", None, None, None, None, None)] = generic[0]
    return sorted(((pos, x) for x, pos in found.items()), key=lambda p: p[0])


def parse(text: str) -> list[EntryAlert | ExitAlert]:
    text = text[:MAX_CHARS]
    found: list[tuple[int, EntryAlert | ExitAlert]] = []
    chars = list(text)
    for s, e, a in _entries(text):
        found.append((s, a))
        chars[s:e] = " " * (e - s)
    found.extend(_exits("".join(chars)))
    found.sort(key=lambda t: t[0])
    return [a for _, a in found]


def resolve_expiry(rule: str | None, received_at: datetime,
                   sessions: Callable[[date], bool] = is_session) -> date:
    """Expiry date of a rule as of received_at (for alerts: the posted time). ValueError if the
    rule is None (not understood), malformed, or a date already past."""
    if rule is None:
        raise ValueError("expiry not understood")
    local = received_at.astimezone(ET)
    day = local.date()
    after_close = local.hour >= 16
    rule = rule.lower()

    def next_after(d: date) -> date:
        d += timedelta(days=1)
        while not sessions(d):
            d += timedelta(days=1)
        return d

    if rule == "today":
        if not after_close and sessions(day):
            return day
        return next_after(day)
    if rule == "tomorrow":
        return next_after(day)
    if "/" in rule:
        mo, dd = (int(x) for x in rule.split("/"))
        d = date(day.year, mo, dd)
        if d < day - timedelta(days=30):
            d = date(day.year + 1, mo, dd)
        if d < day or (d == day and after_close):
            raise ValueError(f"dated expiry already past: {rule!r}")
        return d
    if rule in _WEEKDAYS:
        start = day + timedelta(days=1) if after_close else day
        cand = start + timedelta(days=(_WEEKDAYS.index(rule) - start.weekday()) % 7)
        while True:
            if sessions(cand):
                return cand
            prior = cand - timedelta(days=1)
            while not sessions(prior):
                prior -= timedelta(days=1)
            if prior >= start:
                return prior
            cand += timedelta(days=7)
    raise ValueError(f"unknown expiry rule: {rule!r}")


def resolve_alert_expiry(rule: str | None, posted_at: datetime, read_at: datetime,
                         sessions: Callable[[date], bool] = is_session) -> date:
    """The one expiry resolution every consumer uses: the rule is read against the POSTED time
    (ET date); read_at (receipt) only decides whether the contract had already expired when we
    received the alert (date before the receipt day, or the receipt day after its close)."""
    d = resolve_expiry(rule, posted_at, sessions)
    local = read_at.astimezone(ET)
    close = early_close(local.date()) or time(16, 0)
    if d < local.date() or (d == local.date() and local.time() >= close):
        raise ValueError("expired before receipt")
    return d


def link_exit(exit: ExitAlert, open_trades: list[OpenRef],
              received_at: datetime | None = None,
              sessions: Callable[[date], bool] = is_session,
              named: list[ScreenSpread] | None = None) -> tuple[list[str], bool]:
    """Return (trade keys to close, inferred). Keys are sorted for determinism.

    A generic exit links only to the open trades matching a spread in `named` (the spreads read
    from a screenshot near the exit, R51), then inferred=True; with none it links nothing."""
    if exit.scope == "strikes":
        # side not written ("take gains on 6850/6860"): the order of the strikes is unknown too
        keys = [t.key for t in open_trades
                if ((t.short, t.long) == (exit.short, exit.long)
                    or (exit.right is None and (t.long, t.short) == (exit.short, exit.long)))
                and (exit.right is None or t.right == exit.right)
                and (exit.underlying is None or t.underlying == exit.underlying)]
        return sorted(keys), False
    if exit.scope == "underlying_side":
        # no underlying written ("book gains on tomorrow's Bear calls"): any underlying
        sel = [t for t in open_trades
               if (exit.underlying is None or t.underlying == exit.underlying)
               and t.right == exit.right]
        rule = exit.expiry_rule
        if rule:
            if received_at is not None:
                want = resolve_expiry(rule, received_at, sessions)
                sel = [t for t in sel if t.expiry == want]
            elif "/" in rule:
                mo, dd = (int(x) for x in rule.split("/"))
                sel = [t for t in sel if (t.expiry.month, t.expiry.day) == (mo, dd)]
            elif rule in _WEEKDAYS:
                sel = [t for t in sel if t.expiry.weekday() == _WEEKDAYS.index(rule)]
            # today/tomorrow cannot be resolved without received_at: unfiltered
        return sorted(t.key for t in sel), False
    keys = sorted({t.key for t in open_trades for s in (named or ())
                   if t.underlying == _norm_symbol(s.underlying) and t.right == s.right.upper()
                   and (t.short, t.long) == (float(s.short), float(s.long))
                   and (s.expiry is None or t.expiry == s.expiry)})
    return keys, bool(keys)
