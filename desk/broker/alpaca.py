"""Thin Alpaca REST client. Every method returns None/False on any failure."""
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone

import requests

from desk.models import OptionQuote

log = logging.getLogger(__name__)

TIMEOUT = 15
MAX_PAGES = 50
_OCC = re.compile(r"^([A-Z.]{1,6})(\d{6})([CP])(\d{8})$")


def parse_occ(symbol: str) -> tuple[str, date, str, float]:
    m = _OCC.match(symbol)
    if not m:
        raise ValueError(f"not an OCC symbol: {symbol}")
    root, ymd, cp, strike = m.groups()
    expiry = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:6]))
    return root, expiry, "call" if cp == "C" else "put", int(strike) / 1000


def mleg_limit_price(net: float, is_credit: bool) -> str:
    """Alpaca mleg: negative = net credit, positive = net debit."""
    return f"{-abs(net):.2f}" if is_credit else f"{abs(net):.2f}"


class AlpacaClient:
    def __init__(self, settings):
        self.s = settings
        self.headers = {
            "APCA-API-KEY-ID": settings.ALPACA_API_KEY,
            "APCA-API-SECRET-KEY": settings.ALPACA_API_SECRET,
        }

    def _call(self, method: str, base: str, path: str, *, params=None, json=None,
              not_found=None):
        """Returns (ok, parsed_json_or_None). Never raises, never logs secrets.

        If `not_found` is given, an HTTP 404 returns (True, not_found)."""
        try:
            r = requests.request(method, base + path, headers=self.headers, params=params,
                                 json=json, timeout=TIMEOUT)
        except Exception as e:
            log.warning("alpaca %s %s failed: %s", method, path, type(e).__name__)
            return False, None
        if r.status_code == 404 and not_found is not None:
            return True, not_found
        if not 200 <= r.status_code < 300:
            log.warning("alpaca %s %s status %s", method, path, r.status_code)
            return False, None
        if r.status_code == 204:
            return True, None
        try:
            return True, r.json()
        except Exception:
            log.warning("alpaca %s %s unparseable json (status %s)", method, path, r.status_code)
            return False, None

    def _trading(self, method, path, **kw):
        return self._call(method, self.s.ALPACA_TRADING_URL, path, **kw)[1]

    def _data(self, path, params):
        return self._call("GET", self.s.ALPACA_DATA_URL, path, params=params)[1]

    # ---- market ----
    def clock(self) -> dict | None:
        return self._trading("GET", "/v2/clock")

    def daily_closes(self, symbol: str, days: int = 80) -> list[float] | None:
        start = (date.today() - timedelta(days=days * 2)).isoformat()
        data = self._data(f"/v2/stocks/{symbol}/bars", {
            "timeframe": "1Day", "start": start, "limit": 1000,
            "adjustment": "split", "feed": "iex"})
        if data is None or not isinstance(data.get("bars"), list):
            return None
        return [float(b["c"]) for b in data["bars"]][-days:]

    def option_chain(self, underlying: str, right: str, exp_from: date,
                     exp_to: date) -> list[OptionQuote] | None:
        snaps: dict = {}
        token = None
        seen: set = set()
        while True:
            params = {"feed": "indicative", "type": right,
                      "expiration_date_gte": exp_from.isoformat(),
                      "expiration_date_lte": exp_to.isoformat(), "limit": 1000}
            if token:
                params["page_token"] = token
            data = self._data(f"/v1beta1/options/snapshots/{underlying}", params)
            if data is None:
                return None
            snaps.update(data.get("snapshots") or {})
            token = data.get("next_page_token")
            if not token:
                break
            if token in seen or len(seen) >= MAX_PAGES:
                log.warning("snapshots pagination loop/cap for %s", underlying)
                return None
            seen.add(token)
        oi: dict[str, int] = {}
        token = None
        seen = set()
        while True:
            params = {"underlying_symbols": underlying, "type": right,
                      "expiration_date_gte": exp_from.isoformat(),
                      "expiration_date_lte": exp_to.isoformat(), "limit": 1000}
            if token:
                params["page_token"] = token
            data = self._trading("GET", "/v2/options/contracts", params=params)
            if data is None:
                return None
            for c in data.get("option_contracts") or []:
                try:
                    oi[c["symbol"]] = int(c.get("open_interest") or 0)
                except (ValueError, TypeError):
                    oi[c["symbol"]] = 0
            token = data.get("next_page_token")
            if not token:
                break
            if token in seen or len(seen) >= MAX_PAGES:
                log.warning("contracts pagination loop/cap for %s", underlying)
                return None
            seen.add(token)
        out = []
        for sym, snap in snaps.items():
            q = snap.get("latestQuote")
            if not q:
                continue
            try:
                root, expiry, r, strike = parse_occ(sym)
                bid, ask = float(q["bp"]), float(q["ap"])
            except (ValueError, KeyError, TypeError):
                continue
            delta = (snap.get("greeks") or {}).get("delta")
            iv = snap.get("impliedVolatility")
            out.append(OptionQuote(
                symbol=sym, underlying=root, expiry=expiry, strike=strike, right=r,
                bid=bid, ask=ask, delta=None if delta is None else float(delta),
                iv=None if iv is None else float(iv), open_interest=oi.get(sym, 0)))
        return out

    # ---- orders ----
    def submit_spread(self, legs: list[dict], limit_price: float, is_credit: bool,
                      client_order_id: str) -> dict | None:
        if not limit_price > 0:
            log.error("refusing spread order %s: non-positive net", client_order_id)
            return None
        price = mleg_limit_price(limit_price, is_credit)
        try:
            v = float(price)
        except (ValueError, TypeError):
            v = float("nan")
        if not (math.isfinite(v) and v != 0 and (v < 0 if is_credit else v > 0)):
            log.error("refusing spread order %s: invalid price %s", client_order_id, price)
            return None
        body = {"order_class": "mleg", "type": "limit", "time_in_force": "day", "qty": "1",
                "limit_price": price, "client_order_id": client_order_id, "legs": legs}
        return self._trading("POST", "/v2/orders", json=body)

    def get_order(self, order_id: str) -> dict | None:
        return self._trading("GET", f"/v2/orders/{order_id}")

    def open_orders(self) -> list[dict] | None:
        # nested=true: mleg parents carry their legs (parent "symbol" may be empty).
        return self._trading("GET", "/v2/orders",
                             params={"status": "open", "limit": 500, "nested": "true"})

    def get_order_by_client_id(self, client_order_id: str) -> dict | None:
        """Order dict if found; {} on 404 (definitely not at broker); None on any other error."""
        ok, data = self._call("GET", self.s.ALPACA_TRADING_URL, "/v2/orders:by_client_order_id",
                              params={"client_order_id": client_order_id}, not_found={})
        if not ok or not isinstance(data, dict):
            return None
        return data

    def cancel_order(self, order_id: str) -> bool:
        ok, _ = self._call("DELETE", self.s.ALPACA_TRADING_URL, f"/v2/orders/{order_id}")
        return ok

    def positions(self) -> list[dict] | None:
        return self._trading("GET", "/v2/positions")
