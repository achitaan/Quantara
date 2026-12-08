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
from scipy.optimize import minimize
from scipy.spatial.distance import squareform

from .market import aligned_prices, daily_prices, version
from .serialization import clean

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


# --------------------------------------------------------------------------
# 6b. condition-number-aware adaptive allocation (HRP vs shrunk GMV)
# --------------------------------------------------------------------------

ADAPTIVE_REFERENCES = [
    "Ledoit, O. & Wolf, M. (2004). A well-conditioned estimator for large-dimensional covariance "
    "matrices. Journal of Multivariate Analysis 88(2), 365-411",
    "Lopez de Prado, M. (2016). Building Diversified Portfolios that Outperform Out of Sample. "
    "Journal of Portfolio Management 42(4), 59-69",
    "RiskHub (2026). HRP versus shrunk minimum variance: a bias-variance tradeoff governed by "
    "sample depth T/N and covariance conditioning",
]


def _long_only_gmv(cov):
    """Long-only global minimum variance: min w'Cw subject to sum w = 1, w >= 0 (SLSQP)."""
    n = len(cov)
    scale = float(np.trace(cov) / n)
    scaled = cov / scale if scale > 0 else cov
    start = np.full(n, 1.0 / n)
    result = minimize(
        lambda w: float(w @ scaled @ w),
        start,
        jac=lambda w: 2.0 * scaled @ w,
        method="SLSQP",
        bounds=[(0.0, 1.0)] * n,
        constraints=[
            {"type": "eq", "fun": lambda w: float(w.sum() - 1.0), "jac": lambda w: np.ones(n)}
        ],
        options={"ftol": 1e-14, "maxiter": 1000},
    )
    weights = np.clip(np.asarray(result.x, dtype=float), 0.0, None)
    if not np.isfinite(weights).all() or weights.sum() <= 0:
        weights, converged = start, False
    else:
        converged = bool(result.success)
    return weights / weights.sum(), converged


def adaptive_allocation(dataset, symbols=None, *, condition_threshold=50.0, min_ratio_tn=60.0):
    """Choose HRP or Ledoit-Wolf shrunk long-only GMV from sample depth and conditioning.

    Inverting a covariance matrix pays off only when it is estimated well: enough
    observations per asset (T/N) and a moderate condition number of the raw sample
    covariance. Otherwise HRP, which never inverts the matrix, is the lower-variance choice.
    """
    returns = _returns(dataset, symbols, 5)
    if returns.shape[1] < 2:
        raise ValueError("Adaptive allocation requires at least two symbols")
    _require_variance(returns)
    names = list(returns.columns)
    t, n = len(returns), len(names)
    values = returns.to_numpy()
    sample_cov = returns.cov().to_numpy()
    eig = np.linalg.eigvalsh((sample_cov + sample_cov.T) / 2)
    # A relative floor: an eigenvalue below 1e-12 of the largest is numerical noise, whatever
    # the units of the returns, so the condition number stays finite and scale-invariant.
    max_eig = float(eig.max())
    floor = max(1e-18, 1e-12 * max_eig)
    condition = float(max_eig / max(float(eig.min()), floor))
    t_over_n = t / n
    centered = values - values.mean(axis=0)
    sample, target, intensity = _ledoit_wolf(centered)
    shrunk = (intensity * target + (1 - intensity) * sample) * t / (t - 1)

    hrp = hrp_allocation(dataset, names)
    hrp_vector = np.array([float(hrp["weights"][s]) for s in names])
    gmv_vector, converged = _long_only_gmv(shrunk)
    short_sample = t_over_n < min_ratio_tn
    ill_conditioned = condition > condition_threshold
    # An optimizer that did not converge gives weights nobody should act on: fall back to HRP.
    method = "hrp" if short_sample or ill_conditioned or not converged else "shrunk_gmv"
    recommended = hrp_vector if method == "hrp" else gmv_vector

    def vol(w):
        return float(sqrt(max(float(w @ shrunk @ w), 0.0) * TRADING_DAYS))

    if method == "hrp":
        why = " and ".join(
            part
            for part in (
                f"T/N = {t_over_n:.1f} is below {min_ratio_tn:g}" if short_sample else "",
                f"the sample covariance condition number {condition:,.1f} exceeds "
                f"{condition_threshold:g}"
                if ill_conditioned
                else "",
                "the shrunk minimum-variance optimizer (SLSQP) did not converge"
                if not converged
                else "",
            )
            if part
        )
        verdict = (
            f"Recommended: HRP, because {why}; inverting a noisy covariance would amplify "
            "estimation error (Ledoit-Wolf bias-variance tradeoff), and HRP never inverts it."
        )
    else:
        verdict = (
            f"Recommended: Ledoit-Wolf shrunk minimum variance, because T/N = {t_over_n:.1f} "
            f">= {min_ratio_tn:g} and the condition number {condition:,.1f} <= "
            f"{condition_threshold:g}, so the shrunk covariance is estimated well enough to invert."
        )
    takeaways = [
        verdict,
        f"{t} daily return observations for {n} assets; Ledoit-Wolf shrinkage intensity "
        f"{intensity:.2f} toward a constant-variance diagonal.",
        f"Annualized volatility under the shrunk covariance: HRP {_pct(vol(hrp_vector))}, "
        f"shrunk GMV {_pct(vol(gmv_vector))} (in-sample; out-of-sample risk will differ).",
        "Both weight vectors are long-only and sum to one; they are a research allocation and "
        "are not investment advice.",
    ]
    if not converged:
        takeaways.append("The minimum-variance optimizer did not report convergence; treat its weights with care.")
    return _clean(
        {
            "symbols": names,
            "observations": t,
            "dataset_version": version(dataset),
            "recommended_method": method,
            "recommended_weights": dict(zip(names, recommended)),
            "hrp_weights": dict(zip(names, hrp_vector)),
            "shrunk_gmv_weights": dict(zip(names, gmv_vector)),
            "condition_number": condition,
            "t_over_n": t_over_n,
            "condition_threshold": float(condition_threshold),
            "min_ratio_tn": float(min_ratio_tn),
            "shrinkage_intensity": intensity,
            "gmv_converged": converged,
            "hrp_volatility": vol(hrp_vector),
            "shrunk_gmv_volatility": vol(gmv_vector),
            "statistical_takeaways": takeaways,
            "assumptions": [
                "Daily simple returns of aligned closes; covariance estimated over the whole sample",
                "Condition number of the unbiased sample covariance: largest over max(smallest, "
                "1e-18, 1e-12 x largest) eigenvalue",
                "Shrunk GMV minimizes w' Sigma_LW w subject to sum w = 1 and w >= 0 (SLSQP); "
                "HRP is recommended instead when SLSQP does not converge",
                "HRP uses single-linkage clustering on sqrt((1 - correlation) / 2) and recursive bisection",
                f"Rule: HRP when T/N < {min_ratio_tn:g} or condition number > {condition_threshold:g}, "
                "else shrunk GMV",
            ],
            "limitations": [
                "In-sample estimates; weights and the recommendation can change with the window",
                "Thresholds are heuristics from the bias-variance tradeoff, not a statistical test",
                "No expected returns, transaction costs or turnover are considered",
                "Research only; not investment advice",
            ],
            "references": ADAPTIVE_REFERENCES,
        }
    )


