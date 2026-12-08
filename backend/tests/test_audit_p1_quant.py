"""Audit P1: Almgren (2005) nonlinear impact, the cancel-exempt operator kill switch,
condition-number-aware HRP / shrunk-GMV allocation and the Kronos release-date rule."""

from copy import deepcopy
from dataclasses import replace
import json
import math
import os
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from quantara import forecast_lab, market, quant_stats, risk_gate, simulation
from quantara.api import create_app
from quantara.config import Settings
from quantara.schemas import (
    AdaptiveAllocationRequest,
    Backtest,
    BotEvalRequest,
    Dataset,
    ExperimentRequest,
    ForecastCompareRequest,
    KillSwitchRequest,
    RiskPolicy,
    Strategy,
)
from quantara.timeline import Entry, stable_key

OWNER = "demo"
CAL = market.calendar()


def stamps(n, start="2022-01-03"):
    days = CAL.sessions_in_range(start, "2026-06-30")[:n]
    assert len(days) == n
    return [CAL.session_open(day).to_pydatetime() for day in days]


def build(paths, volumes=None, start="2022-01-03"):
    """Daily bars whose open is the previous close times a small gap, so fills differ from closes."""
    n = len(next(iter(paths.values())))
    rows = []
    for symbol, closes in paths.items():
        vols = volumes[symbol] if volumes else [1e6] * n
        for i, (ts, close) in enumerate(zip(stamps(n, start), closes)):
            close = float(close)
            open_ = float(closes[i - 1]) * 1.001 if i else close
            rows.append(
                dict(
                    timestamp=ts,
                    symbol=symbol,
                    open=open_,
                    high=max(open_, close) * 1.002,
                    low=min(open_, close) * 0.998,
                    close=close,
                    volume=float(vols[i]),
                )
            )
    return Dataset(name="p1", source="synthetic", coverage="test", bars=rows)


def walks(symbols, n, seed=3, sigma=0.012):
    rng = np.random.default_rng(seed)
    return {s: 100 * np.exp(np.cumsum(rng.normal(0.0, sigma, n))) for s in symbols}


def config(**extra):
    values = dict(dataset_id="d", strategy_id="s", benchmark="AAA", participation=1.0)
    return Backtest(**{**values, **extra})


# --------------------------------------------------------------------------- Almgren impact


def drive(dataset, cfg, order_at, weights, symbols=("AAA",), upto=None):
    """Execute bars; submit ``weights`` once after bar ``order_at`` (fills on the next open)."""
    strategy = Strategy(name="probe", type="buy_hold", symbols=list(symbols))
    state = simulation.initial_state(cfg.capital)
    for i, (ts, bars) in enumerate(simulation.groups(dataset)[:upto]):
        simulation.execute(state, bars, ts, cfg, dataset.actions)
        if i == order_at:
            simulation.submit_targets(state, bars, weights, strategy, ts)
    return state


def test_schemas_default_to_fixed_and_validate_impact_model():
    assert Backtest(dataset_id="d", strategy_id="s").impact_model == "fixed"
    assert BotEvalRequest(dataset_id="d", strategy_id="s").impact_model == "fixed"
    assert ExperimentRequest(
        name="xx", hypothesis="hypothesis", dataset_id="d", strategy_id="s"
    ).impact_model == "fixed"
    assert Backtest(dataset_id="d", strategy_id="s", impact_model="almgren").impact_model == "almgren"
    with pytest.raises(ValidationError):
        Backtest(dataset_id="d", strategy_id="s", impact_model="square_root")
    assert simulation.ENGINE_VERSION == 2


