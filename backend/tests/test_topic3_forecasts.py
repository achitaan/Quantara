"""Topic 3: walk-forward forecast comparison with strictly proper scoring rules and calibration."""

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from scipy import integrate, stats

from quantara import forecast_lab, market
from quantara.api import create_app
from quantara.config import Settings
from quantara.forecast_lab import (
    QwenDirectionForecast,
    brier_and_ece,
    diebold_mariano_hln,
    evaluate_calibration,
    gaussian_crps,
    interval_score,
    newey_west_tstat,
    pinball_loss,
)
from quantara.schemas import Bar, Dataset, ForecastCompareRequest

OWNER = "demo"
BACKEND = Path(__file__).resolve().parents[1]


def dataset_from_prices(prices, start="2023-01-02", symbol="AAA"):
    days = pd.bdate_range(start, periods=len(prices), tz="UTC")
    bars = [
        Bar(timestamp=day.to_pydatetime(), symbol=symbol, open=float(v), high=float(v), low=float(v),
            close=float(v), volume=1000)
        for v, day in zip(prices, days)
    ]
    return Dataset(name="synthetic", source="fixture:forecast", coverage="synthetic", bars=bars)


def clustered_prices(n=320, seed=11):
    """GARCH-like returns so the EWMA forecaster has something to track."""
    rng = np.random.default_rng(seed)
    var, r = 1e-4, np.empty(n - 1)
    for i in range(n - 1):
        var = 2e-6 + 0.85 * var + 0.1 * (r[i - 1] ** 2 if i else 1e-4)
        r[i] = rng.normal(0.0003, math.sqrt(var))
    return 100 * np.r_[1.0, np.cumprod(1 + r)]


def request(**overrides):
    return ForecastCompareRequest(**{"dataset_id": "d", "symbol": "AAA", **overrides})


def assert_json_safe(result):
    text = json.dumps(result, allow_nan=False)
    assert json.loads(text) == result
    assert result["statistical_takeaways"]
    assert all(isinstance(line, str) and line for line in result["statistical_takeaways"])


# --------------------------------------------------------------------------- proper-scoring oracles


def test_gaussian_crps_closed_form_and_propriety():
    # CRPS(N(0, 1), 0) = 2 phi(0) - 1/sqrt(pi).
    assert gaussian_crps(0.0, 0.0, 1.0) == pytest.approx(2 * stats.norm.pdf(0) - 1 / math.sqrt(math.pi))
    assert gaussian_crps([0.3], [0.1], [0.0])[0] == pytest.approx(0.2)  # sigma -> 0 limit
    # Numerical check against the integral definition: int F^2 below y plus int (1 - F)^2 above y.
    below = integrate.quad(lambda x: stats.norm.cdf(x, 0.5, 2.0) ** 2, -np.inf, 1.3)[0]
    above = integrate.quad(lambda x: stats.norm.sf(x, 0.5, 2.0) ** 2, 1.3, np.inf)[0]
    assert gaussian_crps(1.3, 0.5, 2.0) == pytest.approx(below + above, rel=1e-8)

    rng = np.random.default_rng(1)
    y = rng.normal(0.001, 0.02, 40000)
    true = gaussian_crps(y, 0.001, 0.02).mean()
    for mu, sigma in ((0.001, 0.04), (0.001, 0.01), (0.011, 0.02), (-0.009, 0.02)):
        assert true < gaussian_crps(y, mu, sigma).mean()


def test_pinball_and_interval_score_oracles():
    assert pinball_loss([1.0], [0.0], 0.9) == pytest.approx(0.9)
    assert pinball_loss([-1.0], [0.0], 0.9) == pytest.approx(0.1)
    assert interval_score([0.0], [-1.0], [1.0], alpha=0.1) == pytest.approx(2.0)
    assert interval_score([-1.5], [-1.0], [1.0], alpha=0.1) == pytest.approx(2.0 + 20 * 0.5)
    assert interval_score([3.0], [-1.0], [1.0], alpha=0.2) == pytest.approx(2.0 + 10 * 2.0)


