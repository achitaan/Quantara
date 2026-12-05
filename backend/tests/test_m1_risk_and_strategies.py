"""M1 lane 1: pre-trade risk gate, drawdown breaker and new research strategies."""

from copy import deepcopy
import json
import time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from quantara import market, quant_stats, risk_gate, simulation
from quantara.schemas import Backtest, Dataset, Optimize, RiskPolicy, Strategy

CAL = market.calendar()


def stamps(n, start="2022-01-03"):
    days = CAL.sessions_in_range(start, "2026-06-30")[:n]
    assert len(days) == n
    return [CAL.session_open(day).to_pydatetime() for day in days]


def build(paths, start="2022-01-03", volume=1e9):
    n = len(next(iter(paths.values())))
    rows = []
    for symbol, closes in paths.items():
        for ts, close in zip(stamps(n, start), closes):
            close = float(close)
            rows.append(
                dict(
                    timestamp=ts,
                    symbol=symbol,
                    open=close,
                    high=close * 1.001,
                    low=close * 0.999,
                    close=close,
                    volume=volume,
                )
            )
    return Dataset(name="m1", source="synthetic", coverage="test", bars=rows)


def random_walks(symbols, n, seed=7, drifts=None):
    rng = np.random.default_rng(seed)
    drifts = drifts or [0.0] * len(symbols)
    return {
        s: 100 * np.exp(np.cumsum(rng.normal(mu, 0.012, n)))
        for s, mu in zip(symbols, drifts)
    }


def costless(benchmark, **extra):
    return Backtest(
        dataset_id="d",
        strategy_id="s",
        slippage_bps=0,
        participation=1,
        benchmark=benchmark,
        **extra,
    )


def step_all(dataset, strategy, config, risk, mode="replay", upto=None, state=None):
    """Advance bar by bar like ``run`` and record the breaker after every bar."""
    frame = market.aligned_prices(dataset, strategy.symbols)
    grouped = simulation.groups(dataset)
    if state is None:
        state = simulation.initial_state(config.capital)
        state["equity"].append(
            {
                "timestamp": (pd.Timestamp(grouped[0][0]) - pd.Timedelta(days=1)).isoformat(),
                "equity": config.capital,
                "cash": config.capital,
            }
        )
    trail = []
    for ts, bars in grouped[:upto]:
        simulation.advance(
            state, ts, bars, frame, strategy, config, dataset.actions, risk=risk, mode=mode
        )
        trail.append(
            dict(
                breaker=state["risk"]["breaker_state"],
                drawdown=state["risk"]["drawdown"],
                holdings=dict(state["holdings"]),
            )
        )
    return state, trail


# --------------------------------------------------------------------------- schemas


def test_risk_policy_schema_and_new_strategy_fields():
    policy = RiskPolicy()
    assert policy.d_reduce < policy.d_halt and policy.replay_reset_policy == "none"
    with pytest.raises(ValidationError, match="d_reduce"):
        RiskPolicy(d_reduce=0.2, d_halt=0.1)
    with pytest.raises(ValidationError):
        RiskPolicy(max_weight=1.5)
    assert Backtest(dataset_id="d", strategy_id="s").risk_policy is None
    hashed = risk_gate.config_hash(policy)
    assert len(hashed) == 16 and hashed == risk_gate.config_hash(policy.model_dump())
    assert hashed != risk_gate.config_hash({"max_weight": 0.5})
    s = Strategy(name="m", type="momentum_12_1", symbols=["AAA", "BBB"], top_k=1)
    assert s.absolute_filter is False and s.target_vol == 0.12 and s.seed == 42
    Strategy(name="h", type="rebalance", method="hrp", symbols=["AAA", "BBB"])
    state = risk_gate.initial_risk_state(1000, policy)
    assert state["breaker_state"] == "normal" and state["halt_bars"] == 0
    assert state["risk_gate_version"] == risk_gate.RISK_GATE_VERSION
    assert state["reporting_hwm"] == state["breaker_hwm"] == 1000


def test_hrp_is_a_strategy_method_but_not_an_optimizer_method():
    with pytest.raises(ValidationError):
        Optimize.model_validate({"dataset_id": "d", "method": "hrp"})
    assert Optimize.model_validate({"dataset_id": "d", "method": "cvar"}).method == "cvar"
    strategy = Strategy(name="x", type="rebalance", symbols=["AAPL", "MSFT"], method="hrp")
    assert strategy.method == "hrp"


# --------------------------------------------------------------------------- parity


def legacy_advance(state, ts, bars, history, strategy, config, actions=()):
    """The engine's original advance() body: the risk=None path must equal it byte for byte."""
    if not simulation.execute(state, bars, ts, config, actions):
        return state
    weights = simulation.targets(history.loc[:ts, strategy.symbols], strategy, state)
    if weights is not None:
        simulation.submit_targets(state, bars, weights, strategy, ts)
    return state


