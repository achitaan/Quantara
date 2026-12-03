import math

import numpy as np
import pandas as pd
from scipy.optimize import linprog, minimize
from scipy.stats import norm

from .market import aligned_prices, daily_prices
from .quant_stats import _ledoit_wolf

TRADING_DAYS = 252


def _ledoit_wolf_diagonal(centered):
    """Exact Ledoit-Wolf analytical shrinkage toward diag(S) (preserves asset variances).

    For portfolio optimization with heteroskedastic assets, shrinking toward diag(S)
    avoids pulling low-volatility assets toward the cross-sectional mean variance while
    optimally shrinking noisy off-diagonal covariances.
    """
    t, n = centered.shape
    sample = (centered.T @ centered) / t
    target = np.diag(np.diag(sample))
    diff = sample - target
    denom = float(np.sum(diff**2))
    if denom <= 1e-30:
        return sample, target, 0.0
    # sum_{i != j} (1/T^2) sum_t (x_{ti} x_{tj} - S_{ij})^2
    # = (1/T^2) [ sum_t (sum_i x_{ti}^2)^2 - sum_t sum_i x_{ti}^4 - T * sum_{i != j} S_{ij}^2 ]
    sq = centered**2
    row_sq_sum = np.sum(sq, axis=1)
    sum_cross_sq = float(np.sum(row_sq_sum**2) - np.sum(sq**2))
    num = (sum_cross_sq - t * denom) / (t**2)
    delta = float(min(max(num / denom, 0.0), 1.0))
    return sample, target, delta


def _covariance_matrix(daily, mode="ledoit_wolf"):
    """Annualized covariance matrix under the requested estimator.

    - ``ledoit_wolf``: Ledoit-Wolf analytical shrinkage toward ``diag(S)``
      (variance-preserving), scaled to unbiased ``t / (t - 1)`` and annualized by 252.
    - ``ledoit_wolf_identity``: Ledoit-Wolf (2004) shrinkage toward ``mu * I``.
    - ``diagonal``: legacy 10% diagonal shrinkage (kept for baseline comparisons).
    - ``sample``: unbiased sample covariance times 252.
    """
    n = daily.shape[1]
    t = len(daily)
    jitter = np.eye(n) * 1e-10
    if mode in ("ledoit_wolf", "ledoit_wolf_identity"):
        arr = daily.to_numpy(dtype=float)
        centered = arr - arr.mean(axis=0)
        if mode == "ledoit_wolf":
            sample, target, delta = _ledoit_wolf_diagonal(centered)
        else:
            sample, target, delta = _ledoit_wolf(centered)
        shrunk = delta * target + (1.0 - delta) * sample
        sigma = shrunk * (t / (t - 1)) * TRADING_DAYS
        return 0.5 * (sigma + sigma.T) + jitter
    raw = daily.cov().to_numpy(dtype=float) * TRADING_DAYS
    if mode == "diagonal":
        sigma = 0.9 * raw + 0.1 * np.diag(np.diag(raw))
        return 0.5 * (sigma + sigma.T) + jitter
    if mode == "sample":
        return 0.5 * (raw + raw.T) + jitter
    raise ValueError(
        "covariance must be 'ledoit_wolf', 'ledoit_wolf_identity', 'sample' or 'diagonal'"
    )


def _sharpe_uncertainty(returns, rf=0.02):
    """Lo (2002) / Mertens (2002) non-normal standard error and 95% CI for annualized Sharpe."""
    r = np.asarray(returns, dtype=float)
    t = len(r)
    if t < 4:
        return None, None
    std = float(r.std(ddof=1))
    if std <= 1e-12:
        return None, None
    rf_daily = rf / TRADING_DAYS
    sr_daily = float((r.mean() - rf_daily) / std)
    z = (r - r.mean()) / std
    skew = float(np.mean(z**3))
    excess_kurt = float(np.mean(z**4) - 3.0)
    var_daily = (1.0 - skew * sr_daily + 0.25 * (excess_kurt + 2.0) * sr_daily**2) / (
        t - 1
    )
    if var_daily <= 0 or not math.isfinite(var_daily):
        return None, None
    se_annual = float(math.sqrt(var_daily) * math.sqrt(TRADING_DAYS))
    sr_annual = float(sr_daily * math.sqrt(TRADING_DAYS))
    ci = [round(sr_annual - 1.96 * se_annual, 6), round(sr_annual + 1.96 * se_annual, 6)]
    return se_annual, ci