# --------------------------------------------------------------------------
# 7. causal regime diagnostics
# --------------------------------------------------------------------------
#
# Five separate layers. Layers 1, 2 and 4 are strictly causal: the value at bar
# t reads only returns[: t + 1], so changing any later bar cannot change it.
# Layer 3 (Hamilton 1989 Markov switching) is estimated by EM on the whole
# sample and is therefore retrospective, even its "filtered" probabilities.
# Layer 5 buckets returns on bar t by the causal regime known at the close of
# bar t - 1. Every layer is descriptive and advisory (Bulla et al. 2011); none
# of it changes a strategy.

REGIME_DIAGNOSTICS_VERSION = "regime-diagnostics-1"
VOL_REGIMES = ("low", "normal", "elevated")
TREND_REGIMES = ("uptrend", "sideways", "drawdown", "stress")
WARMUP = "warmup"
MIN_PRIOR_OBSERVATIONS = 20
LOW_PERCENTILE, HIGH_PERCENTILE = 100 / 3, 200 / 3
STRESS_DRAWDOWN, DRAWDOWN_LEVEL = -0.15, -0.05
UPTREND_RATIO = 1.01
MS_MIN_OBSERVATIONS = 60
MS_MAX_ITERATIONS = 100
MS_TOLERANCE = 1e-6
MS_VARIANCE_FLOOR = 1e-10
CUSUM_K, CUSUM_H = 0.5, 5.0
CORRELATION_SPIKE = 0.15
REGIME_REFERENCES = [
    "Hamilton, J. D. (1989). A New Approach to the Economic Analysis of Nonstationary Time "
    "Series and the Business Cycle. Econometrica 57(2), 357-384. doi:10.2307/1912559",
    "Kim, C.-J. (1994). Dynamic linear models with Markov-switching. Journal of Econometrics 60, 1-22",
    "Ang, A. & Timmermann, A. (2012). Regime Changes and Financial Markets. "
    "Annual Review of Financial Economics 4, 313-337",
    "Bulla, J., Mergner, S., Bulla, I., Sesboue, A. & Chesneau, C. (2011). Markov-switching "
    "asset allocation: do profitable strategies exist? Journal of Asset Management 12, "
    "330-343. doi:10.1057/jam.2010.27",
    "Page, E. S. (1954). Continuous inspection schemes. Biometrika 41(1/2), 100-115",
]