@pytest.mark.parametrize(
    "strategy",
    [
        Strategy(name="sma", type="sma", symbols=["AAPL", "MSFT"]),
        Strategy(name="reb", type="rebalance", symbols=["AAPL", "MSFT"], rebalance_every=7),
        Strategy(name="rsi", type="rsi", symbols=["AAPL"], fast=3, slow=5, limit_offset_bps=20),
    ],
    ids=["sma", "rebalance", "rsi"],
)
def test_risk_none_path_is_byte_identical_and_restart_parity(strategy):
    d = market.fixture()
    c = Backtest(dataset_id="d", strategy_id="s", commission=0.5, participation=0.002)
    expected = simulation.run(d, strategy, c)
    assert "risk_gate_version" not in expected and "risk_summary" not in expected
    for key in ("risk", "decisions", "signal_target"):
        assert key not in expected["state"]
    frame = market.aligned_prices(d, strategy.symbols)
    grouped, _ = simulation.execution_groups(d, c)
    legacy = simulation.initial_state(c.capital)
    legacy["equity"].append(expected["state"]["equity"][0])
    for ts, bars in grouped:
        legacy_advance(legacy, ts, bars, frame.loc[:ts], strategy, c, d.actions)
    assert json.dumps(legacy, sort_keys=True) == json.dumps(
        expected["state"], sort_keys=True
    )
    account = dict(
        status="running",
        mode="replay",
        config=c.model_dump(mode="json"),
        state=simulation.initial_state(c.capital),
    )
    for batch in [1, 4, 29, 1000]:
        account = simulation.replay_step(json.loads(json.dumps(account)), d, strategy, batch)
    # JSON round trips may turn 100000.0 into 100000, so compare values, as the engine tests do.
    assert account["state"] == expected["state"]


def test_risk_policy_run_and_serialized_replay_restarts_match():
    d = market.fixture()
    s = Strategy(name="sma", type="sma", symbols=["AAPL", "MSFT"], fast=3, slow=8)
    policy = RiskPolicy(max_weight=0.4, rebalance_band=0.02, turnover_limit=0.6, d_reduce=0.03, d_halt=0.08)
    c = Backtest(dataset_id="d", strategy_id="s", commission=0.5, risk_policy=policy)
    expected = simulation.run(d, s, c)
    assert expected["risk_gate_version"] == risk_gate.RISK_GATE_VERSION
    assert expected["risk_config_hash"] == risk_gate.config_hash(policy)
    assert expected["risk_summary"]["breaker_state"] in ("normal", "reduce", "halt")
    assert expected["halted_in_backtest"] == (expected["risk_summary"]["breaker_state"] == "halt")
    assert len(expected["state"]["decisions"]) <= risk_gate.MAX_DECISIONS
    account = dict(
        status="running",
        mode="replay",
        config=c.model_dump(mode="json"),
        state=simulation.initial_state(c.capital),
    )
    for batch in [1, 3, 17, 1000]:
        account = simulation.replay_step(json.loads(json.dumps(account)), d, s, batch)
    assert account["replay_complete"]
    assert account["state"] == expected["state"]
    assert simulation.replay_step(account, d, s, 5)["state"] == account["state"]


# --------------------------------------------------------------------------- breaker


def test_buy_hold_reduce_shrinks_without_a_signal_and_recovers_with_hysteresis(monkeypatch):
    prices = [100, 100, 100, 99, 98, 97, 96, 95, 94, 95, 96, 97, 98, 99, 100, 101, 102, 103, 103]
    d = build({"AAA": prices})
    s = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    c = costless("AAA")
    policy = RiskPolicy(d_reduce=0.05, d_halt=0.10, reduce_scale=0.5, recover_ratio=0.5)
    raw = []
    original = simulation.targets

    def recording(*args, **kwargs):
        raw.append(original(*args, **kwargs))
        return raw[-1]

    monkeypatch.setattr(simulation, "targets", recording)
    state, trail = step_all(d, s, c, policy)
    full = trail[2]["holdings"]["AAA"]
    assert full == pytest.approx(1000)
    reduce_at = next(i for i, t in enumerate(trail) if t["breaker"] == "reduce")
    assert prices[reduce_at] == 95 and trail[reduce_at]["drawdown"] >= 0.05
    # buy_hold is silent after its first bar; the breaker alone de-risks.
    assert raw[reduce_at] is None
    assert trail[reduce_at + 1]["holdings"]["AAA"] == pytest.approx(full * 0.5)
    # Hysteresis: drawdown back under d_reduce but above recover_ratio * d_reduce stays reduced.
    held_back = [
        t for t in trail[reduce_at:] if t["breaker"] == "reduce" and t["drawdown"] < 0.05
    ]
    assert held_back and all(t["drawdown"] > 0.025 for t in held_back)
    normal_at = next(
        i for i, t in enumerate(trail) if i > reduce_at and t["breaker"] == "normal"
    )
    assert trail[normal_at]["drawdown"] <= 0.025 and raw[normal_at] is None
    assert trail[normal_at + 1]["holdings"]["AAA"] > 0.9 * full
    moves = [
        (x["from"], x["to"]) for x in state["decisions"] if x["action"] == "transition"
    ]
    assert moves == [("normal", "reduce"), ("reduce", "normal")]
    # The scaled target never makes the strategy re-emit (no churn on signal comparison).
    assert state["signal_target"] == {"AAA": 1.0}


def test_stale_bars_block_new_risk_and_fresh_data_resumes_the_signal():
    d = build({"AAA": [100, 100, 100, 100, 100]})
    s = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    c, policy = costless("AAA"), RiskPolicy()
    frame = market.aligned_prices(d, ["AAA"])
    state = simulation.initial_state(c.capital)
    grouped = simulation.groups(d)
    held = []
    for i, (ts, bars) in enumerate(grouped):
        simulation.advance(state, ts, bars, frame, s, c, risk=policy, stale=i in (1, 2))
        held.append(state["holdings"].get("AAA", 0))
    # The bar-0 buy is cancelled before the stale bar executes; nothing new while stale.
    assert held[:4] == [0, 0, 0, 0] and held[4] == pytest.approx(1000)
    assert [o["status"] for o in state["orders"]] == ["cancelled", "filled"]
    assert state["orders"][0]["cancel_reason"].startswith("Stale")
    assert "resync" not in state["risk"]


