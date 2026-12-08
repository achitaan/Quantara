"""IBKR Client Portal Gateway adapter: loopback guard, hard caps, human approval, kill switch.

Every test runs against `httpx.MockTransport`; nothing here reaches a real gateway.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import os

from fastapi.testclient import TestClient
import httpx
import pytest

from quantara import broker_ibkr, telemetry, timeline
from quantara.api import create_app
from quantara.broker_ibkr import (
    KILL_SWITCH_VIOLATION,
    GatewayError,
    IbkrClient,
    check_order_safety,
    validate_gateway_url,
)
from quantara.config import Settings

GATEWAY = "https://127.0.0.1:5000/v1/api"
PAPER = "DU123456"
LIVE = "U123456"


class FakeGateway:
    """A small in-memory Client Portal Gateway that records every call it receives."""

    def __init__(self, *, online=True, authenticated=True, accounts=(PAPER,), prompts=1):
        self.online = online
        self.authenticated = authenticated
        self.accounts = list(accounts)
        self.prompts = prompts
        self.positions = []
        self.position_pages = None  # list of pages; None serves `positions` as page 0
        self.open_orders = []
        self.trades = []
        self.calls = []
        self.requests = []
        self.placed = []
        self.cancelled = []
        self.next_id = 7001
        self.place_failure = None  # an exception raised after the order POST is received
        self.on_search = None  # a hook run when the contract search arrives

    def paths(self, method=None):
        return [p for m, p, _ in self.calls if method in (None, m)]

    def handler(self, request):
        path = request.url.path.removeprefix("/v1/api")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        self.requests.append(request)
        if not self.online:
            raise httpx.ConnectError("gateway offline", request=request)
        method = request.method
        if (method, path) == ("POST", "/iserver/auth/status"):
            return httpx.Response(
                200, json={"authenticated": self.authenticated, "connected": True, "competing": False}
            )
        if (method, path) == ("GET", "/iserver/accounts"):
            return httpx.Response(200, json={"accounts": self.accounts, "selectedAccount": self.accounts[0]})
        if (method, path) == ("GET", "/portfolio/accounts"):
            return httpx.Response(
                200, json=[{"id": a, "accountId": a, "type": "DEMO", "currency": "CAD"} for a in self.accounts]
            )
        if method == "GET" and path.endswith("/ledger"):
            return httpx.Response(
                200,
                json={
                    "CAD": {"cashbalance": 25000.0, "netliquidationvalue": 31000.0, "currency": "CAD"},
                    "USD": {"cashbalance": 1200.0, "netliquidationvalue": 1200.0, "currency": "USD"},
                    "BASE": {"cashbalance": 26650.0, "netliquidationvalue": 32650.0, "currency": "BASE"},
                },
            )
        if method == "GET" and "/positions/" in path:
            page = int(path.rsplit("/", 1)[1])
            pages = self.position_pages if self.position_pages is not None else [self.positions]
            return httpx.Response(200, json=pages[page] if page < len(pages) else [])
        if (method, path) == ("GET", "/iserver/account/orders"):
            return httpx.Response(200, json={"orders": self.open_orders, "snapshot": True})
        if (method, path) == ("GET", "/iserver/account/trades"):
            return httpx.Response(200, json=self.trades)
        if (method, path) == ("POST", "/iserver/secdef/search"):
            if self.on_search:
                self.on_search()
            return httpx.Response(200, json=CONTRACTS.get(body["symbol"], []))
        if method == "POST" and path.startswith("/iserver/account/") and path.endswith("/orders"):
            self.placed.append(body["orders"][0])
            if self.place_failure is not None:
                outcome = self.place_failure(request)
                if isinstance(outcome, httpx.Response):
                    return outcome
                raise outcome
            if self.prompts:
                return httpx.Response(
                    200,
                    json=[{"id": "reply-1", "message": ["The order exceeds 1% of the daily volume."],
                           "isSuppressed": False}],
                )
            return self._accepted()
        if method == "POST" and path.startswith("/iserver/reply/"):
            return self._accepted()
        if method == "DELETE" and "/order/" in path:
            order_id = path.rsplit("/", 1)[1]
            self.cancelled.append(order_id)
            return httpx.Response(200, json={"msg": "Request was submitted", "order_id": int(order_id)})
        return httpx.Response(404, json={"error": "unknown path " + path})

    def _accepted(self):
        order_id = self.next_id
        self.next_id += 1
        return httpx.Response(200, json=[{"order_id": str(order_id), "order_status": "PreSubmitted"}])


CONTRACTS = {
    "XIU": [
        {"conid": 990001, "symbol": "XIU", "description": "PINK", "sections": [{"secType": "STK", "exchange": "PINK"}]},
        {"conid": 10001, "symbol": "XIU", "description": "TSE",
         "sections": [{"secType": "STK", "exchange": "TSE;CHIXCA;OMEGA"}]},
    ],
    "SPY": [
        {"conid": 5555, "symbol": "SPY", "description": "TSE"},
        {"conid": 756733, "symbol": "SPY", "description": "ARCA",
         "sections": [{"secType": "STK", "exchange": "ARCA;NYSE;SMART"}]},
    ],
    "RY": [
        {"conid": 1111, "symbol": "RY", "description": "NYSE"},
        {"conid": 2222, "symbol": "RY", "description": "TSE"},
    ],
    "ABC": [
        {"conid": 3333, "symbol": "ABC", "description": "TSE"},
        {"conid": 3334, "symbol": "ABC", "description": "VENTURE"},
    ],
}


def gateway_client(gateway, **kwargs):
    return IbkrClient(GATEWAY, transport=httpx.MockTransport(gateway.handler), **kwargs)


@pytest.fixture
def make_api(tmp_path):
    opened = []

    def build(*, live=False, gateway=None):
        settings = replace(
            Settings(),
            runtime=tmp_path,
            database_url="sqlite:///" + str(tmp_path / "broker.db"),
            ibkr_gateway_url=GATEWAY,
            ibkr_verify_ssl=False,
            ibkr_live_enabled=live,
        )
        gateway = gateway or FakeGateway()
        client = TestClient(create_app(settings))
        client.__enter__()
        opened.append(client)
        client.app.state.ibkr_transport = httpx.MockTransport(gateway.handler)
        client.post(
            "/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}
        ).raise_for_status()
        return client, gateway

    yield build
    for client in opened:
        client.__exit__(None, None, None)


def configure(client, **overrides):
    body = {"account_id": PAPER, "environment": "paper"} | overrides
    response = client.put("/api/v1/broker/config", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def propose(client, **overrides):
    body = {"symbol": "XIU.TO", "side": "BUY", "quantity": 10, "order_type": "LMT",
            "limit_price": 35.0, "currency": "CAD"} | overrides
    response = client.post("/api/v1/broker/orders/propose", json=body)
    assert response.status_code == 200, response.text
    return response.json()


# --- Loopback guard ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["https://127.0.0.1:5000/v1/api", "http://localhost:5000/v1/api", "https://[::1]:5000/v1/api"],
)
def test_loopback_gateway_urls_are_accepted(url):
    assert validate_gateway_url(url) == url
    assert IbkrClient(url).base_url == url


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com:5000/v1/api",
        "https://127.0.0.1.evil.example.com/v1/api",
        "https://127.0.0.1@evil.example.com/v1/api",
        "https://user:secret@127.0.0.1:5000/v1/api",
        "https://10.0.0.5:5000/v1/api",
        "https://192.168.1.20:5000/v1/api",
        "ftp://127.0.0.1/v1/api",
        "127.0.0.1:5000/v1/api",
    ],
)
def test_remote_or_malformed_gateway_urls_are_refused(url):
    with pytest.raises(ValueError):
        validate_gateway_url(url)
    with pytest.raises(ValueError):
        IbkrClient(url)


# --- Pure safety gate -------------------------------------------------------------------


def config(**overrides):
    return {**broker_ibkr.DEFAULT_CONFIG, "account_id": PAPER} | overrides


def order(**overrides):
    return {"symbol": "XIU.TO", "side": "BUY", "quantity": 10, "order_type": "LMT",
            "limit_price": 35.0} | overrides


def test_paper_environment_refuses_a_live_account():
    violations = check_order_safety(config(account_id=LIVE), order(), live_env_enabled=True)
    assert any("paper environment only accepts paper accounts" in v for v in violations)


def test_live_environment_needs_the_environment_switch():
    violations = check_order_safety(
        config(environment="live", account_id=LIVE), order(), live_env_enabled=False
    )
    assert any("IBKR_LIVE_ENABLED=true" in v for v in violations)


def test_live_environment_refuses_a_paper_account():
    violations = check_order_safety(
        config(environment="live", account_id=PAPER), order(), live_env_enabled=True
    )
    assert any("refuses paper account" in v for v in violations)


def test_live_environment_refuses_non_u_accounts():
    for bad in ("F1234567", "ABC123"):
        violations = check_order_safety(
            config(environment="live", account_id=bad), order(), live_env_enabled=True
        )
        assert any("only accepts live accounts (U...)" in v for v in violations), bad


def test_live_environment_with_switch_and_live_account_is_allowed():
    live = config(environment="live", account_id=LIVE, allowed_symbols=["SPY"])
    assert check_order_safety(live, order(symbol="SPY"), live_env_enabled=True) == []
    assert check_order_safety(config(), order(), live_env_enabled=False) == []


def test_live_mode_refuses_canadian_tickers_market_orders_and_an_empty_allowlist():
    live = config(environment="live", account_id=LIVE, allowed_symbols=["SPY", "XIU.TO", "ABC.V", "XYZ.NE"])
    for symbol in ("XIU.TO", "ABC.V", "XYZ.NE"):
        violations = check_order_safety(live, order(symbol=symbol), live_env_enabled=True)
        assert violations == [broker_ibkr.CANADIAN_LIVE_VIOLATION], symbol
    assert "CIRO DMR 3200" in broker_ibkr.CANADIAN_LIVE_VIOLATION
    market = order(symbol="SPY", order_type="MKT", limit_price=None, estimated_price=35.0)
    assert check_order_safety(live, market, live_env_enabled=True) == [broker_ibkr.LIVE_MARKET_VIOLATION]
    no_list = check_order_safety(config(environment="live", account_id=LIVE), order(symbol="SPY"),
                                 live_env_enabled=True)
    assert no_list == ["Live mode requires a non-empty allowed_symbols list."]
    # Paper accounts may still test Canadian listings, market orders and an empty allowlist.
    for symbol in ("XIU.TO", "ABC.V", "XYZ.NE"):
        assert check_order_safety(config(), order(symbol=symbol), live_env_enabled=False) == []
    paper_market = order(order_type="MKT", limit_price=None, estimated_price=35.0)
    assert check_order_safety(config(), paper_market, live_env_enabled=False) == []


def test_missing_account_is_blocked():
    violations = check_order_safety(config(account_id=None), order(), live_env_enabled=False)
    assert any("No IBKR account" in v for v in violations)


def test_per_order_notional_cap_and_reference_price():
    assert check_order_safety(config(max_order_notional=350.0), order(), live_env_enabled=False) == []
    blocked = check_order_safety(config(max_order_notional=349.99), order(), live_env_enabled=False)
    assert any("per-order cap" in v for v in blocked)
    market = order(order_type="MKT", limit_price=None, estimated_price=300.0)
    assert any("per-order cap" in v for v in check_order_safety(config(), market, live_env_enabled=False))
    no_price = order(order_type="MKT", limit_price=35.0, estimated_price=None)
    assert any("reference price" in v for v in check_order_safety(config(), no_price, live_env_enabled=False))


def test_daily_order_count_cap_blocks_buys_but_not_risk_reducing_sells():
    stats = {"orders_today": 3, "buy_notional_today": 0.0}
    buy = check_order_safety(config(max_daily_orders=3), order(), live_env_enabled=False, daily_stats=stats)
    assert any("daily cap of 3 broker orders" in v for v in buy)
    sell = check_order_safety(
        config(max_daily_orders=3), order(side="SELL", conid=10001), live_env_enabled=False,
        daily_stats=stats, broker_positions=[{"conid": 10001, "position": 50}],
    )
    assert sell == []
    # With shorting allowed, a sell beyond the holding could open a short, so the count applies.
    short = check_order_safety(
        config(max_daily_orders=3, allow_short=True), order(side="SELL", quantity=80, conid=10001),
        live_env_enabled=False, daily_stats=stats, broker_positions=[{"conid": 10001, "position": 50}],
    )
    assert any("daily cap" in v for v in short)


def test_daily_buy_notional_cap():
    stats = {"orders_today": 1, "buy_notional_today": 9800.0}
    blocked = check_order_safety(config(), order(), live_env_enabled=False, daily_stats=stats)
    assert any("daily cap of 10,000.00" in v for v in blocked)
    fits = check_order_safety(config(), order(quantity=5), live_env_enabled=False, daily_stats=stats)
    assert fits == []
    # Sells never consume the daily buy budget.
    sell = check_order_safety(config(), order(side="SELL"), live_env_enabled=False, daily_stats=stats)
    assert sell == []


def test_symbol_allowlist():
    allowed = config(allowed_symbols=["XEQT.TO", "SPY"])
    assert any("allowlist" in v for v in check_order_safety(allowed, order(), live_env_enabled=False))
    assert check_order_safety(allowed, order(symbol="XEQT.TO"), live_env_enabled=False) == []


def test_no_short_guard_uses_ibkr_positions():
    positions = [
        {"conid": 10001, "contractDesc": "XIU", "position": 6, "currency": "CAD"},
        {"conid": 990001, "contractDesc": "XIU", "position": 100, "currency": "USD"},
    ]
    blocked = check_order_safety(
        config(), order(side="SELL", conid=10001), live_env_enabled=False, broker_positions=positions
    )
    assert any("Short selling is disabled" in v for v in blocked)
    ok = check_order_safety(
        config(), order(side="SELL", quantity=6, conid=10001), live_env_enabled=False,
        broker_positions=positions,
    )
    assert ok == []
    # Without a contract id the ticker and listing currency decide: the USD line is not XIU.TO.
    by_ticker = check_order_safety(
        config(), order(side="SELL", quantity=7), live_env_enabled=False, broker_positions=positions
    )
    assert any("Short selling is disabled" in v for v in by_ticker)
    assert check_order_safety(
        config(allow_short=True), order(side="SELL", conid=10001), live_env_enabled=False,
        broker_positions=positions,
    ) == []


def test_kill_switch_blocks_buys_and_never_sells():
    switched = config(kill_switch=True)
    assert KILL_SWITCH_VIOLATION in check_order_safety(switched, order(), live_env_enabled=False)
    assert check_order_safety(switched, order(side="SELL"), live_env_enabled=False) == []


def test_open_sell_orders_reduce_the_quantity_available_to_sell():
    positions = [{"conid": 10001, "contractDesc": "XIU", "position": 10, "currency": "CAD"}]
    sell = order(side="SELL", quantity=10, conid=10001)
    assert check_order_safety(config(), sell, live_env_enabled=False, broker_positions=positions) == []
    blocked = check_order_safety(
        config(), sell, live_env_enabled=False, broker_positions=positions, open_sell_qty=10
    )
    assert any("Short selling is disabled" in v and "0 available" in v and "10 already in open sell" in v
               for v in blocked)
    assert check_order_safety(
        config(), order(side="SELL", quantity=4, conid=10001), live_env_enabled=False,
        broker_positions=positions, open_sell_qty=6,
    ) == []
    orders = [
        {"id": "a", "symbol": "XIU.TO", "side": "SELL", "quantity": 10, "status": "submitted"},
        {"id": "b", "symbol": "XIU.TO", "side": "SELL", "quantity": 10, "status": "partially_filled",
         "filled_qty": 4},  # IBKR's holding already reflects the 4 sold
        {"id": "c", "symbol": "XIU.TO", "side": "SELL", "quantity": 5, "status": "unknown"},
        {"id": "d", "symbol": "XIU.TO", "side": "SELL", "quantity": 5, "status": "filled", "filled_qty": 5},
        {"id": "e", "symbol": "XIU.TO", "side": "SELL", "quantity": 5, "status": "pending_approval"},
        {"id": "f", "symbol": "XIU.TO", "side": "BUY", "quantity": 5, "status": "submitted"},
        {"id": "g", "symbol": "RY.TO", "side": "SELL", "quantity": 5, "status": "submitted"},
        {"id": "h", "symbol": "XIU.TO", "side": "SELL", "quantity": 7, "status": "partially_filled",
         "filled_qty": 2, "broker_closed": True},  # IBKR cancelled the rest
    ]
    assert broker_ibkr.open_sell_quantity(orders, "xiu.to") == 10 + 6 + 5
    assert broker_ibkr.open_sell_quantity(orders, "XIU.TO", exclude="a") == 6 + 5


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "NaN", "-inf", "lots", True])
def test_non_finite_or_unreadable_positions_are_rejected(bad):
    positions = [{"conid": 10001, "contractDesc": "XIU", "position": bad, "currency": "CAD"}]
    with pytest.raises(ValueError):
        broker_ibkr.current_held_qty(positions, "XIU.TO", 10001)
    violations = check_order_safety(
        config(), order(side="SELL", quantity=1_000_000, conid=10001, limit_price=0.001),
        live_env_enabled=False, broker_positions=positions,
    )
    assert any("position quantity" in v and "refused" in v for v in violations)
    # A bad line for another contract does not matter; "1,234" text still parses.
    other = [{"conid": 1, "position": bad}, {"conid": 10001, "position": "1,234"}]
    assert broker_ibkr.current_held_qty(other, "XIU.TO", 10001) == 1234.0


# --- Client ----------------------------------------------------------------------------


def test_resolve_conid_prefers_the_listing_named_by_the_suffix():
    client = gateway_client(FakeGateway())
    assert client.resolve_conid("XIU.TO") == 10001
    assert client.resolve_conid("SPY", "USD") == 756733
    assert client.resolve_conid("RY.TO") == 2222
    assert client.resolve_conid("RY", "USD") == 1111
    assert client.resolve_conid("ABC.V") == 3334
    with pytest.raises(ValueError, match="No IBKR stock contract"):
        client.resolve_conid("ZZZZ.TO")
    with pytest.raises(ValueError, match="No IBKR stock contract"):
        client.resolve_conid("XIU")  # only a pink-sheet line and the TSX line exist


def test_resolve_conid_never_matches_a_result_without_a_symbol(monkeypatch):
    blank = [
        {"conid": 4444, "description": "TSE"},
        {"conid": 4445, "symbol": "", "description": "TSE"},
        {"conid": 4446, "symbol": None, "description": "NYSE"},
    ]
    monkeypatch.setitem(CONTRACTS, "ZED", blank)
    client = gateway_client(FakeGateway())
    with pytest.raises(ValueError, match="No IBKR stock contract"):
        client.resolve_conid("ZED.TO")
    with pytest.raises(ValueError, match="No IBKR stock contract"):
        client.resolve_conid("ZED", "USD")
    monkeypatch.setitem(CONTRACTS, "ZED", blank + [{"conid": 4447, "symbol": "ZED", "description": "TSE"}])
    assert client.resolve_conid("ZED.TO") == 4447


def test_positions_read_every_page_until_an_empty_one():
    gateway = FakeGateway()
    first = [{"conid": 100 + i, "contractDesc": f"S{i}", "position": 1} for i in range(100)]
    second = [{"conid": 900, "contractDesc": "XIU", "position": 7, "currency": "CAD"}]
    gateway.position_pages = [first, second]
    rows = gateway_client(gateway).positions(PAPER)
    assert len(rows) == 101 and rows[-1]["conid"] == 900
    assert [p for p in gateway.paths("GET") if "/positions/" in p] == [
        f"/portfolio/{PAPER}/positions/0", f"/portfolio/{PAPER}/positions/1", f"/portfolio/{PAPER}/positions/2",
    ]
    # A holding on page 1 is seen by the no-short guard.
    assert broker_ibkr.current_held_qty(rows, "XIU.TO", 900) == 7
    # A gateway that ignores the page number (repeats page 0) stops instead of looping.
    looping = FakeGateway()
    looping.position_pages = [first] * 50
    assert len(gateway_client(looping).positions(PAPER)) == 100
    assert len([p for p in looping.paths("GET") if "/positions/" in p]) == 2
    # Pages are capped.
    endless = FakeGateway()
    endless.position_pages = [[{"conid": page, "position": 1}] for page in range(50)]
    assert len(gateway_client(endless).positions(PAPER)) == broker_ibkr.MAX_POSITION_PAGES


def test_trades_ask_for_seven_days_of_executions():
    gateway = FakeGateway()
    gateway_client(gateway).trades()
    request = gateway.requests[-1]
    assert request.url.path.endswith("/iserver/account/trades") and request.url.params["days"] == "7"
    gateway_client(gateway).trades(days=3)
    assert gateway.requests[-1].url.params["days"] == "3"


def test_offline_gateway_reports_unreachable():
    status = gateway_client(FakeGateway(online=False)).auth_status()
    assert status["reachable"] is False and status["authenticated"] is False
    assert status["connected"] is False and status["error"]


def test_place_order_bounds_confirmation_replies():
    class Nagging(FakeGateway):
        def handler(self, request):
            path = request.url.path.removeprefix("/v1/api")
            if path.startswith("/iserver/reply/"):
                self.calls.append((request.method, path, None))
                return httpx.Response(200, json=[{"id": "reply-again", "message": ["Are you sure?"]}])
            return super().handler(request)

    gateway = Nagging()
    with pytest.raises(GatewayError, match="more than 3 confirmations"):
        gateway_client(gateway).place_order(
            PAPER, conid=10001, side="BUY", quantity=1, order_type="LMT", tif="DAY",
            c_oid="quantara-x", limit_price=35.0, auto_confirm_warnings=True,
        )
    assert len([p for p in gateway.paths("POST") if p.startswith("/iserver/reply/")]) == 3


def test_place_order_never_confirms_warnings_by_default():
    gateway = FakeGateway()
    client = gateway_client(gateway)
    result = client.place_order(
        PAPER, conid=10001, side="BUY", quantity=1, order_type="LMT", tif="DAY",
        c_oid="quantara-x", limit_price=35.0,
    )
    assert result["needs_confirmation"] is True and result["reply_id"] == "reply-1"
    assert result["broker_order_id"] is None
    assert result["warnings"] == ["The order exceeds 1% of the daily volume."]
    assert not [p for p in gateway.paths() if p.startswith("/iserver/reply/")]
    # The owner's explicit confirmation is one reply call.
    confirmed = client.confirm_reply("reply-1", c_oid="quantara-x")
    assert confirmed["needs_confirmation"] is False and confirmed["broker_order_id"] == "7001"
    assert gateway.calls[-1] == ("POST", "/iserver/reply/reply-1", {"confirmed": True})
    with pytest.raises(GatewayError):
        client.confirm_reply("../evil")


# --- Human-in-the-loop lifecycle over HTTP ----------------------------------------------


def test_proposal_never_contacts_ibkr(make_api):
    client, gateway = make_api()
    configure(client)
    proposal = propose(client)
    assert gateway.calls == []
    assert proposal["status"] == "pending_approval"
    assert proposal["c_oid"] == "quantara-" + proposal["id"].replace("-", "")[:20]
    assert proposal["estimated_notional"] == pytest.approx(350.0)
    assert proposal["preflight_warnings"] == []
    # A proposal the caps would refuse is still recorded, with its warnings, for the owner to see.
    big = propose(client, quantity=1000)
    assert any("per-order cap" in w for w in big["preflight_warnings"])
    assert gateway.calls == []
    bad = client.post(
        "/api/v1/broker/orders/propose",
        json={"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT"},
    )
    assert bad.status_code == 422 and gateway.calls == []


def test_approval_resolves_tsx_contract_waits_for_warning_confirmation_and_refuses_a_third_approval(make_api):
    telemetry.reset_metrics()
    client, gateway = make_api()
    configure(client, allowed_symbols=["XIU.TO"])
    proposal = propose(client)
    assert proposal["account_id"] == PAPER and proposal["environment"] == "paper"
    assert proposal["expires_at"] > proposal["created_at"]

    # First approval: IBKR answers with a precautionary warning, which is never auto-confirmed.
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting["status"] == "awaiting_confirmation"
    assert waiting["pending_reply_id"] == "reply-1" and waiting["broker_order_id"] is None
    assert waiting["warnings"] == ["The order exceeds 1% of the daily volume."]
    assert waiting["conid"] == 10001
    assert not [p for p in gateway.paths() if p.startswith("/iserver/reply/")]
    # Approving again without confirming the warnings is a conflict and sends nothing.
    unconfirmed = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve", json={})
    assert unconfirmed.status_code == 409 and "confirm_warnings" in unconfirmed.json()["detail"]
    assert not [p for p in gateway.paths() if p.startswith("/iserver/reply/")]

    response = client.post(
        f"/api/v1/broker/orders/{proposal['id']}/approve", json={"confirm_warnings": True}
    )
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["status"] == "submitted"
    assert approved["broker_order_id"] == "7001"
    assert approved["conid"] == 10001 and approved["pending_reply_id"] is None
    assert approved["warnings"] == ["The order exceeds 1% of the daily volume."]
    assert approved["submitted_at"]

    ticket = gateway.placed[0]
    assert ticket == {
        "acctId": PAPER, "conid": 10001, "cOID": proposal["c_oid"], "orderType": "LMT",
        "side": "BUY", "quantity": 10, "tif": "DAY", "price": 35.0,
    }
    assert ("POST", "/iserver/secdef/search", {"symbol": "XIU", "secType": "STK"}) in gateway.calls
    assert [c for c in gateway.calls if c[1].startswith("/iserver/reply/")] == [
        ("POST", "/iserver/reply/reply-1", {"confirmed": True})
    ]

    again = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve", json={"confirm_warnings": True})
    assert again.status_code == 409
    assert len(gateway.placed) == 1

    entries = timeline.page(client.app.state.store, "demo")["entries"]
    action = [e for e in entries if e["meta"].get("operation") == "broker_order_submitted"]
    assert len(action) == 1 and action[0]["role"] == "action"
    assert action[0]["meta"]["broker_order_id"] == "7001"
    assert action[0]["meta"]["account_id"] == "DU****56"
    assert PAPER not in action[0]["content"]
    asked = [e for e in entries if e["meta"].get("operation") == "broker_order_awaiting_confirmation"]
    assert len(asked) == 1 and "daily volume" in asked[0]["content"]
    spans = telemetry.snapshot_metrics()["spans"]
    assert spans["broker:ibkr_place_order"]["count"] == 1
    assert spans["broker:ibkr_confirm_reply"]["count"] == 1


def test_awaiting_confirmation_can_be_dismissed_and_reconfirmation_rechecks_the_kill_switch(make_api):
    client, gateway = make_api()
    configure(client)
    dismissed, blocked = propose(client), propose(client, quantity=2)
    for proposal in (dismissed, blocked):
        assert client.post(f"/api/v1/broker/orders/{proposal['id']}/approve").json()["status"] == (
            "awaiting_confirmation"
        )
    gone = client.post(f"/api/v1/broker/orders/{dismissed['id']}/dismiss")
    assert gone.status_code == 200 and gone.json()["status"] == "dismissed"
    assert gone.json()["pending_reply_id"] is None
    client.post("/api/v1/broker/kill-switch", json={"active": True}).raise_for_status()
    refused = client.post(f"/api/v1/broker/orders/{blocked['id']}/approve", json={"confirm_warnings": True})
    assert refused.status_code == 400 and KILL_SWITCH_VIOLATION in refused.json()["detail"]
    saved = {o["id"]: o for o in client.get("/api/v1/broker/orders").json()}[blocked["id"]]
    assert saved["status"] == "pending_approval" and saved["pending_reply_id"] is None
    assert not [p for p in gateway.paths() if p.startswith("/iserver/reply/")]


def test_refused_approval_stays_pending_and_never_transmits(make_api):
    client, gateway = make_api()
    configure(client)
    proposal = propose(client, symbol="SPY", currency="USD", limit_price=600.0, quantity=5)
    configure(client, allowed_symbols=["XIU.TO"])  # tightened after the proposal

    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400
    assert "allowlist" in response.json()["detail"]
    saved = [o for o in client.get("/api/v1/broker/orders").json() if o["id"] == proposal["id"]][0]
    assert saved["status"] == "pending_approval"
    assert "allowlist" in saved["last_error"]
    assert gateway.placed == [] and gateway.calls == []


def test_approval_refuses_selling_more_than_ibkr_holds(make_api):
    client, gateway = make_api()
    gateway.positions = [{"conid": 10001, "contractDesc": "XIU", "position": 4, "currency": "CAD"}]
    configure(client)
    proposal = propose(client, side="SELL", quantity=5)
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400
    assert "Short selling is disabled" in response.json()["detail"]
    assert gateway.placed == []


def test_daily_order_cap_counts_submitted_orders(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client, max_daily_orders=1)
    first, second = propose(client), propose(client, quantity=2)
    assert client.post(f"/api/v1/broker/orders/{first['id']}/approve").status_code == 200
    refused = client.post(f"/api/v1/broker/orders/{second['id']}/approve")
    assert refused.status_code == 400 and "daily cap of 1" in refused.json()["detail"]
    assert len(gateway.placed) == 1


def test_live_environment_is_locked_until_enabled(make_api):
    client, gateway = make_api(live=False, gateway=FakeGateway(accounts=(LIVE,)))
    configure(client, environment="live", account_id=LIVE, allowed_symbols=["SPY"])
    proposal = propose(client, symbol="SPY", currency="USD", limit_price=500.0, quantity=1)
    assert any("IBKR_LIVE_ENABLED" in w for w in proposal["preflight_warnings"])
    response = client.post(
        f"/api/v1/broker/orders/{proposal['id']}/approve", json={"password": os.environ["TEAM_PASSWORD"]}
    )
    assert response.status_code == 400 and "IBKR_LIVE_ENABLED" in response.json()["detail"]
    assert gateway.placed == []


def test_live_environment_transmits_when_enabled_to_a_live_account(make_api):
    client, gateway = make_api(live=True, gateway=FakeGateway(accounts=(LIVE,), prompts=0))
    configure(client, environment="live", account_id=LIVE, allowed_symbols=["SPY"])
    proposal = propose(client, symbol="SPY", currency="USD", limit_price=500.0, quantity=1)
    assert proposal["preflight_warnings"] == []
    path = f"/api/v1/broker/orders/{proposal['id']}/approve"
    # A live approval needs the owner's own password, every time.
    for body in (None, {}, {"password": ""}, {"password": "wrong-" + os.environ["TEAM_PASSWORD"]}):
        refused = client.post(path, json=body)
        assert refused.status_code == 403, body
        assert "password" in refused.json()["detail"]
    assert gateway.calls == []
    approved = client.post(
        path,
        json={"password": os.environ["TEAM_PASSWORD"], "expected_account_id": LIVE,
              "expected_environment": "live"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "submitted"
    assert gateway.placed[0]["acctId"] == LIVE and gateway.placed[0]["orderType"] == "LMT"


def test_live_mode_refuses_market_canadian_and_unlisted_orders_at_approval(make_api):
    client, gateway = make_api(live=True, gateway=FakeGateway(accounts=(LIVE,), prompts=0))
    configure(client, environment="live", account_id=LIVE, allowed_symbols=["SPY", "XIU.TO"])
    password = {"password": os.environ["TEAM_PASSWORD"]}
    market = propose(client, symbol="SPY", currency="USD", order_type="MKT", limit_price=None,
                     estimated_price=500.0, quantity=1)
    canadian = propose(client, symbol="XIU.TO", quantity=1)
    for proposal, words in ((market, "Market orders are disabled"), (canadian, "CIRO DMR 3200")):
        assert any(words in w for w in proposal["preflight_warnings"])
        refused = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve", json=password)
        assert refused.status_code == 400 and words in refused.json()["detail"]
    configure(client, environment="live", account_id=LIVE, allowed_symbols=[])
    unlisted = propose(client, symbol="SPY", currency="USD", limit_price=500.0, quantity=1)
    refused = client.post(f"/api/v1/broker/orders/{unlisted['id']}/approve", json=password)
    assert refused.status_code == 400 and "non-empty allowed_symbols" in refused.json()["detail"]
    assert gateway.placed == []


def test_account_missing_from_gateway_session_is_refused(make_api):
    client, gateway = make_api(gateway=FakeGateway(accounts=("DU999999",)))
    configure(client)
    proposal = propose(client)
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400 and "not available" in response.json()["detail"]
    assert gateway.placed == []


def test_dismiss_and_cancel(make_api):
    client, gateway = make_api()
    configure(client)
    dismissed = propose(client)
    response = client.post(f"/api/v1/broker/orders/{dismissed['id']}/dismiss")
    assert response.status_code == 200 and response.json()["status"] == "dismissed"
    assert client.post(f"/api/v1/broker/orders/{dismissed['id']}/approve").status_code == 409
    assert client.post(f"/api/v1/broker/orders/{dismissed['id']}/dismiss").status_code == 409
    assert gateway.calls == []

    live = propose(client)
    assert client.post(f"/api/v1/broker/orders/{live['id']}/cancel").status_code == 409
    client.post(f"/api/v1/broker/orders/{live['id']}/approve").raise_for_status()
    client.post(f"/api/v1/broker/orders/{live['id']}/approve", json={"confirm_warnings": True}).raise_for_status()
    cancelled = client.post(f"/api/v1/broker/orders/{live['id']}/cancel")
    # Only IBKR can say the cancel happened; until a sync sees it, the order is `cancelling`.
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelling"
    assert cancelled.json()["cancel_requested_at"]
    assert ("DELETE", f"/iserver/account/{PAPER}/order/7001", None) in gateway.calls
    assert client.post(f"/api/v1/broker/orders/{live['id']}/cancel").status_code == 409


def test_kill_switch_cancels_open_buys_only_and_blocks_new_buys(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    gateway.positions = [{"conid": 10001, "contractDesc": "XIU", "position": 50, "currency": "CAD"}]
    submitted = propose(client)
    client.post(f"/api/v1/broker/orders/{submitted['id']}/approve").raise_for_status()
    gateway.open_orders = [
        {"orderId": 7001, "acct": PAPER, "ticker": "XIU", "side": "BUY", "status": "PreSubmitted"},
        {"orderId": 8001, "acct": PAPER, "ticker": "XIU", "side": "SELL", "status": "Submitted"},
        {"orderId": 8002, "acct": PAPER, "ticker": "RY", "side": "BUY", "status": "Submitted"},
        {"orderId": 8003, "acct": PAPER, "ticker": "RY", "side": "BUY", "status": "Filled"},
        {"orderId": 8004, "acct": "DU999999", "ticker": "RY", "side": "BUY", "status": "Submitted"},
    ]
    pending_buy, pending_sell = propose(client), propose(client, side="SELL", quantity=5)
    gateway.calls.clear()

    response = client.post("/api/v1/broker/kill-switch", json={"active": True, "reason": "Drill"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kill_switch"] is True
    assert sorted(c["broker_order_id"] for c in result["cancelled_broker_orders"]) == ["7001", "8002"]
    assert result["cancel_errors"] == [] and result["sweep_verified"] is True
    # The SELL, the filled BUY and another account's BUY are untouched.
    assert sorted(gateway.cancelled) == ["7001", "8002"]
    # IBKR's open-order list is read twice: the first call primes the gateway's cache.
    assert gateway.paths("GET").count("/iserver/account/orders") == 2
    statuses = {o["id"]: o for o in client.get("/api/v1/broker/orders").json()}
    assert statuses[submitted["id"]]["status"] == "cancelling"
    assert statuses[submitted["id"]]["cancel_reason"] == "Kill switch: Drill"

    blocked = client.post(f"/api/v1/broker/orders/{pending_buy['id']}/approve")
    assert blocked.status_code == 400 and KILL_SWITCH_VIOLATION in blocked.json()["detail"]
    sold = client.post(f"/api/v1/broker/orders/{pending_sell['id']}/approve")
    assert sold.status_code == 200, sold.text
    assert gateway.placed[-1]["side"] == "SELL"

    # Saving the caps never releases the switch; only the kill-switch route does.
    assert configure(client, max_order_notional=500.0)["kill_switch"] is True
    released = client.post("/api/v1/broker/kill-switch", json={"active": False}).json()
    assert released["kill_switch"] is False and released["cancelled_broker_orders"] == []
    assert client.post(f"/api/v1/broker/orders/{pending_buy['id']}/approve").status_code == 200

    entries = timeline.page(client.app.state.store, "demo")["entries"]
    watches = [e for e in entries if e["meta"].get("operation") == "broker_kill_switch"]
    assert [e["role"] for e in watches] == ["watch", "watch"]
    assert watches[0]["meta"]["buys_cancelled"] == 2


def test_kill_switch_with_offline_gateway_still_engages(make_api):
    client, gateway = make_api(gateway=FakeGateway(online=False))
    configure(client)
    result = client.post("/api/v1/broker/kill-switch", json={"active": True}).json()
    assert result["kill_switch"] is True and result["cancelled_broker_orders"] == []
    assert result["cancel_errors"] and "not reachable" in result["cancel_errors"][0]
    assert result["sweep_verified"] is False
    assert result["config"]["kill_switch_reason"] == "Operator broker kill switch"
    # The switch was saved before the sweep was even attempted.
    assert client.get("/api/v1/broker/status").json()["config"]["kill_switch"] is True


def test_snapshot_degrades_when_gateway_is_offline(make_api):
    client, _gateway = make_api(gateway=FakeGateway(online=False))
    configure(client)
    propose(client)
    response = client.get("/api/v1/broker/snapshot")
    assert response.status_code == 200
    body = response.json()
    assert body["gateway"]["reachable"] is False
    assert body["positions"] == [] and body["open_orders"] == [] and len(body["orders"]) == 1
    status = client.get("/api/v1/broker/status").json()
    assert status["gateway"]["reachable"] is False and status["live_env_enabled"] is False


def test_snapshot_with_gateway_online(make_api):
    client, gateway = make_api()
    gateway.positions = [{"conid": 10001, "contractDesc": "XIU", "position": 12, "mktPrice": 35.2,
                          "currency": "CAD"}]
    gateway.open_orders = [{"orderId": 9, "acct": PAPER, "ticker": "XIU", "side": "BUY", "status": "Submitted"}]
    configure(client)
    body = client.get("/api/v1/broker/snapshot").json()
    assert body["gateway"] == {"reachable": True, "authenticated": True, "connected": True,
                               "competing": False, "message": None, "error": None}
    assert body["accounts"][0]["id"] == PAPER
    assert body["balances"]["CAD"]["cashbalance"] == 25000.0
    assert body["positions"][0]["symbol"] == "XIU" and body["positions"][0]["position"] == 12
    assert body["open_orders"][0]["broker_order_id"] == "9" and body["open_orders"][0]["open"]
    assert body["errors"] == []


def test_config_defaults_and_validation(make_api):
    client, _gateway = make_api()
    defaults = client.get("/api/v1/broker/status").json()["config"]
    assert defaults["environment"] == "paper" and defaults["max_order_notional"] == 2500.0
    assert defaults["max_daily_orders"] == 10 and defaults["max_daily_notional"] == 10000.0
    assert defaults["allowed_symbols"] == [] and defaults["allow_short"] is False
    assert defaults["kill_switch"] is False and defaults["account_id"] is None
    saved = configure(client, account_id=" du123456 ", allowed_symbols=["XEQT.TO", "XIU.TO", "SPY"])
    assert saved["account_id"] == PAPER and saved["allowed_symbols"] == ["SPY", "XEQT.TO", "XIU.TO"]
    bad = client.put("/api/v1/broker/config", json={"account_id": "DU1/../x"})
    assert bad.status_code == 400
    assert client.put("/api/v1/broker/config", json={"max_daily_orders": 0}).status_code == 422
    for symbol in ("XIU.TO", "XEQT.TO", "RY.TO", "ABC.V", "XYZ.NE", "SPY", "AAPL"):
        propose(client, symbol=symbol)


def test_owner_isolation_and_anonymous_access(make_api):
    client, gateway = make_api()
    configure(client)
    proposal = propose(client)
    store = client.app.state.store
    password = "other-" + os.environ["TEAM_PASSWORD"]
    store.team_user("other", password)
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": password}).raise_for_status()
    for action in ("approve", "dismiss", "cancel"):
        assert other.post(f"/api/v1/broker/orders/{proposal['id']}/{action}").status_code == 404
    assert other.get("/api/v1/broker/orders").json() == []
    assert other.get("/api/v1/broker/status").json()["config"]["account_id"] is None
    assert gateway.placed == []

    anonymous = TestClient(client.app)
    for method, path in [
        ("get", "/api/v1/broker/status"),
        ("get", "/api/v1/broker/snapshot"),
        ("get", "/api/v1/broker/orders"),
        ("post", f"/api/v1/broker/orders/{proposal['id']}/approve"),
        ("post", "/api/v1/broker/kill-switch"),
    ]:
        assert getattr(anonymous, method)(path).status_code == 401
    assert anonymous.put("/api/v1/broker/config", json={}).status_code == 401
    assert client.get("/api/v1/broker/orders").json()[0]["status"] == "pending_approval"


def test_daily_stats_counts_utc_day_of_transmission():
    day = datetime(2026, 12, 7, tzinfo=timezone.utc).date()
    orders = [
        {"id": "a", "side": "BUY", "estimated_notional": 300.0, "submitted_at": "2026-12-07T15:00:00+00:00"},
        {"id": "b", "side": "SELL", "estimated_notional": 200.0, "submitted_at": "2026-12-07T16:00:00+00:00"},
        {"id": "c", "side": "BUY", "estimated_notional": 900.0, "submitted_at": "2026-12-06T23:59:00+00:00"},
        {"id": "d", "side": "BUY", "estimated_notional": 50.0, "status": "submitting",
         "claimed_at": "2026-12-07T17:00:00+00:00", "submitted_at": None},
        {"id": "e", "side": "BUY", "estimated_notional": 75.0, "status": "pending_approval", "submitted_at": None},
    ]
    assert broker_ibkr.daily_stats(orders, day) == {"orders_today": 3, "buy_notional_today": 350.0}
    assert broker_ibkr.daily_stats(orders, day, exclude="d") == {"orders_today": 2, "buy_notional_today": 300.0}


def test_daily_stats_count_the_toronto_trading_day_and_in_flight_orders():
    day = date(2026, 12, 7)
    orders = [
        # 22:30 in Toronto on Dec 7, although it is already Dec 8 in UTC.
        {"id": "late", "side": "BUY", "estimated_notional": 100.0, "submitted_at": "2026-12-08T03:30:00+00:00"},
        # 00:30 in Toronto on Dec 8: tomorrow's count.
        {"id": "next", "side": "BUY", "estimated_notional": 50.0, "submitted_at": "2026-12-08T05:30:00+00:00"},
        {"id": "unk", "side": "BUY", "estimated_notional": 25.0, "status": "unknown",
         "claimed_at": "2026-12-07T15:00:00+00:00"},
        {"id": "wait", "side": "SELL", "estimated_notional": 10.0, "status": "awaiting_confirmation",
         "claimed_at": "2026-12-07T15:00:00Z"},
        {"id": "rej", "side": "BUY", "estimated_notional": 999.0, "status": "rejected",
         "claimed_at": "2026-12-07T15:00:00+00:00"},
    ]
    assert broker_ibkr.daily_stats(orders, day) == {"orders_today": 3, "buy_notional_today": 125.0}
    assert broker_ibkr.trading_day(datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc)) == day
    assert broker_ibkr.trading_day(datetime(2026, 7, 8, 3, 30, tzinfo=timezone.utc)) == date(2026, 7, 7)  # EDT
    assert broker_ibkr.TRADING_TZ.key == "America/Toronto"


def order_by_id(client, identifier):
    return {o["id"]: o for o in client.get("/api/v1/broker/orders").json()}[identifier]


def test_timeout_after_the_order_post_leaves_it_unknown_counted_locked_and_reconciled_by_coid(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client, max_daily_orders=1)
    proposal, later = propose(client), propose(client, quantity=2)
    gateway.place_failure = lambda request: httpx.ReadTimeout("timed out", request=request)

    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 502 and "marked unknown" in response.json()["detail"]
    saved = order_by_id(client, proposal["id"])
    assert saved["status"] == "unknown" and "ReadTimeout" in saved["last_error"]
    assert saved["claimed_at"] and saved["submitted_at"] is None and len(gateway.placed) == 1
    entries = timeline.page(client.app.state.store, "demo")["entries"]
    assert [e["role"] for e in entries if e["meta"].get("operation") == "broker_order_unknown"] == ["watch"]

    # It still counts against today's caps...
    facts = broker_ibkr.readiness(client.app.state.store, "demo", live_env_enabled=False)
    assert facts["orders_today"] == 1 and facts["buy_notional_today"] == 350.0
    assert facts["unknown_orders_count"] == 1
    gateway.place_failure = None
    capped = client.post(f"/api/v1/broker/orders/{later['id']}/approve")
    assert capped.status_code == 400 and "daily cap of 1" in capped.json()["detail"]
    # ...and can be neither approved again nor dismissed.
    for action in ("approve", "dismiss"):
        refused = client.post(f"/api/v1/broker/orders/{proposal['id']}/{action}")
        assert refused.status_code == 409 and "sync" in refused.json()["detail"]
    assert len(gateway.placed) == 1

    # IBKR did receive it: the sync matches it by cOID (order_ref) and records the broker id.
    gateway.open_orders = [{"orderId": 9001, "order_ref": proposal["c_oid"], "acct": PAPER, "side": "BUY",
                            "status": "Submitted", "filledQuantity": 0}]
    synced = client.post("/api/v1/broker/sync")
    assert synced.status_code == 200, synced.text
    assert synced.json()["updated_count"] == 1
    reconciled = order_by_id(client, proposal["id"])
    assert reconciled["status"] == "submitted" and reconciled["broker_order_id"] == "9001"
    assert reconciled["submitted_at"] == saved["claimed_at"]
    # Executions reported only by cOID fill it.
    gateway.open_orders = []
    gateway.trades = [{"execution_id": "x1", "order_ref": proposal["c_oid"], "side": "B", "size": 10,
                       "price": 35.0, "commission": 1.0}]
    client.post("/api/v1/broker/sync").raise_for_status()
    assert order_by_id(client, proposal["id"])["status"] == "filled"


def test_an_unknown_order_filled_at_ibkr_is_reconciled_from_executions_by_coid(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    proposal = propose(client)
    gateway.place_failure = lambda request: httpx.Response(503, text="gateway busy")
    assert client.post(f"/api/v1/broker/orders/{proposal['id']}/approve").status_code == 502
    assert order_by_id(client, proposal["id"])["status"] == "unknown"
    gateway.trades = [
        {"execution_id": "x1", "order_id": 9100, "order_ref": proposal["c_oid"], "side": "B", "size": 4,
         "price": 35.0},
        {"execution_id": "x2", "order_id": 9100, "order_ref": proposal["c_oid"], "side": "B", "size": 6,
         "price": 35.1},
    ]
    client.post("/api/v1/broker/sync").raise_for_status()
    done = order_by_id(client, proposal["id"])
    assert (done["status"], done["filled_qty"], done["broker_order_id"]) == ("filled", 10, "9100")


@pytest.mark.parametrize(
    "failure, status",
    [
        (lambda request: httpx.ReadTimeout("timed out", request=request), "unknown"),
        (lambda request: httpx.RemoteProtocolError("dropped", request=request), "unknown"),
        (lambda request: httpx.Response(500, text="internal"), "unknown"),
        # IBKR answered and explicitly refused: nothing is working there.
        (lambda request: httpx.Response(200, json=[{"error": "Insufficient buying power"}]), "rejected"),
        (lambda request: httpx.Response(400, json={"error": "Bad order"}), "rejected"),
    ],
)
def test_failures_after_sending_never_return_the_order_to_pending(make_api, failure, status):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    proposal = propose(client)
    gateway.place_failure = failure
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 502
    saved = order_by_id(client, proposal["id"])
    assert saved["status"] == status and saved["last_error"]
    assert client.post(f"/api/v1/broker/orders/{proposal['id']}/approve").status_code == 409
    assert len(gateway.placed) == 1


def test_a_failed_local_write_after_sending_leaves_the_order_unknown(make_api, monkeypatch):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    proposal = propose(client)

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(broker_ibkr, "_record_transmission", broken)
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 502 and "unknown" in response.json()["detail"]
    saved = order_by_id(client, proposal["id"])
    assert saved["status"] == "unknown" and "disk full" in saved["last_error"]
    assert len(gateway.placed) == 1


def test_a_failure_before_anything_is_sent_returns_the_order_to_pending(make_api, monkeypatch):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    proposal = propose(client, symbol="ZZZZ.TO")  # IBKR has no such contract
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400 and "No IBKR stock contract" in response.json()["detail"]
    saved = order_by_id(client, proposal["id"])
    assert saved["status"] == "pending_approval" and saved["claimed_at"] is None
    assert "No IBKR stock contract" in saved["last_error"] and gateway.placed == []


def test_approval_is_pinned_to_the_account_environment_and_expiry(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0, accounts=(PAPER, "DU654321")))
    configure(client)
    first = propose(client)
    path = f"/api/v1/broker/orders/{first['id']}/approve"
    configure(client, account_id="DU654321")  # settings changed after the proposal
    changed = client.post(path)
    assert changed.status_code == 409 and "propose it again" in changed.json()["detail"]
    configure(client)
    for pins in ({"expected_account_id": "DU654321"}, {"expected_environment": "live"}):
        assert client.post(path, json=pins).status_code == 409, pins
    assert gateway.calls == [] and order_by_id(client, first["id"])["status"] == "pending_approval"

    store = client.app.state.store
    with pytest.raises(broker_ibkr.ConflictError, match="expired"):
        broker_ibkr.approve_order(
            store, "demo", first["id"], gateway_client(gateway), live_env_enabled=False,
            at=datetime.now(timezone.utc) + timedelta(hours=25),
        )
    with store.edit("broker_order", first["id"], "demo") as saved:
        saved["expires_at"] = "2020-01-01T00:00:00+00:00"
    expired = client.post(path)
    assert expired.status_code == 409 and "expired" in expired.json()["detail"]
    assert gateway.placed == []

    fresh = propose(client)
    ok = client.post(f"/api/v1/broker/orders/{fresh['id']}/approve",
                     json={"expected_account_id": PAPER.lower(), "expected_environment": "paper"})
    assert ok.status_code == 200 and ok.json()["status"] == "submitted"
    # An environment change between proposal and approval is refused the same way.
    other = propose(client)
    with broker_ibkr._edit_config(store, "demo") as saved:
        saved["environment"] = "live"
    switched = client.post(f"/api/v1/broker/orders/{other['id']}/approve",
                           json={"password": os.environ["TEAM_PASSWORD"]})
    assert switched.status_code == 409 and "propose it again" in switched.json()["detail"]
    assert len(gateway.placed) == 1


def test_auto_login_sessions_cannot_write_to_the_broker(make_api):
    client, gateway = make_api()
    configure(client)
    proposal = propose(client)
    token = client.app.state.store.start_session("demo", auto=True)
    auto = TestClient(client.app, headers={"Authorization": "Bearer " + token})
    leg = {"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT", "limit_price": 35.0}
    writes = [
        ("put", "/api/v1/broker/config", {"account_id": PAPER}),
        ("post", "/api/v1/broker/orders/propose", leg),
        ("post", f"/api/v1/broker/orders/{proposal['id']}/approve", {}),
        ("post", f"/api/v1/broker/orders/{proposal['id']}/dismiss", None),
        ("post", f"/api/v1/broker/orders/{proposal['id']}/cancel", None),
        ("post", "/api/v1/broker/kill-switch", {"active": True}),
        ("post", "/api/v1/broker/rebalance-plan/stage", {"legs": [leg]}),
    ]
    for method, path, body in writes:
        response = getattr(auto, method)(path, json=body)
        assert response.status_code == 403, path
        assert response.json()["detail"] == "Broker writes require an interactive sign-in, not AUTO_LOGIN."
    # Reads, read-only planning and the sync stay available to the signed-in owner.
    for path in ("/api/v1/broker/status", "/api/v1/broker/snapshot", "/api/v1/broker/orders"):
        assert auto.get(path).status_code == 200, path
    plan = auto.post("/api/v1/broker/rebalance-plan",
                     json={"target_weights": {"XIU.TO": 0.1}, "prices": {"XIU.TO": 35.0}})
    assert plan.status_code == 200, plan.text
    assert auto.post("/api/v1/broker/sync").status_code == 200
    assert gateway.placed == [] and gateway.cancelled == []
    assert order_by_id(client, proposal["id"])["status"] == "pending_approval"
    assert client.get("/api/v1/broker/status").json()["config"]["kill_switch"] is False
    assert len(client.get("/api/v1/broker/orders").json()) == 1


def test_a_second_full_sell_is_blocked_by_the_first_open_sell(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    gateway.positions = [{"conid": 10001, "contractDesc": "XIU", "position": 10, "currency": "CAD"}]
    configure(client)
    first, second = propose(client, side="SELL", quantity=10), propose(client, side="SELL", quantity=10)
    assert client.post(f"/api/v1/broker/orders/{first['id']}/approve").status_code == 200
    refused = client.post(f"/api/v1/broker/orders/{second['id']}/approve")
    assert refused.status_code == 400
    assert "Short selling is disabled" in refused.json()["detail"]
    assert "10 already in open sell orders" in refused.json()["detail"]
    assert len(gateway.placed) == 1


def test_a_holding_on_a_later_positions_page_allows_the_sell_and_nan_blocks_it(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    filler = [{"conid": 500 + i, "contractDesc": f"F{i}", "position": 1, "currency": "CAD"} for i in range(100)]
    gateway.position_pages = [filler, [{"conid": 10001, "contractDesc": "XIU", "position": 10, "currency": "CAD"}]]
    configure(client)
    sell = propose(client, side="SELL", quantity=10)
    assert client.post(f"/api/v1/broker/orders/{sell['id']}/approve").status_code == 200
    gateway.position_pages = [[{"conid": 10001, "contractDesc": "XIU", "position": "NaN", "currency": "CAD"}]]
    poisoned = propose(client, side="SELL", quantity=1)
    refused = client.post(f"/api/v1/broker/orders/{poisoned['id']}/approve")
    assert refused.status_code == 400 and "non-finite position quantity" in refused.json()["detail"]
    assert len(gateway.placed) == 1


def test_a_kill_switch_engaged_during_approval_stops_the_buy_before_it_is_sent(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    proposal = propose(client)
    store = client.app.state.store

    def engage():
        with broker_ibkr._edit_config(store, "demo") as saved:
            saved["kill_switch"] = True

    gateway.on_search = engage  # engaged after the first checks, before the order is sent
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400 and KILL_SWITCH_VIOLATION in response.json()["detail"]
    assert gateway.placed == []
    assert order_by_id(client, proposal["id"])["status"] == "pending_approval"


def test_kill_switch_sweep_is_unverified_when_a_cancel_fails_or_an_order_has_no_account(make_api):
    class Stubborn(FakeGateway):
        def handler(self, request):
            path = request.url.path.removeprefix("/v1/api")
            if request.method == "DELETE" and path.endswith("/order/8002"):
                self.calls.append((request.method, path, None))
                return httpx.Response(500, json={"error": "busy"})
            return super().handler(request)

    client, gateway = make_api(gateway=Stubborn())
    configure(client)
    gateway.open_orders = [
        {"orderId": 8001, "acct": PAPER, "side": "BUY", "status": "Submitted"},
        {"orderId": 8002, "acct": PAPER, "side": "BUY", "status": "Submitted"},
        {"orderId": 8003, "side": "BUY", "status": "Submitted"},  # no account: never guessed
    ]
    result = client.post("/api/v1/broker/kill-switch", json={"active": True}).json()
    assert [c["broker_order_id"] for c in result["cancelled_broker_orders"]] == ["8001"]
    assert len(result["cancel_errors"]) == 2 and result["sweep_verified"] is False
    assert sorted(gateway.cancelled) == ["8001"]
    released = client.post("/api/v1/broker/kill-switch", json={"active": False}).json()
    assert released["sweep_verified"] is False and released["kill_switch"] is False


def test_cancel_stays_cancelling_until_ibkr_confirms_and_a_late_fill_is_kept(make_api):
    client, gateway = make_api(gateway=FakeGateway(prompts=0))
    configure(client)
    full, partial, nothing = (propose(client, estimated_price=35.0) for _ in range(3))
    for proposal in (full, partial, nothing):
        assert client.post(f"/api/v1/broker/orders/{proposal['id']}/approve").status_code == 200
        assert client.post(f"/api/v1/broker/orders/{proposal['id']}/cancel").json()["status"] == "cancelling"
    gateway.open_orders = [
        {"orderId": 7001, "status": "PendingCancel", "side": "BUY"},
        {"orderId": 7002, "status": "PendingCancel", "side": "BUY"},
        {"orderId": 7003, "status": "PendingCancel", "side": "BUY"},
    ]
    client.post("/api/v1/broker/sync").raise_for_status()
    assert {order_by_id(client, p["id"])["status"] for p in (full, partial, nothing)} == {"cancelling"}

    gateway.open_orders = [
        # The cancel lost the race: the whole order filled first.
        {"orderId": 7001, "status": "Filled", "filledQuantity": 10, "avgPrice": 34.9, "side": "BUY"},
        # Cancelled after 4 filled: the fill is kept as a partial fill.
        {"orderId": 7002, "status": "Cancelled", "filledQuantity": 4, "avgPrice": 35.0, "side": "BUY"},
        # Inactive with nothing filled: cancelled.
        {"orderId": 7003, "status": "Inactive", "filledQuantity": 0, "side": "BUY"},
    ]
    gateway.trades = [{"execution_id": "e1", "order_id": 7001, "side": "B", "size": 10, "price": 34.9,
                       "commission": 1.0}]
    result = client.post("/api/v1/broker/sync").json()
    assert result["updated_count"] == 3
    done, part, none = (order_by_id(client, p["id"]) for p in (full, partial, nothing))
    assert (done["status"], done["filled_qty"], done["avg_fill_price"]) == ("filled", 10, 34.9)
    assert done["filled_at"] and done["commission"] == 1.0
    assert done["shortfall_bps"] == pytest.approx((34.9 - 35.0) / 35.0 * 1e4)
    assert (part["status"], part["filled_qty"], part["broker_closed"]) == ("partially_filled", 4, True)
    assert (none["status"], none["filled_qty"]) == ("cancelled", 0) and none["cancelled_at"]
    # The partial buy still shows up for the CRA 30-day superficial-loss window.
    recent = broker_ibkr.collect_recent_buys(client.app.state.store, "demo", datetime.now(timezone.utc))
    assert recent["XIU.TO"]


def test_repeated_ibkr_prompts_need_a_confirmation_each_and_are_bounded(make_api):
    class Nagging(FakeGateway):
        def handler(self, request):
            path = request.url.path.removeprefix("/v1/api")
            if path.startswith("/iserver/reply/"):
                self.calls.append((request.method, path, None))
                hop = len([p for p in self.paths("POST") if p.startswith("/iserver/reply/")])
                return httpx.Response(200, json=[{"id": f"reply-{hop + 1}", "message": [f"Prompt {hop + 1}"]}])
            return super().handler(request)

    client, gateway = make_api(gateway=Nagging())
    configure(client)
    proposal = propose(client)
    path = f"/api/v1/broker/orders/{proposal['id']}/approve"
    first = client.post(path).json()
    assert first["status"] == "awaiting_confirmation" and first["pending_reply_id"] == "reply-1"
    for hop in (2, 3):
        again = client.post(path, json={"confirm_warnings": True})
        assert again.status_code == 200, again.text
        body = again.json()
        assert body["status"] == "awaiting_confirmation" and body["pending_reply_id"] == f"reply-{hop}"
        assert body["warnings"][-1] == f"Prompt {hop}"
    last = client.post(path, json={"confirm_warnings": True})
    assert last.status_code == 502 and "more than 3 confirmations" in last.json()["detail"]
    saved = order_by_id(client, proposal["id"])
    assert saved["status"] == "rejected" and saved["broker_order_id"] is None
    assert [p for p in gateway.paths("POST") if p.startswith("/iserver/reply/")] == [
        "/iserver/reply/reply-1", "/iserver/reply/reply-2", "/iserver/reply/reply-3",
    ]
    assert len(gateway.placed) == 1