def _day(stamp):
    return pd.Timestamp(stamp).strftime("%Y-%m-%d")


def _finite(value):
    return None if value is None or not np.isfinite(value) else float(value)


def _causal_vol_labels(r, window):
    """Trailing-window volatility ranked only among the volatilities known at each bar."""
    n = len(r)
    vols = np.full(n, np.nan)
    percentiles = np.full(n, np.nan)
    labels = [WARMUP] * n
    for t in range(window - 1, n):
        vols[t] = float(np.std(r[t - window + 1 : t + 1], ddof=1)) * sqrt(TRADING_DAYS)
        history = vols[window - 1 : t + 1]
        if len(history) - 1 < MIN_PRIOR_OBSERVATIONS:
            continue
        current = vols[t]
        percentile = (
            (np.sum(history < current) + 0.5 * np.sum(history == current)) / len(history) * 100
        )
        percentiles[t] = percentile
        labels[t] = (
            "low"
            if percentile < LOW_PERCENTILE
            else "elevated"
            if percentile >= HIGH_PERCENTILE
            else "normal"
        )
    return vols, percentiles, labels


def _trend_labels(r, trend_window):
    """Expanding-peak drawdown and trailing SMA ratio of the cumulative return index."""
    n = len(r)
    level = np.cumprod(1 + r)
    peak = np.maximum.accumulate(np.maximum(level, 1.0))  # the starting value 1 is a peak too
    drawdown = level / peak - 1
    ratios = np.full(n, np.nan)
    labels = [WARMUP] * n
    for t in range(trend_window - 1, n):
        sma = float(np.mean(level[t - trend_window + 1 : t + 1]))
        ratios[t] = level[t] / sma - 1
        d = drawdown[t]
        labels[t] = (
            "stress"
            if d <= STRESS_DRAWDOWN
            else "drawdown"
            if d <= DRAWDOWN_LEVEL
            else "uptrend"
            if level[t] > UPTREND_RATIO * sma
            else "sideways"
        )
    return drawdown, ratios, labels


def _regime_summary(labels, states):
    """Counts, shares, empirical transition matrix and durations of a labelled series."""
    labelled = [label for label in labels if label in states]
    counts = {s: labelled.count(s) for s in states}
    total = len(labelled)
    shares = {s: (counts[s] / total * 100 if total else None) for s in states}
    moves = {a: {b: 0 for b in states} for a in states}
    for before, after in zip(labels[:-1], labels[1:]):
        if before in moves and after in moves[before]:
            moves[before][after] += 1
    matrix, expected = {}, {}
    for a in states:
        row = sum(moves[a].values())
        matrix[a] = {b: (moves[a][b] / row if row else None) for b in states}
        stay = matrix[a][a]
        expected[a] = None if stay is None or stay >= 1 else 1 / (1 - stay)
    runs = {s: [] for s in states}
    current, length = None, 0
    for label in labels:
        if label == current:
            length += 1
            continue
        if current in runs:
            runs[current].append(length)
        current, length = label, 1
    if current in runs:
        runs[current].append(length)
    average = {s: (float(np.mean(v)) if v else None) for s, v in runs.items()}
    return {
        "labelled_observations": total,
        "counts": counts,
        "shares_pct": shares,
        "transition_counts": moves,
        "transition_matrix": matrix,
        "expected_duration_bars": expected,
        "average_duration_bars": average,
    }


def _normal_logpdf(r, mean, variance):
    return -0.5 * (np.log(2 * np.pi * variance) + (r[:, None] - mean) ** 2 / variance)


def _hamilton_filter(logf, transition, initial):
    """Hamilton (1989) forward filter in log space: P(S_t | I_t) and the log-likelihood."""
    n = len(logf)
    filtered = np.empty((n, 2))
    predicted = np.empty((n, 2))
    loglik = 0.0
    prior = initial
    for t in range(n):
        predicted[t] = prior
        joint = np.log(np.maximum(prior, 1e-300)) + logf[t]
        top = joint.max()
        weights = np.exp(joint - top)
        total = weights.sum()
        filtered[t] = weights / total
        loglik += top + log(total)
        prior = filtered[t] @ transition
    return filtered, predicted, loglik


