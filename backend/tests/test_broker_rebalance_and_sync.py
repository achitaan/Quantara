"""IBKR Phase 3: rebalance planner (Almgren pre-trade impact, CRA 30-day superficial-loss
shield), staging, execution sync with implementation shortfall, and the read-only
`broker_readiness` assistant tool.

Every gateway call goes to `httpx.MockTransport`; nothing here reaches a real gateway.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os

from fastapi.testclient import TestClient
import httpx
import pytest

from quantara import broker_ibkr
from quantara.api import create_app
from quantara.broker_ibkr import (
    IbkrClient,
    compute_implementation_shortfall,
    compute_rebalance_plan,
    execution_summary,
)
from quantara.config import Settings
from quantara.db import Store
from quantara.llm import BROKER_TOOLS, TOOL_DESCRIPTIONS, TOOL_SCHEMAS, LocalAgent
from quantara.retrieval import Retrieval
from quantara.schemas import BrokerConfigUpdate, BrokerRebalancePlanRequest, Chat

GATEWAY = "https://127.0.0.1:5000/v1/api"
PAPER = "DU123456"
AS_OF = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
DONE = {"done_reason": "stop", "eval_count": 5, "eval_duration": 1_000_000}


def almgren_bps(quantity, adv=500_000.0, sigma=0.015):
    """Independent oracle: 0.5*0.314*sigma*q + 0.142*sigma*q^0.6, q = shares/ADV, cap 10%."""
    q = quantity / adv
    return min(0.10, 0.5 * 0.314 * sigma * q + 0.142 * sigma * q**0.6) * 10000.0


def config(**overrides):
    return {**broker_ibkr.DEFAULT_CONFIG, "account_id": PAPER} | overrides


# --- Pure planner math -----------------------------------------------------------------


def base_plan(**overrides):
    positions = [
        {"symbol": "AAA.TO", "position": 100, "mkt_price": 50.0},
        {"symbol": "CCC.TO", "position": 40, "mkt_price": 25.0},
        {"symbol": "DDD.TO", "position": 10, "mkt_price": 100.0},
    ]
    kwargs = {
        "config": config(max_order_notional=10_000.0, max_daily_notional=20_000.0),
        "daily_stats": {"orders_today": 0, "buy_notional_today": 0.0},
        "live_env_enabled": False,
        "as_of": AS_OF,
    } | overrides
    return compute_rebalance_plan(
        {"AAA.TO": 0.5, "BBB.TO": 0.3, "DDD.TO": 0.055},
        positions,
        20_000.0,
        {"BBB.TO": 40.0},
        **kwargs,
    )


def test_deadband_sell_first_and_exact_share_deltas():
    plan = base_plan()
    assert [(leg["side"], leg["symbol"]) for leg in plan["legs"]] == [
        ("SELL", "CCC.TO"),
        ("BUY", "AAA.TO"),
        ("BUY", "BBB.TO"),
    ]
    legs = {leg["symbol"]: leg for leg in plan["legs"]}
    # AAA: 25% -> 50% of 20,000 at 50 = 100 shares; BBB: 0% -> 30% at 40 = 150; CCC: exit all 40.
    assert legs["AAA.TO"]["quantity"] == 100 and legs["AAA.TO"]["current_weight"] == pytest.approx(0.25)
    assert legs["BBB.TO"]["quantity"] == 150 and legs["BBB.TO"]["limit_price"] == 40.0
    assert legs["CCC.TO"]["quantity"] == 40 and legs["CCC.TO"]["target_weight"] == 0.0
    # DDD: 5% -> 5.5% is a 50 bps move, inside the 100 bps deadband.
    assert [s["symbol"] for s in plan["skipped_deadband"]] == ["DDD.TO"]
    assert plan["skipped_deadband"][0]["delta_weight"] == pytest.approx(0.005)
    assert plan["summary"] == {
        "leg_count": 3,
        "buy_count": 2,
        "sell_count": 1,
        "total_turnover_dollars": pytest.approx(1000.0 + 5000.0 + 6000.0),
        "total_predicted_impact_dollars": pytest.approx(
            1000.0 * almgren_bps(40) / 1e4 + 5000.0 * almgren_bps(100) / 1e4 + 6000.0 * almgren_bps(150) / 1e4
        ),
        "superficial_loss_warnings": 0,
        "blocked_legs": 0,
    }
    assert all(leg["preflight_warnings"] == [] for leg in plan["legs"])
    assert all(leg["currency"] == "CAD" for leg in plan["legs"]) and plan["fx_note"] is None
    # A narrower deadband turns DDD into a 1-share buy: 0.005 * 20,000 / 100 = 1.
    narrow = base_plan(deadband_bps=10.0)
    assert {leg["symbol"]: leg["quantity"] for leg in narrow["legs"]}["DDD.TO"] == 1
    assert narrow["skipped_deadband"] == []


def test_almgren_pre_trade_impact_bps_and_dollars():
    plan = base_plan()
    leg = next(leg for leg in plan["legs"] if leg["symbol"] == "AAA.TO")
    expected = almgren_bps(100)
    assert leg["predicted_impact_bps"] == pytest.approx(expected, rel=1e-6)
    assert leg["predicted_impact_dollars"] == pytest.approx(5000.0 * expected / 1e4, rel=1e-6)
    # Explicit oracle for q = 100 / 500,000: 0.5*0.314*0.015*2e-4 + 0.142*0.015*(2e-4)^0.6.
    assert expected == pytest.approx((0.5 * 0.314 * 0.015 * 2e-4 + 0.142 * 0.015 * (2e-4) ** 0.6) * 1e4)
    # Larger orders, higher volatility or thinner volume all raise the estimate; the cap is 10%.
    heavier = base_plan(daily_vol_default=0.03, adv_default=50_000.0)
    heavy = next(leg for leg in heavier["legs"] if leg["symbol"] == "AAA.TO")
    assert heavy["predicted_impact_bps"] == pytest.approx(almgren_bps(100, 50_000.0, 0.03), rel=1e-6)
    assert heavy["predicted_impact_bps"] > expected
    assert broker_ibkr.almgren_impact_bps(10_000_000, 1.0, 0.5) == pytest.approx(1000.0)


def test_fractional_quantities_below_one_share_and_market_orders():
    plan = compute_rebalance_plan(
        {"BIG.TO": 0.02}, [], 20_000.0, {"BIG.TO": 1000.0}, order_type="MKT", config=config(), as_of=AS_OF
    )
    leg = plan["legs"][0]
    assert leg["quantity"] == 0.4 and leg["side"] == "BUY"
    assert leg["order_type"] == "MKT" and leg["limit_price"] is None and leg["estimated_price"] == 1000.0
    tiny = compute_rebalance_plan({"BIG.TO": 0.02}, [], 1.0, {"BIG.TO": 1e7}, config=config(), as_of=AS_OF)
    assert tiny["legs"] == [] and tiny["skipped_too_small"][0]["symbol"] == "BIG.TO"


def test_preflight_runs_with_running_daily_counters_and_kill_switch():
    plan = base_plan(config=config())  # default caps: 2,500 per order and 10,000 a day
    legs = {leg["symbol"]: leg for leg in plan["legs"]}
    assert legs["CCC.TO"]["preflight_warnings"] == []
    assert any("per-order cap" in w for w in legs["AAA.TO"]["preflight_warnings"])
    # BBB's check counts AAA's 5,000 as already sent: 11,000 > 10,000 daily buy cap.
    assert any("daily cap of 10,000.00" in w for w in legs["BBB.TO"]["preflight_warnings"])
    assert plan["summary"]["blocked_legs"] == 2
    killed = base_plan(config=config(kill_switch=True, max_order_notional=10_000.0, max_daily_notional=20_000.0))
    warned = {leg["symbol"]: leg["preflight_warnings"] for leg in killed["legs"]}
    assert warned["CCC.TO"] == []  # sells stay allowed
    assert broker_ibkr.KILL_SWITCH_VIOLATION in warned["AAA.TO"]


def test_planner_rejects_bad_inputs():
    with pytest.raises(ValueError):
        compute_rebalance_plan({"A.TO": 0.5}, [], 0.0, {"A.TO": 1.0})
    with pytest.raises(ValueError):
        BrokerRebalancePlanRequest(target_weights={"A.TO": 0.7, "B.TO": 0.4})
    with pytest.raises(ValueError):
        BrokerRebalancePlanRequest(target_weights={"A.TO": -0.1})
    with pytest.raises(ValueError):
        BrokerRebalancePlanRequest()  # neither target weights nor a paper account
    assert BrokerRebalancePlanRequest(paper_account_id="p1").deadband_bps == 100.0


# --- CRA 30-day superficial-loss shield ---------------------------------------------------


def loss_plan(avg_cost, buy_dates):
    return compute_rebalance_plan(
        {},
        [{"symbol": "XIU.TO", "position": 100, "mkt_price": 30.0, "avg_cost": avg_cost}],
        10_000.0,
        {},
        recent_buys={"XIU.TO": buy_dates},
        config=config(),
        as_of=AS_OF,
    )["legs"][0]


def test_selling_at_a_loss_within_30_days_of_a_buy_is_flagged():
    leg = loss_plan(35.0, ["2026-11-20T14:00:00+00:00", "2026-10-01"])
    assert leg["side"] == "SELL" and leg["quantity"] == 100
    assert leg["superficial_loss_risk"] is True and leg["last_buy_date"] == "2026-11-20"
    assert leg["tax_warning"] == (
        "CRA 30-day superficial-loss warning: selling at a loss within 30 days of a buy on "
        "2026-11-20 may deny the capital loss."
    )
    assert loss_plan(35.0, ["2026-11-08"])["superficial_loss_risk"] is True  # exactly 30 days


def test_selling_at_a_gain_or_after_30_days_is_not_flagged():
    gain = loss_plan(25.0, ["2026-11-20"])
    assert gain["superficial_loss_risk"] is False and gain["tax_warning"] is None
    stale = loss_plan(35.0, ["2026-11-07", "2026-10-01"])  # 31 and 68 days earlier
    assert stale["superficial_loss_risk"] is False and stale["tax_warning"] is None
    unknown = loss_plan(None, ["2026-11-20"])  # no average cost, no claim of a loss
    assert unknown["superficial_loss_risk"] is False


# --- Gateway double and API fixture ---------------------------------------------------------


class FakeGateway:
    def __init__(self, *, online=True, prompts=0):
        self.online = online
        self.prompts = prompts
        self.positions = []
        self.open_orders = []
        self.trades = []
        self.ledger = {"CAD": {"cashbalance": 28000.0, "netliquidationvalue": 31000.0, "currency": "CAD"}}
        self.calls = []
        self.placed = []
        self.next_id = 7001

    def handler(self, request):
        path = request.url.path.removeprefix("/v1/api")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if not self.online:
            raise httpx.ConnectError("gateway offline", request=request)
        method = request.method
        if (method, path) == ("POST", "/iserver/auth/status"):
            return httpx.Response(200, json={"authenticated": True, "connected": True, "competing": False})
        if (method, path) == ("GET", "/iserver/accounts"):
            return httpx.Response(200, json={"accounts": [PAPER]})
        if (method, path) == ("GET", "/portfolio/accounts"):
            return httpx.Response(200, json=[{"id": PAPER, "accountId": PAPER}])
        if method == "GET" and path.endswith("/ledger"):
            return httpx.Response(200, json=self.ledger)
        if method == "GET" and "/positions/" in path:
            return httpx.Response(200, json=self.positions if path.endswith("/positions/0") else [])
        if (method, path) == ("GET", "/iserver/account/orders"):
            return httpx.Response(200, json={"orders": self.open_orders})
        if (method, path) == ("GET", "/iserver/account/trades"):
            return httpx.Response(200, json=self.trades)
        if (method, path) == ("POST", "/iserver/secdef/search"):
            return httpx.Response(
                200, json=[{"conid": 10001, "symbol": body["symbol"], "description": "TSE"}]
            )
        if method == "POST" and path.startswith("/iserver/account/") and path.endswith("/orders"):
            self.placed.append(body["orders"][0])
            order_id = self.next_id
            self.next_id += 1
            return httpx.Response(200, json=[{"order_id": str(order_id), "order_status": "PreSubmitted"}])
        return httpx.Response(404, json={"error": "unknown path " + path})

    def placements(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/orders")]


@pytest.fixture
def make_api(tmp_path):
    opened = []

    def build(gateway=None):
        settings = replace(
            Settings(),
            runtime=tmp_path,
            database_url="sqlite:///" + str(tmp_path / "broker-p3.db"),
            ibkr_gateway_url=GATEWAY,
            ibkr_verify_ssl=False,
            ibkr_live_enabled=False,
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
    body = {"account_id": PAPER, "environment": "paper", "max_order_notional": 20_000.0,
            "max_daily_notional": 50_000.0} | overrides
    response = client.put("/api/v1/broker/config", json=body)
    assert response.status_code == 200, response.text
    return response.json()


XIU_POSITION = {"conid": 10001, "contractDesc": "XIU", "position": 100, "mktPrice": 30.0,
                "avgCost": 35.0, "currency": "CAD"}


# --- Rebalance plan and staging over HTTP ----------------------------------------------------


def test_plan_with_connected_gateway_reads_ibkr_and_places_nothing(make_api):
    client, gateway = make_api()
    configure(client)
    gateway.positions = [XIU_POSITION]
    store = client.app.state.store
    recent = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    store.create("broker_order", "demo", {"symbol": "XIU.TO", "side": "BUY", "status": "filled",
                                          "quantity": 20, "submitted_at": recent})
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XEQT.TO": 0.5}, "prices": {"XEQT.TO": 31.0}},
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["dry_run"] is False and plan["total_equity"] == 31000.0
    assert plan["account_id"] == PAPER and plan["target_source"] == "manual"
    sell, buy = plan["legs"]
    # XIU: 100 * 30 = 3,000 is 9.68% held at IBKR with a 0% target -> sell all 100 first.
    assert (sell["side"], sell["symbol"], sell["quantity"]) == ("SELL", "XIU.TO", 100)
    assert sell["current_weight"] == pytest.approx(3000.0 / 31000.0, abs=1e-6)
    assert sell["avg_cost"] == 35.0 and sell["superficial_loss_risk"] is True
    assert "CRA 30-day superficial-loss warning" in sell["tax_warning"]
    # XEQT: 50% of 31,000 at 31 = 500 shares.
    assert (buy["side"], buy["symbol"], buy["quantity"]) == ("BUY", "XEQT.TO", 500)
    assert buy["predicted_impact_bps"] == pytest.approx(almgren_bps(500), rel=1e-6)
    assert plan["summary"]["superficial_loss_warnings"] == 1
    assert gateway.placements() == []
    assert not any(p.startswith("/iserver/reply") for _, p, _ in gateway.calls)


def test_offline_gateway_needs_cash_override_for_a_dry_run(make_api):
    client, gateway = make_api(FakeGateway(online=False))
    configure(client)
    refused = client.post("/api/v1/broker/rebalance-plan", json={"target_weights": {"XIU.TO": 0.5}})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "IBKR gateway is offline; connect the gateway or provide cash_override for a dry-run plan."
    )
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XIU.TO": 0.5}, "prices": {"XIU.TO": 25.0}, "cash_override": 10000},
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["dry_run"] is True and plan["gateway_error"] and plan["total_equity"] == 10000.0
    assert [(leg["side"], leg["quantity"]) for leg in plan["legs"]] == [("BUY", 200)]
    warning = "Offline dry-run: live IBKR holdings were not read."
    assert plan["dry_run_warning"] == warning
    assert all(leg["dry_run_warning"] == warning and leg["note"].startswith(warning) for leg in plan["legs"])
    assert gateway.placements() == []


class BrokenPortfolio(FakeGateway):
    """Reachable and signed in, but `/portfolio/.../positions` (or the ledger) answers HTTP 500."""

    def __init__(self, broken="/positions/0", **kwargs):
        super().__init__(**kwargs)
        self.broken = broken

    def handler(self, request):
        path = request.url.path.removeprefix("/v1/api")
        if request.method == "GET" and path.endswith(self.broken):
            self.calls.append((request.method, path, None))
            return httpx.Response(500, json={"error": "internal"})
        return super().handler(request)


@pytest.mark.parametrize("broken", ["/positions/0", "/ledger"])
def test_connected_gateway_failure_refuses_instead_of_planning_from_empty_holdings(make_api, broken):
    client, gateway = make_api(BrokenPortfolio(broken))
    configure(client)
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XIU.TO": 0.5}, "prices": {"XIU.TO": 25.0}, "cash_override": 10000},
    )
    assert response.status_code == 502, response.text
    assert "HTTP 500" in response.json()["detail"]
    assert gateway.placements() == []


def test_connected_gateway_without_net_liquidation_is_refused(make_api):
    client, gateway = make_api()
    gateway.ledger = {"CAD": {"cashbalance": 100.0, "currency": "CAD"}}
    configure(client)
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XIU.TO": 0.5}, "prices": {"XIU.TO": 25.0}, "cash_override": 10000},
    )
    assert response.status_code == 502 and "net liquidation" in response.json()["detail"]


def test_missing_account_allows_a_cash_override_dry_run(make_api):
    client, gateway = make_api()  # online and signed in, but no account_id configured
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XIU.TO": 0.5}, "prices": {"XIU.TO": 25.0}, "cash_override": 10000},
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["dry_run"] is True and "No IBKR account" in plan["gateway_error"]
    assert not any(path.startswith("/portfolio") for _, path, _ in gateway.calls)


def test_plan_from_an_owned_paper_bot_and_owner_isolation(make_api):
    client, _gateway = make_api(FakeGateway(online=False))
    configure(client)
    store = client.app.state.store
    paper = store.create("paper", "demo", {
        "name": "bot", "config": {"dataset_id": "missing", "strategy_id": "missing"}, "mode": "forward",
        "status": "running", "state": {"cash": 1000.0, "holdings": {}, "marks": {"XIU.TO": 40.0, "XEQT.TO": 20.0},
                                       "target": {"XIU.TO": 0.6, "XEQT.TO": 0.3}, "equity": []},
    })
    response = client.post(
        "/api/v1/broker/rebalance-plan", json={"paper_account_id": paper["id"], "cash_override": 20000}
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["target_source"] == "paper_target"
    assert {leg["symbol"]: leg["quantity"] for leg in plan["legs"]} == {"XEQT.TO": 300, "XIU.TO": 300}

    password = "other-" + os.environ["TEAM_PASSWORD"]
    store.team_user("other", password)
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": password}).raise_for_status()
    stolen = other.post(
        "/api/v1/broker/rebalance-plan", json={"paper_account_id": paper["id"], "cash_override": 20000}
    )
    assert stolen.status_code == 404
    anonymous = TestClient(client.app)
    for path in ("/api/v1/broker/rebalance-plan", "/api/v1/broker/rebalance-plan/stage", "/api/v1/broker/sync"):
        assert anonymous.post(path, json={}).status_code == 401


def stage_legs(plan):
    keys = ("symbol", "side", "quantity", "order_type", "limit_price", "estimated_price",
            "currency", "note", "predicted_impact_bps")
    return [{k: leg[k] for k in keys} for leg in plan["legs"]]


def test_stage_creates_pending_orders_and_never_contacts_ibkr(make_api):
    client, gateway = make_api()
    configure(client)
    gateway.positions = [XIU_POSITION]
    plan = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XEQT.TO": 0.5}, "prices": {"XEQT.TO": 31.0}},
    ).json()
    gateway.calls.clear()
    response = client.post(
        "/api/v1/broker/rebalance-plan/stage",
        json={"legs": stage_legs(plan), "source_paper_id": "paper-1"},
    )
    assert response.status_code == 200, response.text
    staged = response.json()
    assert staged["staged_count"] == 2
    assert [o["status"] for o in staged["orders"]] == ["pending_approval", "pending_approval"]
    assert [(o["side"], o["symbol"]) for o in staged["orders"]] == [("SELL", "XIU.TO"), ("BUY", "XEQT.TO")]
    assert staged["orders"][1]["predicted_impact_bps"] == pytest.approx(almgren_bps(500), rel=1e-5)
    # Staged LMT orders keep the planner's decision price as estimated_price (the arrival price).
    assert [(o["limit_price"], o["estimated_price"]) for o in staged["orders"]] == [(30.0, 30.0), (31.0, 31.0)]
    assert all(o["source_paper_id"] == "paper-1" and o["staged_from_plan"] for o in staged["orders"])
    assert gateway.calls == []

    # One invalid leg refuses the whole batch: nothing is staged.
    before = len(client.get("/api/v1/broker/orders").json())
    bad = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": [
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT", "limit_price": 30.0},
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT"},
    ]})
    assert bad.status_code == 400
    assert len(client.get("/api/v1/broker/orders").json()) == before
    assert gateway.calls == []


MULTI_CURRENCY_LEDGER = {
    "BASE": {"netliquidationvalue": 50000.0, "currency": "BASE"},
    "CAD": {"netliquidationvalue": 36500.0, "exchangerate": 1.0, "currency": "CAD"},
    "USD": {"netliquidationvalue": 10000.0, "exchangeRate": 1.35, "currency": "USD"},
}
SPY_POSITION = {"conid": 756733, "contractDesc": "SPY", "position": 10, "mktPrice": 500.0, "currency": "USD"}


@pytest.mark.parametrize("currency, equity", [("CAD", 50000.0), ("USD", 50000.0 / 1.35)])
def test_plan_uses_base_equity_and_converts_foreign_positions_at_ledger_rates(make_api, currency, equity):
    client, gateway = make_api()
    configure(client)
    gateway.ledger = MULTI_CURRENCY_LEDGER
    gateway.positions = [SPY_POSITION, XIU_POSITION]
    response = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"SPY": 0.2, "XIU.TO": 0.06}, "currency": currency},
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    # BASE net liquidation (50,000 CAD) is the equity, not the 36,500 CAD sub-ledger.
    assert plan["total_equity"] == pytest.approx(equity) and plan["currency"] == currency
    # SPY: 10 x 500 USD x 1.35 = 6,750 CAD = 13.5% of equity in either reporting currency.
    (leg,) = plan["legs"]
    assert (leg["symbol"], leg["side"], leg["currency"]) == ("SPY", "BUY", "USD")
    assert leg["current_weight"] == pytest.approx(0.135)
    # 6.5% of 50,000 CAD = 3,250 CAD = 2,407.41 USD = 4.81 shares at 500 USD -> 4 shares.
    assert leg["quantity"] == 4 and leg["limit_price"] == 500.0
    assert leg["fx_rate"] == pytest.approx(1.35 if currency == "CAD" else 1.0)
    # XIU: 100 x 30 CAD = 3,000 CAD = 6% held, on target.
    assert [s["symbol"] for s in plan["skipped_deadband"]] == ["XIU.TO"]
    assert plan["skipped_deadband"][0]["current_weight"] == pytest.approx(0.06)
    if currency == "CAD":
        assert "converted" in plan["fx_note"] and plan["fx_rates"] == {"CAD": 1.0, "USD": 1.35}
    assert gateway.placements() == []


def test_plan_refuses_a_foreign_position_without_a_ledger_exchange_rate(make_api):
    client, gateway = make_api()
    configure(client)
    gateway.ledger = {
        "BASE": {"netliquidationvalue": 50000.0, "currency": "BASE"},
        "CAD": {"netliquidationvalue": 50000.0, "exchangerate": 1.0, "currency": "CAD"},
    }
    gateway.positions = [SPY_POSITION]
    response = client.post("/api/v1/broker/rebalance-plan", json={"target_weights": {"SPY": 0.2}})
    assert response.status_code == 400
    assert "no exchangeRate for USD" in response.json()["detail"]
    # Without any rate at all (a single-currency ledger) a USD holding is refused the same way.
    gateway.ledger = {"CAD": {"netliquidationvalue": 31000.0, "currency": "CAD"}}
    refused = client.post("/api/v1/broker/rebalance-plan", json={"target_weights": {"SPY": 0.2}})
    assert refused.status_code == 400 and "exchangeRate" in refused.json()["detail"]


def test_ledger_equity_prefers_base_and_reexpresses_rates():
    equity, currency, rates = broker_ibkr._ledger_equity(MULTI_CURRENCY_LEDGER, "USD")
    assert equity == pytest.approx(50000.0 / 1.35) and currency == "USD"
    assert rates == {"CAD": pytest.approx(1 / 1.35), "USD": 1.0}
    # No rate for the requested currency: the sub-ledger at rate 1 names the base currency.
    no_usd = {k: v for k, v in MULTI_CURRENCY_LEDGER.items() if k != "USD"}
    assert broker_ibkr._ledger_equity(no_usd, "USD") == (50000.0, "CAD", {"CAD": 1.0})
    # Without BASE the requested sub-ledger is used; without any value nothing is returned.
    assert broker_ibkr._ledger_equity({"CAD": {"netliquidationvalue": 100.0}}, "CAD") == (100.0, "CAD", {"CAD": 1.0})
    assert broker_ibkr._ledger_equity({"CAD": {"cashbalance": 1.0}}, "CAD") == (None, "CAD", {})
    assert broker_ibkr._ledger_equity({"BASE": {"netliquidationvalue": float("nan")}}, "CAD")[0] is None


def test_dry_run_plans_cannot_be_staged(make_api):
    client, gateway = make_api(FakeGateway(online=False))
    configure(client)
    plan = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XIU.TO": 0.5}, "prices": {"XIU.TO": 25.0}, "cash_override": 10000},
    ).json()
    assert plan["dry_run"] is True
    refused = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": stage_legs(plan)})
    assert refused.status_code == 400 and "dry-run" in refused.json()["detail"]
    clean_leg = {"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT", "limit_price": 25.0}
    flagged = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": [clean_leg], "dry_run": True})
    assert flagged.status_code == 400 and "dry-run" in flagged.json()["detail"]
    assert client.get("/api/v1/broker/orders").json() == []


def test_staging_the_same_plan_twice_returns_the_pending_orders_instead_of_duplicates(make_api):
    client, gateway = make_api()
    configure(client)
    gateway.positions = [XIU_POSITION]
    plan = client.post(
        "/api/v1/broker/rebalance-plan",
        json={"target_weights": {"XEQT.TO": 0.5}, "prices": {"XEQT.TO": 31.0}},
    ).json()
    first = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": stage_legs(plan)}).json()
    assert first["staged_count"] == 2 and first["existing_count"] == 0
    again = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": stage_legs(plan)}).json()
    assert again["staged_count"] == 0 and again["existing_count"] == 2
    assert [o["id"] for o in again["orders"]] == [o["id"] for o in first["orders"]]
    assert len(client.get("/api/v1/broker/orders").json()) == 2
    # Once one of them is dismissed (no longer pending), staging creates a fresh order for it.
    client.post(f"/api/v1/broker/orders/{first['orders'][0]['id']}/dismiss").raise_for_status()
    third = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": stage_legs(plan)}).json()
    assert third["staged_count"] == 1 and third["existing_count"] == 1
    assert third["orders"][1]["id"] == first["orders"][1]["id"]
    # A different limit price is a different order.
    changed = stage_legs(plan)[1] | {"limit_price": 31.5}
    assert client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": [changed]}).json()["staged_count"] == 1
    assert gateway.placements() == []


def test_recent_buys_include_fills_on_cancelled_orders_and_use_the_fill_date():
    store = Store("sqlite://")
    rows = [
        {"symbol": "AAA.TO", "status": "cancelled", "filled_qty": 3, "filled_at": None,
         "submitted_at": "2026-12-01T15:00:00+00:00"},
        {"symbol": "BBB.TO", "status": "cancelled", "filled_qty": 0, "submitted_at": "2026-12-01T15:00:00+00:00"},
        {"symbol": "CCC.TO", "status": "cancelling", "filled_qty": 2, "submitted_at": "2026-12-02T15:00:00+00:00"},
        {"symbol": "DDD.TO", "status": "filled", "filled_qty": 5, "filled_at": "2026-12-05T15:00:00+00:00",
         "submitted_at": "2026-11-01T15:00:00+00:00"},  # filled inside the window though sent before it
        {"symbol": "EEE.TO", "status": "dismissed", "created_at": "2026-12-03T15:00:00+00:00"},
        {"symbol": "FFF.TO", "status": "submitted", "created_at": "2026-12-04T15:00:00+00:00"},
    ]
    for row in rows:
        store.create("broker_order", "team", {"side": "BUY", "quantity": 5, **row})
    store.create("broker_order", "team", {"side": "SELL", "symbol": "GGG.TO", "status": "filled",
                                          "submitted_at": "2026-12-04T15:00:00+00:00"})
    assert broker_ibkr.collect_recent_buys(store, "team", AS_OF) == {
        "AAA.TO": ["2026-12-01"],
        "CCC.TO": ["2026-12-02"],
        "DDD.TO": ["2026-12-05"],
        "FFF.TO": ["2026-12-04"],
    }


# --- Implementation shortfall and execution sync ----------------------------------------------


def test_implementation_shortfall_oracle():
    worse_buy = compute_implementation_shortfall("BUY", 100.0, 100.5, 10)
    assert worse_buy["shortfall_bps"] == pytest.approx(50.0) and worse_buy["shortfall_dollars"] == pytest.approx(5.0)
    better_buy = compute_implementation_shortfall("BUY", 100.0, 99.8, 10)
    assert better_buy["shortfall_bps"] == pytest.approx(-20.0)
    assert better_buy["shortfall_dollars"] == pytest.approx(-2.0)
    worse_sell = compute_implementation_shortfall("SELL", 50.0, 49.9, 20)
    assert worse_sell["shortfall_bps"] == pytest.approx(20.0)
    assert worse_sell["shortfall_dollars"] == pytest.approx(2.0)
    better_sell = compute_implementation_shortfall("SELL", 50.0, 50.25, 20)
    assert better_sell["shortfall_bps"] == pytest.approx(-50.0)
    assert better_sell["shortfall_dollars"] == pytest.approx(-5.0)
    with pytest.raises(ValueError):
        compute_implementation_shortfall("HOLD", 1.0, 1.0, 1)
    with pytest.raises(ValueError):
        compute_implementation_shortfall("BUY", 0.0, 1.0, 1)


def test_execution_summary_alert_threshold():
    fills = [{"shortfall_bps": 40.0, "shortfall_dollars": 4.0, "commission": 1.0, "predicted_impact_bps": 5.0}]
    assert execution_summary(fills)["slippage_drift_alert"] is True  # 40 > max(15, 10)
    fills[0]["predicted_impact_bps"] = 25.0
    summary = execution_summary(fills)
    assert summary["slippage_drift_alert"] is False and summary["alert_threshold_bps"] == 50.0
    assert execution_summary([{"shortfall_bps": 14.0}])["slippage_drift_alert"] is False
    assert execution_summary([{"shortfall_bps": 16.0}])["slippage_drift_alert"] is True
    assert execution_summary([])["fills_count"] == 0 and execution_summary([])["slippage_drift_alert"] is False


def test_client_trades_normalises_executions():
    gateway = FakeGateway()
    gateway.trades = [
        {"execution_id": "e1", "order_id": 7001, "order_ref": "q-1", "symbol": "XIU", "side": "B",
         "size": "6", "price": "30.10", "commission": "1.00", "trade_time_r": 1765206000000},
        {"execution_id": "e1", "order_id": 7001, "symbol": "XIU", "side": "B", "size": 6, "price": 30.1},
        "junk",
    ]
    trades = IbkrClient(GATEWAY, transport=httpx.MockTransport(gateway.handler)).trades()
    assert trades == [{
        "execution_id": "e1", "broker_order_id": "7001", "order_ref": "q-1", "symbol": "XIU", "side": "BUY",
        "size": 6.0, "price": 30.1, "commission": 1.0, "trade_time": 1765206000000, "account_id": None,
    }]


def test_sync_reconciles_filled_partial_and_cancelled_orders_and_flags_drift(make_api):
    client, gateway = make_api()
    configure(client)
    gateway.positions = [XIU_POSITION]
    legs = [
        # Each order's arrival price is its estimated_price, deliberately distinct from its limit.
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 10, "limit_price": 30.5, "estimated_price": 30.0,
         "predicted_impact_bps": 5.0},
        {"symbol": "XIU.TO", "side": "SELL", "quantity": 10, "limit_price": 29.5, "estimated_price": 30.0,
         "predicted_impact_bps": 5.0},
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 5, "limit_price": 31.0, "estimated_price": 30.8,
         "predicted_impact_bps": 5.0},
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 10, "limit_price": 30.5, "estimated_price": 30.0,
         "predicted_impact_bps": 5.0},
        # E: no estimated_price, so no arrival price and no shortfall claim (the limit is not used).
        {"symbol": "XIU.TO", "side": "BUY", "quantity": 10, "limit_price": 30.0, "predicted_impact_bps": 5.0},
    ]
    staged = client.post("/api/v1/broker/rebalance-plan/stage", json={"legs": legs}).json()["orders"]
    for order in staged:
        approved = client.post(f"/api/v1/broker/orders/{order['id']}/approve")
        assert approved.status_code == 200, approved.text
    ids = {o["id"]: o for o in client.get("/api/v1/broker/orders").json()}
    a, b, c, d, e = (ids[o["id"]] for o in staged)
    assert [o["broker_order_id"] for o in (a, b, c, d, e)] == ["7001", "7002", "7003", "7004", "7005"]
    assert e["estimated_price"] is None and a["estimated_price"] == 30.0
    placed_before = len(gateway.placements())
    # A: filled through two executions (6 @ 30.10, 4 @ 30.225 -> avg 30.15): +50 bps against the
    # 30.00 arrival price (it would be -49.2 bps against the 30.50 limit).
    gateway.trades = [
        {"execution_id": "x1", "order_id": 7001, "symbol": "XIU", "side": "B", "size": 6, "price": 30.10,
         "commission": 1.0},
        {"execution_id": "x2", "order_ref": a["c_oid"], "symbol": "XIU", "side": "B", "size": 4,
         "price": 30.225, "commission": 0.5},
    ]
    gateway.open_orders = [
        # B: partial sell, 4 of 10 at 29.97 against a 30.00 arrival -> +10 bps.
        {"orderId": 7002, "status": "Submitted", "filledQuantity": 4, "avgPrice": "29.97", "side": "SELL"},
        # C: cancelled at IBKR with nothing filled.
        {"orderId": 7003, "status": "Cancelled", "filledQuantity": 0, "side": "BUY"},
        # D: filled with price improvement, 29.94 against a 30.00 arrival -> -20 bps.
        {"orderId": 7004, "status": "Filled", "filledQuantity": 10, "avgPrice": 29.94, "side": "BUY"},
        # E: filled at 30.30, but without an estimated_price there is nothing to measure against.
        {"orderId": 7005, "status": "Filled", "filledQuantity": 10, "avgPrice": 30.30, "side": "BUY"},
    ]
    response = client.post("/api/v1/broker/sync")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["updated_count"] == 5
    synced = {o["id"]: o for o in result["orders"]}
    a, b, c, d, e = (synced[o["id"]] for o in staged)
    assert (a["status"], a["filled_qty"], a["avg_fill_price"]) == ("filled", 10, pytest.approx(30.15))
    assert a["arrival_price"] == 30.0
    assert a["shortfall_bps"] == pytest.approx((30.15 - 30.0) / 30.0 * 1e4)
    assert a["shortfall_bps"] == pytest.approx(50.0) and a["shortfall_dollars"] == pytest.approx(1.5)
    assert a["commission"] == pytest.approx(1.5) and a["filled_at"]
    assert (b["status"], b["filled_qty"], b["broker_status"]) == ("partially_filled", 4, "Submitted")
    assert b["arrival_price"] == 30.0
    assert b["shortfall_bps"] == pytest.approx(10.0) and b["shortfall_dollars"] == pytest.approx(0.12)
    assert c["status"] == "cancelled" and c["shortfall_bps"] is None and c["cancelled_at"]
    assert d["status"] == "filled" and d["shortfall_bps"] == pytest.approx(-20.0)
    assert d["shortfall_dollars"] == pytest.approx(-0.6)
    assert (e["status"], e["filled_qty"], e["avg_fill_price"]) == ("filled", 10, pytest.approx(30.30))
    assert e["arrival_price"] is None and e["shortfall_bps"] is None and e["shortfall_dollars"] is None
    summary = result["execution_summary"]
    assert summary["fills_count"] == 3
    assert summary["avg_shortfall_bps"] == pytest.approx((50.0 + 10.0 - 20.0) / 3)
    assert summary["total_shortfall_dollars"] == pytest.approx(1.5 + 0.12 - 0.6)
    assert summary["total_commission"] == pytest.approx(1.5)
    assert summary["avg_predicted_impact_bps"] == pytest.approx(5.0)
    assert summary["slippage_drift_alert"] is False  # 13.3 bps is under max(15, 2 x 5)

    # B then fills badly: 10 @ 29.00 on a 30.00 sell is +333.3 bps, well over 2x the prediction.
    gateway.open_orders = [{"orderId": 7002, "status": "Filled", "filledQuantity": 10, "avgPrice": 29.0}]
    again = client.post("/api/v1/broker/sync").json()
    assert again["updated_count"] == 1
    b = {o["id"]: o for o in again["orders"]}[staged[1]["id"]]
    assert b["status"] == "filled" and b["shortfall_bps"] == pytest.approx(10000.0 / 30.0)
    summary = again["execution_summary"]
    assert summary["avg_shortfall_bps"] == pytest.approx((50.0 + 10000.0 / 30.0 - 20.0) / 3)
    assert summary["slippage_drift_alert"] is True
    # Syncing reads IBKR only: no order was placed, replied to or cancelled.
    assert len(gateway.placements()) == placed_before
    assert not any(m == "DELETE" for m, _, _ in gateway.calls)


def test_sync_with_offline_gateway_is_a_502(make_api):
    client, _gateway = make_api(FakeGateway(online=False))
    configure(client)
    assert client.post("/api/v1/broker/sync").status_code == 502


# --- Read-only assistant tool ------------------------------------------------------------------


def seed_orders(store, owner, at):
    today, yesterday = at.isoformat(), (at - timedelta(days=1)).isoformat()
    rows = [
        {"side": "BUY", "status": "submitted", "estimated_notional": 300.0, "submitted_at": today},
        {"side": "BUY", "status": "partially_filled", "estimated_notional": 200.0, "submitted_at": today,
         "shortfall_bps": 8.0},
        {"side": "SELL", "status": "filled", "estimated_notional": 900.0, "submitted_at": today,
         "shortfall_bps": 12.0},
        {"side": "BUY", "status": "filled", "estimated_notional": 700.0, "submitted_at": yesterday,
         "shortfall_bps": -2.0},
        {"side": "BUY", "status": "pending_approval", "estimated_notional": 100.0, "submitted_at": None},
        {"side": "BUY", "status": "pending_approval", "estimated_notional": 100.0, "submitted_at": None},
    ]
    for row in rows:
        store.create("broker_order", owner, {"symbol": "XIU.TO", "quantity": 1, **row})


def test_broker_readiness_facts_are_owner_scoped_and_deterministic():
    store = Store("sqlite://")
    broker_ibkr.update_config(store, "team", BrokerConfigUpdate(
        account_id=PAPER, max_order_notional=1500.0, max_daily_orders=5, max_daily_notional=1000.0))
    seed_orders(store, "team", AS_OF)
    store.create("broker_order", "other", {"side": "BUY", "status": "submitted", "estimated_notional": 999.0,
                                           "submitted_at": AS_OF.isoformat(), "shortfall_bps": 500.0})
    facts = broker_ibkr.readiness(store, "team", live_env_enabled=False, at=AS_OF)
    assert facts == {
        "as_of": AS_OF.isoformat(),
        "environment": "paper",
        "account_id": "DU****56",  # masked: the assistant never sees the account number
        "live_env_enabled": False,
        "kill_switch": False,
        "max_order_notional": 1500.0,
        "max_daily_orders": 5,
        "orders_today": 3,
        "remaining_daily_orders": 2,
        "max_daily_notional": 1000.0,
        "buy_notional_today": 500.0,
        "remaining_daily_buy_notional": 500.0,
        "pending_approvals_count": 2,
        "submitted_orders_count": 2,
        "filled_orders_count": 2,
        "awaiting_confirmation_count": 0,
        "unknown_orders_count": 0,
        "avg_shortfall_bps": pytest.approx((8.0 + 12.0 - 2.0) / 3),
    }
    assert broker_ibkr.readiness(store, "nobody", live_env_enabled=True, at=AS_OF)["orders_today"] == 0
    assert broker_ibkr.readiness(store, "nobody", live_env_enabled=True, at=AS_OF)["account_id"] is None


@pytest.mark.parametrize(
    "account, masked",
    [("DU123456", "DU****56"), ("U7654321", "U****21"), ("du1234567", "DU****67"), ("U12", "U****"),
     ("F1234567", "F****67"), (None, None), ("", None)],
)
def test_account_masking_shows_at_most_the_prefix_and_last_two_characters(account, masked):
    assert broker_ibkr.mask_account(account) == masked


class Ollama:
    """A fake Ollama: `streams` answer the main model in order."""

    def __init__(self, monkeypatch, streams):
        self.requests, self.streams = [], list(streams)
        monkeypatch.setattr(httpx, "stream", self.stream)
        monkeypatch.setattr(httpx, "post", self.post)

    def stream(self, method, url, **kwargs):
        self.requests.append(kwargs["json"])
        lines = self.streams.pop(0)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            def iter_lines(self):
                for chunk in lines:
                    yield json.dumps(chunk)

        return Response()

    def post(self, url, **kwargs):  # pragma: no cover - no specialist is expected here
        raise AssertionError("unexpected specialist request")


def test_broker_readiness_tool_is_read_only_and_never_contacts_ibkr(tmp_path, monkeypatch):
    assert "broker_readiness" in TOOL_SCHEMAS and BROKER_TOOLS == ("broker_readiness",)
    assert "Read-only" in TOOL_DESCRIPTIONS["broker_readiness"]
    offered = {t["function"]["name"]: t["function"] for t in LocalAgent.tool_definitions()}
    assert offered["broker_readiness"]["parameters"].get("properties", {}) == {}
    with pytest.raises(ValueError):
        TOOL_SCHEMAS["broker_readiness"].model_validate({"approve": True})

    def no_gateway(*_args, **_kwargs):
        raise AssertionError("broker_readiness must not contact the IBKR gateway")

    monkeypatch.setattr(IbkrClient, "_request", no_gateway)
    monkeypatch.setattr(httpx, "Client", no_gateway)
    store = Store("sqlite://")
    broker_ibkr.update_config(store, "team", BrokerConfigUpdate(account_id=PAPER, max_daily_orders=5,
                                                                max_daily_notional=1000.0))
    seed_orders(store, "team", datetime.now(timezone.utc))
    settings = replace(Settings(), runtime=tmp_path, llm_think=False)
    instance = LocalAgent(settings, store, Retrieval(tmp_path, "test"), lambda *_: {})
    tool_call = {"message": {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "broker_readiness", "arguments": {}}}]}, "done": True, **DONE}
    answer = {"message": {"role": "assistant", "content": "Two buys are pending your approval."},
              "done": True, **DONE}
    fake = Ollama(monkeypatch, [[tool_call], [answer]])
    before = {kind: len(store.list(kind, "team")) for kind in ("broker_order", "report", "broker_config")}
    result = instance.chat("team", Chat(message="How many IBKR orders can I still send today?"))
    assert [c["name"] for c in result["tools"]] == ["broker_readiness"]
    assert result["tools"][0]["read_only"] is True and not result["tools"][0].get("error")
    tool_messages = [m for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    output = json.loads(tool_messages[0]["content"])
    assert output["read_only"] is True and "not contacted" in output["note"]
    facts = output["facts"]
    assert facts["orders_today"] == 3 and facts["remaining_daily_orders"] == 2
    assert facts["buy_notional_today"] == 500.0 and facts["remaining_daily_buy_notional"] == 500.0
    assert facts["pending_approvals_count"] == 2 and facts["submitted_orders_count"] == 2
    assert facts["filled_orders_count"] == 2 and facts["account_id"] == "DU****56"
    assert PAPER not in json.dumps(fake.requests[1]["messages"])  # the raw account never reaches the model
    # Nothing was written: no order changed, no report saved, no settings touched.
    assert {kind: len(store.list(kind, "team")) for kind in before} == before
    assert sorted(o["status"] for o in store.list("broker_order", "team")) == sorted(
        ["submitted", "partially_filled", "filled", "filled", "pending_approval", "pending_approval"]
    )