def test_calibration_flags_narrow_bands_as_unusable_risk():
    y = np.r_[np.zeros(58), np.full(42, 5.0)]
    lower, upper = np.full(100, -1.0), np.full(100, 1.0)
    cal = evaluate_calibration(y, lower, upper, nominal_coverage=0.90)
    assert cal["empirical_coverage"] == pytest.approx(0.58)
    assert cal["calibration_ratio"] == pytest.approx(1.55, abs=0.01)
    assert cal["under_calibrated"] is True and cal["do_not_use_spread_as_risk"] is True
    assert cal["over_calibrated"] is False
    assert cal["mean_interval_width"] == pytest.approx(2.0)
    wide = evaluate_calibration(np.zeros(50), np.full(50, -1.0), np.full(50, 1.0), 0.80)
    assert wide["over_calibrated"] is True and wide["under_calibrated"] is False


def test_diebold_mariano_hln_oracle():
    rng = np.random.default_rng(2)
    good, bad = rng.normal(0, 0.5, 300), rng.normal(0, 1.5, 300)
    better = diebold_mariano_hln(good, bad, horizon=1)
    assert better["status"] == "ok"
    assert better["dm_stat"] < -2.0 and better["p_value"] < 0.05
    assert better["beats_benchmark_95pct"] is True and better["mean_loss_diff"] < 0
    worse = diebold_mariano_hln(bad, good, horizon=1)
    assert worse["dm_stat"] > 2.0 and worse["beats_benchmark_95pct"] is False
    assert worse["worse_than_benchmark_95pct"] is True

    same = diebold_mariano_hln(good, good.copy(), horizon=3)
    assert same["dm_stat"] == 0 and same["p_value"] == 1.0 and same["beats_benchmark_95pct"] is False

    # HLN scaling and the Bartlett HAC variance, recomputed by hand for h = 3.
    T, h = 300, 3
    d = good**2 - bad**2
    c = d - d.mean()
    lrv = c @ c / T + sum(2 * (1 - k / h) * (c[k:] @ c[:-k]) / T for k in (1, 2))
    raw = d.mean() / math.sqrt(lrv / T)
    hln = raw * math.sqrt((T + 1 - 2 * h + h * (h - 1) / T) / T)
    result = diebold_mariano_hln(good, bad, horizon=h)
    assert result["hac_lags"] == 2 and result["kernel"] == "bartlett"
    assert result["dm_stat_uncorrected"] == pytest.approx(raw)
    assert result["dm_stat"] == pytest.approx(hln)
    assert result["p_value"] == pytest.approx(2 * stats.t.sf(abs(hln), T - 1))
    assert diebold_mariano_hln(good[:3], bad[:3])["status"] == "insufficient_sample"
    with pytest.raises(ValueError):
        diebold_mariano_hln(good, bad[:-1])


def test_newey_west_without_lags_is_the_plain_t_statistic():
    x = np.random.default_rng(3).normal(0.1, 1.0, 200)
    t, p = newey_west_tstat(x, lags=0)
    assert t == pytest.approx(x.mean() / (x.std() / math.sqrt(len(x))))
    assert p == pytest.approx(2 * stats.t.sf(abs(t), len(x) - 1))
    assert newey_west_tstat([1.0, 1.0, 1.0, 1.0]) == (None, None)


def test_newey_west_bartlett_lags_and_default_lag_rule_oracle():
    rng = np.random.default_rng(12)
    e = rng.normal(0, 1, 201)
    x = 0.05 + e[1:] + 0.6 * e[:-1]  # MA(1): positively autocorrelated, n = 200
    n = len(x)
    c = x - x.mean()
    gamma = [c[k:] @ c[: n - k] / n for k in range(5)]
    lrv2 = gamma[0] + 2 * (2 / 3) * gamma[1] + 2 * (1 / 3) * gamma[2]  # Bartlett weights 1 - k/(L+1), L = 2
    t2 = x.mean() / math.sqrt(lrv2 / n)
    t, p = newey_west_tstat(x, lags=2)
    assert t == pytest.approx(t2, rel=1e-12)
    assert p == pytest.approx(2 * stats.t.sf(abs(t2), n - 1), rel=1e-12)
    plain, _ = newey_west_tstat(x, lags=0)
    assert abs(t) < abs(plain)  # positive autocorrelation widens the HAC standard error

    assert math.floor(4 * (200 / 100) ** (2 / 9)) == 4
    assert newey_west_tstat(x) == newey_west_tstat(x, lags=4)
    lrv4 = gamma[0] + 2 * sum((1 - k / 5) * gamma[k] for k in range(1, 5))
    t4 = x.mean() / math.sqrt(lrv4 / n)
    assert newey_west_tstat(x)[0] == pytest.approx(t4, rel=1e-12)
    assert newey_west_tstat(x)[1] == pytest.approx(2 * stats.t.sf(abs(t4), n - 1), rel=1e-12)
    assert newey_west_tstat(x) != newey_west_tstat(x, lags=3)


