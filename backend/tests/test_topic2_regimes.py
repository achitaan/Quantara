"""Topic 2: causal market regime diagnostics, Hamilton (1989) Markov switching and CUSUM breaks."""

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

from quantara import market, quant_stats, simulation
from quantara.api import create_app
from quantara.config import Settings
from quantara.schemas import Backtest, RegimeDiagnosticsRequest, Strategy

from test_m1_risk_and_strategies import build, random_walks
from test_quant_stats import returns_dataset

OWNER = "demo"
BACKEND = Path(__file__).resolve().parents[1]
CAUSAL_LAYERS = ("causal_vol_regime", "trend_drawdown_regime")


def two_regime_returns(seed=7):
    """150 calm bars (0.5%/day), 150 turbulent bars (3%/day), 150 calm bars."""
    rng = np.random.default_rng(seed)
    return np.r_[
        rng.normal(0, 0.005, 150), rng.normal(0, 0.03, 150), rng.normal(0, 0.005, 150)
    ]


def assert_json_safe(result):
    text = json.dumps(result, allow_nan=False)
    assert json.loads(text) == result
    assert result["statistical_takeaways"]
    assert all(isinstance(line, str) and line for line in result["statistical_takeaways"])


def positions(result):
    return {row["timestamp"]: i for i, row in enumerate(result["causal_vol_regime"]["series"])}


# --------------------------------------------------------------------------- no lookahead


def test_every_causal_diagnostic_up_to_t_star_ignores_any_later_bar():
    rng = np.random.default_rng(3)
    n, t_star = 320, 200
    factor = rng.normal(0, 0.008, n)
    columns = {s: factor + rng.normal(0, 0.008, n) for s in ("AAA", "BBB", "CCC")}
    perturbed = {}
    for symbol, r in columns.items():
        shocked = r.copy()
        # Every bar strictly after t*: triple the move and add a crash-style drift.
        shocked[t_star + 1 :] = 3.0 * r[t_star + 1 :] - 0.012
        perturbed[symbol] = shocked
    base = quant_stats.regime_diagnostics(returns_dataset(columns), window=20, trend_window=40)
    other = quant_stats.regime_diagnostics(returns_dataset(perturbed), window=20, trend_window=40)
    assert base["observations"] == other["observations"] == n
    cutoff = base["causal_vol_regime"]["series"][t_star]["timestamp"]

    for layer in CAUSAL_LAYERS:
        assert base[layer]["causality"] == other[layer]["causality"] == "strictly_causal"
        assert base[layer]["series"][: t_star + 1] == other[layer]["series"][: t_star + 1]
        assert base[layer]["series"][t_star + 1 :] != other[layer]["series"][t_star + 1 :]
    # The labels were really assigned before t*, so the comparison is not vacuous.
    labels = {row["regime"] for row in base["causal_vol_regime"]["series"][: t_star + 1]}
    assert {"low", "normal", "elevated"} <= labels
    assert {"uptrend", "sideways"} & {
        row["regime"] for row in base["trend_drawdown_regime"]["series"][: t_star + 1]
    }

    corr, corr_other = (r["correlation_and_breaks"] for r in (base, other))
    assert corr["causality"] == "strictly_causal"
    rolling = corr["rolling_correlation"]["series"]
    assert rolling[: t_star + 1] == corr_other["rolling_correlation"]["series"][: t_star + 1]
    assert any(row["spike"] is not None for row in rolling[: t_star + 1])
    cusum, cusum_other = corr["cusum"], corr_other["cusum"]
    assert cusum["series"][: t_star + 1] == cusum_other["series"][: t_star + 1]
    early = [b for b in cusum["breaks"] if b["timestamp"] <= cutoff]
    assert early == [b for b in cusum_other["breaks"] if b["timestamp"] <= cutoff]
    # The perturbation itself is a volatility shift that the causal CUSUM catches afterwards.
    assert any(b["timestamp"] > cutoff and b["direction"] == "up" for b in cusum_other["breaks"])
    # The full-sample Markov fit is labelled retrospective; it is allowed to change.
    assert other["markov_switching"]["estimation_scope"] == "full_sample_retrospective"
    assert other["causality"]["markov_switching"] == "full_sample_retrospective"

    # Per-bar regime-conditioned assignments (regime at t-1 -> return on bar t) are causal too.
    aligned = base["regime_performance"]["portfolio"]["aligned_bars"]
    aligned_other = other["regime_performance"]["portfolio"]["aligned_bars"]
    assert len(aligned) == len(aligned_other) == n - 1
    early_rows = [row for row in aligned if row["timestamp"] <= cutoff]
    assert len(early_rows) == t_star  # bars 1..t*
    assert early_rows == [row for row in aligned_other if row["timestamp"] <= cutoff]
    assert [row for row in aligned if row["timestamp"] > cutoff] != [
        row for row in aligned_other if row["timestamp"] > cutoff
    ]
    vol_series = base["causal_vol_regime"]["series"]
    trend_series = base["trend_drawdown_regime"]["series"]
    for t, row in enumerate(aligned, start=1):
        assert row["timestamp"] == vol_series[t]["timestamp"]
        assert row["prior_timestamp"] == vol_series[t - 1]["timestamp"]
        assert row["vol_prior"] == vol_series[t - 1]["regime"]
        assert row["trend_prior"] == trend_series[t - 1]["regime"]
    statement = base["causality"]["regime_performance"]
    assert "strictly causal" in statement and "t-1" in statement and "full sample" in statement