def _kim_smoother(filtered, predicted, transition):
    """Kim (1994) backward smoother: P(S_t | I_T) and summed joint transition probabilities."""
    n = len(filtered)
    smoothed = np.empty_like(filtered)
    smoothed[-1] = filtered[-1]
    joint_sum = np.zeros((2, 2))
    for t in range(n - 2, -1, -1):
        ratio = smoothed[t + 1] / np.maximum(predicted[t + 1], 1e-300)
        joint = filtered[t][:, None] * transition * ratio[None, :]
        joint /= max(joint.sum(), 1e-300)
        smoothed[t] = joint.sum(axis=1)
        joint_sum += joint
    return smoothed, joint_sum


def _markov_switching(r, stamps, window):
    """Two-state Gaussian Markov-switching model fitted by EM (Baum-Welch / Hamilton-Kim)."""
    n = len(r)
    scope = "full_sample_retrospective"
    if n < MS_MIN_OBSERVATIONS:
        return {
            "status": "insufficient_sample",
            "estimation_scope": scope,
            "reason": (
                f"The Markov-switching model needs at least {MS_MIN_OBSERVATIONS} daily returns "
                f"to estimate two means, two variances and a transition matrix; found {n}."
            ),
            "observations": n,
        }
    rolling = (
        pd.Series(r).rolling(window, min_periods=2).std(ddof=1).bfill().to_numpy()
    )
    high = rolling > np.median(rolling)
    if high.all() or not high.any():
        spread = np.abs(r - r.mean())
        high = spread > np.median(spread)
    if high.all() or not high.any():
        return {
            "status": "degenerate",
            "estimation_scope": scope,
            "reason": "Returns show no variation, so two volatility states cannot be separated.",
            "observations": n,
        }
    mean = np.array([r[~high].mean(), r[high].mean()])
    variance = np.maximum(np.array([r[~high].var(), r[high].var()]), MS_VARIANCE_FLOOR)
    transition = np.array([[0.95, 0.05], [0.05, 0.95]])
    initial = np.array([0.5, 0.5])

    def expectation(mean, variance, transition, initial):
        filtered, predicted, loglik = _hamilton_filter(
            _normal_logpdf(r, mean, variance), transition, initial
        )
        smoothed, joint = _kim_smoother(filtered, predicted, transition)
        return filtered, smoothed, joint, loglik

    filtered, smoothed, joint, loglik = expectation(mean, variance, transition, initial)
    converged, iterations, status = False, 0, "estimated"
    for iterations in range(1, MS_MAX_ITERATIONS + 1):
        mass = smoothed.sum(axis=0)
        if mass.min() < 1e-8:
            status = "collapsed"
            break
        mean = (smoothed * r[:, None]).sum(axis=0) / mass
        variance = np.maximum(
            (smoothed * (r[:, None] - mean) ** 2).sum(axis=0) / mass, MS_VARIANCE_FLOOR
        )
        transition = joint / np.maximum(joint.sum(axis=1, keepdims=True), 1e-300)
        initial = smoothed[0]
        filtered, smoothed, joint, updated = expectation(mean, variance, transition, initial)
        change, loglik = updated - loglik, updated
        if abs(change) < MS_TOLERANCE:
            converged = True
            break
    if variance[0] > variance[1]:  # state 0 is always the lower-volatility state
        order = [1, 0]
        mean, variance = mean[order], variance[order]
        transition = transition[order][:, order]
        filtered, smoothed = filtered[:, order], smoothed[:, order]

    leave = transition[0, 1] + transition[1, 0]
    stationary = (
        [transition[1, 0] / leave, transition[0, 1] / leave] if leave > 0 else [None, None]
    )
    states = {}
    for k, name in enumerate(("low_vol", "high_vol")):
        stay = float(transition[k, k])
        states[name] = {
            "mean_ann": float(mean[k] * TRADING_DAYS),
            "vol_ann": float(sqrt(variance[k] * TRADING_DAYS)),
            "mean_daily": float(mean[k]),
            "vol_daily": float(sqrt(variance[k])),
            "expected_duration_bars": None if stay >= 1 else 1 / (1 - stay),
            "stationary_prob": stationary[k],
            "smoothed_share": float(smoothed[:, k].mean()),
        }
    return {
        "status": status,
        "estimation_scope": scope,
        "scope_warning": (
            "EM parameters (means, variances, transition matrix) are estimated on the full sample, "
            "so even the 'filtered' probabilities use information from after each date through "
            "those parameters. This layer is a retrospective description, never a causal signal."
        ),
        "observations": n,
        "converged": converged,
        "iterations": iterations,
        "log_likelihood": float(loglik),
        "tolerance": MS_TOLERANCE,
        "max_iterations": MS_MAX_ITERATIONS,
        "variance_floor": MS_VARIANCE_FLOOR,
        "states": states,
        "transition_matrix": transition.tolist(),
        "timestamps": stamps,
        "filtered_prob_high_vol": filtered[:, 1].tolist(),
        "smoothed_prob_high_vol": smoothed[:, 1].tolist(),
        "current_filtered_prob_high_vol": float(filtered[-1, 1]),
        "current_smoothed_prob_high_vol": float(smoothed[-1, 1]),
    }