def test_brier_and_ece_exact_and_calibration_ordering():
    exact = brier_and_ece([1, 0, 1, 1], [0.8, 0.2, 0.6, 0.4], n_bins=5)
    assert exact["brier"] == pytest.approx(0.15)
    assert exact["base_rate"] == pytest.approx(0.75)
    assert exact["brier_skill_score"] == pytest.approx(1 - 0.15 / 0.1875)
    assert exact["ece"] == pytest.approx(0.35)
    assert exact["directional_accuracy"] == pytest.approx(0.75)

    rng = np.random.default_rng(4)
    p = rng.uniform(0, 1, 20000)
    y = (rng.uniform(0, 1, 20000) < p).astype(float)
    calibrated = brier_and_ece(y, p)
    inverted = brier_and_ece(y, 1 - p)
    overconfident = brier_and_ece(y, np.clip(0.5 + 1.8 * (p - 0.5), 0, 1))
    for other in (inverted, overconfident):
        assert calibrated["brier"] < other["brier"]
        assert calibrated["ece"] < other["ece"]
        assert calibrated["log_loss"] < other["log_loss"]
    assert calibrated["ece"] < 0.02 and calibrated["brier_skill_score"] > 0.2
    assert inverted["brier_skill_score"] < 0
    with pytest.raises(ValueError):
        brier_and_ece([1, 2], [0.5, 0.5])


# --------------------------------------------------------------------------- no lookahead / purging


@pytest.mark.parametrize("horizon,step", [(1, 1), (5, 1), (5, 3)])
def test_baseline_forecasts_up_to_t_star_ignore_every_later_bar(horizon, step):
    prices = clustered_prices(320)
    t_star = 190
    shocked = prices.copy()
    rng = np.random.default_rng(99)
    # Every bar strictly after t* (including the purged window [t*+1, t*+h]) changes.
    shocked[t_star + 1 :] = prices[t_star + 1 :] * np.exp(np.cumsum(rng.normal(-0.01, 0.05, len(prices) - t_star - 1)))
    kwargs = {"horizon": horizon, "min_train": 60, "step": step, "nominal_coverage": 0.9}
    base = forecast_lab.walk_forward_baselines(prices, **kwargs)
    other = forecast_lab.walk_forward_baselines(shocked, **kwargs)
    assert np.array_equal(base["origins"], other["origins"])
    early = base["origins"] <= t_star
    assert early.sum() > 30 and (~early).sum() > 10
    for name in forecast_lab.BASELINES:
        for field in ("mu", "sigma", "lower", "upper"):
            a, b = base["models"][name][field], other["models"][name][field]
            assert np.array_equal(a[early], b[early]), (name, field)
            assert np.all(np.isfinite(a)) and np.all(base["models"][name]["sigma"] > 0)
    assert np.array_equal(base["mase_scale"][early], other["mase_scale"][early])
    # Not vacuous: later forecasts do change, and so do the targets inside the purged window.
    for name in ("ewma_vol_shrinkage", "causal_ar1_ridge", "naive_random_walk"):
        assert not np.array_equal(base["models"][name]["sigma"][~early], other["models"][name]["sigma"][~early])
    straddling = early & (base["origins"] + horizon > t_star)
    if horizon > 1:
        assert straddling.any()
        assert not np.array_equal(base["targets"][straddling], other["targets"][straddling])
    assert np.array_equal(base["targets"][base["origins"] + horizon <= t_star],
                          other["targets"][other["origins"] + horizon <= t_star])