def test_fixed_impact_is_the_legacy_engine_and_adds_no_state():
    n = 40
    data = build(walks(["AAA", "BBB"], n), {"AAA": [8e5] * n, "BBB": [6e5] * n})
    strategy = Strategy(
        name="eq", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"], rebalance_every=1
    )
    default = config(slippage_bps=7, spread_bps=3, commission=1.0)
    explicit = config(slippage_bps=7, spread_bps=3, commission=1.0, impact_model="fixed")
    a = simulation.run(data, strategy, default)
    b = simulation.run(data, strategy, explicit)
    assert json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)
    state = a["state"]
    assert "_impact_hist" not in state and "kill_resync" not in state
    assert all("impact_bps" not in fill for fill in state["fills"])
    assert "impact_model" not in a and a["execution_assumptions"] == simulation.EXECUTION_ASSUMPTIONS
    # Legacy oracle: open times (1 +/- (slippage + spread / 2)), nothing else.
    opens = {(b.timestamp.isoformat(), b.symbol): b.open for b in data.bars}
    for fill in state["fills"]:
        sign = 1 if fill["side"] == "buy" else -1
        expected = opens[(fill["timestamp"], fill["symbol"])] * (1 + sign * (7 + 3 / 2) / 10000)
        assert fill["price"] == pytest.approx(expected, rel=1e-15)
    # A legacy config object without the new attribute behaves identically.
    legacy = SimpleNamespace(**{k: getattr(default, k) for k in ("slippage_bps", "spread_bps", "participation", "commission", "cash_yield")})
    s1, s2 = simulation.initial_state(100_000), simulation.initial_state(100_000)
    for i, (ts, bars) in enumerate(simulation.groups(data)):
        simulation.execute(s1, bars, ts, default)
        simulation.execute(s2, bars, ts, legacy)
        if i == 3:
            for s in (s1, s2):
                simulation.submit_targets(s, bars, {"AAA": 0.6, "BBB": 0.3}, strategy, ts)
    assert s1 == s2 and s1["fills"]


def almgren_expected(open_, quantity, sigma, adv, slippage_bps, spread_bps, sign=1):
    q = quantity / max(adv, 1.0)
    permanent_half = 0.5 * 0.314 * sigma * q
    temporary = 0.142 * sigma * q**0.6
    total = min(0.10, spread_bps / 20000 + slippage_bps / 10000 + permanent_half + temporary)
    return open_ * (1 + sign * total), (permanent_half + temporary) * 10000


@pytest.mark.parametrize("capital", [100_000, 10_000_000])
def test_almgren_fill_matches_the_hand_computed_oracle(capital):
    n, fill_at = 32, 25
    closes = walks(["AAA"], n, seed=9)["AAA"]
    volumes = [1e6 * (1 + 0.5 * math.sin(i)) for i in range(n)]
    data = build({"AAA": closes}, {"AAA": volumes})
    cfg = config(capital=capital, slippage_bps=5, spread_bps=2, impact_model="almgren")
    state = drive(data, cfg, fill_at - 1, {"AAA": 0.5})
    fill = next(f for f in state["fills"])
    assert fill["timestamp"] == simulation.groups(data)[fill_at][0].isoformat()
    # Strictly earlier bars only: the last 21 closes and 20 volumes before the fill bar.
    prior = np.asarray(closes[fill_at - 21 : fill_at], dtype=float)
    sigma = max(0.005, float(np.std(prior[1:] / prior[:-1] - 1, ddof=1)))
    adv = float(np.mean(volumes[fill_at - 20 : fill_at]))
    open_ = float(closes[fill_at - 1]) * 1.001
    price, impact = almgren_expected(open_, fill["quantity"], sigma, adv, 5, 2)
    assert fill["price"] == pytest.approx(price, rel=1e-12)
    assert fill["impact_bps"] == pytest.approx(impact, rel=1e-12)
    assert fill["slippage_cost"] == pytest.approx(abs(price - open_) * fill["quantity"], rel=1e-12)
    # The fill is the whole order: half the capital at the signal bar's close.
    assert fill["quantity"] == pytest.approx(0.5 * capital / closes[fill_at - 1], rel=1e-12)
    assert set(state["_impact_hist"]["AAA"]) == {"closes", "volumes"}
    assert len(state["_impact_hist"]["AAA"]["closes"]) == 21