def test_causal_vol_percentile_ranks_only_vols_known_at_each_bar():
    rng = np.random.default_rng(5)
    r = rng.normal(0, 0.01, 120)
    result = quant_stats.regime_diagnostics(returns_dataset({"AAA": r}), window=10, trend_window=20)
    series = result["causal_vol_regime"]["series"]
    returns = pd.Series(100 * np.r_[1.0, np.cumprod(1 + r)]).pct_change().dropna().to_numpy()
    vols = [np.std(returns[t - 9 : t + 1], ddof=1) * np.sqrt(252) for t in range(9, len(returns))]
    for t in range(9, len(returns)):
        row = series[t]
        assert row["vol"] == pytest.approx(vols[t - 9], rel=1e-12)
        history = np.array(vols[: t - 9 + 1])
        if len(history) - 1 < 20:
            assert row["regime"] == "warmup" and row["percentile"] is None
            continue
        expected = (np.sum(history < history[-1]) + 0.5 * np.sum(history == history[-1])) / len(history) * 100
        assert row["percentile"] == pytest.approx(expected)
        label = "low" if expected < 100 / 3 else "elevated" if expected >= 200 / 3 else "normal"
        assert row["regime"] == label
    assert all(row["regime"] == "warmup" for row in series[:9])
    summary = result["causal_vol_regime"]
    for state, row in summary["transition_matrix"].items():
        if summary["counts"][state]:
            assert sum(v for v in row.values() if v is not None) == pytest.approx(1)


def test_trend_drawdown_labels_follow_the_stated_thresholds():
    # Rally, then a 10% drop, then a 25% crash, then flat.
    r = np.r_[np.full(80, 0.004), np.full(20, -0.0053), np.full(40, -0.0062), np.zeros(40)]
    result = quant_stats.regime_diagnostics(returns_dataset({"AAA": r}), window=10, trend_window=20)
    trend = result["trend_drawdown_regime"]
    level = np.cumprod(1 + r)
    peak = np.maximum.accumulate(np.maximum(level, 1.0))
    for t, row in enumerate(trend["series"]):
        d = level[t] / peak[t] - 1
        assert row["drawdown"] == pytest.approx(d, abs=1e-9)
        if t < 19:
            assert row["regime"] == "warmup"
            continue
        sma = level[t - 19 : t + 1].mean()
        expected = (
            "stress" if d <= -0.15 else "drawdown" if d <= -0.05
            else "uptrend" if level[t] > 1.01 * sma else "sideways"
        )
        assert row["regime"] == expected
    assert set(trend["counts"]) == {"uptrend", "sideways", "drawdown", "stress"}
    assert trend["counts"]["uptrend"] and trend["counts"]["drawdown"] and trend["counts"]["stress"]
    assert trend["current_regime"] == "stress"
    assert sum(trend["shares_pct"].values()) == pytest.approx(100)
    assert trend["expected_duration_bars"]["stress"] is None  # stress was never left
    assert_json_safe(result)


