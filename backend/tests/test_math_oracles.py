"""Independent analytic/numeric oracles, chronological holdout comparisons,
stress-scenario invariants and statistical uncertainty checks for analytics & quant_stats."""

import math

import numpy as np
import pandas as pd
import pytest

from quantara import analytics, quant_stats
from quantara.schemas import Bar, Dataset


def dataset_from_returns(columns, start=100.0):
    n = len(next(iter(columns.values())))
    days = pd.bdate_range("2022-01-03", periods=n + 1, tz="UTC")
    bars = []
    for sym, rets in columns.items():
        prices = start * np.r_[1.0, np.cumprod(1.0 + np.asarray(rets, dtype=float))]
        for ts, px in zip(days, prices):
            bars.append(
                Bar(
                    timestamp=ts.to_pydatetime(),
                    symbol=sym,
                    open=float(px),
                    high=float(px),
                    low=float(px),
                    close=float(px),
                    volume=10000.0,
                )
            )
    return Dataset(name="oracle", source="fixture:oracle", coverage="synthetic", bars=bars)


def prices_frame_from_returns(columns, start=100.0):
    n = len(next(iter(columns.values())))
    days = pd.bdate_range("2022-01-03", periods=n + 1, tz="UTC")
    return pd.DataFrame(
        {
            sym: start * np.r_[1.0, np.cumprod(1.0 + np.asarray(rets, dtype=float))]
            for sym, rets in columns.items()
        },
        index=days,
    )


# --- 1. Analytic closed-form minimum-variance & Euler risk-parity oracles ----------------


def test_min_volatility_matches_closed_form_inverse_variance_oracle():
    # Construct orthogonal zero-mean return columns with exact variances v1, v2, v3.
    t = 400
    base = np.linspace(0, 2 * math.pi, t, endpoint=False)
    r1 = 0.005 * np.sin(base)
    r2 = 0.010 * np.cos(base)
    r3 = 0.020 * np.sin(2 * base)
    prices = prices_frame_from_returns({"A": r1, "B": r2, "C": r3})

    weights = analytics.optimize(prices, method="min_volatility", covariance="sample")
    variances = np.array([np.var(r1, ddof=1), np.var(r2, ddof=1), np.var(r3, ddof=1)])
    expected = (1.0 / variances) / np.sum(1.0 / variances)

    for sym, exp_w in zip(("A", "B", "C"), expected):
        assert weights[sym] == pytest.approx(exp_w, abs=1e-3)


def test_risk_parity_and_risk_report_satisfy_euler_decomposition_theorem():
    rng = np.random.default_rng(17)
    t = 300
    factor = rng.normal(0.0, 0.008, t)
    cols = {
        "LOW": 0.4 * factor + rng.normal(0.0, 0.004, t),
        "MID": 0.9 * factor + rng.normal(0.0, 0.008, t),
        "HIGH": 1.6 * factor + rng.normal(0.0, 0.014, t),
    }
    ds = dataset_from_returns(cols)
    prices = prices_frame_from_returns(cols)

    rp_weights = analytics.optimize(prices, method="risk_parity", covariance="ledoit_wolf")
    report = analytics.risk_report(ds, rp_weights)
    rc = report["risk_contributions"]

    # Euler's theorem: percentage risk contributions sum identically to 1.0.
    assert sum(v["percent_of_risk"] for v in rc.values()) == pytest.approx(1.0, abs=1e-10)
    # Risk parity equalizes risk contributions (~1/3 each).
    for v in rc.values():
        assert v["percent_of_risk"] == pytest.approx(1.0 / 3.0, abs=2e-3)


# --- 2. Black-Litterman edge stability & portfolio constraints (min_weight, turnover) ----


def test_black_litterman_confidence_one_is_numerically_stable_and_invalid_rejected():
    rng = np.random.default_rng(21)
    prices = prices_frame_from_returns(
        {"AAPL": rng.normal(0.0004, 0.012, 120), "MSFT": rng.normal(0.0003, 0.011, 120)}
    )
    w = analytics.optimize(
        prices, method="black_litterman", views={"AAPL": 0.20}, confidence=1.0
    )
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["AAPL"] > w["MSFT"]
    with pytest.raises(ValueError, match="confidence"):
        analytics.optimize(prices, method="black_litterman", views={"AAPL": 0.1}, confidence=0.0)