def _rolling_correlation(asset_returns, window):
    """Average pairwise correlation over the trailing window, and its strictly prior median."""
    n = len(asset_returns)
    correlation = np.full(n, np.nan)
    for t in range(window - 1, n):
        block = asset_returns[t - window + 1 : t + 1]
        if (block.std(axis=0, ddof=1) < 1e-14).any():
            continue
        value = _mean_offdiag(np.corrcoef(block, rowvar=False))
        if value is not None:
            correlation[t] = value
    medians = np.full(n, np.nan)
    spikes = [None] * n
    for t in range(n):
        prior = correlation[:t]
        prior = prior[np.isfinite(prior)]
        if len(prior) < MIN_PRIOR_OBSERVATIONS or not np.isfinite(correlation[t]):
            continue
        medians[t] = float(np.median(prior))
        spikes[t] = bool(correlation[t] - medians[t] > CORRELATION_SPIKE)
    return correlation, medians, spikes


def _volatility_cusum(r, stamps):
    """Page (1954) two-sided CUSUM on |return| standardized by its past since the last break."""
    x = np.abs(r)
    n = len(x)
    upper = np.full(n, np.nan)
    lower = np.full(n, np.nan)
    breaks = []
    start, up, down = 0, 0.0, 0.0
    for t in range(n):
        reference = x[start:t]
        if len(reference) < MIN_PRIOR_OBSERVATIONS:
            continue
        spread = float(reference.std(ddof=1))
        if spread < 1e-14:
            continue
        z = (x[t] - float(reference.mean())) / spread
        up = max(0.0, up + z - CUSUM_K)
        down = max(0.0, down - z - CUSUM_K)
        upper[t], lower[t] = up, down
        if up > CUSUM_H or down > CUSUM_H:
            direction = "up" if up >= down else "down"
            breaks.append(
                {"timestamp": stamps[t], "direction": direction, "cusum_stat": max(up, down)}
            )
            start, up, down = t, 0.0, 0.0
    return upper, lower, breaks


def _conditional_stats(values, total):
    x = np.asarray(values, dtype=float)
    n = len(x)
    base = {
        "observations": n,
        "share_pct": (n / total * 100) if total else None,
    }
    if n == 0:
        return {
            **base,
            "annualized_return": None,
            "annualized_vol": None,
            "sharpe": None,
            "hit_rate": None,
            "worst_bar": None,
        }
    annual = float(x.mean() * TRADING_DAYS)
    vol = float(x.std(ddof=1) * sqrt(TRADING_DAYS)) if n >= 2 else None
    return {
        **base,
        "annualized_return": annual,
        "annualized_vol": vol,
        "sharpe": annual / vol if vol is not None and vol > 1e-12 else None,
        "hit_rate": float((x > 0).mean()),
        "worst_bar": float(x.min()),
    }


def _bucket(values, labels, states):
    total = sum(1 for label in labels if label in states)
    return {
        s: _conditional_stats([v for v, label in zip(values, labels) if label == s], total)
        for s in states
    }


def _equity_daily_returns(equity_curve):
    """Daily close-to-close returns of an equity curve, keyed by UTC calendar date."""
    if isinstance(equity_curve, pd.Series):
        series = equity_curve.astype(float)
        index = pd.DatetimeIndex(series.index)
        series.index = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
    else:
        rows = [p for p in equity_curve if p.get("equity") is not None]
        series = pd.Series(
            [float(p["equity"]) for p in rows],
            index=pd.to_datetime([p["timestamp"] for p in rows], utc=True),
        )
    series = series.sort_index()
    daily = series.groupby(series.index.floor("D")).last()
    previous = daily.shift(1)
    returns = (daily / previous - 1)[previous > 0]
    return returns[np.isfinite(returns.to_numpy())]


def _strategy_regime_performance(equity_curve, dates, vol_labels, trend_labels):
    """Bucket strategy returns on bar t by the causal regime known at the close of bar t - 1."""
    returns = _equity_daily_returns(equity_curve)
    positions = dates.get_indexer(returns.index)
    values, vol_prior, trend_prior, bars = [], [], [], []
    for stamp, value, position in zip(returns.index, returns.to_numpy(), positions):
        if position < 1:  # not a dataset bar, or no prior bar with a label
            continue
        values.append(float(value))
        vol_prior.append(vol_labels[position - 1])
        trend_prior.append(trend_labels[position - 1])
        bars.append(
            {
                "timestamp": _day(stamp),
                "prior_timestamp": _day(dates[position - 1]),
                "return": float(value),
                "vol_prior": vol_labels[position - 1],
                "trend_prior": trend_labels[position - 1],
            }
        )
    return {
        "alignment": (
            "Strategy return on bar t (equity at close t over close t-1, minus 1) is bucketed by "
            "the causal regime label computed at the close of bar t-1."
        ),
        "strategy_observations": int(len(returns)),
        "aligned_observations": len(values),
        "unaligned_observations": int(len(returns) - len(values)),
        "by_vol_regime": _bucket(values, vol_prior, VOL_REGIMES),
        "by_trend_regime": _bucket(values, trend_prior, TREND_REGIMES),
        "aligned_bars": bars,
    }