# --------------------------------------------------------------------------- Hamilton 1989 oracle


def test_hamilton_markov_switching_recovers_a_known_two_regime_series():
    data = returns_dataset({"AAA": two_regime_returns()})
    result = quant_stats.regime_diagnostics(data)
    ms = result["markov_switching"]
    assert ms["status"] == "estimated" and ms["estimation_scope"] == "full_sample_retrospective"
    assert "full sample" in ms["scope_warning"]
    assert ms["converged"] is True and 1 <= ms["iterations"] <= 100
    low, high = ms["states"]["low_vol"], ms["states"]["high_vol"]
    assert high["vol_ann"] > 2.5 * low["vol_ann"]
    assert low["vol_ann"] == pytest.approx(0.005 * np.sqrt(252), rel=0.15)
    assert high["vol_ann"] == pytest.approx(0.03 * np.sqrt(252), rel=0.15)
    (p00, p01), (p10, p11) = ms["transition_matrix"]
    assert p00 > 0.90 and p11 > 0.90
    assert p00 + p01 == pytest.approx(1) and p10 + p11 == pytest.approx(1)
    assert low["expected_duration_bars"] == pytest.approx(1 / (1 - p00))
    assert high["expected_duration_bars"] == pytest.approx(1 / (1 - p11))
    assert low["stationary_prob"] + high["stationary_prob"] == pytest.approx(1)
    smoothed = np.array(ms["smoothed_prob_high_vol"])
    filtered = np.array(ms["filtered_prob_high_vol"])
    assert len(smoothed) == len(filtered) == len(ms["timestamps"]) == 450
    assert smoothed[150:300].mean() > 0.85
    assert smoothed[:150].mean() < 0.15 and smoothed[300:].mean() < 0.15
    assert filtered[160:300].mean() > 0.8 and filtered[:150].mean() < 0.2
    assert ((smoothed >= 0) & (smoothed <= 1)).all()
    assert np.isfinite(ms["log_likelihood"])
    assert result["causality"]["markov_switching"] == "full_sample_retrospective"
    assert any("retrospective" in line for line in result["statistical_takeaways"])
    # Deterministic: the same data gives the same fit.
    assert quant_stats.regime_diagnostics(data)["markov_switching"] == ms
    assert_json_safe(result)


def test_markov_switching_reports_an_insufficient_sample_honestly():
    rng = np.random.default_rng(9)
    data = returns_dataset({"AAA": rng.normal(0, 0.01, 34)})  # 35 price bars
    result = quant_stats.regime_diagnostics(data)
    ms = result["markov_switching"]
    assert ms["status"] == "insufficient_sample" and "60" in ms["reason"]
    assert "converged" not in ms and "transition_matrix" not in ms
    assert result["causal_vol_regime"]["current_regime"] == "warmup"
    assert result["trend_drawdown_regime"]["current_regime"] == "warmup"
    assert any("not fitted" in line for line in result["statistical_takeaways"])
    assert_json_safe(result)
    with pytest.raises(ValueError, match="At least 21"):
        quant_stats.regime_diagnostics(returns_dataset({"AAA": rng.normal(0, 0.01, 10)}))