def test_almgren_impact_grows_nonlinearly_with_order_size():
    n = 32
    closes = walks(["AAA"], n, seed=9)["AAA"]
    data = build({"AAA": closes}, {"AAA": [1e6] * n})
    fills = {}
    for capital in (100_000, 10_000_000):
        cfg = config(capital=capital, slippage_bps=5, spread_bps=2, impact_model="almgren")
        fills[capital] = drive(data, cfg, 24, {"AAA": 0.5})["fills"][0]
    small, big = fills[100_000], fills[10_000_000]
    assert big["impact_bps"] > small["impact_bps"] > 0
    assert big["price"] > small["price"]
    # 100x the shares: the temporary term grows by 100^0.6, less than proportionally per share.
    ratio = big["impact_bps"] / small["impact_bps"]
    assert 100**0.6 * 0.99 < ratio < 100
    # Few prior bars: sigma falls back to the 1.5% default and ADV to the current bar's volume.
    early = drive(data, config(capital=100_000, slippage_bps=0, impact_model="almgren"), 0, {"AAA": 0.5})
    first = early["fills"][0]
    open_ = float(closes[0]) * 1.001
    price, impact = almgren_expected(open_, first["quantity"], 0.015, 1e6, 0, 0)
    assert first["price"] == pytest.approx(price, rel=1e-12)
    assert first["impact_bps"] == pytest.approx(impact, rel=1e-12)


def test_almgren_sells_pay_impact_and_the_ten_percent_cap_binds():
    n = 30
    closes = walks(["AAA"], n, seed=5)["AAA"]
    # A thin trailing ADV, then a liquid fill bar: the order is ~180x ADV.
    data = build({"AAA": closes}, {"AAA": [500.0] * 25 + [1e7] * 5})
    cfg = config(capital=10_000_000, slippage_bps=0, impact_model="almgren")
    state = drive(data, cfg, 24, {"AAA": 0.9}, upto=26)
    buy = state["fills"][0]
    bar_open = float(closes[24]) * 1.001
    assert buy["quantity"] / 500.0 > 100
    assert buy["price"] == pytest.approx(bar_open * 1.10, rel=1e-12)  # capped at 10% one-way
    assert buy["impact_bps"] > 1000
    strategy = Strategy(name="probe", type="buy_hold", symbols=["AAA"])
    groups = simulation.groups(data)
    ts, bars = groups[26]
    assert simulation.execute(state, bars, ts, cfg)
    simulation.submit_targets(state, bars, {"AAA": 0.0}, strategy, ts)
    ts, bars = groups[27]
    assert simulation.execute(state, bars, ts, cfg)
    sell = [f for f in state["fills"] if f["side"] == "sell"][0]
    assert sell["price"] < bars["AAA"].open and sell["impact_bps"] > 0


def test_almgren_fills_never_read_the_current_close_or_later_bars():
    n, cut = 60, 35
    paths = walks(["AAA", "BBB"], n, seed=21)
    volumes = {s: [1e5 * (1 + 0.3 * math.cos(i + k)) for i in range(n)] for k, s in enumerate(paths)}
    strategy = Strategy(
        name="eq", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"], rebalance_every=1
    )
    cfg = config(capital=5_000_000, slippage_bps=3, spread_bps=1, impact_model="almgren")
    base = simulation.run(build(paths, volumes), strategy, cfg)
    cutoff = simulation.groups(build(paths, volumes))[cut][0].isoformat()

    def upto(result, stamp):
        return [f for f in result["state"]["fills"] if f["timestamp"] <= stamp]

    # Rewrite every bar after the cut: closes, opens and volumes.
    future = {s: np.r_[p[: cut + 1], p[cut + 1 :] * np.linspace(0.6, 1.8, n - cut - 1)] for s, p in paths.items()}
    future_vol = {s: v[: cut + 1] + [x * 7 for x in v[cut + 1 :]] for s, v in volumes.items()}
    changed = simulation.run(build(future, future_vol), strategy, cfg)
    assert upto(base, cutoff) and upto(base, cutoff) == upto(changed, cutoff)
    assert base["state"]["fills"] != changed["state"]["fills"]
    # Changing only the executing bar's close (and volume upwards) leaves its fills unchanged.
    data = build(paths, volumes)
    shocked = []
    for bar in data.bars:
        if bar.timestamp.isoformat() == cutoff:
            bar = bar.model_copy(update={"close": bar.close * 1.3, "high": bar.high * 1.3, "volume": bar.volume * 5})
        shocked.append(bar)
    shocked = data.model_copy(update={"bars": shocked})
    other = simulation.run(shocked, strategy, cfg)
    assert upto(base, cutoff) == upto(other, cutoff)
    assert base["impact_model"] == "almgren" and base["impact_summary"]["fills"] == len(base["state"]["fills"])


