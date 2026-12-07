"""Walk-forward forecast comparison and calibration with strictly proper scoring rules (paper only).

Every number here comes from Python and the owner's recorded dataset. The study compares causal
baselines for the h-bar forward simple return ``y_t = P_{t+h} / P_t - 1`` of one symbol:

* ``naive_random_walk``  mu = 0, sigma = trailing 60-bar return std * sqrt(h).
* ``expanding_drift``    mean and std of every past target whose horizon has already closed.
* ``ewma_vol_shrinkage`` RiskMetrics EWMA (lambda 0.94) vol, mean shrunk 75% toward zero.
* ``causal_ar1_ridge``   ridge AR(1) on the last one-bar return, fitted on purged pairs only.

Causality: a forecast made at origin ``t`` reads returns ``r_1..r_t`` and training targets
``y_s`` with ``s + h <= t`` only (purging, Lopez de Prado), so no training target overlaps the
evaluated window ``[t+1, t+h]``.

Scoring (Gneiting & Raftery 2007, JASA 102(477)): Gaussian CRPS, pinball loss and the interval
score; MASE scaled by the in-sample naive random-walk error (Hyndman & Koehler 2006); forecast
comparison by the Diebold-Mariano (1995) test with a Bartlett HAC variance and the
Harvey-Leybourne-Newbold (1997) small-sample correction against Student-t(T-1).

Optional extras never produce numbers on their own:

* Kronos (Shi et al., arXiv:2508.02739) is pretrained through ``KRONOS_PRETRAIN_CUTOFF``; it is only
  scored when every origin is on or after ``KRONOS_MIN_EVAL_START``, and only through an injected
  adapter. This module never imports PyTorch or Kronos.
* Qwen (local Ollama, structured JSON, temperature 0) states a direction *probability* from
  strictly past summary features. It never predicts a price or a return; Python scores it with
  the Brier score and expected calibration error.

This module imports neither ``quantara.plaid`` nor any broker SDK. Results are research, not advice.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
import importlib.util
import json
import logging
import math
import os
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlparse

import httpx
import numpy as np
import pandas as pd
from pydantic import Field, ValidationError
from scipy import stats

from . import market
from .schemas import Schema
from .serialization import clean

log = logging.getLogger(__name__)

KRONOS_PRETRAIN_CUTOFF = "2024-06-30"
KRONOS_MIN_EVAL_START = "2024-07-01"
# Public release of Kronos (arXiv:2508.02739).
KRONOS_RELEASE_DATE = "2025-08-02"
BASELINES = ("naive_random_walk", "expanding_drift", "ewma_vol_shrinkage", "causal_ar1_ridge")
BENCHMARK = "naive_random_walk"
NAIVE_WINDOW = 60
EWMA_LAMBDA = 0.94
DRIFT_SHRINK = 0.25
RIDGE_LAMBDA = 1.0
UNDER_TOLERANCE = 0.10
OVER_TOLERANCE = 0.08
MIN_ORIGINS = 5
MIN_DM_OBSERVATIONS = 5
SIGMA_FLOOR = 1e-10
_EPS = np.finfo(float).eps


# --------------------------------------------------------------------------- proper scoring rules


def gaussian_crps(y, mu, sigma):
    """Closed-form CRPS of N(mu, sigma^2) at y (Gneiting & Raftery 2007); sigma -> 0 gives |y - mu|."""
    y, mu, sigma = np.broadcast_arrays(*(np.asarray(v, dtype=float) for v in (y, mu, sigma)))
    shape = y.shape
    y, mu, sigma = (np.atleast_1d(v) for v in (y, mu, sigma))
    out = np.abs(y - mu).astype(float)
    positive = sigma > 0
    if np.any(positive):
        s = sigma[positive]
        z = (y[positive] - mu[positive]) / s
        out[positive] = s * (z * (2 * stats.norm.cdf(z) - 1) + 2 * stats.norm.pdf(z) - 1 / np.sqrt(np.pi))
    return out.reshape(shape)


def pinball_loss(y, q_hat, alpha):
    """Mean quantile (pinball) loss of the alpha-quantile forecast ``q_hat``."""
    diff = np.asarray(y, dtype=float) - np.asarray(q_hat, dtype=float)
    return float(np.mean(np.maximum(alpha * diff, (alpha - 1) * diff)))


def interval_score(y, lower, upper, alpha=0.10):
    """Mean interval score of a central (1 - alpha) interval, Gneiting & Raftery (2007) Eq. (43)."""
    y, lower, upper = (np.asarray(v, dtype=float) for v in (y, lower, upper))
    lo, hi = np.minimum(lower, upper), np.maximum(lower, upper)
    penalty = (2 / alpha) * (np.maximum(lo - y, 0) + np.maximum(y - hi, 0))
    return float(np.mean((hi - lo) + penalty))


def evaluate_calibration(y, lower, upper, nominal_coverage=0.90):
    """Empirical coverage of forecast intervals; under-covered intervals are not a risk estimate."""
    r, lo, hi = (np.asarray(v, dtype=float) for v in (y, lower, upper))
    if not (r.shape == lo.shape == hi.shape):
        raise ValueError("y, lower and upper must have the same length")
    mask = np.isfinite(r) & np.isfinite(lo) & np.isfinite(hi)
    n = int(mask.sum())
    if n == 0:
        return {
            "status": "insufficient_sample",
            "observations": 0,
            "nominal_coverage": float(nominal_coverage),
            "empirical_coverage": None,
            "calibration_ratio": None,
            "under_calibrated": None,
            "over_calibrated": None,
            "do_not_use_spread_as_risk": True,
            "mean_interval_width": None,
        }
    r, lo, hi = r[mask], lo[mask], hi[mask]
    low, high = np.minimum(lo, hi), np.maximum(lo, hi)
    empirical = float(((r >= low) & (r <= high)).mean())
    under = bool(empirical < nominal_coverage - UNDER_TOLERANCE)
    return {
        "status": "ok",
        "observations": n,
        "nominal_coverage": float(nominal_coverage),
        "empirical_coverage": empirical,
        "calibration_ratio": float(nominal_coverage / empirical) if empirical > 0 else None,
        "under_calibrated": under,
        "over_calibrated": bool(empirical > nominal_coverage + OVER_TOLERANCE),
        "do_not_use_spread_as_risk": under,
        "mean_interval_width": float(np.mean(high - low)),
        "below_interval_share": float(np.mean(r < low)),
        "above_interval_share": float(np.mean(r > high)),
    }


def _hac_variance(x, lags):
    """Bartlett-kernel (Newey-West) long-run variance of ``x``."""
    d = x - x.mean()
    n = len(d)
    lags = max(0, min(int(lags), n - 1))
    value = float(d @ d) / n
    for lag in range(1, lags + 1):
        value += 2 * (1 - lag / (lags + 1)) * float(d[lag:] @ d[:-lag]) / n
    return value


def newey_west_tstat(series, lags=None):
    """(t-stat, two-sided p-value) of the mean with a Bartlett HAC standard error, Student-t(T-1)."""
    x = np.asarray(series, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return None, None
    if lags is None:
        lags = int(math.floor(4 * (n / 100) ** (2 / 9)))
    variance = _hac_variance(x, lags)
    if not np.isfinite(variance) or variance <= _EPS * max(float(np.mean(x * x)), 1e-300):
        return None, None
    t = float(x.mean() / math.sqrt(variance / n))
    return t, float(2 * stats.t.sf(abs(t), n - 1))


def diebold_mariano_hln(e_model, e_bench, *, horizon=1, loss="sq"):
    """Diebold-Mariano test with Bartlett HAC variance and the HLN (1997) small-sample correction.

    ``loss`` is ``"sq"`` (squared error), ``"abs"`` (absolute error) or ``"level"`` (the inputs
    are already per-period losses, such as CRPS). A negative ``mean_loss_diff`` means the model's
    loss is lower than the benchmark's.
    """
    a, b = np.asarray(e_model, dtype=float), np.asarray(e_bench, dtype=float)
    if a.shape != b.shape:
        raise ValueError("Both error series must have the same length")
    mask = np.isfinite(a) & np.isfinite(b)
    a, b = a[mask], b[mask]
    if loss == "sq":
        d = a * a - b * b
    elif loss == "abs":
        d = np.abs(a) - np.abs(b)
    elif loss == "level":
        d = a - b
    else:
        raise ValueError("loss must be 'sq', 'abs' or 'level'")
    T, h = len(d), max(1, int(horizon))
    lags = max(0, h - 1)
    base = {"loss": loss, "horizon": h, "hac_lags": lags, "kernel": "bartlett", "observations": T}
    factor = (T + 1 - 2 * h + h * (h - 1) / T) / T if T else 0.0
    if T < MIN_DM_OBSERVATIONS or factor <= 0:
        return {
            **base,
            "status": "insufficient_sample",
            "dm_stat": None,
            "p_value": None,
            "mean_loss_diff": float(d.mean()) if T else None,
            "beats_benchmark_95pct": False,
            "worse_than_benchmark_95pct": False,
        }
    mean_diff = float(d.mean())
    variance = _hac_variance(d, lags)
    if not np.isfinite(variance) or variance <= _EPS * max(float(np.mean(d * d)), 1e-300):
        # Identical (or constantly shifted) losses: no sampling variation to test against.
        identical = mean_diff == 0 or abs(mean_diff) <= _EPS * float(np.mean(np.abs(a)) + np.mean(np.abs(b)) + 1e-300)
        return {
            **base,
            "status": "ok" if identical else "zero_variance",
            "dm_stat": 0.0 if identical else None,
            "dm_stat_uncorrected": 0.0 if identical else None,
            "p_value": 1.0 if identical else None,
            "mean_loss_diff": 0.0 if identical else mean_diff,
            "beats_benchmark_95pct": False,
            "worse_than_benchmark_95pct": False,
        }
    raw = mean_diff / math.sqrt(variance / T)
    corrected = raw * math.sqrt(factor)
    p_value = float(2 * stats.t.sf(abs(corrected), T - 1))
    return {
        **base,
        "status": "ok",
        "dm_stat": float(corrected),
        "dm_stat_uncorrected": float(raw),
        "p_value": p_value,
        "mean_loss_diff": mean_diff,
        "beats_benchmark_95pct": bool(corrected < 0 and p_value < 0.05),
        "worse_than_benchmark_95pct": bool(corrected > 0 and p_value < 0.05),
    }


def brier_and_ece(y_up, prob_up, n_bins=5):
    """Brier score, log loss, expected calibration error and skill vs a constant base rate."""
    y, p = np.asarray(y_up, dtype=float), np.asarray(prob_up, dtype=float)
    if y.shape != p.shape:
        raise ValueError("y_up and prob_up must have the same length")
    mask = np.isfinite(y) & np.isfinite(p)
    y, p = y[mask], p[mask]
    n = len(y)
    if n == 0:
        return {"status": "insufficient_sample", "observations": 0}
    if not np.all((y == 0) | (y == 1)):
        raise ValueError("y_up must be 0 or 1")
    if np.any((p < 0) | (p > 1)):
        raise ValueError("prob_up must lie in [0, 1]")
    brier = float(np.mean((p - y) ** 2))
    clipped = np.clip(p, 1e-6, 1 - 1e-6)
    log_loss = float(-np.mean(y * np.log(clipped) + (1 - y) * np.log(1 - clipped)))
    base_rate = float(y.mean())
    brier_base = base_rate * (1 - base_rate)
    bins = np.minimum((p * n_bins).astype(int), n_bins - 1)
    ece, reliability = 0.0, []
    for k in range(n_bins):
        inside = bins == k
        count = int(inside.sum())
        if not count:
            continue
        mean_p, freq = float(p[inside].mean()), float(y[inside].mean())
        ece += count / n * abs(mean_p - freq)
        reliability.append({
            "bin": [k / n_bins, (k + 1) / n_bins],
            "count": count,
            "mean_prob_up": mean_p,
            "observed_up_rate": freq,
        })
    calls = p != 0.5
    return {
        "status": "ok",
        "observations": n,
        "brier": brier,
        "log_loss": log_loss,
        "ece": float(ece),
        "n_bins": int(n_bins),
        "base_rate": base_rate,
        "brier_base_rate": float(brier_base),
        "brier_skill_score": float(1 - brier / brier_base) if brier_base > 0 else None,
        "directional_accuracy": float(np.mean((p[calls] > 0.5) == (y[calls] == 1))) if calls.any() else None,
        "directional_calls": int(calls.sum()),
        "reliability": reliability,
    }


# --------------------------------------------------------------------------- causal walk-forward baselines


def _ewma(r):
    """Causal adjusted EWMA mean and zero-mean variance; index t uses r_1..r_t only."""
    n = len(r)
    mean, var = np.full(n, np.nan), np.full(n, np.nan)
    s = q = w = 0.0
    for t in range(1, n):
        s = r[t] + EWMA_LAMBDA * s
        q = r[t] * r[t] + EWMA_LAMBDA * q
        w = 1.0 + EWMA_LAMBDA * w
        mean[t], var[t] = s / w, q / w
    return mean, var


def _std(values):
    return float(np.std(values, ddof=1)) if len(values) >= 2 else float("nan")


def _sigma(value, fallback):
    return max(value, SIGMA_FLOOR) if np.isfinite(value) and value > 0 else max(fallback, SIGMA_FLOOR)


def walk_forward_baselines(prices, *, horizon=1, min_train=60, step=1, nominal_coverage=0.90):
    """Causal forecasts of the h-bar forward simple return at every origin ``t``.

    Origins run from ``min_train`` to ``N - 1 - horizon`` (so each target is realized) with stride
    ``step``. At origin ``t`` a model may read prices ``P_0..P_t`` and training targets ``y_s`` with
    ``s + h <= t`` only.
    """
    p = np.asarray(prices, dtype=float)
    n, h = len(p), int(horizon)
    if np.any(~np.isfinite(p)) or np.any(p <= 0):
        raise ValueError("Prices must be finite and positive")
    origins = np.arange(int(min_train), n - h, int(step))
    r = np.full(n, np.nan)
    r[1:] = p[1:] / p[:-1] - 1
    y = np.full(n, np.nan)
    if n > h:
        y[: n - h] = p[h:] / p[:-h] - 1
    ewma_mean, ewma_var = _ewma(r)
    z = float(stats.norm.ppf((1 + nominal_coverage) / 2))
    models = {name: {"mu": np.empty(len(origins)), "sigma": np.empty(len(origins))} for name in BASELINES}
    scale = np.empty(len(origins))
    for i, t in enumerate(origins):
        past = r[1 : t + 1]
        naive_sd = _std(past[-NAIVE_WINDOW:])
        if not np.isfinite(naive_sd):
            naive_sd = _std(past)
        naive_sigma = _sigma(naive_sd * math.sqrt(h), SIGMA_FLOOR)
        models["naive_random_walk"]["mu"][i] = 0.0
        models["naive_random_walk"]["sigma"][i] = naive_sigma

        train_y = y[: t - h + 1]  # targets y_s with s + h <= t (purged)
        drift_mu = float(train_y.mean()) if len(train_y) else 0.0
        models["expanding_drift"]["mu"][i] = drift_mu
        models["expanding_drift"]["sigma"][i] = _sigma(_std(train_y), naive_sigma)

        models["ewma_vol_shrinkage"]["mu"][i] = DRIFT_SHRINK * ewma_mean[t] * h
        models["ewma_vol_shrinkage"]["sigma"][i] = _sigma(math.sqrt(ewma_var[t] * h), naive_sigma)

        x_train, y_train = r[1 : t - h + 1], y[1 : t - h + 1]  # pairs (r_s, y_s), s + h <= t
        ar_mu, ar_sigma = drift_mu, models["expanding_drift"]["sigma"][i]
        if len(x_train) >= 5:
            mx, sx, my = float(x_train.mean()), float(x_train.std()), float(y_train.mean())
            if sx > 0:
                zx = (x_train - mx) / sx
                slope = float(zx @ (y_train - my)) / (float(zx @ zx) + RIDGE_LAMBDA)
                residuals = y_train - (my + slope * zx)
                ar_mu = my + slope * (r[t] - mx) / sx
                ar_sigma = _sigma(math.sqrt(float(residuals @ residuals) / (len(residuals) - 2)), naive_sigma)
        models["causal_ar1_ridge"]["mu"][i] = ar_mu
        models["causal_ar1_ridge"]["sigma"][i] = ar_sigma

        naive_mae = float(np.mean(np.abs(train_y))) if len(train_y) else float("nan")
        scale[i] = naive_mae if naive_mae > 0 else np.nan
    for forecast in models.values():
        forecast["lower"] = forecast["mu"] - z * forecast["sigma"]
        forecast["upper"] = forecast["mu"] + z * forecast["sigma"]
    return {
        "origins": origins,
        "targets": y[origins] if len(origins) else np.array([]),
        "returns": r,
        "forward_returns": y,
        "ewma_var": ewma_var,
        "models": models,
        "mase_scale": scale,
        "z": z,
    }


# --------------------------------------------------------------------------- scoring one forecaster


def _rank_ic(mu, y, lags):
    if len(mu) < 3:
        return None, None, None
    ra, rb = stats.rankdata(mu), stats.rankdata(y)
    if ra.std() == 0 or rb.std() == 0:  # a constant forecast has no cross-time ranking
        return None, None, None
    za, zb = (ra - ra.mean()) / ra.std(), (rb - rb.mean()) / rb.std()
    rho = float(np.mean(za * zb))
    t, p = newey_west_tstat(za * zb, lags=lags)
    return rho, t, p


def score_forecasts(y, mu, sigma, lower, upper, *, scale, nominal_coverage, dm_horizon, benchmark=None):
    """Proper scores of one forecaster; ``benchmark`` (errors, crps) adds HLN-DM tests against it."""
    y, mu, sigma, lower, upper, scale = (np.asarray(v, dtype=float) for v in (y, mu, sigma, lower, upper, scale))
    err = y - mu
    crps = gaussian_crps(y, mu, sigma)
    finite_scale = np.isfinite(scale) & (scale > 0)
    calls = mu != 0
    rho, ic_t, ic_p = _rank_ic(mu, y, max(0, dm_horizon - 1))
    low_q, high_q = (1 - nominal_coverage) / 2, (1 + nominal_coverage) / 2
    metrics = {
        "observations": int(len(y)),
        "mae": float(np.mean(np.abs(err))),
        "rmse": float(np.sqrt(np.mean(err * err))),
        "mase": float(np.mean(np.abs(err[finite_scale]) / scale[finite_scale])) if finite_scale.any() else None,
        "crps": float(np.mean(crps)),
        "interval_score": interval_score(y, lower, upper, alpha=1 - nominal_coverage),
        "pinball_low": pinball_loss(y, lower, low_q),
        "pinball_median": pinball_loss(y, mu, 0.5),
        "pinball_high": pinball_loss(y, upper, high_q),
        "calibration": evaluate_calibration(y, lower, upper, nominal_coverage),
        "directional_accuracy": float(np.mean(np.sign(mu[calls]) == np.sign(y[calls]))) if calls.any() else None,
        "directional_calls": int(calls.sum()),
        "spearman_ic": rho,
        "ic_tstat": ic_t,
        "ic_pvalue": ic_p,
        "mean_forecast": float(np.mean(mu)),
        "mean_sigma": float(np.mean(sigma)),
    }
    if benchmark is not None:
        metrics["dm_vs_naive"] = diebold_mariano_hln(err, benchmark["errors"], horizon=dm_horizon, loss="sq")
        metrics["dm_crps_vs_naive"] = diebold_mariano_hln(crps, benchmark["crps"], horizon=dm_horizon, loss="level")
    else:
        metrics["dm_vs_naive"] = None
        metrics["dm_crps_vs_naive"] = None
    return metrics, {"errors": err, "crps": crps}


# --------------------------------------------------------------------------- Kronos (optional, injected)


class KronosAdapter(Protocol):
    def predict(self, history_df: pd.DataFrame, horizon: int) -> dict:
        """``{"mu", "lower", "upper"}``: h-bar forward simple-return forecast and central interval."""


def kronos_locally_available():
    """True when a Kronos checkout (``KRONOS_REPO``) and PyTorch are installed; imports neither."""
    repo = os.environ.get("KRONOS_REPO")
    if not repo or not (Path(repo) / "model" / "__init__.py").is_file():
        return False
    return importlib.util.find_spec("torch") is not None


def _ohlcv(dataset, symbol, stamps):
    rows = [b.model_dump() for b in dataset.bars if b.symbol == symbol]
    frame = pd.DataFrame(rows).set_index("timestamp").sort_index()
    frame.index = pd.DatetimeIndex(frame.index)
    return frame[["open", "high", "low", "close", "volume"]].reindex(stamps)


def _kronos(dataset, symbol, stamps, wf, adapter, req, benchmark_parts, dm_horizon):
    origins = wf["origins"]
    first = stamps[origins[0]].date()
    guard = {"pretrain_cutoff": KRONOS_PRETRAIN_CUTOFF, "min_eval_start": KRONOS_MIN_EVAL_START,
             "first_origin": first.isoformat()}
    if first < date.fromisoformat(KRONOS_MIN_EVAL_START):
        return {
            **guard,
            "status": "blocked_pretraining_cutoff",
            "reason": "Kronos pretraining covers through 2024-06-30; evaluation must start on or after 2024-07-01",
        }
    # Between the pretraining cutoff and the public release the model's selection could still
    # reflect those bars (a selection shadow); after the release date it cannot.
    shadowed = first < date.fromisoformat(KRONOS_RELEASE_DATE)
    guard.update(release_date=KRONOS_RELEASE_DATE, release_date_warning=shadowed)
    if shadowed:
        guard["release_date_note"] = (
            "Evaluation starts after pretraining cutoff (2024-06-30) but before public release "
            "(2025-08-02); prefer post-2025-08-02 bars to rule out selection shadow."
        )
    if adapter is None:
        if not kronos_locally_available():
            return {
                **guard,
                "status": "unavailable_locally",
                "reason": "Local Kronos weights/repo not installed; run scripts/eval_kronos_bakeoff.py "
                "--mode kronos after pinning weights.",
            }
        return {
            **guard,
            "status": "available_offline_only",
            "reason": "Kronos is installed locally, but the API process never loads PyTorch; score it with "
            "scripts/eval_kronos_bakeoff.py --mode kronos using pinned weights.",
        }
    history = _ohlcv(dataset, symbol, stamps)
    h, z = req.horizon, wf["z"]
    mu = np.full(len(origins), np.nan)
    lower, upper = mu.copy(), mu.copy()
    failures = Counter()
    for i, t in enumerate(origins):
        try:
            out = adapter.predict(history.iloc[: t + 1].copy(), h)  # bars P_0..P_t only
            values = [float(out[key]) for key in ("mu", "lower", "upper")]
            if not all(np.isfinite(values)) or values[1] > values[2]:
                raise ValueError("Kronos forecast must be finite with lower <= upper")
            mu[i], lower[i], upper[i] = values
        except Exception as error:  # an adapter failure degrades one origin, never the study
            failures[type(error).__name__] += 1
    valid = np.isfinite(mu)
    if not valid.any():
        return {**guard, "status": "failed", "reason": "The Kronos adapter returned no valid forecast",
                "failures": dict(failures)}
    sigma = np.maximum((upper - lower) / (2 * z), 0.0)
    metrics, _ = score_forecasts(
        wf["targets"][valid], mu[valid], sigma[valid], lower[valid], upper[valid],
        scale=wf["mase_scale"][valid],
        nominal_coverage=req.nominal_coverage,
        dm_horizon=dm_horizon,
        benchmark={k: v[valid] for k, v in benchmark_parts.items()},
    )
    return {
        **guard,
        "status": "ok" if valid.all() else "degraded",
        "origins_evaluated": int(valid.sum()),
        "origins_failed": int((~valid).sum()),
        "failures": dict(failures),
        "metrics": metrics,
        "crps_note": "CRPS treats the Kronos interval as Gaussian with sigma = (upper - lower) / (2 z).",
    }


# --------------------------------------------------------------------------- Qwen direction probabilities


class QwenDirectionForecast(Schema):
    """The only thing Qwen may return: a direction, its probability, a regime word and a short reason."""

    direction: Literal["up", "down", "flat"]
    prob_up: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    regime_view: Literal["calm", "trending", "volatile", "uncertain"]
    rationale: str = Field(min_length=1, max_length=240)


QWEN_SYSTEM_PREFIX = (
    "You assess an anonymous asset from summary statistics of its PAST prices only. "
    "Estimate the probability that its return over the stated number of future bars is positive. "
    "Never state a price, a price target or a return forecast. Reply only with JSON matching the "
    "schema: direction (up/down/flat), prob_up between 0 and 1, regime_view "
    "(calm/trending/volatile/uncertain) and a rationale of at most 240 characters. "
    "Daily equity returns are close to unpredictable, so probabilities near 0.5 are usually honest."
)


def qwen_features(prices, t, ewma_var, interval="1d"):
    """Strictly past features at origin ``t``: trailing returns, EWMA vol and drawdown (no dates)."""
    p = np.asarray(prices, dtype=float)[: t + 1]
    features = {}
    for k in (5, 20, 60):
        back = max(0, t - k)
        features[f"trailing_return_{k}_bars"] = round(float(p[t] / p[back] - 1), 6)
    vol = math.sqrt(float(ewma_var[t])) if np.isfinite(ewma_var[t]) else None
    features["ewma_vol_per_bar"] = round(vol, 6) if vol is not None else None
    if interval == "1d" and vol is not None:
        features["ewma_vol_annualized"] = round(vol * math.sqrt(252), 6)
    features["drawdown_from_peak"] = round(float(p[t] / p.max() - 1), 6)
    features["bars_of_history"] = int(t + 1)
    return features


def qwen_request_body(features, horizon, seed, settings=None):
    """Ollama ``/api/chat`` body: structured JSON format, temperature 0, fixed seed, no thinking."""
    user = json.dumps({"horizon_bars": int(horizon), "features": features}, sort_keys=True, separators=(",", ":"))
    options = {"temperature": 0.0, "seed": int(seed), "num_predict": 200}
    if settings is not None:
        options["num_ctx"] = min(int(settings.llm_context), 4096)
    body = {
        "model": getattr(settings, "llm_model", "qwen"),
        "messages": [
            {"role": "system", "content": QWEN_SYSTEM_PREFIX},
            {"role": "user", "content": "Past-only features (JSON):\n" + user},
        ],
        "stream": False,
        "think": False,
        "format": QwenDirectionForecast.model_json_schema(),
        "options": options,
    }
    if settings is not None:
        body["keep_alive"] = settings.llm_keep_alive
    return body


def ollama_client(settings):
    """Default transport: one local Ollama ``/api/chat`` call (loopback or the Compose service only)."""

    def call(body, timeout):
        if settings.llm_provider != "ollama":
            raise ValueError("Directional calibration needs the local Ollama provider")
        if "cloud" in settings.llm_model.lower():
            raise ValueError("Cloud models are forbidden in local mode")
        if urlparse(settings.ollama_url).hostname not in ("127.0.0.1", "localhost", "ollama", "::1"):
            raise ValueError("Local mode requires a loopback address or the Compose ollama service")
        response = httpx.post(
            settings.ollama_url.rstrip("/") + "/api/chat", json=body, timeout=timeout, trust_env=False
        )
        response.raise_for_status()
        return response.json()

    return call


def _failure_reason(error):
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return "http_error"
    if isinstance(error, httpx.TransportError):
        return "offline"
    if isinstance(error, (ValidationError, json.JSONDecodeError, KeyError, TypeError)):
        return "invalid_output"
    return "unavailable"


def _qwen_directional(prices, stamps, wf, req, settings, client, interval):
    origins = wf["origins"]
    count = min(req.qwen_max_origins, len(origins))
    picks = sorted({int(i) for i in np.linspace(0, len(origins) - 1, count).round()})
    base = {
        "scope": "Qwen states only a direction probability from past summary features; Python scores it.",
        "model": getattr(settings, "llm_model", None),
        "requested_origins": len(picks),
        "seed": req.seed,
        "temperature": 0.0,
    }
    if client is None:
        if settings is None:
            return {**base, "status": "degraded", "reason": "No local model settings were supplied",
                    "valid_forecasts": 0, "scores": None}
        client = ollama_client(settings)
    timeout = float(getattr(settings, "llm_timeout", 60.0))
    records, failures, stopped = [], Counter(), None
    y = wf["forward_returns"]
    for i in picks:
        t = int(origins[i])
        features = qwen_features(prices, t, wf["ewma_var"], interval)
        body = qwen_request_body(features, req.horizon, req.seed, settings)
        try:
            reply = client(body, timeout)
            parsed = QwenDirectionForecast.model_validate(json.loads(reply["message"]["content"]))
        except Exception as error:  # a model outage degrades this study, never the job
            reason = _failure_reason(error)
            failures[reason] += 1
            log.warning("Qwen directional forecast degraded (%s): %s", reason, type(error).__name__)
            if reason in ("offline", "timeout"):
                stopped = reason
                break
            continue
        train = y[: t - req.horizon + 1]
        records.append({
            "origin": stamps[t].isoformat(),
            "direction": parsed.direction,
            "prob_up": parsed.prob_up,
            "regime_view": parsed.regime_view,
            "rationale": parsed.rationale,
            "causal_base_rate": float(np.mean(train > 0)) if len(train) else 0.5,
            "realized_up": bool(y[t] > 0),
        })
    result = {**base, "valid_forecasts": len(records), "failures": dict(failures), "forecasts": records}
    if stopped:
        result["stopped_early"] = stopped
    if not records:
        return {**result, "status": "degraded",
                "reason": "The local model returned no valid structured forecast", "scores": None}
    realized = np.array([r["realized_up"] for r in records], dtype=float)
    probs = np.array([r["prob_up"] for r in records], dtype=float)
    climatology = np.array([r["causal_base_rate"] for r in records], dtype=float)
    scores = brier_and_ece(realized, probs)
    reference = float(np.mean((climatology - realized) ** 2))
    scores["brier_causal_base_rate"] = reference
    scores["brier_skill_vs_causal_base_rate"] = float(1 - scores["brier"] / reference) if reference > 0 else None
    # Strictly causal directional reference: call "up" whenever the past up-rate is at least one half.
    base_hits = float(np.mean((climatology >= 0.5) == (realized == 1)))
    scores["directional_hit_rate_causal_base"] = base_hits
    accuracy = scores.get("directional_accuracy")
    scores["directional_skill_vs_causal_base"] = float(accuracy - base_hits) if accuracy is not None else None
    return {**result, "status": "ok" if len(records) == len(picks) else "degraded", "scores": scores}


# --------------------------------------------------------------------------- the study


def _leaderboard(rows):
    ranked_crps = sorted(rows, key=lambda r: (r["crps"], r["model"]))
    ranked_mase = sorted(rows, key=lambda r: (r["mase"] if r["mase"] is not None else math.inf, r["model"]))
    beaters = [r["model"] for r in rows if r["beats_naive_95pct"]]
    return {
        "benchmark": BENCHMARK,
        "test": "Diebold-Mariano with Bartlett HAC variance and Harvey-Leybourne-Newbold correction, "
        "squared error, two-sided Student-t(T-1)",
        "by_crps": [{**r, "rank": i + 1} for i, r in enumerate(ranked_crps)],
        "by_mase": [{**r, "rank": i + 1} for i, r in enumerate(ranked_mase)],
        "any_model_beats_naive_95pct": bool(beaters),
        "models_beating_naive_95pct": beaters,
        "models_beating_naive_crps_95pct": [r["model"] for r in rows if r["beats_naive_crps_95pct"]],
    }


def _row(name, metrics):
    dm, dm_crps = metrics.get("dm_vs_naive") or {}, metrics.get("dm_crps_vs_naive") or {}
    return {
        "model": name,
        "crps": metrics["crps"],
        "mase": metrics["mase"],
        "interval_score": metrics["interval_score"],
        "empirical_coverage": metrics["calibration"].get("empirical_coverage"),
        "dm_stat": dm.get("dm_stat"),
        "dm_p_value": dm.get("p_value"),
        "beats_naive_95pct": bool(dm.get("beats_benchmark_95pct")),
        "beats_naive_crps_95pct": bool(dm_crps.get("beats_benchmark_95pct")),
    }


def _pct(value):
    return f"{value * 100:.0f}%" if value is not None else "n/a"


def _takeaways(models, board, req, provenance, kronos, qwen):
    lines = []
    best = board["by_crps"][0]
    naive = models[BENCHMARK]
    lines.append(
        f"Across {provenance['origins_evaluated']} walk-forward origins ({provenance['first_origin'][:10]} to "
        f"{provenance['last_origin'][:10]}), {best['model']} had the lowest CRPS ({best['crps']:.5f} vs "
        f"{naive['crps']:.5f} for the naive random walk) on {req.horizon}-bar returns of {req.symbol}."
    )
    if board["any_model_beats_naive_95pct"]:
        lines.append(
            "Beat the naive random walk at 95% confidence (HLN-DM, squared error): "
            + ", ".join(board["models_beating_naive_95pct"]) + ". Check it holds on a fresh period before relying on it."
        )
    else:
        lines.append(
            "No model beat the naive random walk at 95% confidence under the HLN-DM test; differences this "
            "small are what you'd expect from noise, which is the usual result for liquid-market returns."
        )
    for name, metrics in models.items():
        cal = metrics["calibration"]
        if cal.get("under_calibrated"):
            lines.append(
                f"{name}'s {_pct(req.nominal_coverage)} intervals covered only {_pct(cal['empirical_coverage'])} "
                "of outcomes, so don't use its spread as a risk estimate."
            )
        elif cal.get("over_calibrated"):
            lines.append(
                f"{name}'s intervals covered {_pct(cal['empirical_coverage'])} against {_pct(req.nominal_coverage)} "
                "nominal: too wide, so they overstate risk."
            )
    if kronos is not None:
        if kronos["status"] in ("ok", "degraded"):
            dm = kronos["metrics"]["dm_vs_naive"] or {}
            verdict = "beat" if dm.get("beats_benchmark_95pct") else "did not beat"
            lines.append(f"Kronos {verdict} the naive random walk at 95% confidence on post-cutoff origins.")
        else:
            lines.append(f"Kronos was not scored: {kronos['reason']}")
    if qwen is not None:
        scores = qwen.get("scores")
        if scores:
            bss = scores.get("brier_skill_score")
            skill = scores.get("directional_skill_vs_causal_base")
            lines.append(
                f"Qwen's direction probabilities on {qwen['valid_forecasts']} origins scored a Brier of "
                f"{scores['brier']:.3f} (skill vs a constant base rate: "
                f"{'n/a' if bss is None else f'{bss:.2f}'}; ECE {scores['ece']:.3f}). Its direction calls hit "
                f"{_pct(scores.get('directional_accuracy'))} against {_pct(scores['directional_hit_rate_causal_base'])} "
                f"for always following the past up-rate"
                f"{'' if skill is None else f' ({skill * 100:+.0f} points)'}. With this few origins "
                "treat it as a calibration check, not evidence of skill."
            )
        else:
            lines.append(f"Qwen's direction probabilities were not scored: {qwen.get('reason', 'unavailable')}.")
    lines.append("This is paper-only research on recorded data, not investment advice.")
    return lines


ASSUMPTIONS = [
    "Target: h-bar forward simple return P_{t+h} / P_t - 1 on point-in-time total-return prices.",
    "Every forecast at origin t reads prices up to t and training targets y_s with s + h <= t only (purged).",
    "Predictive distributions are Gaussian: N(mu, sigma^2) for CRPS; central intervals mu +/- z sigma.",
    "MASE divides each absolute error by the in-sample naive random-walk MAE of h-bar returns known at t.",
    "HLN-DM uses Bartlett HAC lags = ceil(h / step) - 1 in units of evaluated origins and Student-t(T-1).",
    "The ridge AR(1) standardizes its single feature with training statistics; lambda = 1.0, intercept free.",
    "EWMA uses RiskMetrics lambda = 0.94; its mean is shrunk 75% toward zero.",
]

LIMITATIONS = [
    "One symbol and one period: a model that wins here may lose on another sample.",
    "Overlapping h-bar targets are serially correlated; HAC corrects the test, but effective sample size is smaller.",
    "Gaussian intervals miss fat tails; check empirical coverage before trusting any spread.",
    "No transaction costs: a better forecast is not a profitable strategy.",
    "Qwen is scored on few origins and may still recall market history despite anonymized, date-free prompts.",
]


def compare_forecasts(dataset, req, *, settings=None, kronos_adapter=None, qwen_client=None, progress=None):
    """Walk-forward comparison of causal baselines (and optional Kronos / Qwen) with proper scores."""
    progress = progress or (lambda *_: None)
    frame = market.return_frame(dataset)
    if req.symbol not in frame.columns:
        raise ValueError(f"Symbol {req.symbol} is not in this dataset")
    series = frame[req.symbol].dropna()
    stamps = series.index
    wf = walk_forward_baselines(
        series.to_numpy(),
        horizon=req.horizon,
        min_train=req.min_train,
        step=req.step,
        nominal_coverage=req.nominal_coverage,
    )
    origins = wf["origins"]
    if len(origins) < MIN_ORIGINS:
        needed = req.min_train + req.horizon + (MIN_ORIGINS - 1) * req.step + 1
        raise ValueError(
            f"Need at least {needed} bars of {req.symbol} for {MIN_ORIGINS} walk-forward origins; "
            f"the dataset has {len(series)}"
        )
    progress(0.3, "Scoring baselines")
    dm_horizon = max(1, math.ceil(req.horizon / req.step))
    y = wf["targets"]
    models, parts = {}, {}
    for name in BASELINES:
        forecast = wf["models"][name]
        metrics, parts[name] = score_forecasts(
            y, forecast["mu"], forecast["sigma"], forecast["lower"], forecast["upper"],
            scale=wf["mase_scale"],
            nominal_coverage=req.nominal_coverage,
            dm_horizon=dm_horizon,
            benchmark=None if name == BENCHMARK else parts[BENCHMARK],
        )
        models[name] = metrics
    provenance = {
        "dataset_id": req.dataset_id,
        "dataset_version": market.version(dataset),
        "fixture": bool(dataset.fixture),
        "interval": dataset.interval,
        "symbol": req.symbol,
        "horizon": req.horizon,
        "min_train": req.min_train,
        "step": req.step,
        "origins_evaluated": int(len(origins)),
        "first_origin": stamps[origins[0]].isoformat(),
        "last_origin": stamps[origins[-1]].isoformat(),
        "seed": req.seed,
        "nominal_coverage": req.nominal_coverage,
        "dm_hac_horizon": dm_horizon,
    }
    rows = [_row(name, metrics) for name, metrics in models.items()]
    result = {"provenance": provenance, "models": models, "advisory_only": True}
    kronos = qwen = None
    if req.include_kronos:
        progress(0.5, "Checking Kronos")
        kronos = _kronos(dataset, req.symbol, stamps, wf, kronos_adapter, req, parts[BENCHMARK], dm_horizon)
        result["kronos"] = kronos
        if kronos["status"] in ("ok", "degraded"):
            rows.append(_row("kronos", kronos["metrics"]))
    if req.include_qwen:
        progress(0.6, "Asking the local model for direction probabilities")
        qwen = _qwen_directional(series.to_numpy(), stamps, wf, req, settings, qwen_client, dataset.interval)
        result["qwen_directional"] = qwen
    board = _leaderboard(rows)
    result["leaderboard"] = board
    result["assumptions"] = ASSUMPTIONS
    result["limitations"] = LIMITATIONS
    result["statistical_takeaways"] = _takeaways(models, board, req, provenance, kronos, qwen)
    progress(0.95, "Forecast comparison complete")
    return clean(result)
