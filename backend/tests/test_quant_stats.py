"""Properties of the statistical research functions on synthetic, seeded data."""

import json

import numpy as np
import pandas as pd
import pytest

from quantara import quant_stats
from quantara.schemas import Bar, Dataset


def dataset_from_prices(prices):
    """Build a daily Dataset from {symbol: price array} (close == open == high == low)."""
    length = len(next(iter(prices.values())))
    days = pd.bdate_range("2023-01-02", periods=length, tz="UTC")
    bars = [
        Bar(
            timestamp=day.to_pydatetime(),
            symbol=symbol,
            open=float(values[i]),
            high=float(values[i]),
            low=float(values[i]),
            close=float(values[i]),
            volume=1000,
        )
        for symbol, values in prices.items()
        for i, day in enumerate(days)
    ]
    return Dataset(
        name="synthetic", source="fixture:quant", coverage="synthetic", bars=bars
    )


def prices_from_returns(returns, start=100.0):
    returns = np.asarray(returns, dtype=float)
    return start * np.r_[1.0, np.cumprod(1 + returns)]


def returns_dataset(columns, start=100.0):
    return dataset_from_prices(
        {s: prices_from_returns(r, start) for s, r in columns.items()}
    )


def assert_json_safe(result):
    text = json.dumps(result, allow_nan=False)
    assert json.loads(text) == result
    assert result["statistical_takeaways"]
    assert all(
        isinstance(line, str) and line for line in result["statistical_takeaways"]
    )


# ------------------------------------------------------------------ covariance


def test_perfectly_correlated_assets_have_one_effective_bet():
    rng = np.random.default_rng(1)
    base = rng.normal(0, 0.01, 300)
    data = returns_dataset({"AAA": base, "BBB": 2 * base, "CCC": 0.5 * base})
    result = quant_stats.covariance_analysis(data)
    assert result["pca"]["explained_variance_ratio"][0] > 0.999
    assert result["pca"]["effective_bets"] < 1.05
    assert result["condition_number"]["sample"] is None  # numerically singular
    assert result["condition_number"]["shrunk"] > 1
    assert result["strongest_pair"]["correlation"] == pytest.approx(1, abs=1e-9)
    assert any(
        "effective independent" in line for line in result["statistical_takeaways"]
    )
    assert_json_safe(result)


def test_independent_equal_vol_assets_have_about_n_effective_bets():
    rng = np.random.default_rng(2)
    data = returns_dataset({s: rng.normal(0, 0.01, 1500) for s in ("A", "B", "C", "D")})
    result = quant_stats.covariance_analysis(data)
    pca = result["pca"]
    assert pca["effective_bets"] > 3.8
    ratios = pca["explained_variance_ratio"]
    assert ratios == sorted(ratios, reverse=True)
    assert sum(ratios) == pytest.approx(1)
    assert 0 <= result["shrinkage_intensity"] <= 1
    assert abs(result["strongest_pair"]["correlation"]) < 0.15
    assert (
        result["strongest_pair"]["correlation"] >= result["weakest_pair"]["correlation"]
    )
    assert_json_safe(result)


def test_covariance_shrinkage_matrices():
    rng = np.random.default_rng(3)
    cols = {s: rng.normal(0, 0.01 * (i + 1), 60) for i, s in enumerate("ABC")}
    data = returns_dataset(cols)
    estimated = quant_stats.covariance_analysis(data)
    assert 0 < estimated["shrinkage_intensity"] < 1
    sample = np.array(estimated["sample_covariance"])
    returns = pd.DataFrame(cols)
    assert sample == pytest.approx(returns.cov().to_numpy() * 252, rel=1e-6)

    none = quant_stats.covariance_analysis(data, shrinkage=0)
    assert np.array(none["shrunk_covariance"]) == pytest.approx(sample)
    full = quant_stats.covariance_analysis(data, shrinkage=1)
    shrunk = np.array(full["shrunk_covariance"])
    assert shrunk[0, 1] == pytest.approx(0, abs=1e-12)
    assert shrunk[0, 0] == pytest.approx(shrunk[2, 2])
    assert (
        full["condition_number"]["shrunk"]
        <= estimated["condition_number"]["sample"] + 1e-9
    )
    with pytest.raises(ValueError):
        quant_stats.covariance_analysis(data, shrinkage=1.5)