def test_bot_eval_threads_the_impact_model():
    from quantara import bot_eval

    n = 40
    data = build(walks(["AAA", "BBB"], n, seed=4), {"AAA": [2e4] * n, "BBB": [2e4] * n})
    strategy = Strategy(name="eq", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"], rebalance_every=5)
    common = dict(dataset_id="d", strategy_id="s", benchmark="AAA", participation=1.0, capital=5_000_000, include_baselines=False)
    fixed = bot_eval.evaluate(data, strategy, BotEvalRequest(**common))
    almgren = bot_eval.evaluate(data, strategy, BotEvalRequest(**common, impact_model="almgren"))
    assert fixed["costs"]["impact_model"] == "fixed" and almgren["costs"]["impact_model"] == "almgren"
    assert almgren["target"] != fixed["target"]


def test_submit_targets_never_appends_a_duplicate_open_order_id():
    data = build(walks(["AAA", "BBB"], 5), None)
    strategy = Strategy(name="eq", type="buy_hold", symbols=["AAA", "BBB"])
    state = simulation.initial_state(100_000)
    ts, bars = simulation.groups(data)[0]
    simulation.execute(state, bars, ts, config())
    simulation.submit_targets(state, bars, {"AAA": 0.5, "BBB": 0.5}, strategy, ts)
    simulation.submit_targets(state, bars, {"AAA": 0.3, "BBB": 0.5}, strategy, ts)
    ids = [o["id"] for o in state["orders"]]
    assert len(ids) == len(set(ids)) == 2
    aaa = next(o for o in state["orders"] if o["symbol"] == "AAA")
    assert aaa["status"] == "pending"
    assert aaa["quantity"] == pytest.approx(0.3 * 100_000 / bars["AAA"].close)


# --------------------------------------------------------------------------- kill switch (engine)


def calm(n=40, seed=8):
    return build(walks(["AAA", "BBB"], n, seed=seed, sigma=0.002), None)


LOOSE = RiskPolicy(d_reduce=0.5, d_halt=0.9, daily_loss_limit=0.9)
EQUAL = Strategy(name="eq", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"], rebalance_every=1)


def seed_orders(state, stamp, sell_symbol="AAA", buy_symbol="BBB"):
    """Cancel open orders, then queue one pending sell (half of a holding) and one pending buy."""
    for order in state["orders"]:
        if order["status"] in ("pending", "partial"):
            order["status"] = "cancelled"
    half = state["holdings"][sell_symbol] / 2
    sell = {"id": "seed-sell", "symbol": sell_symbol, "side": "sell", "quantity": half,
            "remaining": half, "limit": None, "submitted_at": stamp, "status": "pending"}
    buy = {"id": "seed-buy", "symbol": buy_symbol, "side": "buy", "quantity": 10.0, "remaining": 10.0,
           "limit": None, "submitted_at": stamp, "status": "pending"}
    state["orders"] += [sell, buy]
    return sell, buy


@pytest.mark.parametrize("risk", [None, LOOSE], ids=["no_policy", "risk_policy"])
def test_killed_engine_fills_pending_sells_and_blocks_every_buy(risk):
    data = calm()
    frame = market.aligned_prices(data, EQUAL.symbols)
    groups = simulation.groups(data)
    cfg = config()
    state = simulation.initial_state(cfg.capital)
    for ts, bars in groups[:5]:
        simulation.advance(state, ts, bars, frame, EQUAL, cfg, risk=risk)
    sell, buy = seed_orders(state, state["last_timestamp"])
    fills_before = len(state["fills"])
    for ts, bars in groups[5:9]:
        simulation.advance(state, ts, bars, frame, EQUAL, cfg, risk=risk, kill_switch=True)
    by_id = {o["id"]: o for o in state["orders"]}
    assert by_id["seed-buy"]["status"] == "cancelled"
    assert "kill switch" in by_id["seed-buy"]["cancel_reason"].lower()
    assert by_id["seed-sell"]["status"] == "filled"
    new_fills = state["fills"][fills_before:]
    assert any(f["order_id"] == "seed-sell" for f in new_fills)
    assert all(f["side"] == "sell" for f in new_fills)
    killed_stamps = {ts.isoformat() for ts, _ in groups[5:9]}
    assert all(o["side"] == "sell" for o in state["orders"] if o["submitted_at"] in killed_stamps)
    assert not risk_gate._open_buys(state)
    if risk is not None:
        actions = {d["action"] for d in state["decisions"]}
        assert {"cancel_buys", "kill_switch_block"} <= actions
    # Released: the strategy's underweight AAA is bought back.
    ts, bars = groups[9]
    simulation.advance(state, ts, bars, frame, EQUAL, cfg, risk=risk)
    assert any(o["side"] == "buy" and o["submitted_at"] == ts.isoformat() for o in state["orders"])
    ts, bars = groups[10]
    simulation.advance(state, ts, bars, frame, EQUAL, cfg, risk=risk)
    assert any(f["side"] == "buy" and f["timestamp"] == ts.isoformat() for f in state["fills"])


def test_kill_switch_released_resumes_a_signal_strategy_without_a_risk_policy():
    data = calm(60, seed=2)
    frame = market.aligned_prices(data, ["AAA", "BBB"])
    groups = simulation.groups(data)
    strategy = Strategy(name="bh", type="buy_hold", symbols=["AAA", "BBB"])
    cfg = config()
    state = simulation.initial_state(cfg.capital)
    ts, bars = groups[0]
    simulation.advance(state, ts, bars, frame, strategy, cfg, kill_switch=True)  # signal on step 1
    assert state["orders"] == [] and state["target"]
    ts, bars = groups[1]
    simulation.advance(state, ts, bars, frame, strategy, cfg)
    assert {o["side"] for o in state["orders"]} == {"buy"}
    assert "kill_resync" not in state


def test_pre_and_post_gates_are_cancel_exempt_for_sells():
    data = calm()
    groups = simulation.groups(data)
    cfg = config()
    state = simulation.initial_state(cfg.capital)
    frame = market.aligned_prices(data, EQUAL.symbols)
    for ts, bars in groups[:4]:
        simulation.advance(state, ts, bars, frame, EQUAL, cfg, risk=LOOSE)
    seed_orders(state, state["last_timestamp"])
    ts, bars = groups[4]
    decisions = risk_gate.pre_execute_gate(state, bars, ts, LOOSE, kill_switch=True)
    assert decisions and decisions[0]["order_ids"] == ["seed-buy"]
    assert next(o for o in state["orders"] if o["id"] == "seed-sell")["status"] == "pending"
    simulation.execute(state, bars, ts, cfg)
    weights, decided = risk_gate.post_bar_gate(state, bars, ts, {"AAA": 0.5, "BBB": 0.5}, LOOSE, kill_switch=True)
    current = {s: q * bars[s].close / simulation.equity(state, bars) for s, q in state["holdings"].items()}
    if weights is not None:
        assert all(weights[s] <= current.get(s, 0.0) + 1e-12 for s in weights)
    assert any(d["action"] == "kill_switch_block" for d in decided)
    assert state["risk"]["resync"] is True


# --------------------------------------------------------------------------- kill switch (HTTP)


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def ws(tmp_path):
    settings = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "p1.db"))
    with TestClient(create_app(settings)) as client:
        login(client)
        yield client, client.app.state.store