def test_scaled_gate_target_does_not_cause_signal_churn():
    full = market.aligned_prices(market.fixture(), ["AAPL"])["AAPL"]
    end = next(i for i in range(5, len(full)) if full.iloc[i - 1] > full.iloc[i - 3])
    frame = full.iloc[:end].to_frame()
    s = Strategy(name="m", type="momentum", symbols=["AAPL"], fast=2, slow=3)
    state = simulation.initial_state(1000)
    state["steps"] = 10
    signal = simulation.targets(frame, s, state)
    assert signal == {"AAPL": 1.0}
    # The book holds a reduce-scaled version of the same signal: nothing new to submit.
    state["signal_target"] = dict(signal)
    state["target"] = {k: v * 0.5 for k, v in signal.items()}
    assert simulation.targets(frame, s, state) is None
    # Without a gate the legacy comparison against the submitted target still applies.
    del state["signal_target"]
    assert simulation.targets(frame, s, state) == signal


def crash_dataset(extra=30):
    return build({"AAA": [100] * 4 + [88] + [88] * extra})


@pytest.mark.parametrize(
    "mode,reset_policy,expect",
    [
        ("forward", "cooldown_bars", "halt"),
        ("replay", "none", "halt"),
        ("replay", "cooldown_bars", "normal"),
    ],
)
def test_halt_flattens_and_only_replay_cooldown_self_clears(mode, reset_policy, expect):
    d = crash_dataset()
    s = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    policy = RiskPolicy(daily_loss_limit=0.5, replay_reset_policy=reset_policy, cooldown_bars=5)
    state, trail = step_all(d, s, costless("AAA"), policy, mode=mode)
    halt_at = next(i for i, t in enumerate(trail) if t["breaker"] == "halt")
    assert halt_at == 4
    assert trail[halt_at + 1]["holdings"]["AAA"] == pytest.approx(0, abs=1e-9)
    assert state["risk"]["breaker_state"] == expect
    assert state["risk"]["reporting_hwm"] == pytest.approx(100000)
    if expect == "halt":
        assert state["risk"]["halt_bars"] == len(trail) - 1 - halt_at
        assert state["holdings"]["AAA"] == pytest.approx(0, abs=1e-9)
    else:
        assert trail[halt_at + 5]["breaker"] == "normal"
        assert state["risk"]["resets"] == 1
        assert state["risk"]["breaker_hwm"] < state["risk"]["reporting_hwm"]
        # Rebased breaker re-enters the strategy's own target.
        assert state["holdings"]["AAA"] > 0


def test_backtest_reports_halt():
    d = crash_dataset(5)
    c = costless("AAA", risk_policy=RiskPolicy(daily_loss_limit=0.5))
    result = simulation.run(d, Strategy(name="hold", symbols=["AAA"]), c)
    assert result["halted_in_backtest"] is True
    assert result["risk_summary"]["reporting_hwm"] == pytest.approx(100000)


def test_reset_breaker_rebases_breaker_hwm_and_preserves_reporting_hwm():
    d = crash_dataset(10)
    s = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    policy = RiskPolicy(daily_loss_limit=0.5)
    state, _ = step_all(d, s, costless("AAA"), policy, mode="forward", upto=10)
    assert state["risk"]["breaker_state"] == "halt"
    account = {"risk_policy": policy.model_dump(mode="json"), "state": state, "stale": True}
    now = pd.Timestamp("2026-12-05T15:00Z").to_pydatetime()
    with pytest.raises(ValueError, match="stale"):
        risk_gate.reset_breaker(account, now)
    account["stale"] = False
    state["orders"].append(
        {"id": "x", "symbol": "AAA", "side": "buy", "quantity": 1, "remaining": 1,
         "limit": None, "submitted_at": state["last_timestamp"], "status": "pending"}
    )
    with pytest.raises(ValueError, match="buy"):
        risk_gate.reset_breaker(account, now)
    state["orders"].pop()
    with pytest.raises(ValueError, match="risk policy"):
        risk_gate.reset_breaker({"state": state}, now)
    equity = state["equity"][-1]["equity"]
    last_bar = state["last_timestamp"]
    assert last_bar
    audit = risk_gate.reset_breaker(account, now)
    assert audit["breaker_hwm"] == pytest.approx(equity) == pytest.approx(88000)
    assert audit["reporting_hwm"] == pytest.approx(100000)
    assert audit["resets"] == 1 and audit["reset_at"] == now.isoformat()
    assert state["risk"]["breaker_state"] == "normal"
    assert state["decisions"][-1]["action"] == "reset_breaker"
    # The wall-clock reset is anchored to the last executed bar for charts.
    assert state["decisions"][-1]["bar_timestamp"] == last_bar == state["last_timestamp"]
    assert state["decisions"][-1]["timestamp"] == now.isoformat()
    with pytest.raises(ValueError, match="not halted"):
        risk_gate.reset_breaker(account, now)
    # The next bar resumes the strategy's own target from the rebased high-water mark.
    step_all(d, s, costless("AAA"), policy, mode="forward", state=state)
    assert state["risk"]["breaker_state"] == "normal"
    assert state["holdings"]["AAA"] > 0
    assert state["risk"]["reporting_hwm"] == pytest.approx(100000)