def test_covariance_symbols_and_errors():
    rng = np.random.default_rng(4)
    data = returns_dataset({s: rng.normal(0, 0.01, 50) for s in "ABC"})
    subset = quant_stats.covariance_analysis(data, ["A", "C"])
    assert subset["symbols"] == ["A", "C"]
    with pytest.raises(ValueError):
        quant_stats.covariance_analysis(data, ["A"])
    with pytest.raises(ValueError):
        quant_stats.covariance_analysis(data, ["A", "Z"])
    short = returns_dataset({s: rng.normal(0, 0.01, 4) for s in "AB"})
    with pytest.raises(ValueError):
        quant_stats.covariance_analysis(short)
    flat = dataset_from_prices(
        {"A": prices_from_returns(rng.normal(0, 0.01, 30)), "B": np.full(31, 50.0)}
    )
    with pytest.raises(ValueError):
        quant_stats.covariance_analysis(flat)


# ---------------------------------------------------------------- distribution


def test_fat_tails_reject_normality_and_normal_data_does_not():
    rng = np.random.default_rng(5)
    fat = rng.standard_t(3, 1500) * 0.006
    normal = rng.normal(0.0004, 0.01, 1500)
    result = quant_stats.distribution_stats(
        returns_dataset({"FAT": fat, "GAUSS": normal})
    )
    series = result["series"]
    assert series["FAT"]["normal_rejected_5pct"] is True
    assert series["FAT"]["excess_kurtosis"] > 1
    assert series["GAUSS"]["normal_rejected_5pct"] is False
    assert series["GAUSS"]["jarque_bera_pvalue"] > 0.05
    assert "PORTFOLIO" in series
    assert any(
        "understate tail risk" in line for line in result["statistical_takeaways"]
    )
    assert_json_safe(result)


def test_distribution_metrics_match_direct_computation():
    rng = np.random.default_rng(6)
    r = rng.normal(0.0005, 0.01, 400)
    result = quant_stats.distribution_stats(
        returns_dataset({"X": r, "Y": r * 0.5}), rf=0.0
    )
    row = result["series"]["X"]
    assert row["annualized_return"] == pytest.approx(r.mean() * 252)
    assert row["annualized_volatility"] == pytest.approx(r.std(ddof=1) * np.sqrt(252))
    assert row["omega_ratio"] == pytest.approx(r[r > 0].sum() / -r[r < 0].sum())
    equity = np.r_[1, np.cumprod(1 + r)]
    assert row["max_drawdown"] == pytest.approx(
        (1 - equity / np.maximum.accumulate(equity)).max()
    )
    assert row["max_drawdown_days"] > 0
    assert row["sortino_ratio"] is not None and row["calmar_ratio"] is not None
    portfolio = result["series"]["PORTFOLIO"]
    assert portfolio["annualized_return"] == pytest.approx((r * 0.75).mean() * 252)


def test_distribution_weights_and_autocorrelation():
    rng = np.random.default_rng(7)
    noise = rng.normal(0, 0.01, 1000)
    momentum = np.zeros(1000)
    for i in range(1, 1000):
        momentum[i] = 0.4 * momentum[i - 1] + noise[i]
    data = returns_dataset({"MOM": momentum, "FLAT": rng.normal(0, 0.01, 1000)})
    result = quant_stats.distribution_stats(data, weights={"MOM": 1.0, "FLAT": 0.0})
    assert result["weighting"] == "supplied"
    assert result["series"]["MOM"]["lag1_autocorrelation"] > 0.3
    assert result["series"]["PORTFOLIO"]["annualized_return"] == pytest.approx(
        result["series"]["MOM"]["annualized_return"]
    )
    assert any("momentum" in line for line in result["statistical_takeaways"])
    with pytest.raises(ValueError):
        quant_stats.distribution_stats(data, weights={"MOM": 0.7, "FLAT": 0.7})
    with pytest.raises(ValueError):
        quant_stats.distribution_stats(
            data, symbols=["MOM"], weights={"MOM": 0.5, "FLAT": 0.5}
        )