def wait(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(600):
        job = client.get("/api/v1/jobs/" + identifier).json()
        if job["status"] in ("complete", "failed", "cancelled"):
            return job
        time.sleep(0.03)
    pytest.fail("Job timeout")


def replay_account(client, store, risk):
    dataset = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    strategy = client.post(
        "/api/v1/strategies",
        json={"name": "Equal", "type": "rebalance", "method": "equal_weight",
              "symbols": ["AAPL", "MSFT"], "rebalance_every": 1},
    ).json()
    body = {"name": "Killable", "mode": "replay", "feed": "yahoo",
            "config": {"dataset_id": dataset, "strategy_id": strategy["id"], "benchmark": "SPY"}}
    if risk:
        body["risk_policy"] = LOOSE.model_dump(mode="json")
    created = client.post("/api/v1/paper-accounts", json=body)
    assert created.status_code == 200, created.text
    identifier = created.json()["id"]
    assert client.post(f"/api/v1/paper-accounts/{identifier}/control", json={"action": "start"}).status_code == 200
    return identifier


def step(client, identifier, bars=1):
    return client.app.state.services.execute("paper_step", {"paper_id": identifier, "bars": bars}, OWNER)


def kill_entries(store, identifier):
    with store.sessions() as session:
        rows = session.scalars(select(Entry).where(Entry.owner == OWNER, Entry.role == "watch")).all()
    return [r for r in rows if (r.meta or {}).get("operation") == "paper_kill_switch"
            and r.meta.get("paper_id") == identifier]


@pytest.mark.parametrize("risk", [False, True], ids=["no_policy", "risk_policy"])
def test_kill_switch_endpoint_cancels_buys_keeps_sells_and_resumes(ws, risk):
    client, store = ws
    identifier = replay_account(client, store, risk)
    step(client, identifier, 3)
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        seed_orders(saved["state"], saved["state"]["last_timestamp"], "AAPL", "MSFT")
    path = f"/api/v1/paper-accounts/{identifier}/kill-switch"
    response = client.post(path, json={"active": True, "reason": "Desk review"})
    assert response.status_code == 200, response.text
    account = response.json()
    assert account["kill_switch"] is True and account["kill_switch_reason"] == "Desk review"
    orders = {o["id"]: o for o in account["state"]["orders"]}
    assert orders["seed-buy"]["status"] == "cancelled"
    assert orders["seed-buy"]["cancel_reason"] == "Kill switch: Desk review"
    assert orders["seed-sell"]["status"] == "pending"
    entries = kill_entries(store, identifier)
    assert len(entries) == 1 and entries[0].role == "watch"
    assert entries[0].key == stable_key(OWNER, "paper_kill_switch", identifier, "True", account["kill_switch_at"])
    assert entries[0].meta["buys_cancelled"] == 1

    before = len(account["state"]["fills"])
    stepped = step(client, identifier, 2)
    fills = stepped["state"]["fills"][before:]
    assert any(f["order_id"] == "seed-sell" for f in fills)
    assert all(f["side"] == "sell" for f in fills)
    assert not [o for o in stepped["state"]["orders"] if o["side"] == "buy" and o["status"] in ("pending", "partial")]

    released = client.post(path, json={"active": False})
    assert released.status_code == 200
    assert released.json()["kill_switch"] is False and released.json()["kill_switch_reason"] is None
    assert len(kill_entries(store, identifier)) == 2
    resumed = step(client, identifier, 1)
    last = resumed["state"]["last_timestamp"]
    assert any(o["side"] == "buy" and o["submitted_at"] == last for o in resumed["state"]["orders"])


def test_kill_switch_is_owner_scoped_and_validated(ws):
    client, store = ws
    foreign = store.create("paper", "someone-else", {"name": "Theirs", "state": {"orders": []}, "status": "running"})
    path = f"/api/v1/paper-accounts/{foreign['id']}/kill-switch"
    assert client.post(path, json={"active": True}).status_code == 404
    assert store.get("paper", foreign["id"], "someone-else").get("kill_switch") is None
    identifier = replay_account(client, store, False)
    own = f"/api/v1/paper-accounts/{identifier}/kill-switch"
    assert client.post(own, json={"active": True, "reason": ""}).status_code == 422
    assert client.post(own, json={"active": True, "extra": 1}).status_code == 422
    assert KillSwitchRequest(active=True).reason == "Operator kill switch"
    client.cookies.clear()
    assert client.post(path, json={"active": True}).status_code == 401


# --------------------------------------------------------------------------- adaptive allocation


def correlated(n, seed, rho=0.0, sigma=0.01, k=3):
    rng = np.random.default_rng(seed)
    common = rng.normal(0, sigma, n)
    returns = [math.sqrt(rho) * common + math.sqrt(1 - rho) * rng.normal(0, sigma * (1 + 0.3 * i), n) for i in range(k)]
    return {f"A{i}": 100 * np.cumprod(1 + r) for i, r in enumerate(returns)}


def check_weights(weights):
    values = np.array(list(weights.values()))
    assert (values >= -1e-12).all() and values.sum() == pytest.approx(1.0, abs=1e-9)


def test_deep_well_conditioned_sample_selects_shrunk_gmv():
    data = build(correlated(400, seed=1), None)
    result = quant_stats.adaptive_allocation(data)
    assert result["t_over_n"] >= 60 and result["condition_number"] < 50
    assert result["recommended_method"] == "shrunk_gmv"
    assert result["recommended_weights"] == result["shrunk_gmv_weights"]
    for key in ("recommended_weights", "hrp_weights", "shrunk_gmv_weights"):
        check_weights(result[key])
    assert result["hrp_weights"] == quant_stats.hrp_allocation(data)["weights"]
    assert result["observations"] == 399 and result["symbols"] == ["A0", "A1", "A2"]
    assert result["dataset_version"] == market.version(data)
    assert result["statistical_takeaways"] and result["assumptions"] and result["limitations"]
    json.dumps(result, allow_nan=False)


def test_shrunk_gmv_matches_the_two_asset_closed_form():
    data = build(correlated(300, seed=6, k=2), None)
    result = quant_stats.adaptive_allocation(data)
    returns = market.daily_prices(market.aligned_prices(data, ["A0", "A1"])).pct_change().dropna().to_numpy()
    centered = returns - returns.mean(axis=0)
    sample, target, delta = quant_stats._ledoit_wolf(centered)
    c = delta * target + (1 - delta) * sample
    w0 = (c[1, 1] - c[0, 1]) / (c[0, 0] + c[1, 1] - 2 * c[0, 1])
    assert 0 < w0 < 1
    assert result["shrunk_gmv_weights"]["A0"] == pytest.approx(w0, abs=1e-6)
    raw = np.cov(returns.T, ddof=1)
    eig = np.linalg.eigvalsh(raw)
    assert result["condition_number"] == pytest.approx(eig.max() / eig.min(), rel=1e-9)


def test_short_or_ill_conditioned_samples_select_hrp():
    short = quant_stats.adaptive_allocation(build(correlated(40, seed=2), None))
    assert short["t_over_n"] < 60 and short["recommended_method"] == "hrp"
    assert short["recommended_weights"] == short["hrp_weights"]
    near_collinear = quant_stats.adaptive_allocation(build(correlated(400, seed=3, rho=0.995), None))
    assert near_collinear["t_over_n"] >= 60 and near_collinear["condition_number"] > 50
    assert near_collinear["recommended_method"] == "hrp"
    for result in (short, near_collinear):
        for key in ("recommended_weights", "hrp_weights", "shrunk_gmv_weights"):
            check_weights(result[key])
    # The thresholds are the caller's: a permissive rule flips the deep collinear case.
    loose = quant_stats.adaptive_allocation(
        build(correlated(400, seed=3, rho=0.995), None), condition_threshold=1e6
    )
    assert loose["recommended_method"] == "shrunk_gmv"
    with pytest.raises(ValueError):
        quant_stats.adaptive_allocation(build(correlated(40, seed=2), None), ["A0"])


def test_condition_number_uses_a_relative_eigenvalue_floor():
    prices = correlated(400, seed=4)
    prices["A3"] = prices["A0"] * 1.0000000001  # an exact duplicate in returns: singular covariance
    result = quant_stats.adaptive_allocation(build(prices, None))
    returns = market.daily_prices(
        market.aligned_prices(build(prices, None), ["A0", "A1", "A2", "A3"])
    ).pct_change().dropna().to_numpy()
    eig = np.linalg.eigvalsh(np.cov(returns.T, ddof=1))
    floor = max(1e-18, 1e-12 * eig.max())
    assert eig.min() < floor  # numerically singular, so the floor decides
    assert result["condition_number"] == pytest.approx(eig.max() / floor, rel=1e-9)
    assert math.isfinite(result["condition_number"]) and result["condition_number"] <= 1e12 * (1 + 1e-9)
    assert result["recommended_method"] == "hrp"
    json.dumps(result, allow_nan=False)


def test_unconverged_shrunk_gmv_falls_back_to_hrp(monkeypatch):
    data = build(correlated(400, seed=1), None)
    assert quant_stats.adaptive_allocation(data)["recommended_method"] == "shrunk_gmv"

    def stalled(cov):
        n = len(cov)
        return np.full(n, 1.0 / n), False

    monkeypatch.setattr(quant_stats, "_long_only_gmv", stalled)
    result = quant_stats.adaptive_allocation(data)
    assert result["gmv_converged"] is False
    assert result["recommended_method"] == "hrp"
    assert result["recommended_weights"] == result["hrp_weights"]
    assert "did not converge" in result["statistical_takeaways"][0]
    check_weights(result["recommended_weights"])


def test_adaptive_allocation_endpoint_saves_a_report(ws):
    client, store = ws
    dataset = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    route = "/api/v1/quant/adaptive-allocation"
    job = wait(client, client.post(route, json={"dataset_id": dataset, "symbols": ["AAPL", "MSFT", "SPY"]}))
    assert job["status"] == "complete", job
    result = job["result"]
    assert result["recommended_method"] in ("hrp", "shrunk_gmv")
    assert result["dataset_id"] == dataset and result["dataset_version"] == market.version(market.fixture())
    check_weights(result["recommended_weights"])
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == "adaptive_allocation"
    direct = quant_stats.adaptive_allocation(market.fixture(), ["AAPL", "MSFT", "SPY"])
    assert result["recommended_method"] == direct["recommended_method"]
    assert client.post(route, json={"dataset_id": dataset, "condition_threshold": 0}).status_code == 422
    assert client.post(route, json={"dataset_id": dataset, "min_ratio_tn": 6000}).status_code == 422
    assert AdaptiveAllocationRequest(dataset_id="d").condition_threshold == 50.0


# --------------------------------------------------------------------------- Kronos release date


def prices(n=200, seed=11):
    rng = np.random.default_rng(seed)
    return 100 * np.cumprod(1 + rng.normal(0.0003, 0.01, n))


def series(start):
    days = pd.bdate_range(start, periods=200, tz="UTC")
    return Dataset(
        name="k", source="fixture:forecast", coverage="synthetic",
        bars=[dict(timestamp=d.to_pydatetime(), symbol="AAA", open=float(v), high=float(v), low=float(v),
                   close=float(v), volume=1000) for v, d in zip(prices(), days)],
    )


class FlatKronos:
    def predict(self, history_df, horizon):
        return {"mu": 0.0, "lower": -0.02, "upper": 0.02}


def kronos(start, adapter=None):
    req = ForecastCompareRequest(dataset_id="d", symbol="AAA", include_kronos=True)
    return forecast_lab.compare_forecasts(series(start), req, kronos_adapter=adapter)["kronos"]


def test_kronos_release_date_rule(monkeypatch):
    monkeypatch.delenv("KRONOS_REPO", raising=False)
    assert forecast_lab.KRONOS_RELEASE_DATE == "2025-08-02"
    # Origins start 60 bars in: a 2024-06 start puts the first origin in early September 2024.
    shadow = kronos("2024-06-10")
    assert "2024-07-01" <= shadow["first_origin"] < "2025-08-02"
    assert shadow["release_date_warning"] is True
    assert shadow["release_date_note"] == (
        "Evaluation starts after pretraining cutoff (2024-06-30) but before public release "
        "(2025-08-02); prefer post-2025-08-02 bars to rule out selection shadow."
    )
    assert kronos("2024-06-10", FlatKronos())["release_date_warning"] is True
    clean = kronos("2025-06-09", FlatKronos())
    assert clean["first_origin"] >= "2025-08-02" and clean["status"] == "ok"
    assert clean["release_date_warning"] is False and "release_date_note" not in clean
    blocked = kronos("2024-01-02")
    assert blocked["status"] == "blocked_pretraining_cutoff" and "release_date_warning" not in blocked