def test_min_weight_and_turnover_constraints_hold_for_slsqp_and_cvar_lp():
    rng = np.random.default_rng(33)
    cols = {
        "A": rng.normal(0.0008, 0.020, 150),
        "B": rng.normal(0.0002, 0.006, 150),
        "C": rng.normal(0.0004, 0.012, 150),
    }
    prices = prices_frame_from_returns(cols)
    current = {"A": 0.50, "B": 0.25, "C": 0.25}

    for method in ("min_volatility", "cvar"):
        w = analytics.optimize(
            prices,
            method=method,
            min_weight=0.10,
            max_weight=0.60,
            turnover_limit=0.20,
            current_weights=current,
        )
        assert sum(w.values()) == pytest.approx(1.0, abs=1e-5)
        assert all(0.10 - 1e-6 <= val <= 0.60 + 1e-6 for val in w.values())
        l1_turnover = sum(abs(w[s] - current[s]) for s in current)
        assert l1_turnover <= 0.20 + 1e-4


# --- 3. Stress scenarios, Cornish-Fisher VaR, CAGR & statistical uncertainty -------------


def test_risk_report_stress_scenarios_cornish_fisher_and_uncertainty_intervals():
    rng = np.random.default_rng(99)
    t = 300
    # Inject negatively skewed fat-tailed crashes so Cornish-Fisher VaR > Gaussian VaR.
    r1 = rng.normal(0.0005, 0.009, t)
    r2 = rng.normal(0.0004, 0.010, t)
    r1[[30, 90, 180, 240]] = -0.065
    r2[[30, 90, 180, 240]] = -0.055
    ds = dataset_from_returns({"A": r1, "B": r2})
    weights = {"A": 0.6, "B": 0.4}

    report = analytics.risk_report(ds, weights, confidence=0.95, shocks={"A": -0.30, "B": -0.10})
    assert report["cornish_fisher_var"] > report["parametric_var"]

    # Stress scenario ordering & exact analytic scaling.
    stress = report["stress_scenarios"]
    assert stress["severe_drawdown_35pct"]["portfolio_loss"] == pytest.approx(0.35)
    assert stress["equity_crash_20pct"]["portfolio_loss"] == pytest.approx(0.20)
    assert stress["custom_shock"]["portfolio_loss"] == pytest.approx(0.6 * 0.30 + 0.4 * 0.10)
    assert stress["correlation_breakdown_090"]["vol_increase_ratio"] > 1.0

    # Statistical uncertainty intervals bracket point estimates.
    unc = report["uncertainty"]
    assert unc["sharpe_se"] > 0
    assert unc["sharpe_ci_95"][0] < report["sharpe"] < unc["sharpe_ci_95"][1]
    assert unc["historical_var_ci_95"][0] <= report["historical_var"] <= unc["historical_var_ci_95"][1]
    assert unc["expected_shortfall_ci_95"][0] <= report["expected_shortfall"] <= unc["expected_shortfall_ci_95"][1]
    # Volatility drag: geometric CAGR < arithmetic annualized return on noisy positive equity.
    assert report["cagr"] < report["annualized_return"]


# --- 4. Cointegration BIC-selected ADF(p), MacKinnon finite-sample CVs & uncertainty -----


def test_cointegration_bic_adf_lags_finite_sample_cv_and_independent_walk_rejection():
    rng = np.random.default_rng(77)
    n = 260
    base = np.cumsum(rng.normal(0.0, 0.012, n))
    # AR(2) mean-reverting spread: e_t = 0.9 * e_{t-1} - 0.35 * e_{t-2} + eps_t (stationary, needs lag >= 1).
    e = np.zeros(n)
    for t in range(2, n):
        e[t] = 0.9 * e[t - 1] - 0.35 * e[t - 2] + rng.normal(0.0, 0.008)
    log_b = 4.5 + base
    log_a = 0.5 + 1.25 * log_b + e
    days = pd.bdate_range("2023-01-02", periods=n, tz="UTC")
    bars = []
    for sym, arr in (("A", np.exp(log_a)), ("B", np.exp(log_b))):
        for ts, px in zip(days, arr):
            bars.append(
                Bar(
                    timestamp=ts.to_pydatetime(),
                    symbol=sym,
                    open=float(px),
                    high=float(px),
                    low=float(px),
                    close=float(px),
                    volume=1000.0,
                )
            )
    coint_ds = Dataset(name="coint", source="fixture:coint", coverage="synthetic", bars=bars)
    res = quant_stats.cointegration_analysis(coint_ds, "A", "B")

    assert res["adf_lags_used"] >= 1
    assert res["cointegrated_5pct"] is True
    assert res["critical_values"]["5%"] < -3.34  # stricter than asymptotic -3.34
    assert res["hedge_ratio_ci_95"][0] <= res["hedge_ratio"] <= res["hedge_ratio_ci_95"][1]
    assert abs(res["hedge_ratio"] - 1.25) < 0.1
    assert res["half_life_ci_95"] is not None
    assert res["half_life_ci_95"][0] <= res["half_life_days"] <= res["half_life_ci_95"][1]

    # Independent random walks must not be flagged as cointegrated.
    rw_a = np.exp(4.0 + np.cumsum(rng.normal(0.0, 0.01, n)))
    rw_b = np.exp(4.0 + np.cumsum(rng.normal(0.0, 0.01, n)))
    rw_bars = [
        Bar(timestamp=ts.to_pydatetime(), symbol=sym, open=float(px), high=float(px), low=float(px), close=float(px), volume=1000.0)
        for sym, arr in (("RW1", rw_a), ("RW2", rw_b))
        for ts, px in zip(days, arr)
    ]
    rw_ds = Dataset(name="rw", source="fixture:rw", coverage="synthetic", bars=rw_bars)
    rw_res = quant_stats.cointegration_analysis(rw_ds, "RW1", "RW2")
    assert rw_res["cointegrated_5pct"] is False