def test_distribution_insufficient_or_flat_data():
    rng = np.random.default_rng(8)
    with pytest.raises(ValueError):
        quant_stats.distribution_stats(returns_dataset({"A": rng.normal(0, 0.01, 9)}))
    flat = dataset_from_prices({"A": np.full(40, 10.0)})
    with pytest.raises(ValueError):
        quant_stats.distribution_stats(flat)


# --------------------------------------------------------------- cointegration


def pair_prices(seed, cointegrated, n=500):
    rng = np.random.default_rng(seed)
    log_b = np.log(50) + np.cumsum(rng.normal(0, 0.01, n))
    if cointegrated:
        spread = np.zeros(n)
        for i in range(1, n):
            spread[i] = 0.8 * spread[i - 1] + rng.normal(0, 0.01)
        log_a = 0.4 + 1.2 * log_b + spread
    else:
        log_a = np.log(80) + np.cumsum(rng.normal(0, 0.01, n))
    return {"AAA": np.exp(log_a), "BBB": np.exp(log_b)}


def test_cointegrated_pair_is_detected():
    result = quant_stats.cointegration_analysis(
        dataset_from_prices(pair_prices(10, True)), "AAA", "BBB"
    )
    assert result["cointegrated_5pct"] is True
    assert result["adf_statistic"] < result["critical_values"]["5%"]
    assert result["hedge_ratio"] == pytest.approx(1.2, abs=0.1)
    assert result["r_squared"] > 0.9
    assert result["half_life_days"] is not None and 0 < result["half_life_days"] < 10
    # true half-life: -ln2 / ln(0.8) = 3.1 days
    assert result["half_life_days"] == pytest.approx(3.1, abs=1.5)
    assert result["hurst_exponent"] < 0.5
    assert 0 <= result["hurst_exponent"] <= 1
    assert abs(result["current_zscore"]) < 6
    assert any("mean reversion" in line for line in result["statistical_takeaways"])
    assert_json_safe(result)


def test_independent_random_walks_are_not_cointegrated():
    for seed in (11, 13, 15, 17):
        result = quant_stats.cointegration_analysis(
            dataset_from_prices(pair_prices(seed, False)), "AAA", "BBB"
        )
        assert result["cointegrated_5pct"] is False
        assert result["adf_statistic"] > result["critical_values"]["5%"]
        assert_json_safe(result)


def test_cointegration_errors():
    data = dataset_from_prices(pair_prices(14, True, n=30))
    assert quant_stats.cointegration_analysis(data, "AAA", "BBB")["observations"] == 30
    with pytest.raises(ValueError):
        quant_stats.cointegration_analysis(data, "AAA", "AAA")
    with pytest.raises(ValueError):
        quant_stats.cointegration_analysis(data, "AAA", "ZZZ")
    with pytest.raises(ValueError):
        quant_stats.cointegration_analysis(
            dataset_from_prices(pair_prices(14, True, n=19)), "AAA", "BBB"
        )
    proportional = dataset_from_prices(
        {"AAA": np.linspace(10, 20, 40) * 2, "BBB": np.linspace(10, 20, 40)}
    )
    with pytest.raises(ValueError):
        quant_stats.cointegration_analysis(proportional, "AAA", "BBB")


# ---------------------------------------------------------------------- regime