# --------------------------------------------------------------------------- pre-execution gate

T0 = pd.Timestamp("2024-01-02T14:30Z")
T1 = pd.Timestamp("2024-01-03T14:30Z")


def bar(price, close=None):
    close = price if close is None else close
    return SimpleNamespace(open=price, high=price, low=price, close=close, volume=1e9)


def order(ident, symbol, side, quantity, status="pending"):
    return {
        "id": ident,
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "remaining": quantity,
        "limit": None,
        "submitted_at": T0.isoformat(),
        "status": status,
    }


def gate_state(breaker="normal", extra_buy=False):
    # Equity at previous closes: 60,000 cash + 200 A + 200 C at 100 = 100,000.
    state = simulation.initial_state(0)
    state.update(
        cash=60000.0,
        holdings={"A": 200.0, "C": 200.0},
        marks={"A": 100.0, "B": 100.0, "C": 100.0},
        last_timestamp=T0.isoformat(),
        steps=1,
    )
    state["orders"] = [
        order("buyA", "A", "buy", 150.0),
        order("buyB", "B", "buy", 300.0, status="partial"),
        order("sellC", "C", "sell", 200.0),
    ]
    if extra_buy:
        state["orders"].append(order("buyA2", "A", "buy", 100.0))
    if breaker != "normal":
        state["risk"] = risk_gate.initial_risk_state(100000, RiskPolicy())
        state["risk"]["breaker_state"] = breaker
    return state


# A crashed to 50 on the executing bar: valuing at that bar would hide the breach.
CRASH = {"A": bar(50.0), "B": bar(100.0), "C": bar(100.0)}


def statuses(state):
    return {o["id"]: o["status"] for o in state["orders"]}


def test_pre_gate_normal_mode_uses_previous_close_and_aggregate_pending_buys():
    policy = RiskPolicy(max_weight=0.4)
    state = gate_state()
    assert risk_gate.pre_execute_gate(state, CRASH, T1, policy) == []
    assert set(statuses(state).values()) == {"pending", "partial"}
    # Each A buy alone stays under 40 %, together they project 45 % at the previous close.
    state = gate_state(extra_buy=True)
    decisions = risk_gate.pre_execute_gate(state, CRASH, T1, policy)
    assert statuses(state) == {
        "buyA": "cancelled", "buyA2": "cancelled", "buyB": "partial", "sellC": "pending"
    }
    assert decisions and decisions[0]["symbols"] == ["A"]
    assert state["decisions"][-1]["stage"] == "pre_execute"


def test_pre_gate_reduce_mode_scales_caps():
    policy = RiskPolicy(max_weight=0.4, reduce_scale=0.5)
    state = gate_state("reduce")
    risk_gate.pre_execute_gate(state, CRASH, T1, policy)
    assert statuses(state) == {"buyA": "cancelled", "buyB": "cancelled", "sellC": "pending"}


@pytest.mark.parametrize(
    "policy",
    [RiskPolicy(gross_cap=0.6), RiskPolicy(turnover_limit=0.5)],
    ids=["gross_cap", "turnover_limit"],
)
def test_pre_gate_gross_and_turnover_cancel_buys_only(policy):
    state = gate_state()
    risk_gate.pre_execute_gate(state, CRASH, T1, policy)
    assert statuses(state) == {"buyA": "cancelled", "buyB": "cancelled", "sellC": "pending"}


@pytest.mark.parametrize("case", ["halt", "nan", "stale", "nonpositive"])
def test_pre_gate_cancels_all_buys_on_halt_invalid_bar_or_stale(case):
    state = gate_state("halt" if case == "halt" else "normal")
    bars = dict(CRASH)
    if case == "nan":
        bars["B"] = bar(100.0, close=float("nan"))
    if case == "nonpositive":
        bars["C"] = bar(0.0)
    decisions = risk_gate.pre_execute_gate(
        state, bars, T1, RiskPolicy(), stale=case == "stale"
    )
    assert statuses(state) == {"buyA": "cancelled", "buyB": "cancelled", "sellC": "pending"}
    assert decisions[0]["count"] == 2


def test_pre_gate_is_a_no_op_on_redelivered_bars():
    for at in (T0, T0 - pd.Timedelta(days=1)):
        state = gate_state("halt")
        before = deepcopy(state)
        assert risk_gate.pre_execute_gate(state, CRASH, at, RiskPolicy(), stale=True) == []
        assert state == before
    d = market.fixture()
    s = Strategy(name="sma", type="sma", symbols=["AAPL", "MSFT"], fast=3, slow=8)
    policy = RiskPolicy(max_weight=0.4)
    state, _ = step_all(d, s, Backtest(dataset_id="d", strategy_id="s"), policy, upto=40)
    before = deepcopy(state)
    frame = market.aligned_prices(d, s.symbols)
    for ts, bars in simulation.groups(d)[35:40]:
        assert simulation.advance(state, ts, bars, frame, s, Backtest(dataset_id="d", strategy_id="s"), risk=policy, stale=True) is False
    assert state == before


def test_cancel_pending_buys_never_touches_sells():
    state = gate_state()
    assert risk_gate.cancel_pending_buys(state, T1, "Feed outage") == 2
    assert statuses(state)["sellC"] == "pending"
    assert state["decisions"][-1]["reason"] == "Feed outage"
    assert risk_gate.cancel_pending_buys(state, T1, "again") == 0
    assert len(state["decisions"]) == 1


