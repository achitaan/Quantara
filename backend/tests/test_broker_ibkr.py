"""IBKR Client Portal Gateway adapter: loopback guard, hard caps, human approval, kill switch.

Every test runs against `httpx.MockTransport`; nothing here reaches a real gateway.
"""

from dataclasses import replace
from datetime import datetime, timezone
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
        self.open_orders = []
        self.calls = []
        self.placed = []
        self.cancelled = []
        self.next_id = 7001

    def paths(self, method=None):
        return [p for m, p, _ in self.calls if method in (None, m)]

    def handler(self, request):
        path = request.url.path.removeprefix("/v1/api")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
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
        if method == "GET" and path.endswith("/positions/0"):
            return httpx.Response(200, json=self.positions)
        if (method, path) == ("GET", "/iserver/account/orders"):
            return httpx.Response(200, json={"orders": self.open_orders, "snapshot": True})
        if (method, path) == ("POST", "/iserver/secdef/search"):
            return httpx.Response(200, json=CONTRACTS.get(body["symbol"], []))
        if method == "POST" and path.startswith("/iserver/account/") and path.endswith("/orders"):
            self.placed.append(body["orders"][0])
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
    assert check_order_safety(config(environment="live", account_id=LIVE), order(), live_env_enabled=True) == []
    assert check_order_safety(config(), order(), live_env_enabled=False) == []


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
            c_oid="quantara-x", limit_price=35.0,
        )
    assert len([p for p in gateway.paths("POST") if p.startswith("/iserver/reply/")]) == 3


def test_place_order_without_auto_confirm_never_replies():
    gateway = FakeGateway()
    with pytest.raises(GatewayError, match="not transmitted"):
        gateway_client(gateway).place_order(
            PAPER, conid=10001, side="BUY", quantity=1, order_type="LMT", tif="DAY",
            c_oid="quantara-x", limit_price=35.0, auto_confirm_warnings=False,
        )
    assert not [p for p in gateway.paths() if p.startswith("/iserver/reply/")]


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


def test_approval_resolves_tsx_contract_confirms_warning_and_refuses_a_second_approval(make_api):
    telemetry.reset_metrics()
    client, gateway = make_api()
    configure(client, allowed_symbols=["XIU.TO"])
    proposal = propose(client)

    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["status"] == "submitted"
    assert approved["broker_order_id"] == "7001"
    assert approved["conid"] == 10001
    assert approved["warnings"] == ["The order exceeds 1% of the daily volume."]
    assert approved["submitted_at"]

    ticket = gateway.placed[0]
    assert ticket == {
        "acctId": PAPER, "conid": 10001, "cOID": proposal["c_oid"], "orderType": "LMT",
        "side": "BUY", "quantity": 10, "tif": "DAY", "price": 35.0,
    }
    assert ("POST", "/iserver/secdef/search", {"symbol": "XIU", "secType": "STK"}) in gateway.calls
    assert ("POST", "/iserver/reply/reply-1", {"confirmed": True}) in gateway.calls

    again = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert again.status_code == 409
    assert len(gateway.placed) == 1

    entries = timeline.page(client.app.state.store, "demo")["entries"]
    action = [e for e in entries if e["meta"].get("operation") == "broker_order_submitted"]
    assert len(action) == 1 and action[0]["role"] == "action"
    assert action[0]["meta"]["broker_order_id"] == "7001"
    assert telemetry.snapshot_metrics()["spans"]["broker:ibkr_place_order"]["count"] == 1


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
    configure(client, environment="live", account_id=LIVE)
    proposal = propose(client)
    assert any("IBKR_LIVE_ENABLED" in w for w in proposal["preflight_warnings"])
    response = client.post(f"/api/v1/broker/orders/{proposal['id']}/approve")
    assert response.status_code == 400 and "IBKR_LIVE_ENABLED" in response.json()["detail"]
    assert gateway.placed == []


def test_live_environment_transmits_when_enabled_to_a_live_account(make_api):
    client, gateway = make_api(live=True, gateway=FakeGateway(accounts=(LIVE,), prompts=0))
    configure(client, environment="live", account_id=LIVE)
    proposal = propose(client)
    assert client.post(f"/api/v1/broker/orders/{proposal['id']}/approve").status_code == 200
    assert gateway.placed[0]["acctId"] == LIVE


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
    cancelled = client.post(f"/api/v1/broker/orders/{live['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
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
    ]
    pending_buy, pending_sell = propose(client), propose(client, side="SELL", quantity=5)

    response = client.post("/api/v1/broker/kill-switch", json={"active": True, "reason": "Drill"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kill_switch"] is True
    assert sorted(c["broker_order_id"] for c in result["cancelled_broker_orders"]) == ["7001", "8002"]
    assert result["cancel_errors"] == []
    assert sorted(gateway.cancelled) == ["7001", "8002"]  # the SELL and the filled BUY untouched
    statuses = {o["id"]: o["status"] for o in client.get("/api/v1/broker/orders").json()}
    assert statuses[submitted["id"]] == "cancelled"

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
    assert result["config"]["kill_switch_reason"] == "Operator broker kill switch"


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