def test_volatility_spike_is_elevated_with_correlation_spike():
    rng = np.random.default_rng(20)
    calm = rng.normal(0, 0.004, (200, 2))
    shock = rng.normal(0, 0.03, 20)
    turbulent = np.c_[shock, shock + rng.normal(0, 0.001, 20)]
    both = np.r_[calm, turbulent]
    data = returns_dataset({"A": both[:, 0], "B": both[:, 1]})
    result = quant_stats.regime_analysis(data)
    assert result["regime"] == "elevated"
    assert result["vol_percentile"] > 90
    assert result["current_vol"] > 3 * result["full_sample_vol"] / 2
    assert result["rolling_avg_correlation_current"] > 0.9
    assert result["ewma_vol"] > 0
    assert result["vol_clustering_autocorr"] is not None
    assert_json_safe(result)


def test_correlation_spike_is_flagged():
    rng = np.random.default_rng(23)
    independent = rng.normal(0, 0.01, (200, 2))
    shared = rng.normal(0, 0.01, 20)
    locked = np.c_[shared, shared + rng.normal(0, 0.001, 20)]
    both = np.r_[independent, locked]
    result = quant_stats.regime_analysis(
        returns_dataset({"A": both[:, 0], "B": both[:, 1]})
    )
    assert result["rolling_avg_correlation_current"] > 0.9
    assert abs(result["full_sample_avg_correlation"]) < 0.3
    assert result["correlation_spiking"] is True
    assert any("spiking" in line for line in result["statistical_takeaways"])
    assert_json_safe(result)


def test_calm_ending_is_low_and_series_is_compact():
    rng = np.random.default_rng(21)
    loud = rng.normal(0, 0.03, 150)
    quiet = rng.normal(0, 0.002, 150)
    data = returns_dataset({"A": np.r_[loud, quiet]})
    result = quant_stats.regime_analysis(data, window=10)
    assert result["regime"] == "low"
    assert result["rolling_avg_correlation_current"] is None
    assert result["full_sample_avg_correlation"] is None
    series = result["rolling_volatility"]
    assert len(series) <= 60
    assert series[0]["date"] < series[-1]["date"]
    last_day = pd.bdate_range("2023-01-02", periods=301)[-1].strftime("%Y-%m-%d")
    assert series[-1]["date"] == last_day
    assert series[-1]["vol"] == pytest.approx(result["current_vol"])


def test_regime_weights_and_errors():
    rng = np.random.default_rng(22)
    data = returns_dataset({"A": rng.normal(0, 0.01, 60), "B": rng.normal(0, 0.02, 60)})
    result = quant_stats.regime_analysis(data, weights={"A": 0.5, "B": 0.5})
    assert result["regime"] in {"low", "normal", "elevated"}
    assert 0 <= result["vol_percentile"] <= 100
    with pytest.raises(ValueError):
        quant_stats.regime_analysis(returns_dataset({"A": rng.normal(0, 0.01, 24)}))
    with pytest.raises(ValueError):
        quant_stats.regime_analysis(data, window=1)


# ----------------------------------------------------------------- monte carlo


def mc_dataset(seed=30, n=300):
    rng = np.random.default_rng(seed)
    fat = rng.standard_t(3, (n, 2)) * 0.007 + 0.0004
    return returns_dataset({"A": fat[:, 0], "B": fat[:, 1]})


def test_monte_carlo_is_deterministic_and_ordered():
    data = mc_dataset()
    first = quant_stats.monte_carlo_analysis(data, seed=7, paths=500)
    second = quant_stats.monte_carlo_analysis(data, seed=7, paths=500)
    other = quant_stats.monte_carlo_analysis(data, seed=8, paths=500)
    assert first == second
    assert first != other
    for model in ("bootstrap", "normal"):
        row = first[model]
        assert row["p05"] <= row["p25"] <= row["p50"] <= row["p75"] <= row["p95"]
        assert 0 <= row["prob_drawdown_20pct"] <= row["prob_drawdown_10pct"] <= 1
        assert 0 <= row["prob_loss"] <= 1
    assert first["block_length"] == 5
    assert first["horizon_days"] == 60
    assert any("not forecasts" in line for line in first["statistical_takeaways"])
    assert_json_safe(first)


