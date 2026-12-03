"""Read-only Schwab market-data client. No order endpoints. Never raises from quotes(); never logs
tokens, codes, secrets or URLs with query strings (exception type / status code only).

The Schwab developer app is shared with TradeWise: its login invalidates our access token, so a 401 is
answered with one refresh + one retry. The desk keeps its own token file (SCHWAB_TOKEN_PATH)."""
import argparse
import json
import logging
import os
import sys
import tempfile
import time as _time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote as urlquote, unquote, urlsplit
from zoneinfo import ZoneInfo

import requests

from desk.books.calendar import is_session
from desk.books.model import DailyBar, Quote

log = logging.getLogger(__name__)

BASE = "https://api.schwabapi.com"
TIMEOUT = 15
MAX_SYMBOLS = 200
REFRESH_MARGIN_S = 60
REFRESH_LIFETIME_S = 7 * 86400
MAX_ATTEMPTS = 6
ET = ZoneInfo("America/New_York")

_INDEX = {"SPX": "$SPX", "XSP": "$XSP", "NDX": "$NDX", "RUT": "$RUT"}
_ETFS = {"SPY", "QQQ", "IWM"}
# underlyings the books trade; alert entries on anything else (single stocks) are skipped
SUPPORTED_UNDERLYINGS = frozenset(_INDEX) | frozenset(_ETFS)


class SchwabAuthError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


def occ_schwab(root: str, expiry: date, right: str, strike: float) -> str:
    return f"{root:<6}{expiry:%y%m%d}{right}{round(strike * 1000):08d}"


def index_symbol(underlying: str) -> str:
    return _INDEX[underlying]


def _third_friday(year: int, month: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(4 - d.weekday()) % 7)
    return d + timedelta(days=14)


def option_root(underlying: str, expiry: date, sessions=is_session,
                am: bool = False) -> tuple[str, Literal["AM", "PM"]]:
    """OCC root and settlement style. SPX is the PM-settled SPXW for every expiry, third Fridays
    included; the AM-settled monthly SPX only when the alert asks for it (am=True) and the
    expiry is the monthly date."""
    if underlying in _ETFS:
        return underlying, "PM"
    if underlying == "SPX":
        monthly = _third_friday(expiry.year, expiry.month)
        while not sessions(monthly):
            monthly -= timedelta(days=1)
        return ("SPX", "AM") if am and expiry == monthly else ("SPXW", "PM")
    roots = {"NDX": "NDXP", "RUT": "RUTW", "XSP": "XSP"}
    if underlying in roots:
        return roots[underlying], "PM"
    raise ValueError(f"unknown underlying: {underlying}")