def test_expanding_drift_and_ar1_train_only_on_purged_targets():
    prices = clustered_prices(200, seed=5)
    h, t = 5, 120
    wf = forecast_lab.walk_forward_baselines(prices, horizon=h, min_train=60, step=1)
    i = int(np.where(wf["origins"] == t)[0][0])
    y = prices[h:] / prices[:-h] - 1
    train = y[: t - h + 1]  # s + h <= t
    assert wf["models"]["expanding_drift"]["mu"][i] == pytest.approx(train.mean())
    assert wf["models"]["expanding_drift"]["sigma"][i] == pytest.approx(train.std(ddof=1))
    r = prices[1:] / prices[:-1] - 1  # r[k] is the return into bar k + 1
    assert wf["models"]["naive_random_walk"]["sigma"][i] == pytest.approx(r[t - 60 : t].std(ddof=1) * math.sqrt(h))
    x, yy = r[: t - h], y[1 : t - h + 1]
    zx = (x - x.mean()) / x.std()
    slope = zx @ (yy - yy.mean()) / (zx @ zx + 1.0)
    expected = yy.mean() + slope * (r[t - 1] - x.mean()) / x.std()
    assert wf["models"]["causal_ar1_ridge"]["mu"][i] == pytest.approx(expected)


def test_compare_forecasts_detects_a_real_ar1_edge_and_is_json_safe():
    rng = np.random.default_rng(8)
    r = np.zeros(700)
    for i in range(1, 700):
        r[i] = 0.5 * r[i - 1] + rng.normal(0, 0.01)
    data = dataset_from_prices(100 * np.r_[1.0, np.cumprod(1 + r)])
    result = forecast_lab.compare_forecasts(data, request())
    assert_json_safe(result)
    ar = result["models"]["causal_ar1_ridge"]
    assert ar["dm_vs_naive"]["beats_benchmark_95pct"] is True
    assert ar["spearman_ic"] > 0.3 and ar["ic_tstat"] > 3
    assert result["models"]["naive_random_walk"]["dm_vs_naive"] is None
    assert result["models"]["naive_random_walk"]["mase"] == pytest.approx(1.0, abs=0.15)
    board = result["leaderboard"]
    assert board["any_model_beats_naive_95pct"] is True
    assert "causal_ar1_ridge" in board["models_beating_naive_95pct"]
    assert board["by_crps"][0]["model"] == "causal_ar1_ridge"
    assert [row["rank"] for row in board["by_mase"]] == [1, 2, 3, 4]
    prov = result["provenance"]
    assert prov["origins_evaluated"] == 701 - 1 - 60  # origins 60..699 of 701 prices
    assert prov["dataset_version"] == market.version(data) and prov["fixture"] is False
    assert "kronos" not in result and "qwen_directional" not in result
    assert forecast_lab.compare_forecasts(data, request()) == result  # deterministic


def test_compare_forecasts_refuses_a_too_short_sample():
    data = dataset_from_prices(clustered_prices(64))
    with pytest.raises(ValueError, match="walk-forward origins"):
        forecast_lab.compare_forecasts(data, request())
    with pytest.raises(ValueError, match="not in this dataset"):
        forecast_lab.compare_forecasts(dataset_from_prices(clustered_prices(200)), request(symbol="ZZZ"))


# --------------------------------------------------------------------------- Kronos cutoff guard


class RecordingKronos:
    def __init__(self, fail_every=None):
        self.lengths, self.last_stamps, self.fail_every = [], [], fail_every

    def predict(self, history_df, horizon):
        self.lengths.append(len(history_df))
        self.last_stamps.append(history_df.index[-1])
        if self.fail_every and len(self.lengths) % self.fail_every == 0:
            raise RuntimeError("adapter hiccup")
        closes = history_df["close"].to_numpy()
        sd = np.std(np.diff(closes[-41:]) / closes[-41:-1], ddof=1) * math.sqrt(horizon)
        return {"mu": 0.0005, "lower": 0.0005 - 1.6 * sd, "upper": 0.0005 + 1.6 * sd}