# --- 5. Chronological holdout comparison: Ledoit-Wolf vs sample covariance ---------------


def test_ledoit_wolf_beats_sample_covariance_on_short_window_chronological_holdout():
    """In a short-window high-dimensional regime (N=15, T_train=16), variance-preserving
    Ledoit-Wolf shrinkage achieves lower out-of-sample realized volatility, lower Frobenius
    error and dramatically better conditioning than raw sample covariance and equal weight."""
    lw_vols, sample_vols, eq_vols = [], [], []
    lw_frob, sample_frob, lw_cond, sample_cond = [], [], [], []
    n_assets, t_train, t_test = 15, 16, 252
    for seed in range(10):
        rng = np.random.default_rng(200 + seed)
        t_total = t_train + t_test
        mkt = rng.normal(0.0003, 0.010, t_total)
        betas = np.linspace(0.5, 1.5, n_assets)
        idios = np.linspace(0.006, 0.018, n_assets)
        true_cov = (np.outer(betas, betas) * (0.010**2) + np.diag(idios**2)) * 252
        cols = {
            f"S{i}": betas[i] * mkt + rng.normal(0.0, idios[i], t_total)
            for i in range(n_assets)
        }
        prices = prices_frame_from_returns(cols)
        train_prices = prices.iloc[: t_train + 1]
        train_returns = train_prices.pct_change().dropna()
        test_returns = prices.iloc[t_train:].pct_change().dropna()

        sig_lw = analytics._covariance_matrix(train_returns, mode="ledoit_wolf")
        sig_sm = analytics._covariance_matrix(train_returns, mode="sample")
        lw_frob.append(float(np.linalg.norm(sig_lw - true_cov, "fro")))
        sample_frob.append(float(np.linalg.norm(sig_sm - true_cov, "fro")))
        e_lw = np.linalg.eigvalsh(sig_lw)
        e_sm = np.linalg.eigvalsh(sig_sm)
        lw_cond.append(float(e_lw.max() / max(e_lw.min(), 1e-12)))
        sample_cond.append(float(e_sm.max() / max(e_sm.min(), 1e-12)))

        w_lw = analytics.optimize(train_prices, method="min_volatility", covariance="ledoit_wolf")
        w_sm = analytics.optimize(train_prices, method="min_volatility", covariance="sample")
        v_lw = np.array([w_lw[c] for c in test_returns.columns])
        v_sm = np.array([w_sm[c] for c in test_returns.columns])
        v_eq = np.full(n_assets, 1.0 / n_assets)
        lw_vols.append(float((test_returns.to_numpy() @ v_lw).std(ddof=1) * math.sqrt(252)))
        sample_vols.append(float((test_returns.to_numpy() @ v_sm).std(ddof=1) * math.sqrt(252)))
        eq_vols.append(float((test_returns.to_numpy() @ v_eq).std(ddof=1) * math.sqrt(252)))

    assert float(np.mean(lw_vols)) < float(np.mean(sample_vols)) < float(np.mean(eq_vols))
    assert float(np.mean(lw_frob)) < float(np.mean(sample_frob))
    assert float(np.median(lw_cond)) < float(np.median(sample_cond)) / 10.0