class SchwabData:
    def __init__(self, settings, http=requests, *, clock=None, sleep=None, wall=None):
        self.s = settings
        self.http = http
        self._clock = clock or _time.monotonic
        self._sleep = sleep or (lambda s: _time.sleep(s))
        self._wall = wall or _time.time
        self._sent: deque[float] = deque()
        self.last_error: str | None = None

    # ---- token file ----
    def _read_token(self) -> dict | None:
        try:
            with open(self.s.SCHWAB_TOKEN_PATH) as f:
                return json.load(f)
        except Exception:
            return None

    def _write_token(self, tok: dict) -> None:
        path = self.s.SCHWAB_TOKEN_PATH
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".schwab_token_")  # mkstemp creates mode 0600
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(tok, f)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def token_expires_at(self) -> datetime | None:
        tok = self._read_token()
        if not tok or "refresh_expires_at" not in tok:
            return None
        return datetime.fromtimestamp(tok["refresh_expires_at"], timezone.utc)

    # ---- rate limit ----
    def _throttle(self) -> None:
        limit = self.s.SCHWAB_MAX_REQ_PER_MIN
        while True:
            now = self._clock()
            while self._sent and self._sent[0] <= now - 60:
                self._sent.popleft()
            if len(self._sent) < limit:
                self._sent.append(now)
                return
            self._sleep(max(self._sent[0] + 60 - now, 0.0))

    # ---- oauth ----
    def login_url(self) -> str:
        return (f"{BASE}/v1/oauth/authorize?client_id={urlquote(self.s.SCHWAB_APP_KEY, safe='')}"
                f"&redirect_uri={urlquote(self.s.SCHWAB_CALLBACK_URL, safe='')}")

    def _token_post(self, data: dict) -> dict:
        self._throttle()
        r = self.http.post(BASE + "/v1/oauth/token", auth=(self.s.SCHWAB_APP_KEY,
                           self.s.SCHWAB_APP_SECRET), data=data, timeout=TIMEOUT)
        if not 200 <= r.status_code < 300:
            raise SchwabAuthError(f"token endpoint status {r.status_code}", r.status_code)
        body = r.json()
        if not body.get("access_token"):
            raise SchwabAuthError("no access_token in response")
        return body

    def exchange_code(self, redirected_url: str) -> None:
        code = None
        for part in urlsplit(redirected_url.strip()).query.split("&"):
            k, _, v = part.partition("=")
            if k == "code":
                code = unquote(v)  # already percent-encoded in the pasted URL: decode once
        if not code:
            raise ValueError("no code in redirected url")
        body = self._token_post({"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": self.s.SCHWAB_CALLBACK_URL})
        now = self._wall()
        self._write_token({
            "access_token": body["access_token"],
            "refresh_token": body.get("refresh_token", ""),
            "access_expires_at": now + float(body.get("expires_in", 1800)),
            "refresh_expires_at": now + REFRESH_LIFETIME_S,
        })

    def _refresh(self, tok: dict) -> dict | None:
        """Returns the updated token dict or None. Refresh expiry is NOT extended."""
        if tok.get("refresh_expires_at", 0) <= self._wall() or not tok.get("refresh_token"):
            self.last_error = "RefreshExpired"
            return None
        try:
            body = self._token_post({"grant_type": "refresh_token",
                                     "refresh_token": tok["refresh_token"]})
            new = dict(tok)
            new["access_token"] = body["access_token"]
            new["refresh_token"] = body.get("refresh_token") or tok["refresh_token"]
            new["access_expires_at"] = self._wall() + float(body.get("expires_in", 1800))
            self._write_token(new)
            return new
        except Exception as e:
            log.warning("schwab refresh failed: %s", type(e).__name__)
            # only a refused refresh is an auth failure (the recorder exits 3 on repeats); a
            # network error or a token-endpoint 5xx is transient
            if isinstance(e, SchwabAuthError):
                st = e.status
                self.last_error = (f"TokenHTTP{st}" if st is not None and st >= 500
                                   else "AuthFailed")
            else:
                self.last_error = type(e).__name__
            return None

    # ---- market data ----
    def _get(self, path: str, params: dict):
        """Returns parsed json or None. Handles 401 (refresh+retry once) and 429 backoff."""
        self.last_error = None
        tok = self._read_token()
        if not tok:
            self.last_error = "NoToken"
            log.warning("schwab auth failed: no token")
            return None
        if tok.get("access_expires_at", 0) - self._wall() < REFRESH_MARGIN_S:
            tok = self._refresh(tok)
            if tok is None:
                log.warning("schwab auth failed")
                return None
        refreshed_on_401 = False
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                r = self.http.get(BASE + path, headers={
                    "Authorization": f"Bearer {tok['access_token']}", "Accept": "application/json"},
                    params=params, timeout=TIMEOUT)
            except Exception as e:
                log.warning("schwab GET %s failed: %s", path, type(e).__name__)
                self.last_error = type(e).__name__
                return None
            if r.status_code == 401:
                if refreshed_on_401:
                    self.last_error = "AuthFailed"
                    log.warning("schwab auth failed")
                    return None
                refreshed_on_401 = True
                tok = self._refresh(self._read_token() or tok)
                if tok is None:
                    log.warning("schwab auth failed")
                    return None
                continue
            if r.status_code == 429:
                if attempt == MAX_ATTEMPTS - 1:
                    break
                self._sleep(min(2 ** (attempt + 1), 60))
                continue
            if not 200 <= r.status_code < 300:
                log.warning("schwab GET %s status %s", path, r.status_code)
                self.last_error = f"HTTP{r.status_code}"
                return None
            try:
                return r.json()
            except Exception:
                log.warning("schwab GET %s unparseable json", path)
                self.last_error = "BadJson"
                return None
        log.warning("schwab GET %s gave up after rate limiting", path)
        self.last_error = "RateLimited"
        return None

    def quotes(self, symbols: list[str]) -> dict[str, Quote] | None:
        out: dict[str, Quote] = {}
        for i in range(0, len(symbols), MAX_SYMBOLS):
            data = self._get("/marketdata/v1/quotes",
                             {"symbols": ",".join(symbols[i:i + MAX_SYMBOLS])})
            if not isinstance(data, dict):
                self.last_error = self.last_error or "NoQuote"
                return None
            for sym, item in data.items():
                # "errors" (invalid symbols) and entries without a quote object: skip quietly
                if sym == "errors" or not isinstance(item, dict) or not isinstance(
                        item.get("quote"), dict):
                    continue
                try:
                    q = item["quote"]
                    last = q.get("lastPrice")
                    bid, ask = q.get("bidPrice"), q.get("askPrice")
                    if sym.startswith("$"):
                        if bid is None or ask is None or bid <= 0 or ask <= 0:
                            if last is None or last <= 0:
                                continue
                            bid = ask = last
                    elif bid is None or ask is None or bid < 0 or ask <= 0:
                        continue  # a 0.0 option bid is real; never substitute last
                    ms = q.get("quoteTime")
                    if not ms and sym.startswith("$"):
                        ms = q.get("tradeTime")  # Schwab index quotes carry tradeTime only
                    if not ms:
                        continue  # no timestamp: never pass off a stale quote as fresh
                    ts = datetime.fromtimestamp(ms / 1000, timezone.utc)
                    reg = item.get("regular")
                    close = reg.get("regularMarketLastPrice") if isinstance(reg, dict) else None
                    if close is None:
                        close = q.get("regularMarketLastPrice")
                    out[sym] = Quote(sym, ts, float(bid), float(ask),
                                     float(last) if last is not None else None,
                                     close=float(close) if close else None)
                except Exception as e:
                    log.warning("schwab quote parse failed: %s", type(e).__name__)
        return out

    def daily_bars(self, symbol: str, years: int = 2) -> list[DailyBar] | None:
        """Daily candles for `years` years; the ET calendar date of each candle. None on failure."""
        data = self._get("/marketdata/v1/pricehistory", {
            "symbol": symbol, "periodType": "year", "period": years,
            "frequencyType": "daily", "frequency": 1})
        if not isinstance(data, dict) or not isinstance(data.get("candles"), list):
            self.last_error = self.last_error or "NoCandles"
            return None
        out = []
        for c in data["candles"]:
            try:
                day = datetime.fromtimestamp(c["datetime"] / 1000, timezone.utc).astimezone(ET).date()
                out.append(DailyBar(day, float(c["open"]), float(c["high"]), float(c["low"]),
                                    float(c["close"])))
            except Exception as e:
                log.warning("schwab candle parse failed: %s", type(e).__name__)
        return out