def test_decisions_are_capped():
    state = gate_state()
    for i in range(risk_gate.MAX_DECISIONS + 30):
        state["orders"].append(order(f"b{i}", "B", "buy", 1.0))
        risk_gate.cancel_pending_buys(state, T1, f"r{i}")
    assert len(state["decisions"]) == risk_gate.MAX_DECISIONS
    assert state["decisions"][-1]["reason"] == f"r{risk_gate.MAX_DECISIONS + 29}"


# --------------------------------------------------------------------------- band and turnover


def traded(state):
    return sum(f["quantity"] * f["price"] for f in state["fills"])


def test_rebalance_band_cuts_turnover_and_halt_exit_bypasses_band():
    d = build(random_walks(["AAA", "BBB"], 150, seed=3))
    s = Strategy(name="ew", type="rebalance", symbols=["AAA", "BBB"], rebalance_every=1)
    loose = dict(d_reduce=0.5, d_halt=0.9, daily_loss_limit=0.5)
    c = costless("AAA")
    base, _ = step_all(d, s, c, RiskPolicy(**loose))
    banded, _ = step_all(d, s, c, RiskPolicy(rebalance_band=0.05, **loose))
    entry = 100000  # Both enter close to fully invested; the rest is rebalancing turnover.
    assert traded(banded) - entry < 0.5 * (traded(base) - entry)
    assert traded(banded) > 0.5 * entry
    assert any(x["action"] in ("gate_skip", "gate_modified") for x in banded["decisions"])
    # The band alone would leave 20 % in the book; a halt is a mandatory full exit.
    crash = build({"AAA": [100, 100, 100, 85, 85, 85]})
    hold = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    state, trail = step_all(crash, hold, c, RiskPolicy(rebalance_band=0.2, daily_loss_limit=0.5))
    assert trail[2]["holdings"]["AAA"] == pytest.approx(800)
    assert trail[3]["breaker"] == "halt"
    assert state["holdings"]["AAA"] == pytest.approx(0, abs=1e-9)


def test_turnover_limit_scales_trades_but_not_reduce_derisking():
    d = build(random_walks(["AAA", "BBB", "CCC"], 60, seed=5))
    s = Strategy(name="rnd", type="random_control", symbols=["AAA", "BBB", "CCC"], rebalance_every=1)
    loose = dict(d_reduce=0.5, d_halt=0.9, daily_loss_limit=0.5)
    c = costless("AAA")
    limited, _ = step_all(d, s, c, RiskPolicy(turnover_limit=0.1, **loose))
    free, _ = step_all(d, s, c, RiskPolicy(**loose))
    assert traded(limited) < 0.5 * traded(free)
    prices = [100, 100, 100, 99, 98, 97, 96, 95, 95, 95]
    hold = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    state, trail = step_all(build({"AAA": prices}), hold, c, RiskPolicy(turnover_limit=0.01))
    # Entry is throttled to 1 % per bar, but a normal -> reduce transition is not.
    assert trail[2]["holdings"]["AAA"] < 20
    prices = [100] * 8 + [99, 98, 97, 96, 95, 94, 94]
    s = Strategy(name="ew", type="rebalance", symbols=["AAA"], rebalance_every=1)
    policy = RiskPolicy(turnover_limit=0.2, d_halt=0.2)
    state, trail = step_all(build({"AAA": prices}), s, c, policy)
    reduce_at = next(i for i, t in enumerate(trail) if t["breaker"] == "reduce")
    held = trail[reduce_at]["holdings"]["AAA"]
    equity = state["equity"][reduce_at + 1]["equity"]  # +1: the baseline row comes first.
    assert held * prices[reduce_at] / equity - 0.5 > 0.2  # More than the turnover limit.
    after = trail[reduce_at + 1]["holdings"]["AAA"]
    assert after == pytest.approx(0.5 * equity / prices[reduce_at], rel=1e-9)


# --------------------------------------------------------------------------- strategies

SYMBOLS = ["AAA", "BBB", "CCC", "DDD"]
NEW_STRATEGIES = [
    dict(type="rebalance", method="hrp"),
    dict(type="momentum_12_1"),
    dict(type="momentum_12_1", absolute_filter=True),
    dict(type="reversal_5d"),
    dict(type="tsmom"),
    dict(type="random_control"),
]
IDS = ["hrp", "momentum_12_1", "momentum_12_1_abs", "reversal_5d", "tsmom", "random_control"]


@pytest.fixture(scope="module")
def long_history():
    return build(
        random_walks(SYMBOLS, 300, seed=11, drifts=[0.0015, 0.0005, -0.0005, -0.0015])
    )


def perturbed(d, boundary):
    rng = np.random.default_rng(99)
    factors = {ts: rng.uniform(0.4, 2.5) for ts in sorted({b.timestamp for b in d.bars})}
    return d.model_copy(
        update={
            "bars": [
                b.model_copy(
                    update={
                        k: getattr(b, k) * factors[b.timestamp] * (1.3 if b.symbol == "DDD" else 1)
                        for k in ("open", "high", "low", "close")
                    }
                )
                if b.timestamp >= boundary
                else b
                for b in d.bars
            ]
        }
    )