def test_kronos_is_blocked_before_the_pretraining_cutoff(monkeypatch):
    monkeypatch.delenv("KRONOS_REPO", raising=False)
    adapter = RecordingKronos()
    for start in ("2024-01-02", "2024-04-01"):  # first origin is still before 2024-07-01
        data = dataset_from_prices(clustered_prices(200), start=start)
        result = forecast_lab.compare_forecasts(data, request(include_kronos=True), kronos_adapter=adapter)
        kronos = result["kronos"]
        assert kronos["status"] == "blocked_pretraining_cutoff"
        assert kronos["reason"] == (
            "Kronos pretraining covers through 2024-06-30; evaluation must start on or after 2024-07-01"
        )
        assert "metrics" not in kronos and kronos["first_origin"] < "2024-07-01"
        assert all(row["model"] != "kronos" for row in result["leaderboard"]["by_crps"])
    assert adapter.lengths == []  # never even asked


def test_kronos_after_the_cutoff_is_unavailable_or_scored_through_an_adapter(monkeypatch):
    monkeypatch.delenv("KRONOS_REPO", raising=False)
    data = dataset_from_prices(clustered_prices(200), start="2024-07-01")
    plain = forecast_lab.compare_forecasts(data, request(include_kronos=True))
    assert plain["kronos"]["status"] == "unavailable_locally"
    assert "eval_kronos_bakeoff.py --mode kronos" in plain["kronos"]["reason"]
    assert "metrics" not in plain["kronos"]

    adapter = RecordingKronos()
    result = forecast_lab.compare_forecasts(data, request(include_kronos=True), kronos_adapter=adapter)
    kronos = result["kronos"]
    assert kronos["status"] == "ok" and kronos["first_origin"] >= "2024-07-01"
    origins = list(range(60, 199))
    assert adapter.lengths == [t + 1 for t in origins]  # history ends at the origin, never later
    stamps = pd.bdate_range("2024-07-01", periods=200, tz="UTC")
    assert adapter.last_stamps == [stamps[t] for t in origins]
    metrics = kronos["metrics"]
    for key in ("mae", "rmse", "mase", "crps", "interval_score", "pinball_low", "pinball_median",
                "pinball_high", "calibration", "directional_accuracy", "spearman_ic", "dm_vs_naive"):
        assert key in metrics
    assert metrics["dm_vs_naive"]["status"] == "ok" and metrics["dm_vs_naive"]["dm_stat"] is not None
    assert kronos["origins_evaluated"] == len(origins)
    assert any(row["model"] == "kronos" for row in result["leaderboard"]["by_crps"])
    # CRPS of the adapter's own numbers, recomputed independently.
    prices = clustered_prices(200)
    y = np.array([prices[t + 1] / prices[t] - 1 for t in origins])
    rerun = RecordingKronos()
    outs = [rerun.predict(data_frame, 1) for data_frame in (
        pd.DataFrame({"close": prices[: t + 1]}) for t in origins)]
    z = stats.norm.ppf(0.95)
    sigma = np.array([(o["upper"] - o["lower"]) / (2 * z) for o in outs])
    assert metrics["crps"] == pytest.approx(gaussian_crps(y, 0.0005, sigma).mean(), rel=1e-9)
    assert_json_safe(result)

    flaky = forecast_lab.compare_forecasts(
        data, request(include_kronos=True), kronos_adapter=RecordingKronos(fail_every=4)
    )["kronos"]
    assert flaky["status"] == "degraded" and flaky["origins_failed"] == len(origins) // 4
    assert flaky["failures"] == {"RuntimeError": len(origins) // 4}


# --------------------------------------------------------------------------- bounded Qwen directional calibration


def test_qwen_schema_forbids_numbers_beyond_a_probability():
    ok = {"direction": "up", "prob_up": 0.55, "regime_view": "calm", "rationale": "Mild uptrend."}
    QwenDirectionForecast.model_validate(ok)
    for bad in ({**ok, "price_target": 123.4}, {**ok, "expected_return": 0.02}, {**ok, "prob_up": 1.2},
                {**ok, "direction": "sideways"}, {**ok, "rationale": "x" * 241}, {**ok, "rationale": ""}):
        with pytest.raises(ValidationError):
            QwenDirectionForecast.model_validate(bad)
    assert QwenDirectionForecast.model_json_schema()["additionalProperties"] is False


class MockOllama:
    def __init__(self):
        self.bodies = []

    def __call__(self, body, timeout):
        self.bodies.append(body)
        features = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])["features"]
        up = features["trailing_return_20_bars"] > 0
        content = {"direction": "up" if up else "down", "prob_up": 0.62 if up else 0.41,
                   "regime_view": "trending", "rationale": "Follows the 20-bar trend."}
        return {"message": {"role": "assistant", "content": json.dumps(content)}}