def regime_diagnostics(
    dataset,
    symbols=None,
    weights=None,
    window=20,
    trend_window=60,
    equity_curve=None,
    strategy_source=None,
):
    """Causal volatility, trend and correlation regimes, a retrospective Hamilton (1989)
    Markov-switching fit, CUSUM breaks and regime-conditioned performance.

    Descriptive and advisory only: nothing here changes or recommends changing a strategy.
    """
    for name, value, smallest in (("window", window, 2), ("trend_window", trend_window, 2)):
        if int(value) != value or value < smallest:
            raise ValueError(f"{name} must be an integer of at least {smallest}")
    window, trend_window = int(window), int(trend_window)
    returns = _returns(dataset, symbols, window + 1, weights)
    _, weighting = _weight_vector(list(returns.columns), weights)
    portfolio = _portfolio_returns(returns, weights)
    r = portfolio.to_numpy(dtype=float)
    dates = returns.index
    stamps = [_day(ts) for ts in dates]
    n = len(r)

    # 1. causal volatility regime
    vols, percentiles, vol_labels = _causal_vol_labels(r, window)
    vol_summary = _regime_summary(vol_labels, VOL_REGIMES)
    causal_vol = {
        "causality": "strictly_causal",
        "window": window,
        "min_prior_observations": MIN_PRIOR_OBSERVATIONS,
        "current_regime": vol_labels[-1],
        "current_vol": _finite(vols[-1]),
        "current_percentile": _finite(percentiles[-1]),
        "current_ewma_vol": float(_ewma_vol(r, window)),
        **vol_summary,
        "series": [
            {
                "timestamp": stamps[t],
                "vol": _finite(vols[t]),
                "percentile": _finite(percentiles[t]),
                "regime": vol_labels[t],
            }
            for t in range(n)
        ],
    }

    # 2. causal trend and drawdown regime
    drawdown, ratios, trend_labels = _trend_labels(r, trend_window)
    trend_summary = _regime_summary(trend_labels, TREND_REGIMES)
    trend = {
        "causality": "strictly_causal",
        "trend_window": trend_window,
        "current_regime": trend_labels[-1],
        "current_drawdown": float(drawdown[-1]),
        "current_sma_ratio": _finite(ratios[-1]),
        **trend_summary,
        "series": [
            {
                "timestamp": stamps[t],
                "drawdown": float(drawdown[t]),
                "sma_ratio": _finite(ratios[t]),
                "regime": trend_labels[t],
            }
            for t in range(n)
        ],
    }

    # 3. retrospective Markov-switching model
    markov = _markov_switching(r, stamps, window)

    # 4. causal correlation and structural breaks
    upper, lower, breaks = _volatility_cusum(r, stamps)
    if returns.shape[1] >= 2:
        correlation, medians, spikes = _rolling_correlation(
            returns.to_numpy(dtype=float), window
        )
        rolling_corr = {
            "status": "computed",
            "current_avg_correlation": _finite(correlation[-1]),
            "expanding_median_correlation": _finite(medians[-1]),
            "stress_correlation_spike": spikes[-1],
            "series": [
                {
                    "timestamp": stamps[t],
                    "avg_correlation": _finite(correlation[t]),
                    "expanding_median": _finite(medians[t]),
                    "spike": spikes[t],
                }
                for t in range(n)
            ],
        }
    else:
        rolling_corr = {
            "status": "single_series",
            "reason": "Pairwise correlation needs at least two symbols.",
            "current_avg_correlation": None,
            "expanding_median_correlation": None,
            "stress_correlation_spike": None,
            "series": [],
        }
    breaks_layer = {
        "causality": "strictly_causal",
        "window": window,
        "rolling_correlation": rolling_corr,
        "cusum": {
            "statistic": "absolute portfolio return standardized by its mean and standard deviation "
            "over strictly earlier bars since the last detected break",
            "k": CUSUM_K,
            "h": CUSUM_H,
            "min_reference_observations": MIN_PRIOR_OBSERVATIONS,
            "breaks": breaks,
            "series": [
                {"timestamp": stamps[t], "upper": _finite(upper[t]), "lower": _finite(lower[t])}
                for t in range(n)
            ],
        },
    }

    # 5. regime-conditioned performance (regime at t-1 -> return on bar t)
    performance = {
        "alignment": (
            "Return on bar t is bucketed by the causal regime label computed at the close of bar t-1."
        ),
        "portfolio": {
            "observations": max(n - 1, 0),
            "by_vol_regime": _bucket(r[1:], vol_labels[:-1], VOL_REGIMES),
            "by_trend_regime": _bucket(r[1:], trend_labels[:-1], TREND_REGIMES),
            "aligned_bars": [
                {
                    "timestamp": stamps[t],
                    "prior_timestamp": stamps[t - 1],
                    "return": float(r[t]),
                    "vol_prior": vol_labels[t - 1],
                    "trend_prior": trend_labels[t - 1],
                }
                for t in range(1, n)
            ],
        },
        "strategy": None,
    }
    if equity_curve is not None:
        performance["strategy"] = {
            **({"source": strategy_source} if strategy_source else {}),
            **_strategy_regime_performance(equity_curve, dates, vol_labels, trend_labels),
        }

    takeaways = _regime_takeaways(
        causal_vol, trend, markov, breaks_layer, performance, window, trend_window
    )
    result = {
        "kind": "regime_diagnostics",
        "advisory_only": True,
        "observations": n,
        "symbols": list(returns.columns),
        "weighting": weighting,
        "window": window,
        "trend_window": trend_window,
        "dataset_version": version(dataset),
        "causality": {
            "causal_vol_regime": "strictly_causal",
            "trend_drawdown_regime": "strictly_causal",
            "markov_switching": "full_sample_retrospective",
            "correlation_and_breaks": "strictly_causal",
            "regime_performance": (
                "per-bar assignments (aligned_bars) are strictly causal: the return on bar t is "
                "labelled with the regime computed at the close of bar t-1; the bucket summary "
                "statistics aggregate the full sample"
            ),
        },
        "causal_vol_regime": causal_vol,
        "trend_drawdown_regime": trend,
        "markov_switching": markov,
        "correlation_and_breaks": breaks_layer,
        "regime_performance": performance,
        "provenance": {
            "method_version": REGIME_DIAGNOSTICS_VERSION,
            "dataset_version": version(dataset),
            "dataset_name": dataset.name,
            "dataset_source": dataset.source,
            "first_date": stamps[0],
            "last_date": stamps[-1],
            "return_series": "daily close-to-close portfolio returns from total-return prices",
            "references": REGIME_REFERENCES,
        },
        "assumptions": [
            "Portfolio returns use fixed weights rebalanced every bar (equal weight when none are given).",
            "Volatility is the sample standard deviation of the trailing window times sqrt(252).",
            "Causal regime labels need at least 20 earlier rolling values before a label is assigned; "
            "earlier bars are labelled 'warmup'.",
            "The Markov-switching model assumes Gaussian returns within each of two states and a "
            "first-order, time-homogeneous transition matrix.",
            "CUSUM uses k = 0.5 and h = 5.0 on standardized absolute returns and restarts its "
            "reference sample at each detected break.",
        ],
        "limitations": [
            "Markov-switching parameters are fitted on the full sample; its probabilities are "
            "retrospective and must not be read as real-time signals.",
            "Percentile thresholds are relative to this sample's own history, so labels shift with "
            "the sample start and are unstable on short histories.",
            "Regime-conditioned statistics come from few, autocorrelated observations per bucket; "
            "differences between buckets are not tested for significance.",
            "With k = 0.5 and h = 5 the CUSUM's in-control average run length is only a few hundred "
            "bars for Gaussian data, and estimating the reference from 20 or more earlier bars adds "
            "noise, so isolated flags can be false alarms.",
            "A trailing-window correlation is noisy (about 1 / sqrt(window) for unrelated series), so "
            "with few symbols the 0.15 correlation-spike flag can fire without real stress.",
            "Regimes describe past data. They are not forecasts, not trading signals and not "
            "investment advice, and they never change a strategy automatically.",
        ],
        "definitions": {
            "causal_vol_regime": "Trailing-window volatility at bar t ranked (mid-rank percentile) among "
            "rolling volatilities known at t: low < 33.3, elevated >= 66.7, else normal",
            "trend_drawdown_regime": "stress if drawdown <= -15%, drawdown if <= -5%, uptrend if price > "
            "1.01 x trailing SMA, else sideways",
            "markov_switching": "Two-state Gaussian Markov-switching model (Hamilton 1989) fitted by EM; "
            "filtered = P(S_t = high | data to t, full-sample parameters), smoothed = Kim smoother "
            "P(S_t = high | all data)",
            "expected_duration_bars": "1 / (1 - p_ii)",
            "stress_correlation_spike": "Current trailing-window average pairwise correlation exceeds the "
            "median of all earlier rolling values by more than 0.15",
            "average_duration_bars": "Mean length of consecutive runs of a label; the final run is "
            "still open, so it is censored",
        },
        "statistical_takeaways": takeaways,
    }
    return clean(_clean(result))