def _block_bootstrap_tail_ci(losses, confidence, resamples=400, seed=42):
    """Circular block bootstrap 95% CIs for historical VaR and Expected Shortfall."""
    x = np.asarray(losses, dtype=float)
    t = len(x)
    if t < 10:
        return None, None
    block = max(2, min(10, int(round(t ** (1.0 / 3.0)))))
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(t / block))
    starts = rng.integers(0, t, size=(resamples, n_blocks))
    offsets = np.arange(block)
    idx = (starts[:, :, None] + offsets[None, None, :]) % t
    idx = idx.reshape(resamples, n_blocks * block)[:, :t]
    samples = x[idx]
    vars_ = np.quantile(samples, confidence, axis=1)
    es_ = np.array(
        [
            float(row[row >= q].mean()) if np.any(row >= q) else float(q)
            for row, q in zip(samples, vars_)
        ]
    )
    var_ci = [max(0.0, float(np.quantile(vars_, 0.025))), max(0.0, float(np.quantile(vars_, 0.975)))]
    es_ci = [max(0.0, float(np.quantile(es_, 0.025))), max(0.0, float(np.quantile(es_, 0.975)))]
    return var_ci, es_ci


def _nearest_psd(matrix):
    """Project a symmetric matrix to the nearest PSD cone via eigenvalue clipping."""
    sym = 0.5 * (matrix + matrix.T)
    vals, vecs = np.linalg.eigh(sym)
    vals = np.clip(vals, 1e-10, None)
    return (vecs * vals) @ vecs.T