def test_qwen_direction_probabilities_are_scored_exactly_from_mocked_ollama():
    prices = clustered_prices(260)
    data = dataset_from_prices(prices, start="2024-07-01")
    client = MockOllama()
    req = request(include_qwen=True, qwen_max_origins=12, seed=7, horizon=3)
    result = forecast_lab.compare_forecasts(data, req, settings=Settings(), qwen_client=client)
    qwen = result["qwen_directional"]
    assert qwen["status"] == "ok" and qwen["valid_forecasts"] == 12 == len(client.bodies)
    schema = QwenDirectionForecast.model_json_schema()
    for body in client.bodies:
        assert body["format"] == schema and body["stream"] is False and body["think"] is False
        assert body["options"]["temperature"] == 0.0 and body["options"]["seed"] == 7
        text = body["messages"][-1]["content"]
        assert "AAA" not in text and "2024" not in text and "2025" not in text  # anonymized, date-free

    stamps = pd.bdate_range("2024-07-01", periods=len(prices), tz="UTC")
    index = {stamp.isoformat(): i for i, stamp in enumerate(stamps)}
    realized, probs, causal = [], [], []
    for row in qwen["forecasts"]:
        t = index[row["origin"]]
        realized.append(float(prices[t + 3] / prices[t] - 1 > 0))
        trailing = prices[t] / prices[t - 20] - 1
        probs.append(0.62 if trailing > 0 else 0.41)
        past = prices[3 : t + 1] / prices[: t - 2] - 1  # y_s for s + 3 <= t only
        causal.append(float(np.mean(past > 0)))
        assert row["realized_up"] == bool(realized[-1]) and row["prob_up"] == probs[-1]
        assert row["causal_base_rate"] == causal[-1]
    realized, probs, causal = np.array(realized), np.array(probs), np.array(causal)
    scores = qwen["scores"]
    assert scores["brier"] == pytest.approx(np.mean((probs - realized) ** 2))
    accuracy = float(np.mean((probs > 0.5) == (realized == 1)))
    assert scores["directional_accuracy"] == accuracy
    base_hits = float(np.mean((causal >= 0.5) == (realized == 1)))
    assert scores["directional_hit_rate_causal_base"] == base_hits
    assert scores["directional_skill_vs_causal_base"] == accuracy - base_hits
    expected = brier_and_ece(realized, probs)
    assert scores["ece"] == pytest.approx(expected["ece"])
    assert scores["brier_skill_score"] == pytest.approx(expected["brier_skill_score"])
    assert scores["brier_causal_base_rate"] > 0
    assert_json_safe(result)


def test_qwen_prompts_use_only_past_features():
    prices = clustered_prices(260)
    t_star = 180
    shocked = prices.copy()
    noise = np.random.default_rng(5).normal(-0.01, 0.05, len(prices) - t_star - 1)
    shocked[t_star + 1 :] = prices[t_star + 1 :] * np.exp(np.cumsum(noise))
    bodies = []
    for series in (prices, shocked):
        client = MockOllama()
        forecast_lab.compare_forecasts(
            dataset_from_prices(series), request(include_qwen=True, qwen_max_origins=20), qwen_client=client
        )
        bodies.append(client.bodies)
    wf = forecast_lab.walk_forward_baselines(prices, horizon=1, min_train=60, step=1)
    picks = sorted({int(i) for i in np.linspace(0, len(wf["origins"]) - 1, 20).round()})
    early = [k for k, i in enumerate(picks) if wf["origins"][i] <= t_star]
    assert len(early) >= 8
    for k in early:
        assert bodies[0][k] == bodies[1][k]
    assert bodies[0][-1] != bodies[1][-1]