def _regime_takeaways(vol, trend, markov, breaks, performance, window, trend_window):
    lines = []
    if vol["current_regime"] == WARMUP:
        lines.append(
            f"The causal volatility regime is still warming up: it needs {window} returns for the "
            f"first rolling volatility and {MIN_PRIOR_OBSERVATIONS} earlier rolling values to rank it."
        )
    else:
        lines.append(
            f"Causal volatility regime: {vol['current_regime']}. The latest {window}-day annualized "
            f"volatility is {_pct(vol['current_vol'])}, at the {vol['current_percentile']:.0f}th "
            "percentile of the rolling volatilities known up to today, so no later data was used."
        )
    if trend["current_regime"] == WARMUP:
        lines.append(
            f"The trend and drawdown regime needs {trend_window} returns for its moving average; "
            f"the current drawdown from the running peak is {_pct(trend['current_drawdown'])}."
        )
    else:
        lines.append(
            f"Trend and drawdown regime: {trend['current_regime']}, with the portfolio "
            f"{_pct(-trend['current_drawdown'])} below its running peak and "
            f"{_pct(trend['current_sma_ratio'])} relative to its {trend_window}-day average."
        )
    if markov.get("status") == "insufficient_sample":
        lines.append("The Markov-switching model was not fitted: " + markov["reason"])
    elif markov.get("status") == "degenerate":
        lines.append("The Markov-switching model was not fitted: " + markov["reason"])
    else:
        low, high = markov["states"]["low_vol"], markov["states"]["high_vol"]
        p = markov["transition_matrix"]
        fit = (
            f"converged after {markov['iterations']} EM iterations"
            if markov["converged"]
            else f"did not converge within {markov['iterations']} EM iterations, so treat it with extra care"
        )
        lines.append(
            "A two-state Markov-switching model (Hamilton 1989) "
            + fit
            + f": a calm state with {_pct(low['vol_ann'])} annualized volatility and a turbulent "
            f"state with {_pct(high['vol_ann'])}. Staying probabilities are {p[0][0]:.3f} and "
            f"{p[1][1]:.3f}, implying typical spells of about "
            f"{_fmt_number(low['expected_duration_bars'], 0)} and "
            f"{_fmt_number(high['expected_duration_bars'], 0)} days."
        )
        lines.append(
            f"The smoothed probability of the turbulent state today is "
            f"{markov['current_smoothed_prob_high_vol']:.2f}. These parameters were estimated on the "
            "whole sample, so this is a retrospective description, not something that was knowable "
            "in real time."
        )
    corr = breaks["rolling_correlation"]
    if corr["stress_correlation_spike"] is True:
        lines.append(
            f"Average pairwise correlation over the last {window} days is "
            f"{corr['current_avg_correlation']:.2f} versus an earlier median of "
            f"{corr['expanding_median_correlation']:.2f}: a stress-style correlation spike, which "
            "weakens diversification (Ang and Timmermann 2012)."
        )
    elif corr["stress_correlation_spike"] is False:
        lines.append(
            f"Average pairwise correlation over the last {window} days "
            f"({corr['current_avg_correlation']:.2f}) is not more than 0.15 above its earlier median "
            f"({corr['expanding_median_correlation']:.2f})."
        )
    found = breaks["cusum"]["breaks"]
    if found:
        last = found[-1]
        lines.append(
            f"The causal CUSUM test (Page 1954) flagged {len(found)} volatility shift"
            f"{'s' if len(found) != 1 else ''}; the latest, on {last['timestamp']}, was "
            f"{'an upward' if last['direction'] == 'up' else 'a downward'} shift. Each flag uses "
            "only data available on its date."
        )
    else:
        lines.append("The causal CUSUM test (Page 1954) flagged no volatility shift in this sample.")
    strategy = performance.get("strategy")
    if strategy:
        buckets = strategy["by_vol_regime"]
        parts = [
            f"{name} {_pct(stats['annualized_return'])} over {stats['observations']} days"
            for name, stats in buckets.items()
            if stats["observations"]
        ]
        if parts:
            lines.append(
                "Strategy returns, bucketed by the volatility regime known at the previous close: "
                + "; ".join(parts)
                + ". Buckets are small and autocorrelated, so differences are uncertain."
            )
    lines.append(
        "These diagnostics are descriptive research. They do not forecast, are not investment "
        "advice, and never change a strategy automatically."
    )
    return lines