@pytest.mark.parametrize(
    "risk",
    [
        None,
        RiskPolicy(
            max_weight=0.6,
            rebalance_band=0.01,
            d_reduce=0.06,
            d_halt=0.4,
            daily_loss_limit=0.1,
            replay_reset_policy="cooldown_bars",
            cooldown_bars=10,
        ),
    ],
    ids=["plain", "gated"],
)
@pytest.mark.parametrize("spec", NEW_STRATEGIES, ids=IDS)
def test_new_strategies_have_no_lookahead(long_history, spec, risk):
    d = long_history
    sessions = sorted({b.timestamp for b in d.bars})
    boundary = sessions[285]
    altered = perturbed(d, boundary)
    s = Strategy(name="x", symbols=SYMBOLS, rebalance_every=5, top_k=2, **spec)
    c = Backtest(dataset_id="d", strategy_id="s", benchmark="AAA", risk_policy=risk)
    a, b = simulation.run(d, s, c), simulation.run(altered, s, c)

    def before(result):
        return [
            (o["id"], o["symbol"], o["side"], o["quantity"], o["limit"])
            for o in result["state"]["orders"]
            if pd.Timestamp(o["submitted_at"]) < boundary
        ], [f for f in result["state"]["fills"] if pd.Timestamp(f["timestamp"]) < boundary]

    orders, fills = before(a)
    assert before(b) == (orders, fills)
    assert orders and fills
    # Momentum and trend need a year of history; they must still trade before the boundary.
    assert any(
        pd.Timestamp(o["submitted_at"]) >= sessions[252]
        for o in a["state"]["orders"]
        if pd.Timestamp(o["submitted_at"]) < boundary
    )
    # The perturbation is real: later orders differ.
    assert a["state"]["orders"] != b["state"]["orders"]
    # Signal level: identical targets from truncated history at every scheduled step before t.
    frame, other = (market.aligned_prices(x, SYMBOLS) for x in (d, altered))
    for i in range(255, 285, 5):
        state = simulation.initial_state(1000)
        state["steps"] = i + 1
        ts = sessions[i]
        assert simulation.targets(frame.loc[:ts], s, state) == simulation.targets(
            other.loc[:ts], s, state
        )


def test_strategy_targets_match_definitions(long_history):
    frame = market.aligned_prices(long_history, SYMBOLS)
    state = simulation.initial_state(1000)
    state["steps"] = 1
    p = frame.to_numpy()
    trend = p[-22] / p[-252] - 1
    mom = simulation.targets(frame, Strategy(name="m", type="momentum_12_1", symbols=SYMBOLS, top_k=2), state)
    top = [SYMBOLS[i] for i in np.argsort(-trend)[:2]]
    assert mom == {s: (0.5 if s in top else 0.0) for s in SYMBOLS}
    strict = Strategy(name="m", type="momentum_12_1", symbols=SYMBOLS, top_k=3, absolute_filter=True)
    weights = simulation.targets(frame, strict, state)
    for i, s in enumerate(SYMBOLS):
        expected = 1 / 3 if s in [SYMBOLS[j] for j in np.argsort(-trend)[:3]] and trend[i] > 0 else 0.0
        assert weights[s] == pytest.approx(expected)
    assert sum(weights.values()) <= 1 + 1e-12
    five = p[-1] / p[-6] - 1
    rev = simulation.targets(frame, Strategy(name="r", type="reversal_5d", symbols=SYMBOLS), state)
    assert {s for s, w in rev.items() if w} == {SYMBOLS[i] for i in np.argsort(five)[:2]}
    tsmom = Strategy(name="t", type="tsmom", symbols=SYMBOLS, target_vol=0.05)
    ts = simulation.targets(frame, tsmom, state)
    n = len(SYMBOLS)
    assert all(0 <= w <= min(1.0, 2.0 / n) + 1e-12 for w in ts.values())
    assert all((ts[s] > 0) == (trend[i] > 0) for i, s in enumerate(SYMBOLS))
    assert sum(ts.values()) <= 1 + 1e-12
    assert tsmom_ex_ante_vol(p, ts) <= 0.05 + 1e-6
    hrp = simulation.targets(frame, Strategy(name="h", type="rebalance", method="hrp", symbols=SYMBOLS), state)
    assert sum(hrp.values()) == pytest.approx(1) and all(w > 0 for w in hrp.values())
    rnd = Strategy(name="c", type="random_control", symbols=SYMBOLS, seed=3)
    one, two = simulation.targets(frame, rnd, state), simulation.targets(frame, rnd, state)
    assert one == two and sum(one.values()) == pytest.approx(1)
    assert one != simulation.targets(frame, rnd.model_copy(update={"seed": 4}), state)
    short = frame.iloc[:200]
    assert simulation.targets(short, Strategy(name="m", type="momentum_12_1", symbols=SYMBOLS), state) is None
    assert simulation.targets(short, Strategy(name="t", type="tsmom", symbols=SYMBOLS), state) is None
    state["steps"] = 2
    assert simulation.targets(frame, Strategy(name="r", type="reversal_5d", symbols=SYMBOLS, rebalance_every=5), state) is None


def tsmom_ex_ante_vol(prices, weights):
    """Independent ex-ante volatility: 60-day sample covariance shrunk 80/20 to EWMA variances."""
    returns = np.diff(prices, axis=0) / prices[:-1]
    ewma = np.array([quant_stats._ewma_vol(returns[:, i], 20) for i in range(prices.shape[1])])
    cov = 0.8 * np.cov(returns[-60:].T, ddof=1) * 252.0 + 0.2 * np.diag(ewma**2)
    w = np.array(list(weights.values()))
    return float(np.sqrt(max(0.0, w @ cov @ w)))