def _valid_until(c: SchwabData) -> str:
    exp = c.token_expires_at()
    return exp.astimezone(ET).strftime("%Y-%m-%d ET") if exp else "unknown"


def main(argv=None, settings=None, http=requests, stdin=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.books.schwab")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--login", action="store_true")
    g.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    if settings is None:
        from desk.books.settings import BooksSettings
        settings = BooksSettings()
    if not settings.SCHWAB_APP_KEY or not settings.SCHWAB_APP_SECRET:
        print("SCHWAB_APP_KEY and SCHWAB_APP_SECRET must be set", file=sys.stderr)
        return 2
    c = SchwabData(settings, http)
    if args.login:
        print("Open this URL, log in, click Allow, then paste the full address of the page you land "
              "on within 30 seconds:")
        print(c.login_url())
        line = next(stdin) if stdin is not None else sys.stdin.readline()
        try:
            c.exchange_code(line)
        except Exception as e:
            print(f"login failed: {type(e).__name__}")
            return 1
        print(f"logged in; login valid until {_valid_until(c)}")
        return 0
    if c._read_token() is None:
        print("no token: run --login")
        return 1
    try:
        res = c.quotes(["$SPX"])
    except Exception as e:
        print(f"failed: {type(e).__name__}")
        return 1
    if not res or "$SPX" not in res:
        print(f"failed: {c.last_error or 'NoQuote'}")
        return 1
    q = res["$SPX"]
    print(f"ok $SPX {q.last if q.last is not None else q.bid}; login valid until {_valid_until(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