def test_markov_switching_sample_boundary_is_exactly_sixty_returns():
    rng = np.random.default_rng(13)
    r = rng.normal(0, 0.01, 60)
    short = quant_stats.regime_diagnostics(returns_dataset({"AAA": r[:59]}))  # 60 price bars
    assert short["observations"] == 59
    assert short["markov_switching"]["status"] == "insufficient_sample"
    enough = quant_stats.regime_diagnostics(returns_dataset({"AAA": r}))  # 61 price bars
    assert enough["observations"] == 60
    ms = enough["markov_switching"]
    assert ms["status"] != "insufficient_sample"
    assert ms["status"] == "estimated" and ms["observations"] == 60
    assert len(ms["smoothed_prob_high_vol"]) == 60
    assert_json_safe(enough)


# --------------------------------------------------------------------------- correlation and CUSUM


def test_correlation_spike_and_cusum_breaks_match_the_planted_changes():
    rng = np.random.default_rng(21)
    names = ("AAA", "BBB", "CCC", "DDD", "EEE")
    calm = {s: rng.normal(0, 0.01, 200) for s in names}
    common = rng.normal(0, 0.02, 40)
    stressed = {s: common + rng.normal(0, 0.004, 40) for s in names}
    data = returns_dataset({s: np.r_[calm[s], stressed[s]] for s in calm})
    result = quant_stats.regime_diagnostics(data)
    corr = result["correlation_and_breaks"]["rolling_correlation"]
    assert corr["status"] == "computed"
    assert corr["current_avg_correlation"] > 0.8
    assert abs(corr["expanding_median_correlation"]) < 0.2
    assert corr["stress_correlation_spike"] is True
    assert all(row["spike"] is True for row in corr["series"][-15:])
    calm_rows = [row for row in corr["series"][40:200] if row["spike"] is not None]
    assert calm_rows and sum(row["spike"] for row in calm_rows) / len(calm_rows) < 0.2
    first = next(i for i, row in enumerate(corr["series"]) if row["avg_correlation"] is not None)
    assert first == 19  # first full 20-bar window
    assert any("correlation spike" in line for line in result["statistical_takeaways"])

    regimes = quant_stats.regime_diagnostics(returns_dataset({"AAA": two_regime_returns()}))
    cusum = regimes["correlation_and_breaks"]["cusum"]
    index = positions(regimes)
    breaks = [(index[b["timestamp"]], b["direction"], b["cusum_stat"]) for b in cusum["breaks"]]
    assert breaks and all(i >= 150 for i, _, _ in breaks)  # no flag before the shift
    first_index, first_direction, stat = breaks[0]
    assert first_direction == "up" and 150 <= first_index <= 160 and stat > 5.0
    assert cusum["series"][first_index]["upper"] == pytest.approx(stat)
    assert any(d == "down" and 300 <= i <= 345 for i, d, _ in breaks)
    assert all(row["upper"] is None for row in cusum["series"][:20])  # reference warm-up
    single = regimes["correlation_and_breaks"]["rolling_correlation"]
    assert single["status"] == "single_series" and single["stress_correlation_spike"] is None


# --------------------------------------------------------------------------- regime-conditioned performance