def trending(vols, n=300, seed=5, drift=0.002):
    """Independent (uncorrelated) up-trending random walks with the given annual volatilities."""
    rng = np.random.default_rng(seed)
    return {
        f"T{i}": 100 * np.exp(np.cumsum(rng.normal(drift, v / np.sqrt(252), n)))
        for i, v in enumerate(vols)
    }


def test_tsmom_targets_portfolio_volatility_so_diversification_deploys_capital():
    d = build(trending([0.20] * 4))
    symbols = sorted({b.symbol for b in d.bars})
    frame = market.aligned_prices(d, symbols)
    p = frame.to_numpy()
    assert (p[-22] / p[-252] - 1 > 0).all()
    state = simulation.initial_state(1000)
    state["steps"] = 1
    weights = simulation.targets(frame, Strategy(name="t", type="tsmom", symbols=symbols, target_vol=0.12), state)
    returns = np.diff(p, axis=0) / p[:-1]
    # The old per-sleeve rule: (1/n) * min(1, target_vol / vol_i), about 4 * 0.25 * 0.6 = 0.60.
    old = sum(0.25 * min(1.0, 0.12 / quant_stats._ewma_vol(returns[:, i], 20)) for i in range(4))
    total = sum(weights.values())
    assert 0.45 < old < 0.75
    assert total > old + 0.2 and total > 0.8 and total <= 1 + 1e-12
    assert all(0 < w <= 0.5 + 1e-12 for w in weights.values())
    assert tsmom_ex_ante_vol(p, weights) <= 0.12 + 1e-6


def test_tsmom_caps_a_lone_trending_asset_and_holds_cash_without_a_trend():
    paths = trending([0.05, 0.20, 0.20, 0.20])
    for symbol in ("T1", "T2", "T3"):
        paths[symbol] = paths[symbol][::-1].copy()  # falling: negative 12-1 trend
    d = build(paths)
    symbols = sorted(paths)
    frame = market.aligned_prices(d, symbols)
    state = simulation.initial_state(1000)
    state["steps"] = 1
    s = Strategy(name="t", type="tsmom", symbols=symbols, target_vol=0.12)
    weights = simulation.targets(frame, s, state)
    # A 5%-vol asset alone would be levered to 100%; the per-asset cap keeps it at 2 / n.
    assert weights["T0"] == pytest.approx(0.5)
    assert all(weights[x] == 0.0 for x in ("T1", "T2", "T3"))
    falling = build({k: v[::-1].copy() if k == "T0" else v for k, v in paths.items()})
    flat = simulation.targets(market.aligned_prices(falling, symbols), s, state)
    assert flat == {x: 0.0 for x in symbols}


# --------------------------------------------------------------------------- idle-cash yield


def flat_dataset(n=12, price=100.0):
    return build({"AAA": [price] * n})


def test_zero_cash_yield_leaves_the_state_byte_identical():
    d = market.fixture()
    s = Strategy(name="sma", type="sma", symbols=["AAPL", "MSFT"], fast=3, slow=8)
    base = Backtest(dataset_id="d", strategy_id="s", commission=0.5)
    explicit = Backtest(dataset_id="d", strategy_id="s", commission=0.5, cash_yield=0.0)
    assert base.cash_yield == 0.0
    a, b = simulation.run(d, s, base), simulation.run(d, s, explicit)
    assert "cash_interest" not in a["state"] and "cash_interest" not in b["state"]
    assert json.dumps(a["state"], sort_keys=True) == json.dumps(b["state"], sort_keys=True)
    with pytest.raises(ValidationError):
        Backtest(dataset_id="d", strategy_id="s", cash_yield=0.3)
    with pytest.raises(ValidationError):
        Backtest(dataset_id="d", strategy_id="s", cash_yield=-0.01)


def test_cash_yield_accrues_exact_calendar_interest_on_idle_cash_in_run_and_replay():
    d = flat_dataset(15)
    # Momentum needs a year of history, so this account stays entirely in cash.
    s = Strategy(name="m", type="momentum_12_1", symbols=["AAA"])
    c = costless("AAA", cash_yield=0.04)
    result = simulation.run(d, s, c)
    rows = result["state"]["equity"]
    assert not result["state"]["fills"]
    expected, previous = float(c.capital), None
    for row in rows[1:]:
        stamp = pd.Timestamp(row["timestamp"])
        if previous is not None:
            days = min(30.0, (stamp - previous).total_seconds() / 86400.0)
            expected += expected * 0.04 * days / 365.0
        previous = stamp
        assert row["cash"] == pytest.approx(expected, rel=1e-12)
        assert row["equity"] == pytest.approx(expected, rel=1e-12)
    span = (pd.Timestamp(rows[-1]["timestamp"]) - pd.Timestamp(rows[1]["timestamp"])).days
    assert result["state"]["cash_interest"] == pytest.approx(expected - c.capital, rel=1e-12)
    assert result["state"]["cash_interest"] > c.capital * 0.04 * span / 365.0 - 1e-6
    account = dict(
        status="running",
        mode="replay",
        config=c.model_dump(mode="json"),
        state=simulation.initial_state(c.capital),
    )
    for batch in [1, 3, 1000]:
        account = simulation.replay_step(json.loads(json.dumps(account)), d, s, batch)
    assert account["replay_complete"] and account["state"] == result["state"]
    totals = [
        simulation.run(d, s, costless("AAA", cash_yield=y))["metrics"]["total_return"]
        for y in (0.0, 0.02, 0.04)
    ]
    assert totals[0] == pytest.approx(0.0) and totals[0] < totals[1] < totals[2]