def optimize(
    prices,
    method="equal_weight",
    max_weight=1.0,
    rf=0.02,
    views=None,
    confidence=0.5,
    risk_aversion=2.5,
    allow_short=False,
    covariance="ledoit_wolf",
    min_weight=0.0,
    turnover_limit=None,
    current_weights=None,
):
    if allow_short:
        raise ValueError(
            "This release supports long-only allocations; short selling requires a borrow/margin model"
        )
    if prices.isna().any().any() or len(prices) < 3 or (prices <= 0).any().any():
        raise ValueError("Need at least three complete positive price observations")
    symbols = list(prices.columns)
    n = len(symbols)
    if (
        not n
        or not 0 <= min_weight <= max_weight <= 1
        or n * max_weight < 1 - 1e-9
        or n * min_weight > 1 + 1e-9
    ):
        raise ValueError(
            "Infeasible allocation cap: number of assets × weight bounds must permit summing to 1"
        )
    if turnover_limit is not None:
        if turnover_limit < 0 or not math.isfinite(turnover_limit):
            raise ValueError("turnover_limit must be a non-negative finite number")
        if current_weights is None:
            raise ValueError("current_weights is required when turnover_limit is set")
        w0 = np.array([float(current_weights.get(s, 0.0)) for s in symbols], dtype=float)
        if abs(w0.sum() - 1.0) > 1e-5 or (w0 < -1e-9).any():
            raise ValueError("current_weights must be non-negative and sum to 1")
    else:
        w0 = None

    daily = daily_prices(prices).pct_change().dropna()
    if len(daily) < 2:
        raise ValueError(
            "At least three market sessions are required for annualized optimization"
        )
    mu = daily.mean().to_numpy(dtype=float) * TRADING_DAYS
    sigma = _covariance_matrix(daily, mode=covariance)
    initial = w0.copy() if w0 is not None else np.ones(n) / n
    initial = np.clip(initial, min_weight, max_weight)
    initial = initial / initial.sum() if initial.sum() > 0 else np.ones(n) / n
    bounds = [(min_weight, max_weight)] * n
    constraints = [{"type": "eq", "fun": lambda w: w.sum() - 1.0}]
    if turnover_limit is not None:
        constraints.append(
            {
                "type": "ineq",
                "fun": lambda w, base=w0, lim=float(turnover_limit): lim
                - float(np.sum(np.abs(w - base))),
            }
        )

    if method == "equal_weight":
        weights = np.ones(n) / n
        if turnover_limit is not None and float(np.sum(np.abs(weights - w0))) > turnover_limit + 1e-6:
            raise ValueError("Equal weight exceeds the supplied turnover_limit")
    elif method == "cvar":
        losses = -daily.to_numpy(dtype=float)
        count = len(losses)
        if turnover_limit is None:
            objective = np.r_[np.zeros(n), 1.0, np.ones(count) / (0.05 * count)]
            aub = np.c_[losses, -np.ones(count), -np.eye(count)]
            bub = np.zeros(count)
            aeq = np.array([np.r_[np.ones(n), np.zeros(count + 1)]])
            lp_bounds = bounds + [(None, None)] + [(0, None)] * count
        else:
            # Variables: [w (n), alpha (1), u (count), d (n)] where d_i >= |w_i - w0_i|, sum(d) <= L.
            objective = np.r_[np.zeros(n), 1.0, np.ones(count) / (0.05 * count), np.zeros(n)]
            row_cvar = np.c_[losses, -np.ones(count), -np.eye(count), np.zeros((count, n))]
            row_pos = np.c_[np.eye(n), np.zeros((n, 1 + count)), -np.eye(n)]
            row_neg = np.c_[-np.eye(n), np.zeros((n, 1 + count)), -np.eye(n)]
            row_turn = np.r_[np.zeros(n + 1 + count), np.ones(n)][None, :]
            aub = np.vstack([row_cvar, row_pos, row_neg, row_turn])
            bub = np.r_[np.zeros(count), w0, -w0, float(turnover_limit)]
            aeq = np.array([np.r_[np.ones(n), np.zeros(1 + count + n)]])
            lp_bounds = bounds + [(None, None)] + [(0, None)] * count + [(0, None)] * n
        result = linprog(
            objective,
            A_ub=aub,
            b_ub=bub,
            A_eq=aeq,
            b_eq=[1.0],
            bounds=lp_bounds,
            method="highs",
        )
        if not result.success:
            raise ValueError("CVaR solver failed: " + result.message)
        weights = result.x[:n]
    else:
        if method == "black_litterman":
            if not views or set(views) - set(symbols):
                raise ValueError(
                    "Black-Litterman requires views for valid portfolio symbols"
                )
            if not 0 < confidence <= 1:
                raise ValueError("Black-Litterman confidence must be in (0, 1]")
            p = np.array([[float(s == symbol) for s in symbols] for symbol in views])
            q = np.array(list(views.values()), dtype=float)
            tau = 0.05
            tau_sigma = tau * sigma
            prior = risk_aversion * sigma @ (np.ones(n) / n)
            scale = max((1.0 - confidence) / confidence, 1e-9)
            omega_diag = np.maximum(np.diag(p @ tau_sigma @ p.T) * scale, 1e-10)
            omega = np.diag(omega_diag)
            # Numerically stable posterior: mu_bl = prior + tau*Sigma*P^T (P*tau*Sigma*P^T + Omega)^-1 (Q - P*prior)
            s_mat = p @ tau_sigma @ p.T + omega
            mu = prior + tau_sigma @ p.T @ np.linalg.solve(s_mat, q - p @ prior)

            def objective(w):
                return float(risk_aversion * (w @ sigma @ w) / 2.0 - w @ mu)
        elif method == "mean_variance":

            def objective(w):
                return float(-(w @ mu - rf) / math.sqrt(max(float(w @ sigma @ w), 1e-12)))
        elif method == "min_volatility":

            def objective(w):
                return float(w @ sigma @ w)
        elif method == "risk_parity":

            def objective(w):
                contributions = w * (sigma @ w)
                normalized = contributions / max(float(contributions.sum()), 1e-12)
                return float(np.sum((normalized - 1.0 / n) ** 2))
        else:
            raise ValueError("Unknown optimization method")
        result = minimize(
            objective,
            initial,
            bounds=bounds,
            constraints=constraints,
            method="SLSQP",
            options={"maxiter": 2000, "ftol": 1e-12},
        )
        if not result.success:
            raise ValueError("Allocation solver failed: " + result.message)
        weights = result.x
    if (
        abs(weights.sum() - 1.0) > 1e-5
        or weights.min() < min_weight - 1e-6
        or weights.max() > max_weight + 1e-6
    ):
        raise ValueError("Solver returned an invalid allocation")
    if turnover_limit is not None and float(np.sum(np.abs(weights - w0))) > turnover_limit + 1e-4:
        raise ValueError("Solver violated turnover_limit")
    return dict(zip(symbols, map(float, weights)))


