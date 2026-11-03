import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from desk.broker.alpaca import AlpacaClient, mleg_limit_price, parse_occ
from desk.config import Settings


@pytest.fixture
def client():
    s = Settings(ALPACA_API_KEY="k", ALPACA_API_SECRET="s", _env_file=None)
    return AlpacaClient(s)


def resp(status=200, body=None, bad_json=False):
    r = MagicMock()
    r.status_code = status
    if bad_json:
        r.json.side_effect = ValueError("bad")
    else:
        r.json.return_value = body
    return r


LEGS = [
    {"symbol": "SPY261204P00505000", "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_open"},
    {"symbol": "SPY261204P00504000", "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_open"},
]


def test_occ_symbol_parse():
    assert parse_occ("SPY261204P00505000") == ("SPY", date(2026, 12, 4), "put", 505.0)
    assert parse_occ("GOOGL261204C00150500") == ("GOOGL", date(2026, 12, 4), "call", 150.5)


def test_mleg_limit_price_sign():
    assert mleg_limit_price(0.29, True) == "-0.29"
    assert mleg_limit_price(-0.29, True) == "-0.29"
    assert mleg_limit_price(0.29, False) == "0.29"


def test_client_returns_none_on_http_error(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(500, {})):
        assert client.get_order("abc") is None


def test_client_returns_none_on_exception_and_bad_json(client):
    with patch("desk.broker.alpaca.requests.request", side_effect=OSError("boom")):
        assert client.clock() is None
        assert client.cancel_order("x") is False
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, bad_json=True)):
        assert client.clock() is None


def test_cancel_order_204(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(204)) as m:
        assert client.cancel_order("abc") is True
    assert m.call_args.args[0] == "DELETE" and m.call_args.args[1].endswith("/v2/orders/abc")
    assert m.call_args.kwargs["timeout"] == 15
    assert m.call_args.kwargs["headers"]["APCA-API-KEY-ID"] == "k"


def test_submit_spread_payload(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, {"id": "o1"})) as m:
        out = client.submit_spread(LEGS, 0.29, True, "desk-v0-1")
    assert out == {"id": "o1"}
    assert m.call_args.args[0] == "POST"
    body = m.call_args.kwargs["json"]
    assert body["order_class"] == "mleg" and body["type"] == "limit"
    assert body["time_in_force"] == "day" and body["qty"] == "1"
    assert body["limit_price"] == "-0.29"
    assert [l["position_intent"] for l in body["legs"]] == ["sell_to_open", "buy_to_open"]
    assert body["client_order_id"] == "desk-v0-1"


def test_submit_spread_close_is_positive_debit(client):
    legs = [
        {"symbol": "A", "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_close"},
        {"symbol": "B", "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_close"},
    ]
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, {"id": "o2"})) as m:
        client.submit_spread(legs, 0.15, False, "desk-v0-1-x")
    assert m.call_args.kwargs["json"]["limit_price"] == "0.15"


def test_submit_spread_refuses_nonpositive_net(client):
    with patch("desk.broker.alpaca.requests.request") as m:
        assert client.submit_spread(LEGS, 0.0, True, "c") is None
        assert client.submit_spread(LEGS, -0.1, True, "c") is None
    m.assert_not_called()


def test_submit_spread_refuses_positive_credit_price(client):
    with patch("desk.broker.alpaca.requests.request") as m, \
         patch("desk.broker.alpaca.mleg_limit_price", return_value="0.29"):
        assert client.submit_spread(LEGS, 0.29, True, "c") is None
    m.assert_not_called()


def test_daily_closes(client):
    bars = {"bars": [{"c": float(i)} for i in range(10)]}
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, bars)) as m:
        assert client.daily_closes("SPY", days=5) == [5.0, 6.0, 7.0, 8.0, 9.0]
    p = m.call_args.kwargs["params"]
    assert p["timeframe"] == "1Day" and p["feed"] == "iex" and p["adjustment"] == "split"
    assert p["limit"] == 1000 and "start" in p
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, {"bars": None})):
        assert client.daily_closes("SPY") is None or client.daily_closes("SPY") == []