def test_cash_yield_is_capped_across_long_data_gaps():
    d = flat_dataset(3)
    grouped = simulation.groups(d)
    state = simulation.initial_state(1000.0)
    ts, bars = grouped[1]
    state["last_timestamp"] = (ts - pd.Timedelta(days=100)).isoformat()
    simulation.execute(state, bars, ts, costless("AAA", cash_yield=0.05))
    assert state["cash_interest"] == pytest.approx(1000.0 * 0.05 * 30 / 365, rel=1e-12)
    assert state["cash"] == pytest.approx(1000.0 + state["cash_interest"], rel=1e-12)


def test_cash_yield_lifts_a_halted_book_monotonically():
    d = crash_dataset(20)
    s = Strategy(name="hold", type="buy_hold", symbols=["AAA"])
    policy = RiskPolicy(daily_loss_limit=0.5)
    runs = [
        simulation.run(d, s, costless("AAA", risk_policy=policy, cash_yield=y))
        for y in (0.0, 0.03, 0.06)
    ]
    assert all(r["halted_in_backtest"] for r in runs)
    assert all(r["state"]["holdings"]["AAA"] == pytest.approx(0, abs=1e-9) for r in runs)
    totals = [r["metrics"]["total_return"] for r in runs]
    assert totals[0] < totals[1] < totals[2]
    assert "cash_interest" not in runs[0]["state"]
    assert runs[2]["state"]["cash_interest"] > runs[1]["state"]["cash_interest"] > 0


# --------------------------------------------------------------------------- performance


def test_one_year_ten_symbol_gated_replay_is_fast():
    symbols = [f"S{i}" for i in range(9)] + ["SPY"]
    d = build(random_walks(symbols, 252, seed=21))
    s = Strategy(name="hrp", type="rebalance", method="hrp", symbols=symbols, rebalance_every=5)
    policy = RiskPolicy(max_weight=0.3, rebalance_band=0.01, turnover_limit=0.5)
    c = Backtest(dataset_id="d", strategy_id="s", risk_policy=policy)
    account = dict(
        status="running",
        mode="replay",
        config=c.model_dump(mode="json"),
        state=simulation.initial_state(c.capital),
    )
    started = time.perf_counter()
    result = simulation.replay_step(account, d, s, 1000)
    elapsed = time.perf_counter() - started
    assert result["replay_complete"] and result["state"]["steps"] == 252
    assert result["state"]["fills"]
    assert elapsed < 1.5, f"replay took {elapsed:.2f}s"


def test_halt_flatten_uses_market_sells_even_when_strategy_sets_limit_offset():
    # Steadily falling series after entry: a passive above-market limit sell would never fill,
    # so mandatory halt exits must submit market sells (limit=None) and flatten on the next bar.
    closes = [100.0, 100.0, 100.0, 96.0, 91.0, 88.0, 85.0, 82.0]
    d = build({"AAA": closes, "SPY": closes})
    s = Strategy(name="bh-lim", type="buy_hold", symbols=["AAA"], limit_offset_bps=50.0)
    policy = RiskPolicy(d_reduce=0.03, d_halt=0.08, daily_loss_limit=0.07, flatten_on_halt=True)
    result = simulation.run(d, s, Backtest(dataset_id="d", strategy_id="s", risk_policy=policy))
    assert result["halted_in_backtest"] is True
    # Entry filled, then halt flatten filled immediately at market (no remaining position).
    sells = [o for o in result["state"]["orders"] if o["side"] == "sell"]
    assert sells and all(o["limit"] is None for o in sells)
    assert result["state"]["holdings"].get("AAA", 0.0) == pytest.approx(0.0, abs=1e-6)


def test_turnover_limit_never_throttles_mandatory_cap_trim_sells():
    # Holding drifted to 0.70 while max_weight is 0.50; turnover_limit=0.05 must NOT block the
    # mandatory -0.20 sell back down to 0.50, while throttling discretionary moves beyond the cap.
    d = build({"AAA": [100.0, 100.0, 100.0], "BBB": [100.0, 100.0, 100.0], "SPY": [100.0, 100.0, 100.0]})
    grouped = simulation.groups(d)
    ts, bars = grouped[1]
    state = simulation.initial_state(100000.0)
    state["cash"] = 30000.0
    state["holdings"] = {"AAA": 700.0, "BBB": 0.0}  # 70% AAA, 30% cash
    state["equity"] = [{"timestamp": grouped[0][0].isoformat(), "equity": 100000.0}]
    policy = RiskPolicy(max_weight=0.50, gross_cap=1.0, turnover_limit=0.05)
    gated, _ = risk_gate.post_bar_gate(
        state, bars, ts, {"AAA": 0.30, "BBB": 0.50}, policy, mode="replay"
    )
    assert gated is not None
    # Mandatory trim down to 0.50 completed in full (never stuck above max_weight).
    assert gated["AAA"] <= 0.50 + 1e-9
    # Discretionary move beyond the mandatory trim is capped to remaining turnover budget (0).
    assert gated["AAA"] == pytest.approx(0.50, abs=1e-6)
    assert gated["BBB"] == pytest.approx(0.0, abs=1e-6)