def performance(equity, rf=0.02):
    daily = pd.Series(equity, dtype=float).resample("1D").last().dropna()
    returns = daily.pct_change().dropna()
    total = float(daily.iloc[-1] / daily.iloc[0] - 1) if len(daily) else 0.0
    vol = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS)) if len(returns) > 1 else 0.0
    annual = float(returns.mean() * TRADING_DAYS) if len(returns) else 0.0
    cagr = (
        float((1.0 + total) ** (TRADING_DAYS / len(returns)) - 1.0)
        if len(returns) > 0 and (1.0 + total) > 0
        else None
    )
    rf_daily = rf / TRADING_DAYS
    downside = np.minimum(returns.to_numpy(dtype=float) - rf_daily, 0.0) if len(returns) else np.array([])
    down_dev = float(math.sqrt(float(np.mean(downside**2))) * math.sqrt(TRADING_DAYS)) if len(downside) > 1 else 0.0
    sortino = float((annual - rf) / down_dev) if down_dev > 1e-12 else None
    sharpe_se, sharpe_ci = _sharpe_uncertainty(returns, rf=rf)
    full = pd.Series(equity, dtype=float)
    drawdown = full / full.cummax() - 1
    return {
        "total_return": total,
        "annualized_return": annual,
        "cagr": cagr,
        "volatility": vol,
        "sharpe": float((annual - rf) / vol) if vol > 1e-12 else None,
        "sharpe_se": sharpe_se,
        "sharpe_ci_95": sharpe_ci,
        "sortino": sortino,
        "max_drawdown": float(-drawdown.min()) if len(drawdown) else 0.0,
        "observations": len(returns),
    }


