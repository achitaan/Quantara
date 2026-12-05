"""M2b: costed baseline and walk-forward evaluation harness (read-only)."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from quantara import bot_eval, simulation
from quantara.api import create_app
from quantara.config import Settings
from quantara.schemas import BotEvalRequest, Strategy

from test_m1_risk_and_strategies import build, random_walks

OWNER = "demo"
SYMBOLS = ["AAA", "BBB", "CCC"]
BACKEND = Path(__file__).resolve().parents[1]


def dataset(n=300, seed=11):
    paths = random_walks(
        SYMBOLS + ["SPY"], n, seed=seed, drifts=[0.0006, 0.0003, 0.0, 0.0004]
    )
    return build(paths)


def target_strategy(**extra):
    return Strategy(
        name="target", type="rebalance", method="equal_weight", symbols=SYMBOLS, **extra
    )


def request(**extra):
    return BotEvalRequest(dataset_id="d", strategy_id="s", **extra)


# --------------------------------------------------------------------------- pure statistics


def test_top_5_day_profit_share_flags_a_lottery_ticket_edge():
    rng = np.random.default_rng(3)
    returns = rng.normal(0.0, 0.0004, 250)
    returns[[20, 70, 120, 170, 220]] += 0.04
    equity = pd.Series(100_000 * np.cumprod(1 + returns))
    share, basis = bot_eval.top_day_profit_share(equity, 5)
    assert basis == "net_pnl" and share > 0.8
    steady = pd.Series(
        100_000 * np.cumprod(1 + np.full(250, 0.0008) + rng.normal(0, 0.0001, 250))
    )
    assert bot_eval.top_day_profit_share(steady, 5)[0] < 0.1
    assert bot_eval.top_day_profit_share(pd.Series([100.0, 90.0, 80.0]), 5) == (
        None,
        None,
    )


def test_turnover_and_break_even_cost_oracles():
    # 200k traded on 100k average equity over half a year is 4x annualized.
    turnover = bot_eval.annualized_turnover(200_000, 100_000, 126)
    assert turnover == pytest.approx(4.0)
    # (12% - 2%) of excess return spread over 4x turnover is 250 bps per traded dollar.
    assert bot_eval.break_even_cost_bps(0.12, turnover) == pytest.approx(250.0)
    assert bot_eval.break_even_cost_bps(0.12, 0.0) is None
    assert bot_eval.break_even_cost_bps(0.015, turnover) is None
    assert bot_eval.annualized_turnover(0, 100_000, 0) == 0.0


def test_deflated_sharpe_strictly_falls_as_trials_grow():
    values = [
        bot_eval.deflated_sharpe(0.08, 500, -0.2, 4.5, n)["dsr"] for n in range(1, 101)
    ]
    assert all(0.0 <= v <= 1.0 for v in values)
    assert all(a > b for a, b in zip(values, values[1:]))
    assert bot_eval.deflated_sharpe(0.08, 500, -0.2, 4.5, 7)["trial_count_used"] == 7
    assert bot_eval.deflated_sharpe(0.08, 500, 0, 3, 0)["trial_count_used"] == 1
    flat = bot_eval.deflated_sharpe_from_returns(np.zeros(50), 3)
    assert flat["dsr"] is None and flat["status"] == "insufficient_sample"


def test_pbo_is_gated_on_configs_and_history_and_otherwise_a_probability():
    rng = np.random.default_rng(5)
    few = rng.normal(0, 0.01, (400, 3))
    assert bot_eval.cscv_pbo(few) == {
        "status": "insufficient_sample",
        "pbo": None,
        "reason": few_reason(3),
    }
    single = bot_eval.cscv_pbo(rng.normal(0, 0.01, 400))
    assert single["status"] == "insufficient_sample" and single["pbo"] is None
    short = bot_eval.cscv_pbo(rng.normal(0, 0.01, (150, 5)))
    assert short["status"] == "insufficient_sample" and short["pbo"] is None
    noise = bot_eval.cscv_pbo(rng.normal(0, 0.01, (220, 5)))
    assert noise["status"] == "ok" and 0.0 <= noise["pbo"] <= 1.0
    assert (
        noise["n_blocks"] >= 8
        and noise["block_bars"] >= 20
        and noise["n_combinations"] >= 70
    )
    # One configuration that is genuinely best everywhere is not overfit.
    skilled = rng.normal(0, 0.005, (240, 4))
    skilled[:, 0] += 0.01
    assert bot_eval.cscv_pbo(skilled)["pbo"] == 0.0


def few_reason(n):
    return f"CSCV needs at least 4 candidate configurations; have {n}."


def test_purged_walk_forward_separates_train_and_test_and_stitches_oos():
    rng = np.random.default_rng(9)
    n = 200
    a = rng.normal(0, 0.002, n) + np.where(np.arange(n) < 100, 0.01, -0.01)
    b = rng.normal(0, 0.002, n) + np.where(np.arange(n) < 100, -0.01, 0.01)
    index = pd.date_range("2023-01-02", periods=n, freq="B", tz="UTC")
    frame = pd.DataFrame({0: a, 1: b}, index=index)
    # Garbage inside the purge gap must not influence the selection.
    frame.iloc[70:80, 1] = 0.5
    summary, stitched = bot_eval.walk_forward_select(
        frame, purge_bars=5, embargo_bars=5
    )
    assert summary["status"] == "ok"
    folds = summary["folds"]
    assert len(folds) == 3
    assert all(
        f["selected_config"] == 0 for f in folds
    )  # train-only: config 0 wins the past
    for fold in folds:
        assert fold["test_start_index"] - fold["train_end_index"] == 10
        assert fold["purged_gap_bars"] == 10
        assert fold["train_end_index"] <= fold["test_start_index"] - 10
        assert pd.Timestamp(fold["train_end"]) < pd.Timestamp(fold["test_start"])
    for left, right in zip(folds, folds[1:]):
        assert (
            left["test_end_index"] == right["test_start_index"]
        )  # contiguous, disjoint
        assert left["train_end_index"] < right["train_end_index"]
    assert stitched.index.is_unique and stitched.index.is_monotonic_increasing
    assert (
        len(stitched)
        == summary["oos_observations"]
        == folds[-1]["test_end_index"] - folds[0]["test_start_index"]
    )
    expected = pd.concat(
        [frame.iloc[f["test_start_index"] : f["test_end_index"], 0] for f in folds]
    )
    pd.testing.assert_series_equal(stitched, expected, check_names=False)
    assert summary["stitched_oos"]["observations"] == len(stitched)
    # Config 0 collapsed after day 100, so the honest stitched Sharpe is poor.
    assert folds[-1]["test_sharpe"] < 0 < folds[0]["train_sharpe"]
    short = bot_eval.walk_forward_select(frame.iloc[:60], 5, 5)[0]
    assert short["status"] == "insufficient_sample"


def test_paired_block_bootstrap_is_deterministic_and_dependence_aware():
    rng = np.random.default_rng(1)
    index = pd.date_range("2023-01-02", periods=400, freq="B", tz="UTC")
    base = pd.Series(rng.normal(0.0002, 0.01, 400), index=index)
    better = base + 0.0025 + pd.Series(rng.normal(0, 0.001, 400), index=index)
    result = bot_eval.paired_sharpe_bootstrap(better, base)
    assert (
        result["status"] == "ok" and result["resamples"] == 400 and result["seed"] == 42
    )
    assert result["block_length"] == max(2, min(10, round(400 ** (1 / 3))))
    low, high = result["ci_95"]
    assert low <= result["diff_sharpe"] <= high and result["beats_baseline_95pct"] is (
        low > 0
    )
    assert result["diff_sharpe"] > 0 and result["beats_baseline_95pct"] is True
    assert result == bot_eval.paired_sharpe_bootstrap(better, base)
    same = bot_eval.paired_sharpe_bootstrap(base, base)
    assert same["diff_sharpe"] == 0 and same["beats_baseline_95pct"] is False
    worse = bot_eval.paired_sharpe_bootstrap(base - 0.003, base)
    assert worse["diff_sharpe"] < 0 and worse["beats_baseline_95pct"] is False
    assert (
        bot_eval.paired_sharpe_bootstrap(base[:10], base[:10])["status"]
        == "insufficient_sample"
    )


# --------------------------------------------------------------------------- engine glue


def test_every_baseline_runs_through_the_same_costed_engine(monkeypatch):
    data, strategy = dataset(), target_strategy()
    configs, original = [], simulation.run

    def spy(dataset, strat, config, *args, **kwargs):
        configs.append((strat.name, config.model_dump(mode="json")))
        return original(dataset, strat, config, *args, **kwargs)

    monkeypatch.setattr(simulation, "run", spy)
    levels = [(0, 0, 0), (5, 2, 1), (25, 10, 5)]
    finals = []
    for slippage, spread, commission in levels:
        configs.clear()
        result = bot_eval.evaluate(
            data,
            strategy,
            request(
                slippage_bps=slippage,
                spread_bps=spread,
                commission=commission,
                participation=1,
            ),
        )
        names = {name for name, _ in configs}
        assert {
            "target",
            "baseline:buy_hold",
            "baseline:equal_weight",
            "baseline:hrp",
            "baseline:min_volatility",
            "baseline:momentum_12_1",
            "baseline:tsmom",
            "baseline:reversal_5d",
            "baseline:random_control",
        } <= names
        assert len({json.dumps(config, sort_keys=True) for _, config in configs}) == 1
        costs = configs[0][1]
        assert (costs["slippage_bps"], costs["spread_bps"], costs["commission"]) == (
            slippage,
            spread,
            commission,
        )
        assert (
            result["skipped_baselines"] == []
            and result["baselines"]["reversal_5d"]["baseline_only"] is True
        )
        finals.append(
            {
                "target": result["target"]["total_return"],
                **{k: v["total_return"] for k, v in result["baselines"].items()},
            }
        )
    for name in finals[0]:
        assert finals[0][name] >= finals[1][name] >= finals[2][name], name
    for name in ("target", "buy_hold", "equal_weight"):
        assert finals[0][name] > finals[1][name] > finals[2][name], name


def test_short_history_and_single_symbol_baselines_are_skipped_not_crashed():
    paths = random_walks(["AAA", "SPY"], 120, seed=2)
    data = build(paths)
    strategy = Strategy(name="solo", type="buy_hold", symbols=["AAA"])
    result = bot_eval.evaluate(data, strategy, request(participation=1))
    skipped = {s["name"]: s["reason"] for s in result["skipped_baselines"]}
    assert set(skipped) == {"min_volatility", "hrp", "momentum_12_1", "tsmom"}
    assert "two symbols" in skipped["hrp"] and "252" in skipped["tsmom"]
    assert set(result["baselines"]) == {
        "buy_hold",
        "equal_weight",
        "reversal_5d",
        "random_control",
    }
    assert result["overfitting"]["pbo"]["pbo"] is None
    assert result["walk_forward_selection"]["status"] == "not_requested"
    assert result["trial_count_used"] == 1
    assert (
        bot_eval.evaluate(data, strategy, request(include_baselines=False))["baselines"]
        == {}
    )


def test_evaluate_reports_overfitting_safeguards_and_json_safe_provenance():
    data, strategy = dataset(), target_strategy()
    grid = [{"rebalance_every": n} for n in (5, 10, 20, 40)]
    result = bot_eval.evaluate(
        data,
        strategy,
        request(parameter_grid=grid, purge_bars=3, embargo_bars=2),
        prior_trials=6,
    )
    json.dumps(result, allow_nan=False)
    over = result["overfitting"]
    assert over["trial_count_used"] == result["trial_count_used"] == 6 + 1 + 4
    assert (over["existing_backtest_trials"], over["current_eval_trials"]) == (6, 5)
    assert 0.0 <= over["deflated_sharpe"]["dsr"] <= 1.0
    assert over["pbo"]["status"] == "ok" and 0.0 <= over["pbo"]["pbo"] <= 1.0
    walk = result["walk_forward_selection"]
    assert walk["status"] == "ok" and all(
        f["purged_gap_bars"] == 5 for f in walk["folds"]
    )
    assert set(result["paired_comparisons"]) == {"equal_weight", "buy_hold"}
    for comparison in result["paired_comparisons"].values():
        assert comparison["status"] == "ok" and len(comparison["ci_95"]) == 2
    target = result["target"]
    for key in (
        "total_return",
        "cagr",
        "annualized_return",
        "volatility",
        "sharpe",
        "sharpe_se",
        "sharpe_ci_95",
        "sortino",
        "max_drawdown",
        "observations",
        "annualized_turnover",
        "break_even_cost_bps",
        "top_5_day_profit_share",
        "halted_in_backtest",
    ):
        assert key in target
    assert (
        result["dataset_version"]
        and result["engine_version"] == simulation.ENGINE_VERSION
    )
    assert result["risk_gate_version"] == 1 and result["seed"] == 42
    assert (
        result["statistical_takeaways"]
        and result["assumptions"]
        and result["limitations"]
    )
    with pytest.raises(ValueError, match="symbols"):
        bot_eval.evaluate(
            data, strategy, request(parameter_grid=[{"symbols": ["AAA"]}])
        )
    with pytest.raises(ValueError, match="type"):
        bot_eval.evaluate(
            data, strategy, request(parameter_grid=[{"type": "rl"}])
        )
    with pytest.raises(ValueError, match="model_id"):
        bot_eval.evaluate(
            data, strategy, request(parameter_grid=[{"model_id": "forged"}])
        )


def test_risk_policy_is_shared_and_reports_halts():
    data, strategy = dataset(), target_strategy()
    result = bot_eval.evaluate(
        data,
        strategy,
        request(
            risk_policy={"d_reduce": 0.001, "d_halt": 0.002, "daily_loss_limit": 0.001}
        ),
    )
    assert result["costs"]["risk_policy_applied"] is True
    assert isinstance(result["target"]["halted_in_backtest"], bool)
    assert all(
        isinstance(b["halted_in_backtest"], bool) for b in result["baselines"].values()
    )


def test_request_schema_defaults_and_limits():
    req = request()
    assert (
        req.slippage_bps,
        req.participation,
        req.purge_bars,
        req.embargo_bars,
        req.seed,
    ) == (5, 0.01, 5, 5, 42)
    for bad in (
        {"parameter_grid": [{}] * 17},
        {"purge_bars": 61},
        {"slippage_bps": 1001},
        {"participation": 1.5},
        {"unknown": 1},
        {"start": "2024-01-01T00:00:00"},
        {"cash_yield": 0.26},
        {"cash_yield": -0.01},
    ):
        with pytest.raises(ValidationError):
            request(**bad)
    assert req.cash_yield == 0.0


def test_cash_yield_threads_into_every_shared_run_and_the_costs(monkeypatch):
    data, strategy = dataset(), target_strategy()
    configs, original = [], simulation.run

    def spy(dataset, strat, config, *args, **kwargs):
        configs.append(config.model_dump(mode="json"))
        return original(dataset, strat, config, *args, **kwargs)

    monkeypatch.setattr(simulation, "run", spy)
    plain = bot_eval.evaluate(data, strategy, request(participation=1))
    assert plain["costs"]["cash_yield"] == 0.0
    assert configs and all(c["cash_yield"] == 0.0 for c in configs)
    configs.clear()
    paid = bot_eval.evaluate(data, strategy, request(participation=1, cash_yield=0.03))
    assert paid["costs"]["cash_yield"] == 0.03
    assert len(configs) > 1 and all(c["cash_yield"] == 0.03 for c in configs)
    # The yield changes the simulated path (interest on idle cash), not just the label.
    assert paid["target"]["total_return"] != plain["target"]["total_return"]


# --------------------------------------------------------------------------- HTTP and isolation


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": password or os.environ["TEAM_PASSWORD"],
        },
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def ws(tmp_path):
    config = replace(
        Settings(),
        runtime=tmp_path,
        database_url="sqlite:///" + str(tmp_path / "m2b.db"),
    )
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


def finish(client, job):
    for _ in range(1500):
        state = client.get("/api/v1/jobs/" + job["id"]).json()
        if state["status"] in ("complete", "failed", "cancelled"):
            return state
        time.sleep(0.03)
    pytest.fail("Job timeout")


def test_endpoint_runs_a_saved_report_and_is_owner_scoped(ws):
    client, store = ws
    dataset_id = store.create("dataset", OWNER, dataset().model_dump(mode="json"))["id"]
    strategy_id = store.create(
        "strategy", OWNER, target_strategy().model_dump(mode="json")
    )["id"]
    body = {
        "dataset_id": dataset_id,
        "strategy_id": strategy_id,
        "participation": 1,
        "parameter_grid": [{"rebalance_every": n} for n in (5, 10, 20, 40)],
    }
    response = client.post("/api/v1/bot/evaluate", json=body)
    assert response.status_code == 200, response.text
    state = finish(client, response.json())
    assert state["status"] == "complete", state
    result = state["result"]
    assert (
        result["trial_count_used"] == 5
        and result["overfitting"]["pbo"]["status"] == "ok"
    )
    assert result["dataset_id"] == dataset_id and result["report_id"]
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == "bot_eval" and report["result"]["statistical_takeaways"]
    json.dumps(result, allow_nan=False)
    # The evaluation is read-only: it saves a report and nothing else.
    assert store.list("backtest", OWNER) == [] and store.list("paper", OWNER) == []

    assert (
        client.post("/api/v1/bot/evaluate", json={**body, "unknown": 1}).status_code
        == 422
    )
    assert (
        client.post("/api/v1/bot/evaluate", json={"dataset_id": dataset_id}).status_code
        == 422
    )

    store.team_user("bob", "bob-password")
    other = TestClient(client.app)
    login(other, "bob", "bob-password")
    stolen = finish(other, other.post("/api/v1/bot/evaluate", json=body).json())
    assert stolen["status"] == "failed" and "report_id" not in (stolen["result"] or {})
    anonymous = TestClient(client.app)
    assert anonymous.post("/api/v1/bot/evaluate", json=body).status_code == 401


def test_bot_eval_never_imports_a_broker_sdk():
    code = (
        "import sys, quantara.bot_eval, quantara.service\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "bot_eval.py").read_text(encoding="utf-8")
    assert "plaid" not in source.lower() and "alpaca" not in source.lower()