def test_monte_carlo_matches_the_history_it_resamples():
    rng = np.random.default_rng(31)
    r = rng.normal(0.001, 0.01, 400)
    result = quant_stats.monte_carlo_analysis(
        returns_dataset({"A": r}), horizon_days=20, paths=4000, seed=1
    )
    expected_median = (1 + r.mean()) ** 20 - 1
    assert result["bootstrap"]["p50"] == pytest.approx(expected_median, abs=0.01)
    assert result["normal"]["p50"] == pytest.approx(expected_median, abs=0.01)
    # a sizeable loss probability cannot appear from a strongly positive drift this short
    assert result["bootstrap"]["prob_drawdown_20pct"] < 0.05


def test_monte_carlo_crash_prone_history_has_drawdown_risk():
    rng = np.random.default_rng(32)
    r = np.where(rng.random(400) < 0.03, -0.08, 0.002)
    result = quant_stats.monte_carlo_analysis(
        returns_dataset({"A": r}), horizon_days=60, paths=2000, seed=3
    )
    assert result["bootstrap"]["prob_drawdown_10pct"] > 0.3
    assert result["bootstrap"]["p05"] != result["normal"]["p05"]
    assert_json_safe(result)


def test_monte_carlo_weights_and_errors():
    data = mc_dataset()
    weighted = quant_stats.monte_carlo_analysis(
        data, weights={"A": 1.0, "B": 0.0}, paths=200
    )
    assert weighted["symbols"] == ["A", "B"]
    with pytest.raises(ValueError):
        quant_stats.monte_carlo_analysis(data, horizon_days=0)
    with pytest.raises(ValueError):
        quant_stats.monte_carlo_analysis(data, paths=10)
    with pytest.raises(ValueError):
        quant_stats.monte_carlo_analysis(data, weights={"A": 0.3, "B": 0.3})
    rng = np.random.default_rng(33)
    with pytest.raises(ValueError):
        quant_stats.monte_carlo_analysis(returns_dataset({"A": rng.normal(0, 0.01, 9)}))


# ------------------------------------------------------------------------- HRP


def test_hrp_weights_are_long_only_and_favor_low_variance():
    rng = np.random.default_rng(40)
    common = rng.normal(0, 0.005, 500)
    cols = {
        "LOW": common + rng.normal(0, 0.003, 500),
        "MID": common + rng.normal(0, 0.006, 500),
        "HIGH": rng.normal(0, 0.03, 500),
        "TWIN": common + rng.normal(0, 0.003, 500),
    }
    result = quant_stats.hrp_allocation(returns_dataset(cols))
    weights = result["weights"]
    assert sum(weights.values()) == pytest.approx(1)
    assert min(weights.values()) >= 0
    assert weights["HIGH"] < weights["LOW"]
    assert sorted(result["cluster_order"]) == sorted(cols)
    assert result["portfolio_volatility"] < result["equal_weight_volatility"]
    assert result["diversification_ratio"] >= 1
    assert_json_safe(result)


def test_hrp_two_assets_equals_inverse_variance():
    rng = np.random.default_rng(41)
    a, b = rng.normal(0, 0.01, 300), rng.normal(0, 0.02, 300)
    result = quant_stats.hrp_allocation(returns_dataset({"A": a, "B": b}))
    va, vb = a.var(ddof=1), b.var(ddof=1)
    # prices_from_returns round-trips returns exactly, so variances match
    assert result["weights"]["A"] == pytest.approx(
        (1 / va) / (1 / va + 1 / vb), rel=1e-6
    )
    assert result["weights"]["A"] > result["weights"]["B"]


def test_hrp_subset_and_errors():
    rng = np.random.default_rng(42)
    data = returns_dataset({s: rng.normal(0, 0.01, 40) for s in "ABC"})
    subset = quant_stats.hrp_allocation(data, ["B", "C"])
    assert set(subset["weights"]) == {"B", "C"}
    with pytest.raises(ValueError):
        quant_stats.hrp_allocation(data, ["A"])
    with pytest.raises(ValueError):
        quant_stats.hrp_allocation(
            returns_dataset({s: rng.normal(0, 0.01, 4) for s in "AB"})
        )
