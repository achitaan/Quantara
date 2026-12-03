"""Statistical and quantitative-finance research functions.

Every public function takes a ``Dataset`` and returns plain, JSON-safe Python
values (no NaN/Inf, no numpy scalars): exact numerical metrics plus a
deterministic ``statistical_takeaways`` list that states, in words, what the
numbers do and do not imply. Numbers always come from the arithmetic here; the
sentences only restate them. Results describe past data and are research, not
investment advice. Insufficient or degenerate data raises ``ValueError``.
"""

from math import ceil, exp, isfinite, log, sqrt

import numpy as np
import pandas as pd
from scipy import stats
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.spatial.distance import squareform

from .market import aligned_prices, daily_prices

TRADING_DAYS = 252
EWMA_LAMBDA = 0.94
# MacKinnon (1991) asymptotic critical values for the Engle-Granger residual
# test with two variables and a constant.
ENGLE_GRANGER_CRITICAL = {"1%": -3.90, "5%": -3.34, "10%": -3.04}
NOT_A_FORECAST = (
    "Simulated paths resample or extend past returns; they are not forecasts "
    "and not investment advice."
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _clean(value):
    """Convert numpy/pandas values to plain Python and drop non-finite floats."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return _clean(value.tolist())
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if isfinite(number) else None
    return value


def _symbols(symbols, weights):
    if weights:
        if symbols is not None and set(symbols) != set(weights):
            raise ValueError("symbols must match the portfolio weight symbols")
        return list(weights)
    if symbols is None:
        return None
    unique = list(dict.fromkeys(symbols))
    if not unique:
        raise ValueError("At least one symbol is required")
    return unique


def _returns(dataset, symbols, minimum, weights=None, label="daily return"):
    names = _symbols(symbols, weights)
    prices = daily_prices(aligned_prices(dataset, names))
    returns = prices.pct_change().dropna()
    if len(returns) < minimum:
        raise ValueError(
            f"At least {minimum} {label} observations are required; "
            f"found {len(returns)}"
        )
    return returns


def _weight_vector(columns, weights):
    if not weights:
        return np.full(len(columns), 1 / len(columns)), "equal_weight"
    values = np.array([float(weights[s]) for s in columns])
    if (values < 0).any() or not np.isfinite(values).all():
        raise ValueError("Portfolio weights must be non-negative (long-only)")
    if abs(values.sum() - 1) > 1e-6:
        raise ValueError("Portfolio weights must sum to one")
    return values, "supplied"


def _portfolio_returns(returns, weights):
    vector, _ = _weight_vector(list(returns.columns), weights)
    return pd.Series(returns.to_numpy() @ vector, index=returns.index)


def _require_variance(returns):
    flat = [s for s in returns.columns if returns[s].std(ddof=1) < 1e-12]
    if flat:
        raise ValueError(
            "Zero-variance (constant price) series cannot be analysed: "
            + ", ".join(flat)
        )


def _lag1(values):
    x = np.asarray(values, dtype=float)
    if len(x) < 3 or x[:-1].std() < 1e-14 or x[1:].std() < 1e-14:
        return None
    return float(np.corrcoef(x[:-1], x[1:])[0, 1])


def _condition_number(matrix):
    eig = np.linalg.eigvalsh((matrix + matrix.T) / 2)
    low, high = float(eig.min()), float(eig.max())
    if high <= 0 or low <= high * 1e-14:
        return None  # numerically singular
    return high / low


def _pct(value, digits=1):
    return f"{value * 100:.{digits}f}%"


def _fmt_number(value, digits=2):
    return "n/a" if value is None else f"{value:.{digits}f}"


def _max_drawdown(returns):
    equity = np.r_[1.0, np.cumprod(1 + np.asarray(returns, dtype=float))]
    peak = np.maximum.accumulate(equity)
    drawdown = 1 - equity / peak
    trough = int(drawdown.argmax())
    depth = float(drawdown[trough])
    if depth <= 0:
        return 0.0, 0
    start = int(equity[: trough + 1].argmax())
    return depth, trough - start


# --------------------------------------------------------------------------
# 1. covariance and PCA
# --------------------------------------------------------------------------


def _ledoit_wolf(centered):
    """Ledoit-Wolf (2004) analytical shrinkage toward mu * I; returns (S, F, delta)."""
    t, n = centered.shape
    sample = centered.T @ centered / t
    mu = np.trace(sample) / n
    target = mu * np.eye(n)
    d2 = float(np.sum((sample - target) ** 2) / n)
    if d2 <= 1e-30:
        return sample, target, 0.0
    norms = np.sum(centered**2, axis=1)
    b2_bar = float((np.sum(norms**2) - t * np.sum(sample**2)) / (t**2 * n))
    b2 = min(max(b2_bar, 0.0), d2)
    return sample, target, float(b2 / d2)


def covariance_analysis(dataset, symbols=None, shrinkage=None):
    """Annualized covariance, Ledoit-Wolf shrinkage, correlation and PCA."""
    returns = _returns(dataset, symbols, 5)
    if returns.shape[1] < 2:
        raise ValueError("Covariance analysis requires at least two symbols")
    _require_variance(returns)
    names = list(returns.columns)
    n, t = len(names), len(returns)
    centered = returns.to_numpy() - returns.to_numpy().mean(axis=0)
    sample, target, estimated = _ledoit_wolf(centered)
    if shrinkage is None:
        intensity = estimated
    else:
        if not 0 <= float(shrinkage) <= 1:
            raise ValueError("shrinkage must be between 0 and 1")
        intensity = float(shrinkage)
    shrunk = intensity * target + (1 - intensity) * sample
    # Report the unbiased (n - 1) sample covariance, annualized.
    sample_unbiased = returns.cov().to_numpy()
    shrunk_unbiased = shrunk * t / (t - 1)
    sample_annual = sample_unbiased * TRADING_DAYS
    shrunk_annual = shrunk_unbiased * TRADING_DAYS

    corr = returns.corr().to_numpy()
    eigenvalues, _ = np.linalg.eigh(corr)
    eigenvalues = np.clip(eigenvalues[::-1], 0.0, None)
    ratios = eigenvalues / eigenvalues.sum()
    positive = ratios[ratios > 1e-15]
    effective_bets = float(exp(-np.sum(positive * np.log(positive))))
    herfindahl_bets = float(1 / np.sum(ratios**2))

    off = [(corr[i, j], names[i], names[j]) for i in range(n) for j in range(i + 1, n)]
    strongest = max(off, key=lambda item: item[0])
    weakest = min(off, key=lambda item: item[0])
    cond_sample = _condition_number(sample_annual)
    cond_shrunk = _condition_number(shrunk_annual)
    avg_corr = float(np.mean([item[0] for item in off]))

    takeaways = [
        f"{n} assets behave like about {effective_bets:.1f} effective independent "
        f"bets (entropy effective rank of the correlation eigenvalues); "
        + (
            "diversification across holdings is much thinner than the asset count suggests."
            if effective_bets < 0.5 * n
            else "diversification is reasonably close to the asset count."
        ),
        f"The first principal component explains {_pct(ratios[0])} of total "
        f"variance; average pairwise correlation is {avg_corr:.2f}.",
        f"Strongest co-movement: {strongest[1]}/{strongest[2]} "
        f"(correlation {strongest[0]:.2f}); weakest: {weakest[1]}/{weakest[2]} "
        f"(correlation {weakest[0]:.2f}).",
    ]
    if cond_sample is None or cond_sample > 1000:
        takeaways.append(
            "The sample covariance is "
            + (
                "numerically singular"
                if cond_sample is None
                else f"ill-conditioned (condition number {cond_sample:,.0f})"
            )
            + f"; shrinkage (intensity {intensity:.2f}) gives a condition number of "
            + f"{_fmt_number(cond_shrunk, 1)}, so optimizers that invert it are far more stable."
        )
    else:
        takeaways.append(
            f"The sample covariance is well-conditioned (condition number "
            f"{cond_sample:,.1f}); shrinkage intensity {intensity:.2f} changes it modestly."
        )
    if t < 3 * n:
        takeaways.append(
            f"Only {t} return observations for {n} assets: sample correlations "
            "are noisy and the structure above may not persist."
        )
    if weakest[0] < 0:
        takeaways.append(
            f"{weakest[1]} and {weakest[2]} moved in opposite directions on average "
            "in this sample; negative correlation estimates are unstable out of sample."
        )

    return _clean(
        {
            "symbols": names,
            "observations": t,
            "annualization": TRADING_DAYS,
            "sample_covariance": sample_annual,
            "shrunk_covariance": shrunk_annual,
            "shrinkage_intensity": intensity,
            "shrinkage_source": "estimated" if shrinkage is None else "supplied",
            "correlation": corr,
            "condition_number": {"sample": cond_sample, "shrunk": cond_shrunk},
            "pca": {
                "eigenvalues": eigenvalues,
                "explained_variance_ratio": ratios,
                "effective_bets": effective_bets,
                "effective_bets_inverse_herfindahl": herfindahl_bets,
            },
            "average_correlation": avg_corr,
            "strongest_pair": {
                "symbols": [strongest[1], strongest[2]],
                "correlation": strongest[0],
            },
            "weakest_pair": {
                "symbols": [weakest[1], weakest[2]],
                "correlation": weakest[0],
            },
            "definitions": {
                "sample_covariance": "Unbiased (n-1) covariance of daily simple returns times 252",
                "shrunk_covariance": "Ledoit-Wolf analytical shrinkage toward a constant-variance diagonal (mean variance times identity)",
                "shrinkage_intensity": "Weight on the diagonal target, between 0 (pure sample) and 1 (pure target)",
                "condition_number": "Largest over smallest eigenvalue; null means numerically singular",
                "effective_bets": "exp(-sum p_i ln p_i) where p_i are the correlation-matrix eigenvalues divided by their sum (entropy effective rank)",
                "effective_bets_inverse_herfindahl": "1 / sum p_i^2 on the same eigenvalue shares, a stricter alternative",
                "pca": "Eigen-decomposition of the correlation matrix, so every asset counts equally regardless of volatility",
            },
            "statistical_takeaways": takeaways,
        }
    )


# --------------------------------------------------------------------------
# 2. return distribution
# --------------------------------------------------------------------------


def _series_stats(values, rf):
    x = np.asarray(values, dtype=float)
    n = len(x)
    std = float(x.std(ddof=1))
    if std < 1e-12:
        raise ValueError("Zero-variance return series cannot be analysed")
    annual_return = float(x.mean() * TRADING_DAYS)
    annual_vol = std * sqrt(TRADING_DAYS)
    jb_stat, jb_p = stats.jarque_bera(x)
    downside = np.minimum(x - rf / TRADING_DAYS, 0.0)
    downside_dev = float(np.sqrt(np.mean(downside**2)) * sqrt(TRADING_DAYS))
    depth, days = _max_drawdown(x)
    gains, losses = float(x[x > 0].sum()), float(-x[x < 0].sum())
    return {
        "observations": n,
        "annualized_return": annual_return,
        "annualized_volatility": annual_vol,
        "skewness": float(stats.skew(x, bias=False)) if n > 2 else 0.0,
        "excess_kurtosis": float(stats.kurtosis(x, fisher=True, bias=False))
        if n > 3
        else 0.0,
        "jarque_bera_stat": float(jb_stat),
        "jarque_bera_pvalue": float(jb_p),
        "normal_rejected_5pct": bool(jb_p < 0.05),
        "sortino_ratio": (annual_return - rf) / downside_dev
        if downside_dev > 1e-12
        else None,
        "calmar_ratio": annual_return / depth if depth > 1e-12 else None,
        "omega_ratio": gains / losses if losses > 1e-12 else None,
        "lag1_autocorrelation": _lag1(x),
        "max_drawdown": depth,
        "max_drawdown_days": days,
    }


def _distribution_lines(name, row, headline):
    lines = []
    n = row["observations"]
    notable = False
    if row["normal_rejected_5pct"]:
        notable = True
        lines.append(
            f"{name}: returns reject normality at 5% (Jarque-Bera p={row['jarque_bera_pvalue']:.3f}, "
            f"excess kurtosis {row['excess_kurtosis']:.2f}), so a parametric normal VaR "
            "is likely to understate tail risk."
        )
    elif headline:
        lines.append(
            f"{name}: normality is not rejected at 5% (Jarque-Bera p={row['jarque_bera_pvalue']:.3f}); "
            f"with only {n} observations this test has limited power, so fat tails cannot be ruled out."
        )
    if row["skewness"] <= -0.5:
        notable = True
        lines.append(
            f"{name}: negative skew ({row['skewness']:.2f}) means large losses were more extreme than large gains."
        )
    elif row["skewness"] >= 0.5:
        notable = True
        lines.append(
            f"{name}: positive skew ({row['skewness']:.2f}) means large gains were more extreme than large losses."
        )
    elif headline:
        lines.append(f"{name}: skew is modest ({row['skewness']:.2f}).")
    ac = row["lag1_autocorrelation"]
    if ac is not None:
        band = 1.96 / sqrt(n)
        if ac > band:
            notable = True
            lines.append(
                f"{name}: lag-1 autocorrelation {ac:.2f} exceeds the ±{band:.2f} noise band, "
                "a momentum-like pattern (up days tended to follow up days)."
            )
        elif ac < -band:
            notable = True
            lines.append(
                f"{name}: lag-1 autocorrelation {ac:.2f} is below the ±{band:.2f} noise band, "
                "a mean-reverting pattern (up days tended to follow down days)."
            )
        elif headline:
            lines.append(
                f"{name}: lag-1 autocorrelation {ac:.2f} is inside the ±{band:.2f} noise band, "
                "so no statistically meaningful momentum or mean reversion at daily horizon."
            )
    if headline:
        lines.append(
            f"{name}: maximum drawdown {_pct(row['max_drawdown'])} over "
            f"{row['max_drawdown_days']} daily observations peak-to-trough."
        )
    return lines if (headline or notable) else []


def distribution_stats(dataset, symbols=None, weights=None, rf=0.02):
    """Moments, normality test, downside ratios and drawdown per symbol and portfolio."""
    returns = _returns(dataset, symbols, 10, weights)
    _require_variance(returns)
    portfolio = _portfolio_returns(returns, weights)
    _, weighting = _weight_vector(list(returns.columns), weights)
    series = {s: _series_stats(returns[s], rf) for s in returns.columns}
    series["PORTFOLIO"] = _series_stats(portfolio, rf)

    takeaways = _distribution_lines("Portfolio", series["PORTFOLIO"], True)
    for name in returns.columns:
        takeaways += _distribution_lines(name, series[name], False)
    rejected = [s for s in returns.columns if series[s]["normal_rejected_5pct"]]
    if len(returns.columns) > 1:
        takeaways.append(
            f"{len(rejected)} of {len(returns.columns)} individual symbols reject normality at 5%."
        )

    return _clean(
        {
            "symbols": list(returns.columns),
            "observations": len(returns),
            "weighting": weighting,
            "weights": dict(
                zip(returns.columns, _weight_vector(list(returns.columns), weights)[0])
            ),
            "risk_free_rate": rf,
            "series": series,
            "definitions": {
                "annualized_return": "Mean daily simple return times 252",
                "annualized_volatility": "Daily sample standard deviation times sqrt(252)",
                "skewness": "Adjusted Fisher-Pearson sample skewness",
                "excess_kurtosis": "Sample excess kurtosis (0 for a normal distribution)",
                "jarque_bera": "Test that skewness and kurtosis match a normal distribution; p below 0.05 rejects normality",
                "sortino_ratio": "(annualized return - rf) / annualized downside deviation below rf/252",
                "calmar_ratio": "Annualized return / maximum drawdown; null when no drawdown",
                "omega_ratio": "Sum of gains over sum of losses at threshold 0; null when no losses",
                "lag1_autocorrelation": "Correlation of each daily return with the previous one",
                "max_drawdown": "Largest peak-to-trough fall of the compounded equity curve, as a positive fraction",
                "max_drawdown_days": "Daily observations between the peak and the trough of that maximum drawdown",
            },
            "statistical_takeaways": takeaways,
        }
    )


# --------------------------------------------------------------------------
# 3. cointegration
# --------------------------------------------------------------------------


def _hurst(spread):
    """Slope of log std(x[t+tau] - x[t]) against log tau; 0.5 is a random walk."""
    x = np.asarray(spread, dtype=float)
    lags = np.arange(2, min(20, len(x) // 3) + 1)
    spreads = np.array([np.std(x[lag:] - x[:-lag]) for lag in lags])
    if len(lags) < 2 or (spreads <= 1e-14).any():
        return None
    slope = np.polyfit(np.log(lags), np.log(spreads), 1)[0]
    return float(min(1.0, max(0.0, slope)))


def _mackinnon_eg_critical(n_obs):
    """MacKinnon (2010) finite-sample Engle-Granger critical values (2 variables, constant)."""
    t = max(float(n_obs), 20.0)
    return {
        "1%": round(-3.9001 - 10.534 / t - 30.03 / (t**2), 3),
        "5%": round(-3.3377 - 5.967 / t - 8.98 / (t**2), 3),
        "10%": round(-3.0462 - 4.069 / t - 5.73 / (t**2), 3),
    }


def _adf_regression(spread, lags):
    """Run ADF regression d(e_t) = c + gamma * e_{t-1} + sum phi_k d(e_{t-k}) + u_t."""
    diff = np.diff(spread)
    lagged = spread[:-1]
    t_eff = len(diff) - lags
    if t_eff <= lags + 3:
        return None
    y = diff[lags:]
    cols = [np.ones(t_eff), lagged[lags:]]
    for k in range(1, lags + 1):
        cols.append(diff[lags - k : len(diff) - k])
    design = np.column_stack(cols)
    coef, *_ = np.linalg.lstsq(design, y, rcond=None)
    resid = y - design @ coef
    k_params = design.shape[1]
    dof = t_eff - k_params
    rss = float(resid @ resid)
    sigma2 = rss / dof
    try:
        xtx_inv = np.linalg.inv(design.T @ design)
    except np.linalg.LinAlgError:
        return None
    gamma = float(coef[1])
    se = float(sqrt(max(sigma2 * xtx_inv[1, 1], 0.0)))
    if se < 1e-14:
        return None
    bic = t_eff * log(max(rss / t_eff, 1e-30)) + k_params * log(t_eff)
    return {
        "lags": lags,
        "gamma": gamma,
        "se": se,
        "adf_stat": gamma / se,
        "bic": bic,
        "t_eff": t_eff,
    }


def cointegration_analysis(dataset, symbol_a, symbol_b, max_lags=None):
    """Engle-Granger two-step cointegration test with BIC-selected ADF lags & uncertainty."""
    if symbol_a == symbol_b:
        raise ValueError("Cointegration requires two different symbols")
    prices = daily_prices(aligned_prices(dataset, [symbol_a, symbol_b])).dropna()
    if len(prices) < 20:
        raise ValueError(
            f"At least 20 aligned daily observations are required; found {len(prices)}"
        )
    la, lb = np.log(prices[symbol_a].to_numpy()), np.log(prices[symbol_b].to_numpy())
    if lb.std() < 1e-12:
        raise ValueError(
            f"{symbol_b} has constant prices; the hedge ratio is undefined"
        )
    design = np.c_[np.ones(len(lb)), lb]
    (intercept, beta), *_ = np.linalg.lstsq(design, la, rcond=None)
    spread = la - intercept - beta * lb
    total = float(np.sum((la - la.mean()) ** 2))
    r_squared = 1 - float(np.sum(spread**2)) / total if total > 0 else 0.0
    spread_std = float(spread.std(ddof=1))
    if spread_std < 1e-10:
        raise ValueError("Spread has no variance (series are exactly proportional)")

    # OLS standard error on hedge ratio (note: non-stationary levels make OLS SE optimistic).
    ols_sigma2 = float(spread @ spread) / max(len(lb) - 2, 1)
    ols_cov = ols_sigma2 * np.linalg.inv(design.T @ design)
    beta_se = float(sqrt(max(ols_cov[1, 1], 0.0)))
    beta_ci = [float(beta - 1.96 * beta_se), float(beta + 1.96 * beta_se)]

    # True Augmented Dickey-Fuller with BIC lag selection (p = 0..max_lags).
    cap = (
        int(max_lags)
        if max_lags is not None
        else min(6, max(0, int(len(prices) ** (1.0 / 3.0))))
    )
    if cap < 0:
        raise ValueError("max_lags must be non-negative")
    candidates = [
        fit for lag in range(cap + 1) if (fit := _adf_regression(spread, lag)) is not None
    ]
    if not candidates:
        raise ValueError("Spread is degenerate; the ADF statistic is undefined")
    best = min(candidates, key=lambda item: item["bic"])
    gamma = best["gamma"]
    se = best["se"]
    adf_stat = best["adf_stat"]
    adf_lags = best["lags"]
    critical = _mackinnon_eg_critical(best["t_eff"])

    half_life = float(-log(2) / log(1 + gamma)) if -1 < gamma < 0 else None
    g_lo, g_hi = gamma - 1.96 * se, gamma + 1.96 * se
    half_life_ci = (
        [float(-log(2) / log(1 + g_lo)), float(-log(2) / log(1 + g_hi))]
        if (-1 < g_lo < 0 and -1 < g_hi < 0)
        else None
    )
    level = next(
        (name for name, value in critical.items() if adf_stat < value),
        None,
    )
    cointegrated = adf_stat < critical["5%"]
    zscore = float((spread[-1] - spread.mean()) / spread_std)
    hurst = _hurst(spread)

    pair = f"{symbol_a}/{symbol_b}"
    takeaways = []
    if cointegrated:
        takeaways.append(
            f"The Engle-Granger ADF({adf_lags}) statistic {adf_stat:.2f} is below the "
            f"finite-sample 5% critical value {critical['5%']:.2f}: the spread of {pair} "
            "looks stationary, so the pair shows statistical mean reversion in this sample."
        )
    else:
        takeaways.append(
            f"The Engle-Granger ADF({adf_lags}) statistic {adf_stat:.2f} does not reach the "
            f"finite-sample 5% critical value {critical['5%']:.2f}: no statistically reliable "
            f"mean reversion in the {pair} spread; apparent relationships may be spurious."
        )
    if half_life is None:
        takeaways.append(
            "The spread shows no pull back toward its mean (mean-reversion coefficient "
            f"{gamma:.3f}), so there is no finite half-life."
        )
    else:
        takeaways.append(
            f"Estimated half-life of {half_life:.1f} trading days: half of a deviation "
            "from the spread's mean is expected to decay in that time."
            + (
                " This is long relative to the sample, so the estimate is fragile."
                if half_life > len(prices) / 4
                else ""
            )
        )
    side = "above" if zscore > 0 else "below"
    takeaways.append(
        f"The latest spread is {abs(zscore):.2f} standard deviations {side} its sample mean"
        + (
            " (an unusually wide deviation)."
            if abs(zscore) >= 2
            else " (within the typical range)."
        )
    )
    if hurst is not None:
        reading = (
            "mean-reverting (below 0.5)"
            if hurst < 0.45
            else "trending (above 0.5)"
            if hurst > 0.55
            else "close to a random walk (about 0.5)"
        )
        takeaways.append(
            f"The Hurst estimate {hurst:.2f} for the spread is {reading}; "
            "Hurst estimates are noisy on short samples."
        )
    takeaways.append(
        f"Hedge ratio {beta:.2f} (±{1.96 * beta_se:.2f}, R² {r_squared:.2f}) is estimated "
        f"in-sample on {len(prices)} observations and can drift; cointegration found in the past can break."
    )

    return _clean(
        {
            "symbol_a": symbol_a,
            "symbol_b": symbol_b,
            "observations": len(prices),
            "hedge_ratio": float(beta),
            "hedge_ratio_se": beta_se,
            "hedge_ratio_ci_95": beta_ci,
            "intercept": float(intercept),
            "r_squared": r_squared,
            "adf_statistic": adf_stat,
            "adf_lags_used": adf_lags,
            "mean_reversion_coefficient": gamma,
            "mean_reversion_se": se,
            "critical_values": critical,
            "significance_level": level,
            "cointegrated_5pct": bool(cointegrated),
            "half_life_days": half_life,
            "half_life_ci_95": half_life_ci,
            "current_zscore": zscore,
            "spread_std": spread_std,
            "hurst_exponent": hurst,
            "definitions": {
                "hedge_ratio": "OLS slope of log price A on log price B",
                "adf_statistic": "t-statistic of gamma in BIC-selected ADF(p) regression on spread residuals",
                "critical_values": "MacKinnon (2010) finite-sample Engle-Granger values for two variables with a constant",
                "half_life_days": "-ln(2) / ln(1 + gamma) when -1 < gamma < 0, otherwise null",
                "current_zscore": "Latest spread residual minus its mean, divided by its standard deviation",
                "hurst_exponent": "Slope of log standard deviation of lagged spread differences against log lag, clamped to [0, 1]; noisy on short samples",
            },
            "statistical_takeaways": takeaways,
        }
    )


# --------------------------------------------------------------------------
# 4. volatility regime
# --------------------------------------------------------------------------


def _ewma_vol(returns, window):
    x = np.asarray(returns, dtype=float)
    seed = x[:window]
    variance = float(np.mean(seed**2))
    for value in x[window:]:
        variance = EWMA_LAMBDA * variance + (1 - EWMA_LAMBDA) * value**2
    return sqrt(variance * TRADING_DAYS)


def _mean_offdiag(matrix):
    n = matrix.shape[0]
    values = matrix[np.triu_indices(n, k=1)]
    if not np.isfinite(values).all():
        return None
    return float(values.mean())


def regime_analysis(dataset, symbols=None, weights=None, window=20):
    """Rolling volatility regime, volatility clustering and correlation spikes."""
    if int(window) != window or window < 2:
        raise ValueError("window must be an integer of at least 2")
    window = int(window)
    returns = _returns(dataset, symbols, window + 5, weights)
    portfolio = _portfolio_returns(returns, weights)
    rolling = (portfolio.rolling(window).std(ddof=1) * sqrt(TRADING_DAYS)).dropna()
    current = float(rolling.iloc[-1])
    full_vol = float(portfolio.std(ddof=1) * sqrt(TRADING_DAYS))
    values = rolling.to_numpy()
    percentile = float(
        (np.sum(values < current) + 0.5 * np.sum(values == current)) / len(values) * 100
    )
    regime = "low" if percentile < 33 else "elevated" if percentile > 67 else "normal"
    ewma = float(_ewma_vol(portfolio, window))
    clustering = _lag1(portfolio.to_numpy() ** 2)

    picks = np.unique(
        np.linspace(0, len(rolling) - 1, min(60, len(rolling))).round().astype(int)
    )
    series = [
        {"date": rolling.index[i].strftime("%Y-%m-%d"), "vol": float(rolling.iloc[i])}
        for i in picks
    ]

    current_corr = full_corr = None
    if returns.shape[1] >= 2:
        full_corr = _mean_offdiag(returns.corr().to_numpy())
        current_corr = _mean_offdiag(returns.iloc[-window:].corr().to_numpy())
    spike = (
        None
        if current_corr is None or full_corr is None
        else bool(current_corr - full_corr > 0.15)
    )

    takeaways = [
        f"Current {window}-day annualized volatility is {_pct(current)} versus "
        f"{_pct(full_vol)} over the full sample; it sits at the {percentile:.0f}th percentile "
        f"of its own history, a {regime} regime."
    ]
    ratio_text = f"EWMA (RiskMetrics λ=0.94) volatility is {_pct(ewma)}, " + (
        "above the rolling estimate, so the most recent days are more volatile than the window average."
        if ewma > current * 1.1
        else "below the rolling estimate, so the most recent days are calmer than the window average."
        if ewma < current * 0.9
        else "consistent with the rolling estimate."
    )
    takeaways.append(ratio_text)
    if clustering is not None:
        takeaways.append(
            f"Lag-1 autocorrelation of squared returns is {clustering:.2f}: "
            + (
                "volatility clusters (calm and turbulent days tend to come in streaks), "
                "so today's volatility is informative about tomorrow's."
                if clustering > 0.1
                else "no strong volatility clustering is visible in this sample."
            )
        )
    if spike is True:
        takeaways.append(
            f"Average pairwise correlation over the last {window} days is {current_corr:.2f} versus "
            f"{full_corr:.2f} for the full sample: correlations are currently spiking, "
            "which reduces diversification when it is needed most."
        )
    elif spike is False:
        takeaways.append(
            f"Average pairwise correlation over the last {window} days ({current_corr:.2f}) is "
            f"not materially above the full-sample level ({full_corr:.2f})."
        )
    takeaways.append(
        "Regimes are labelled by the current volatility's rank within its own sample "
        "history; with few observations the ranking is unstable and is not a forecast."
    )

    return _clean(
        {
            "observations": len(returns),
            "window": window,
            "current_vol": current,
            "full_sample_vol": full_vol,
            "vol_percentile": percentile,
            "ewma_vol": ewma,
            "regime": regime,
            "vol_clustering_autocorr": clustering,
            "rolling_avg_correlation_current": current_corr,
            "full_sample_avg_correlation": full_corr,
            "correlation_spiking": spike,
            "rolling_volatility": series,
            "definitions": {
                "current_vol": "Latest rolling-window standard deviation of portfolio daily returns times sqrt(252)",
                "vol_percentile": "Mid-rank percentile (0-100) of current_vol among all rolling volatilities in the sample",
                "regime": "low below the 33rd percentile, elevated above the 67th, otherwise normal",
                "ewma_vol": "RiskMetrics exponentially weighted volatility, lambda 0.94, zero-mean, seeded with the first window",
                "vol_clustering_autocorr": "Lag-1 autocorrelation of squared portfolio returns",
                "correlation_spiking": "True when the latest-window average correlation exceeds the full-sample average by more than 0.15",
            },
            "statistical_takeaways": takeaways,
        }
    )


# --------------------------------------------------------------------------
# 5. Monte Carlo
# --------------------------------------------------------------------------

BLOCK_LENGTH = 5


def _simulation_summary(daily):
    paths, horizon = daily.shape
    growth = np.cumprod(np.maximum(1 + daily, 0.0), axis=1)
    terminal = growth[:, -1] - 1
    equity = np.c_[np.ones(paths), growth]
    drawdown = 1 - equity / np.maximum.accumulate(equity, axis=1)
    worst = drawdown.max(axis=1)
    p05, p25, p50, p75, p95 = np.quantile(terminal, [0.05, 0.25, 0.5, 0.75, 0.95])
    return {
        "p05": float(p05),
        "p25": float(p25),
        "p50": float(p50),
        "p75": float(p75),
        "p95": float(p95),
        "prob_loss": float(np.mean(terminal < 0)),
        "prob_drawdown_10pct": float(np.mean(worst >= 0.10)),
        "prob_drawdown_20pct": float(np.mean(worst >= 0.20)),
    }


def monte_carlo_analysis(dataset, weights=None, horizon_days=60, paths=1000, seed=42):
    """Seeded block-bootstrap versus parametric-normal portfolio simulation."""
    if int(horizon_days) != horizon_days or not 1 <= horizon_days <= 1260:
        raise ValueError("horizon_days must be an integer between 1 and 1260")
    if int(paths) != paths or not 100 <= paths <= 20000:
        raise ValueError("paths must be an integer between 100 and 20000")
    horizon_days, paths = int(horizon_days), int(paths)
    returns = _returns(dataset, None, 10, weights)
    portfolio = _portfolio_returns(returns, weights).to_numpy()
    mean, std = float(portfolio.mean()), float(portfolio.std(ddof=1))
    if std < 1e-12:
        raise ValueError("Zero-variance portfolio cannot be simulated")

    rng = np.random.default_rng(seed)
    blocks = ceil(horizon_days / BLOCK_LENGTH)
    starts = rng.integers(0, len(portfolio) - BLOCK_LENGTH + 1, size=(paths, blocks))
    index = (starts[:, :, None] + np.arange(BLOCK_LENGTH)).reshape(paths, -1)
    boot_daily = portfolio[index][:, :horizon_days]
    normal_daily = rng.normal(mean, std, size=(paths, horizon_days))
    bootstrap = _simulation_summary(boot_daily)
    normal = _simulation_summary(normal_daily)

    gap = bootstrap["p05"] - normal["p05"]
    if gap < -0.005:
        tail = (
            f"The bootstrap 5th-percentile terminal return ({_pct(bootstrap['p05'])}) is worse than the "
            f"normal one ({_pct(normal['p05'])}): historical fat tails and volatility clustering "
            "made the downside deeper than a Gaussian assumption implies."
        )
    elif gap > 0.005:
        tail = (
            f"The bootstrap 5th-percentile terminal return ({_pct(bootstrap['p05'])}) is milder than the "
            f"normal one ({_pct(normal['p05'])}): the sample history was less extreme than a "
            "Gaussian of the same volatility."
        )
    else:
        tail = (
            f"Bootstrap and normal 5th-percentile terminal returns are similar "
            f"({_pct(bootstrap['p05'])} versus {_pct(normal['p05'])}): the Gaussian assumption "
            "does not visibly misstate the downside tail on this sample."
        )
    takeaways = [
        f"Over {horizon_days} trading days the bootstrap median terminal return is "
        f"{_pct(bootstrap['p50'])} with a {_pct(bootstrap['prob_loss'])} chance of finishing below zero "
        f"(normal: {_pct(normal['prob_loss'])}).",
        tail,
        f"Probability of a drawdown of at least 10%: {_pct(bootstrap['prob_drawdown_10pct'])} bootstrap, "
        f"{_pct(normal['prob_drawdown_10pct'])} normal; at least 20%: "
        f"{_pct(bootstrap['prob_drawdown_20pct'])} bootstrap, {_pct(normal['prob_drawdown_20pct'])} normal.",
        f"Both models reuse the historical mean daily return ({_pct(mean, 3)}), so the sample's "
        "past drift is assumed to continue; short samples make that drift very uncertain.",
        NOT_A_FORECAST,
    ]

    return _clean(
        {
            "symbols": list(returns.columns),
            "observations": len(portfolio),
            "horizon_days": horizon_days,
            "paths": paths,
            "seed": int(seed),
            "block_length": BLOCK_LENGTH,
            "historical": {
                "daily_mean": mean,
                "daily_std": std,
                "annualized_volatility": std * sqrt(TRADING_DAYS),
            },
            "bootstrap": bootstrap,
            "normal": normal,
            "definitions": {
                "bootstrap": "Moving block bootstrap (blocks of 5 consecutive days) of historical daily portfolio returns, preserving short-term volatility clustering",
                "normal": "Independent normal daily returns with the same mean and standard deviation as history",
                "p05": "5th percentile of terminal cumulative return over the horizon (p25, p50, p75, p95 likewise)",
                "prob_drawdown_10pct": "Share of paths whose peak-to-trough fall reaches at least 10% at any point",
            },
            "statistical_takeaways": takeaways,
        }
    )


# --------------------------------------------------------------------------
# 6. Hierarchical risk parity
# --------------------------------------------------------------------------


def _cluster_variance(cov, items):
    sub = cov[np.ix_(items, items)]
    inverse = 1 / np.diag(sub)
    w = inverse / inverse.sum()
    return float(w @ sub @ w)


def _recursive_bisection(cov, order):
    weights = np.ones(len(cov))
    stack = [list(order)]
    while stack:
        cluster = stack.pop()
        if len(cluster) < 2:
            continue
        mid = len(cluster) // 2
        left, right = cluster[:mid], cluster[mid:]
        var_left, var_right = (
            _cluster_variance(cov, left),
            _cluster_variance(cov, right),
        )
        alpha = 1 - var_left / (var_left + var_right)
        weights[left] *= alpha
        weights[right] *= 1 - alpha
        stack += [left, right]
    return weights


def hrp_allocation(dataset, symbols=None):
    """Lopez de Prado hierarchical risk parity (single linkage, long-only)."""
    returns = _returns(dataset, symbols, 5)
    if returns.shape[1] < 2:
        raise ValueError("Hierarchical risk parity requires at least two symbols")
    _require_variance(returns)
    names = list(returns.columns)
    n = len(names)
    cov = returns.cov().to_numpy()
    corr = np.clip(returns.corr().to_numpy(), -1.0, 1.0)
    distance = np.sqrt((1 - corr) / 2)
    np.fill_diagonal(distance, 0.0)
    tree = linkage(squareform(distance, checks=False), method="single")
    order = [int(i) for i in leaves_list(tree)]
    weights = _recursive_bisection(cov, order)
    weights = weights / weights.sum()

    vols = np.sqrt(np.diag(cov)) * sqrt(TRADING_DAYS)
    hrp_vol = float(sqrt(weights @ cov @ weights * TRADING_DAYS))
    equal = np.full(n, 1 / n)
    equal_vol = float(sqrt(equal @ cov @ equal * TRADING_DAYS))
    ratio = float(weights @ vols / hrp_vol)
    equal_ratio = float(equal @ vols / equal_vol)
    effective_holdings = float(1 / np.sum(weights**2))
    top = int(weights.argmax())
    low = int(weights.argmin())

    takeaways = [
        f"HRP allocates the most to {names[top]} ({_pct(weights[top])}) and the least to "
        f"{names[low]} ({_pct(weights[low])}), using only the correlation tree and variances; "
        "no expected returns and no matrix inversion are involved.",
        f"HRP annualized volatility is {_pct(hrp_vol)} versus {_pct(equal_vol)} for equal weight "
        + (
            "(lower risk in-sample)."
            if hrp_vol < equal_vol
            else "(not lower in-sample)."
        ),
        f"Diversification ratio {ratio:.2f} (equal weight: {equal_ratio:.2f}); values above 1 mean "
        "weighted asset volatilities exceed portfolio volatility because of imperfect correlation.",
        f"Weights equal about {effective_holdings:.1f} effective holdings out of {n}.",
        "Weights come from in-sample covariance over "
        f"{len(returns)} observations; they are a research allocation and are not investment advice.",
    ]

    return _clean(
        {
            "symbols": names,
            "observations": len(returns),
            "weights": dict(zip(names, weights)),
            "cluster_order": [names[i] for i in order],
            "portfolio_volatility": hrp_vol,
            "equal_weight_volatility": equal_vol,
            "diversification_ratio": ratio,
            "equal_weight_diversification_ratio": equal_ratio,
            "effective_holdings": effective_holdings,
            "definitions": {
                "weights": "Long-only HRP weights summing to one, from recursive bisection with inverse-variance cluster risk",
                "cluster_order": "Symbols in quasi-diagonal order from single-linkage clustering on distance sqrt((1 - correlation) / 2)",
                "portfolio_volatility": "Annualized volatility of the HRP portfolio under the sample covariance",
                "diversification_ratio": "Weighted average asset volatility divided by portfolio volatility",
            },
            "statistical_takeaways": takeaways,
        }
    )