def backtest_fixture(n=300):
    data = build(random_walks(["AAA", "BBB", "SPY"], n, seed=4, drifts=[0.0005, 0.0002, 0.0003]))
    strategy = Strategy(name="ew", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"])
    run = simulation.run(data, strategy, Backtest(dataset_id="d", strategy_id="s", benchmark="SPY"))
    return data, run


def test_strategy_returns_are_bucketed_by_the_prior_bar_causal_regime():
    data, run = backtest_fixture()
    curve = run["state"]["equity"]
    result = quant_stats.regime_diagnostics(
        data, symbols=["AAA", "BBB"], window=10, trend_window=20, equity_curve=curve
    )
    strategy = result["regime_performance"]["strategy"]
    vol_rows = result["causal_vol_regime"]["series"]
    trend_rows = result["trend_drawdown_regime"]["series"]
    index = positions(result)

    equity = pd.Series(
        [p["equity"] for p in curve], index=pd.to_datetime([p["timestamp"] for p in curve], utc=True)
    )
    daily = equity.groupby(equity.index.floor("D")).last()
    returns = (daily / daily.shift(1) - 1).dropna()
    prior = {"vol": {}, "trend": {}}
    same = {}
    for stamp, value in returns.items():
        i = index.get(stamp.strftime("%Y-%m-%d"))
        if i is None or i < 1:
            continue
        prior["vol"].setdefault(vol_rows[i - 1]["regime"], []).append(value)
        prior["trend"].setdefault(trend_rows[i - 1]["regime"], []).append(value)
        same.setdefault(vol_rows[i]["regime"], []).append(value)
    assert strategy["aligned_observations"] == sum(len(v) for v in prior["vol"].values())
    assert strategy["aligned_observations"] > 250
    assert len(strategy["aligned_bars"]) == strategy["aligned_observations"]
    for row in strategy["aligned_bars"]:
        i = index[row["timestamp"]]
        assert row["prior_timestamp"] == vol_rows[i - 1]["timestamp"]
        assert row["vol_prior"] == vol_rows[i - 1]["regime"]
        assert row["trend_prior"] == trend_rows[i - 1]["regime"]
    for key, buckets in (("by_vol_regime", prior["vol"]), ("by_trend_regime", prior["trend"])):
        for regime, stats in strategy[key].items():
            values = np.array(buckets.get(regime, []))
            assert stats["observations"] == len(values)
            if len(values):
                assert stats["annualized_return"] == pytest.approx(values.mean() * 252)
                assert stats["worst_bar"] == pytest.approx(values.min())
                assert stats["hit_rate"] == pytest.approx((values > 0).mean())
            if len(values) >= 2:
                assert stats["annualized_vol"] == pytest.approx(values.std(ddof=1) * np.sqrt(252))
    same_counts = {r: len(same.get(r, [])) for r in ("low", "normal", "elevated")}
    prior_counts = {r: s["observations"] for r, s in strategy["by_vol_regime"].items()}
    assert same_counts != prior_counts  # the t-1 alignment is real, not a same-bar relabel
    assert set(strategy["by_vol_regime"]) == {"low", "normal", "elevated"}
    assert "t-1" in strategy["alignment"]
    labelled = sum(s["observations"] for s in strategy["by_vol_regime"].values())
    assert sum(s["share_pct"] for s in strategy["by_vol_regime"].values() if s["observations"]) == (
        pytest.approx(100 if labelled else 0)
    )

    # Changing the strategy's return on the final bar cannot change which regime earlier bars used.
    edited = [dict(p) for p in curve]
    edited[-1]["equity"] *= 1.5
    again = quant_stats.regime_diagnostics(
        data, symbols=["AAA", "BBB"], window=10, trend_window=20, equity_curve=edited
    )["regime_performance"]["strategy"]
    last_regime = vol_rows[-2]["regime"]
    for regime, stats in again["by_vol_regime"].items():
        assert stats["observations"] == strategy["by_vol_regime"][regime]["observations"]
        if regime != last_regime:
            assert stats == strategy["by_vol_regime"][regime]
    # The dataset's own series is always conditioned too.
    portfolio = result["regime_performance"]["portfolio"]
    assert portfolio["observations"] == result["observations"] - 1
    assert set(portfolio["by_trend_regime"]) == {"uptrend", "sideways", "drawdown", "stress"}
    assert_json_safe(result)


# --------------------------------------------------------------------------- schema, HTTP and imports


def test_request_schema_bounds_and_single_strategy_source():
    RegimeDiagnosticsRequest(dataset_id="d", backtest_id="b")
    RegimeDiagnosticsRequest(dataset_id="d", paper_id="p")
    for bad in (
        {"backtest_id": "b", "paper_id": "p"},
        {"window": 4},
        {"window": 253},
        {"trend_window": 9},
        {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            RegimeDiagnosticsRequest(dataset_id="d", **bad)


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


def finish(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(600):
        job = client.get("/api/v1/jobs/" + identifier).json()
        if job["status"] in ("complete", "failed", "cancelled"):
            return job
        time.sleep(0.03)
    pytest.fail("Job timeout")


@pytest.fixture
def ws(tmp_path):
    config = replace(
        Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic2.db")
    )
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


def test_regime_diagnostics_endpoint_saves_a_report_and_is_owner_scoped(ws):
    client, store = ws
    dataset_id = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    strategy_id = store.create(
        "strategy",
        OWNER,
        Strategy(name="ew", type="rebalance", method="equal_weight", symbols=["AAPL", "MSFT"]).model_dump(mode="json"),
    )["id"]
    backtest = finish(
        client, client.post("/api/v1/backtests", json={"dataset_id": dataset_id, "strategy_id": strategy_id})
    )
    assert backtest["status"] == "complete", backtest
    backtest_id = backtest["result"]["id"]

    done = finish(
        client,
        client.post(
            "/api/v1/quant/regime-diagnostics",
            json={"dataset_id": dataset_id, "symbols": ["AAPL", "MSFT"], "backtest_id": backtest_id},
        ),
    )
    assert done["status"] == "complete", done
    result = done["result"]
    assert result["dataset_id"] == dataset_id
    assert result["dataset_version"] == market.version(market.fixture())
    assert result["advisory_only"] is True
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == "regime_diagnostics"
    assert report["result"]["statistical_takeaways"] == result["statistical_takeaways"]
    strategy = result["regime_performance"]["strategy"]
    assert strategy["source"]["kind"] == "backtest" and strategy["source"]["id"] == backtest_id
    assert strategy["source"]["same_dataset"] is True and strategy["aligned_observations"] > 150
    for layer in ("causal_vol_regime", "trend_drawdown_regime", "markov_switching", "correlation_and_breaks"):
        assert layer in result
    assert any(r["id"] == result["report_id"] for r in client.get("/api/v1/reports").json())

    route = "/api/v1/quant/regime-diagnostics"
    both = {"dataset_id": dataset_id, "backtest_id": backtest_id, "paper_id": "x"}
    assert client.post(route, json=both).status_code == 422
    assert client.post(route, json={"dataset_id": dataset_id, "window": 4}).status_code == 422
    missing = finish(client, client.post(route, json={"dataset_id": dataset_id, "paper_id": "nope"}))
    assert missing["status"] == "failed"

    store.team_user("bob", "bob-password")
    bob = TestClient(client.app)
    login(bob, "bob", "bob-password")
    stolen = finish(bob, bob.post(route, json={"dataset_id": dataset_id}))
    assert stolen["status"] == "failed" and "report_id" not in (stolen["result"] or {})
    own = store.create("dataset", "bob", market.fixture().model_dump(mode="json"))["id"]
    borrowed = finish(bob, bob.post(route, json={"dataset_id": own, "backtest_id": backtest_id}))
    assert borrowed["status"] == "failed"
    assert bob.get("/api/v1/backtests/" + backtest_id).status_code == 404
    assert all(r["id"] != result["report_id"] for r in bob.get("/api/v1/reports").json())
    assert store.list("report", "bob") == []

    anonymous = TestClient(client.app)
    assert anonymous.post(route, json={"dataset_id": dataset_id}).status_code == 401


def test_regime_diagnostics_import_no_plaid_broker_or_extra_dependency():
    code = (
        "import sys, quantara.quant_stats, quantara.service\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync', 'hmmlearn', 'statsmodels')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "quant_stats.py").read_text(encoding="utf-8").lower()
    for name in ("plaid", "alpaca", "hmmlearn", "statsmodels"):
        assert name not in source