def test_qwen_offline_or_invalid_output_degrades_without_raising():
    data = dataset_from_prices(clustered_prices(200))

    def offline(body, timeout):
        raise httpx.ConnectError("connection refused")

    result = forecast_lab.compare_forecasts(data, request(include_qwen=True), settings=Settings(), qwen_client=offline)
    qwen = result["qwen_directional"]
    assert qwen["status"] == "degraded" and qwen["scores"] is None
    assert qwen["failures"] == {"offline": 1} and qwen["stopped_early"] == "offline"
    assert set(result["models"]) == set(forecast_lab.BASELINES)
    assert_json_safe(result)

    calls = []

    def garbage(body, timeout):
        calls.append(1)
        bad = {"direction": "up", "prob_up": 0.7, "regime_view": "calm", "rationale": "x", "target": 512.0}
        return {"message": {"content": json.dumps(bad) if len(calls) % 2 else "not json"}}

    partial = forecast_lab.compare_forecasts(data, request(include_qwen=True, qwen_max_origins=6), qwen_client=garbage)
    qwen = partial["qwen_directional"]
    assert len(calls) == 6 and qwen["failures"] == {"invalid_output": 6}
    assert qwen["status"] == "degraded" and qwen["valid_forecasts"] == 0 and qwen["scores"] is None

    no_settings = forecast_lab.compare_forecasts(data, request(include_qwen=True))["qwen_directional"]
    assert no_settings["status"] == "degraded" and no_settings["scores"] is None


# --------------------------------------------------------------------------- schema, HTTP and imports


def test_request_schema_bounds():
    ForecastCompareRequest(dataset_id="d", symbol="SPY")
    for bad in ({"horizon": 0}, {"horizon": 21}, {"min_train": 19}, {"step": 21},
                {"nominal_coverage": 0.4}, {"nominal_coverage": 0.995}, {"qwen_max_origins": 51},
                {"seed": -1}, {"symbol": "spy"}, {"unknown": 1}):
        with pytest.raises(ValidationError):
            ForecastCompareRequest(**{"dataset_id": "d", "symbol": "SPY", **bad})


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
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic3.db"))
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


def test_forecast_compare_endpoint_saves_a_report_and_is_owner_scoped(ws):
    client, store = ws
    dataset_id = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    route = "/api/v1/research/forecast-compare"
    done = finish(client, client.post(route, json={"dataset_id": dataset_id, "symbol": "AAPL", "include_kronos": True}))
    assert done["status"] == "complete", done
    result = done["result"]
    assert result["provenance"]["dataset_id"] == dataset_id
    assert result["provenance"]["dataset_version"] == market.version(market.fixture())
    assert result["provenance"]["fixture"] is True and result["provenance"]["symbol"] == "AAPL"
    assert result["kronos"]["status"] == "blocked_pretraining_cutoff"  # the fixture is 2024 H1-heavy
    assert set(result["models"]) == set(forecast_lab.BASELINES)
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == "forecast_compare"
    assert report["result"]["leaderboard"] == result["leaderboard"]
    assert any(r["id"] == result["report_id"] for r in client.get("/api/v1/reports").json())

    assert client.post(route, json={"dataset_id": dataset_id, "symbol": "AAPL", "horizon": 21}).status_code == 422
    assert client.post(route, json={"dataset_id": dataset_id, "symbol": "AAPL", "extra": 1}).status_code == 422
    missing = finish(client, client.post(route, json={"dataset_id": dataset_id, "symbol": "ZZZ"}))
    assert missing["status"] == "failed" and "ZZZ" in missing["error"]

    store.team_user("bob", "bob-password")
    bob = TestClient(client.app)
    login(bob, "bob", "bob-password")
    stolen = finish(bob, bob.post(route, json={"dataset_id": dataset_id, "symbol": "AAPL"}))
    assert stolen["status"] == "failed" and "report_id" not in (stolen["result"] or {})
    assert bob.get("/api/v1/jobs/" + done["id"]).status_code == 404
    assert all(r["id"] != result["report_id"] for r in bob.get("/api/v1/reports").json())
    assert store.list("report", "bob") == []

    anonymous = TestClient(client.app)
    assert anonymous.post(route, json={"dataset_id": dataset_id, "symbol": "AAPL"}).status_code == 401


def test_forecast_lab_imports_no_torch_kronos_plaid_or_broker():
    code = (
        "import sys, quantara.forecast_lab, quantara.service\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('torch', 'kronos', 'model', 'plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "forecast_lab.py").read_text(encoding="utf-8")
    for statement in ("import torch", "from torch", "import kronos", "from kronos", "from . import plaid",
                      "from .plaid", "import quantara.plaid", "from quantara.plaid"):
        assert statement not in source