def risk_report(dataset, weights, benchmark="SPY", confidence=0.95, shocks=None):
    if not weights or abs(sum(weights.values()) - 1) > 1e-6:
        raise ValueError("Portfolio weights must sum to one")
    prices = daily_prices(aligned_prices(dataset, list(weights)))
    returns = prices.pct_change().dropna()
    if len(returns) < 2:
        raise ValueError("Insufficient daily history for risk metrics")
    cols = list(prices.columns)
    w = np.array([weights[s] for s in cols], dtype=float)
    rp = returns.to_numpy(dtype=float) @ w
    losses = -rp
    cutoff = float(np.quantile(losses, confidence))
    tail = losses[losses >= cutoff]
    rp_mean = float(rp.mean())
    rp_std = float(rp.std(ddof=1))
    z_alpha = float(norm.ppf(confidence))
    parametric_var = max(0.0, float(-rp_mean + z_alpha * rp_std))

    # Cornish-Fisher expansion on the loss distribution L = -rp (positive skew => heavier right loss tail).
    cornish_fisher_var = parametric_var
    if len(losses) >= 4 and rp_std > 1e-12:
        loss_mean = float(losses.mean())
        z_loss = (losses - loss_mean) / rp_std
        skew_loss = float(np.mean(z_loss**3))
        excess_kurt = float(np.mean(z_loss**4) - 3.0)
        z_cf = (
            z_alpha
            + (z_alpha**2 - 1.0) * skew_loss / 6.0
            + (z_alpha**3 - 3.0 * z_alpha) * excess_kurt / 24.0
            - (2.0 * z_alpha**3 - 5.0 * z_alpha) * (skew_loss**2) / 36.0
        )
        cornish_fisher_var = max(0.0, float(loss_mean + z_cf * rp_std))

    # Euler risk decomposition using Ledoit-Wolf shrunk covariance.
    sigma_ann = _covariance_matrix(returns, mode="ledoit_wolf")
    port_var = float(w @ sigma_ann @ w)
    port_vol = math.sqrt(max(port_var, 0.0))
    if port_var > 1e-14:
        marginal = (sigma_ann @ w) / port_vol
        pct_contrib = (w * (sigma_ann @ w)) / port_var
    else:
        marginal = np.zeros(len(cols))
        pct_contrib = np.zeros(len(cols))
    risk_contributions = {
        s: {
            "weight": float(w[i]),
            "marginal_vol": float(marginal[i]),
            "percent_of_risk": float(pct_contrib[i]),
        }
        for i, s in enumerate(cols)
    }

    # Structured stress scenarios (deterministic, read-only research).
    vols = np.sqrt(np.maximum(np.diag(sigma_ann), 1e-12))
    corr_mat = returns.corr().to_numpy(dtype=float)
    corr_mat = np.nan_to_num(corr_mat, nan=0.0)
    np.fill_diagonal(corr_mat, 1.0)
    stressed_corr = np.maximum(corr_mat, 0.90)
    np.fill_diagonal(stressed_corr, 1.0)
    stressed_sigma_corr = _nearest_psd(np.outer(vols, vols) * stressed_corr)
    vol_corr_stress = math.sqrt(max(float(w @ stressed_sigma_corr @ w), 0.0))
    vol_2x_stress = port_vol * 2.0

    stress_scenarios = {
        "equity_crash_20pct": {
            "description": "Uniform -20% instantaneous price shock across all holdings",
            "portfolio_loss": float(sum(w) * 0.20),
        },
        "severe_drawdown_35pct": {
            "description": "Uniform -35% instantaneous price shock across all holdings",
            "portfolio_loss": float(sum(w) * 0.35),
        },
        "volatility_spike_2x": {
            "description": "Realized volatility doubles (2x) while correlations stay fixed",
            "stressed_annualized_vol": float(vol_2x_stress),
            "stressed_daily_var": float(max(0.0, z_alpha * vol_2x_stress / math.sqrt(TRADING_DAYS))),
        },
        "correlation_breakdown_090": {
            "description": "All pairwise correlations jump to at least 0.90 (diversification breakdown)",
            "stressed_annualized_vol": float(vol_corr_stress),
            "vol_increase_ratio": float(vol_corr_stress / port_vol) if port_vol > 1e-12 else 1.0,
            "stressed_daily_var": float(max(0.0, z_alpha * vol_corr_stress / math.sqrt(TRADING_DAYS))),
        },
    }
    if shocks:
        stress_scenarios["custom_shock"] = {
            "description": "User-supplied per-symbol shock vector",
            "portfolio_loss": float(
                -sum(weights[s] * shocks.get(s, -0.2) for s in weights)
            ),
        }

    var_ci, es_ci = _block_bootstrap_tail_ci(losses, confidence)

    equity = pd.Series(np.r_[1, np.cumprod(1 + rp)], index=prices.index)
    report = performance(equity)
    report.update(
        {
            "historical_var": max(0.0, cutoff),
            "expected_shortfall": max(0.0, float(tail.mean())),
            "parametric_var": parametric_var,
            "cornish_fisher_var": cornish_fisher_var,
            "confidence": confidence,
            "risk_contributions": risk_contributions,
            "stress_scenarios": stress_scenarios,
            "uncertainty": {
                "sharpe_se": report["sharpe_se"],
                "sharpe_ci_95": report["sharpe_ci_95"],
                "historical_var_ci_95": var_ci,
                "expected_shortfall_ci_95": es_ci,
                "method": "Mertens (2002) non-normal Sharpe SE; circular block bootstrap (400 resamples, seed=42) for VaR/ES",
            },
            "metric_definitions": {
                "historical_var": "Daily historical loss quantile at the supplied confidence; not a guaranteed maximum loss",
                "expected_shortfall": "Mean daily loss in the tail at or above historical VaR; not a lower bound on every tail loss",
                "cornish_fisher_var": "4th-order Cornish-Fisher parametric VaR adjusting for sample skewness and excess kurtosis",
                "risk_contributions": "Euler decomposition of Ledoit-Wolf portfolio variance; percentage shares sum to 1.0",
                "benchmark_beta": "Return sensitivity to one benchmark factor; not a volatility ratio or causal attribution",
            },
            "worst_day": float(rp.min()),
            "best_day": float(rp.max()),
            "correlation": returns.corr().to_dict(),
            "stress_loss": float(
                -sum(weights[s] * (shocks or {}).get(s, -0.2) for s in weights)
            ),
        }
    )
    all_prices = daily_prices(aligned_prices(dataset))
    if benchmark in all_prices:
        market = all_prices[benchmark].pct_change().reindex(returns.index).dropna()
        port = pd.Series(rp, index=returns.index).reindex(market.index)
        variance = market.var()
        report["benchmark_beta"] = (
            float(port.cov(market) / variance) if variance > 1e-12 else None
        )
        report["factor_exposures"] = {
            s: float(returns[s].cov(market) / variance) if variance > 1e-12 else None
            for s in returns.columns
        }
        report["factor_definition"] = (
            "Single market factor, benchmark return; not Fama-French attribution"
        )
    return report