def test_option_chain_pages_and_merges_oi(client):
    snap1 = {"snapshots": {
        "SPY261204P00505000": {"latestQuote": {"bp": 0.8, "ap": 0.84}, "greeks": {"delta": -0.2},
                               "impliedVolatility": 0.2},
        "SPY261204P00504000": {"latestQuote": {"bp": 0.5, "ap": 0.54}},
        "SPY261204P00503000": {},
    }, "next_page_token": "tok"}
    snap2 = {"snapshots": {"SPY261204P00500000": {"latestQuote": {"bp": 0.1, "ap": 0.12},
                                                  "greeks": {"delta": -0.05}}}}
    contracts = {"option_contracts": [
        {"symbol": "SPY261204P00505000", "open_interest": "250"},
        {"symbol": "SPY261204P00504000"},
    ]}
    calls = []

    def fake(method, url, **kw):
        calls.append((url, kw.get("params")))
        if "snapshots" in url:
            return resp(200, snap2 if kw["params"].get("page_token") == "tok" else snap1)
        return resp(200, contracts)

    with patch("desk.broker.alpaca.requests.request", side_effect=fake):
        qs = client.option_chain("SPY", "put", date(2026, 12, 1), date(2026, 12, 10))
    by = {q.symbol: q for q in qs}
    assert set(by) == {"SPY261204P00505000", "SPY261204P00504000", "SPY261204P00500000"}
    a = by["SPY261204P00505000"]
    assert (a.bid, a.ask, a.delta, a.iv, a.open_interest) == (0.8, 0.84, -0.2, 0.2, 250)
    assert a.underlying == "SPY" and a.strike == 505.0 and a.right == "put"
    assert a.expiry == date(2026, 12, 4)
    b = by["SPY261204P00504000"]
    assert b.delta is None and b.iv is None and b.open_interest == 0
    snap_calls = [c for c in calls if "snapshots" in c[0]]
    assert len(snap_calls) == 2 and snap_calls[0][1]["feed"] == "indicative"
    assert snap_calls[0][1]["type"] == "put" and snap_calls[0][1]["limit"] == 1000


def test_option_chain_none_on_error(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(500, {})):
        assert client.option_chain("SPY", "put", date(2026, 12, 1), date(2026, 12, 10)) is None


@pytest.mark.parametrize("net,is_credit", [(0.004, True), (0.004, False),
                                           (float("inf"), True), (float("nan"), True),
                                           (float("inf"), False)])
def test_submit_spread_refuses_degenerate_price(client, net, is_credit):
    with patch("desk.broker.alpaca.requests.request") as m:
        assert client.submit_spread(LEGS, net, is_credit, "c") is None
    m.assert_not_called()


def test_option_chain_stops_on_repeated_token(client):
    page = {"snapshots": {}, "next_page_token": "same"}
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, page)) as m:
        assert client.option_chain("SPY", "put", date(2026, 12, 1), date(2026, 12, 10)) is None
    assert m.call_count <= 3


def test_option_chain_caps_pages(client):
    n = {"i": 0}

    def fake(method, url, **kw):
        n["i"] += 1
        return resp(200, {"snapshots": {}, "next_page_token": f"t{n['i']}"})

    with patch("desk.broker.alpaca.requests.request", side_effect=fake):
        assert client.option_chain("SPY", "put", date(2026, 12, 1), date(2026, 12, 10)) is None
    assert n["i"] <= 51


def test_get_order_by_client_id_found(client):
    with patch("desk.broker.alpaca.requests.request",
               return_value=resp(200, {"id": "o9", "status": "new"})) as m:
        assert client.get_order_by_client_id("desk-v0-3") == {"id": "o9", "status": "new"}
    assert m.call_args.args[0] == "GET"
    assert m.call_args.args[1].endswith("/v2/orders:by_client_order_id")
    assert m.call_args.kwargs["params"] == {"client_order_id": "desk-v0-3"}


def test_get_order_by_client_id_404_is_empty_dict(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(404, {"message": "x"})):
        assert client.get_order_by_client_id("desk-v0-3") == {}


def test_get_order_by_client_id_other_errors_are_none(client):
    with patch("desk.broker.alpaca.requests.request", return_value=resp(500, {})):
        assert client.get_order_by_client_id("desk-v0-3") is None
    with patch("desk.broker.alpaca.requests.request", side_effect=OSError("boom")):
        assert client.get_order_by_client_id("desk-v0-3") is None
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, bad_json=True)):
        assert client.get_order_by_client_id("desk-v0-3") is None


def test_open_orders_requests_nested_legs(client):
    body = [{"id": "p", "client_order_id": "desk-v0-1", "symbol": "", "order_class": "mleg",
             "legs": [{"symbol": "SPY261204P00505000"}, {"symbol": "SPY261204P00504000"}]}]
    with patch("desk.broker.alpaca.requests.request", return_value=resp(200, body)) as m:
        assert client.open_orders() == body
    assert m.call_args.kwargs["params"] == {"status": "open", "limit": 500, "nested": "true"}
