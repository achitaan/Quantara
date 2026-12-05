"""Standalone, kill-gated offline bake-off of a Kronos price forecaster (milestone M4 spike).

This script is research tooling only. It never touches the database, a broker or the API, and it
adds no dependencies to Quantara: ``torch`` and Kronos are imported lazily, and only when
``--mode kronos --kronos-repo <path>`` is requested. ``--mode dry-run`` exercises the whole
pipeline (leakage guard, causal forecast-to-weights, band calibration audit, costed simulation
against the locked baselines and the kill gate) with a seeded synthetic forecaster on CPU.

Every strategy, the forecaster's included, runs through the same costed ``simulation.run``
engine with identical capital, commission, slippage, spread, participation, dates and optional
risk policy. Evaluated bars start on or after ``MIN_EVAL_START`` because Kronos was pretrained on
bars through ``KRONOS_PRETRAIN_CUTOFF``; earlier bars may only appear as lookback context.

Usage:
    python scripts/eval_kronos_bakeoff.py --mode dry-run
    python scripts/eval_kronos_bakeoff.py --mode kronos --kronos-repo C:/src/Kronos --tier small \
        --checkpoint C:/models/Kronos-small --tokenizer C:/models/Kronos-Tokenizer-base \
        --dataset my_dataset.json
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
import importlib
import json
import math
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Protocol, runtime_checkable

import numpy as np
import pandas as pd
from scipy.stats import norm, spearmanr

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from quantara import bot_eval, market, simulation  # noqa: E402
from quantara.schemas import Backtest, Bar, Dataset, RiskPolicy, Strategy  # noqa: E402
from quantara.serialization import clean  # noqa: E402

SCRIPT_VERSION = 1
KRONOS_PRETRAIN_CUTOFF = "2024-06-30"
MIN_EVAL_START = "2024-07-01"
LOCKED_BASELINES = (
    "buy_hold",
    "equal_weight",
    "momentum_12_1",
    "tsmom",
    "reversal_5d",
    "hrp",
)
PROMOTE = "PROMOTE_TO_EXPERIMENTAL_ADAPTER"
KILL = "KILL_ARCHIVE_ONLY"
MAX_TOP5_PROFIT_SHARE = 0.70
CALIBRATION_TOLERANCE = 0.10
DEFAULT_OUTPUT = ROOT / "runtime" / "kronos-bakeoff"
KRONOS_TIERS = {
    "mini": {
        "model": "NeoQuasar/Kronos-mini",
        "tokenizer": "NeoQuasar/Kronos-Tokenizer-2k",
        "max_context": 2048,
    },
    "small": {
        "model": "NeoQuasar/Kronos-small",
        "tokenizer": "NeoQuasar/Kronos-Tokenizer-base",
        "max_context": 512,
    },
}
GATE_CHECKS = (
    "post_cutoff_clean",
    "cpu_latency_ok",
    "beats_best_baseline_net",
    "not_lottery_ticket",
    "provenance_pinned",
)


class KronosSetupError(RuntimeError):
    """Kronos or its runtime is not available locally; the message says how to set it up."""


# ----------------------------------------------------------------------------- leakage guard


def _as_utc(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def validate_eval_window(start_date):
    """Refuse any evaluation that starts before ``MIN_EVAL_START``.

    Kronos was pretrained on bars through ``KRONOS_PRETRAIN_CUTOFF``, so an evaluation that
    scores forecasts of earlier bars would grade the model on its own training data. Returns the
    start as a timezone-aware UTC timestamp.
    """
    if start_date is None or (isinstance(start_date, str) and not start_date.strip()):
        raise ValueError(
            f"An evaluation start date on or after {MIN_EVAL_START} is required"
        )
    try:
        stamp = _as_utc(start_date)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unreadable evaluation start date: {start_date!r}") from exc
    if pd.isna(stamp):
        raise ValueError(f"Unreadable evaluation start date: {start_date!r}")
    if stamp.date() < date.fromisoformat(MIN_EVAL_START):
        raise ValueError(
            f"Evaluation start {stamp.date()} is before {MIN_EVAL_START}: Kronos was pretrained on "
            f"bars through {KRONOS_PRETRAIN_CUTOFF}, so earlier bars would leak training data "
            "into the bake-off."
        )
    return stamp


# ----------------------------------------------------------------------------- provenance


def _file_sha256(path):
    digest = sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_hash(path):
    """SHA-256 of a file, or of a sorted manifest of ``<sha256>  <relative path>`` lines.

    Hidden files and folders (``.git``, ``.cache`` written by Hugging Face downloads) are left
    out of a directory manifest so a re-download of the same weights hashes the same.
    """
    target = Path(path)
    if target.is_file():
        return {
            "path": str(target),
            "kind": "file",
            "files": 1,
            "sha256": _file_sha256(target),
        }
    if target.is_dir():
        entries = []
        for item in sorted(target.rglob("*")):
            relative = item.relative_to(target)
            if not item.is_file() or any(p.startswith(".") for p in relative.parts):
                continue
            entries.append(f"{_file_sha256(item)}  {relative.as_posix()}")
        if not entries:
            raise ValueError(f"Artifact directory {target} contains no files to pin")
        manifest = "\n".join(entries) + "\n"
        return {
            "path": str(target),
            "kind": "directory_manifest",
            "files": len(entries),
            "sha256": sha256(manifest.encode()).hexdigest(),
        }
    raise FileNotFoundError(f"Artifact not found: {target}")


def verify_artifact_pins(checkpoint_path, tokenizer_path, expected_hashes=None):
    """Hash the checkpoint and tokenizer and check them against expected pins.

    ``expected_hashes`` may hold ``checkpoint`` and/or ``tokenizer`` SHA-256 hex digests; a
    supplied pin that does not match raises ``ValueError``. The computed hashes are always
    returned so the bake-off report records exactly what ran.
    """
    expected = {k: v for k, v in (expected_hashes or {}).items() if v}
    unknown = set(expected) - {"checkpoint", "tokenizer"}
    if unknown:
        raise ValueError(f"Unknown artifact pins: {sorted(unknown)}")
    out = {
        "checkpoint": _artifact_hash(checkpoint_path),
        "tokenizer": _artifact_hash(tokenizer_path),
    }
    for name, want in expected.items():
        got = out[name]["sha256"]
        if got.lower() != str(want).strip().lower():
            raise ValueError(
                f"{name} SHA-256 mismatch: expected {want}, computed {got} ({out[name]['path']})"
            )
    out["checkpoint_sha256"] = out["checkpoint"]["sha256"]
    out["tokenizer_sha256"] = out["tokenizer"]["sha256"]
    out["pins_checked"] = sorted(expected)
    return out


def _is_sha256(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(c in "0123456789abcdef" for c in value.lower())
    )


# ----------------------------------------------------------------------------- forecasters


@runtime_checkable
class Forecaster(Protocol):
    """A per-symbol horizon-return forecaster.

    ``forecast`` receives, per symbol, an OHLCV frame whose last row is the decision bar (nothing
    after ``decision_at``) and returns ``{symbol: {"predicted_return", "lower", "upper"}}``:
    the point forecast and a central band at ``nominal_coverage`` for the close-to-close return
    over the next ``horizon`` bars.
    """

    name: str

    def forecast(self, context, decision_at, horizon, nominal_coverage): ...

    def provenance(self): ...


class SyntheticForecastAdapter:
    """Seeded persistence-plus-noise forecaster for dry runs and tests (no model weights).

    The point forecast is the trailing mean daily log return over ``lookback`` bars times the
    horizon, plus Gaussian noise; the band is ``z * sigma * sqrt(horizon) * band_scale`` around
    it. Noise is seeded by ``(seed, decision time)``, so results do not depend on call order.
    """

    name = "synthetic-persistence"

    def __init__(self, seed=42, lookback=20, noise_scale=0.01, band_scale=1.0):
        self.seed = int(seed)
        self.lookback = int(lookback)
        self.noise_scale = float(noise_scale)
        self.band_scale = float(band_scale)

    def forecast(self, context, decision_at, horizon, nominal_coverage):
        rng = np.random.default_rng(
            [self.seed, int(pd.Timestamp(decision_at).value // 1_000_000_000)]
        )
        z = float(norm.ppf(0.5 + nominal_coverage / 2))
        out = {}
        for symbol in sorted(context):
            closes = context[symbol]["close"].to_numpy(float)[-(self.lookback + 1) :]
            noise = float(rng.normal(0.0, self.noise_scale))
            if len(closes) < 3:
                out[symbol] = {
                    "predicted_return": float("nan"),
                    "lower": float("nan"),
                    "upper": float("nan"),
                }
                continue
            logs = np.diff(np.log(closes))
            center = float(math.expm1(logs.mean() * horizon + noise))
            half = z * float(logs.std(ddof=1)) * math.sqrt(horizon) * self.band_scale
            out[symbol] = {
                "predicted_return": center,
                "lower": center - half,
                "upper": center + half,
            }
        return out

    def provenance(self):
        return {
            "adapter": "synthetic",
            "model": None,
            "checkpoint_sha256": None,
            "tokenizer_sha256": None,
            "seed": self.seed,
            "parameters": {
                "lookback": self.lookback,
                "noise_scale": self.noise_scale,
                "band_scale": self.band_scale,
            },
            "note": "Synthetic dry-run forecaster: no pinned artifacts, so it can never be promoted.",
        }


class KronosLocalAdapter:
    """Optional adapter for a locally cloned Kronos repository and locally downloaded weights.

    Nothing here is imported until the adapter is constructed. Setup problems raise
    ``KronosSetupError`` with the steps to fix them; Quantara's own requirements never change.
    """

    def __init__(
        self,
        kronos_repo,
        checkpoint_path,
        tokenizer_path,
        tier="small",
        seed=42,
        samples=8,
        temperature=1.0,
        top_p=0.9,
        context_bars=None,
        expected_hashes=None,
        device="cpu",
    ):
        if tier not in KRONOS_TIERS:
            raise KronosSetupError(f"Unknown Kronos tier {tier!r}; use one of {sorted(KRONOS_TIERS)}")
        spec = KRONOS_TIERS[tier]
        repo = Path(kronos_repo) if kronos_repo else None
        if repo is None or not (repo / "model" / "__init__.py").is_file():
            raise KronosSetupError(
                f"Kronos repository not found at {kronos_repo!r}. Clone it outside Quantara:\n"
                "  git clone https://github.com/shiyu-coder/Kronos <path>\n"
                "then pass --kronos-repo <path> (the folder that contains model/__init__.py)."
            )
        for label, path, hub_id in (
            ("--checkpoint", checkpoint_path, spec["model"]),
            ("--tokenizer", tokenizer_path, spec["tokenizer"]),
        ):
            if not path or not Path(path).exists():
                raise KronosSetupError(
                    f"{label} must point to local {hub_id} files so they can be SHA-256 pinned. "
                    f"Download them once, for example:\n"
                    f"  huggingface-cli download {hub_id} --local-dir <dir>\n"
                    f"then pass {label} <dir>."
                )
        # Pin before loading anything: a mismatched artifact never runs.
        self.pins = verify_artifact_pins(checkpoint_path, tokenizer_path, expected_hashes)
        try:
            torch = importlib.import_module("torch")
        except ImportError as exc:
            raise KronosSetupError(
                "PyTorch is not installed in this interpreter. Quantara does not ship it for this "
                "spike: create a separate environment, install torch (CPU build) and the Kronos "
                "repository's requirements.txt, then rerun this script with that interpreter."
            ) from exc
        if str(repo) not in sys.path:
            sys.path.insert(0, str(repo))
        try:
            kronos_model = importlib.import_module("model")
            Kronos = kronos_model.Kronos
            KronosTokenizer = kronos_model.KronosTokenizer
            KronosPredictor = kronos_model.KronosPredictor
        except (ImportError, AttributeError) as exc:
            raise KronosSetupError(
                f"Could not import Kronos from {repo}: {exc}. Install the repository's "
                "requirements.txt in this interpreter (not in Quantara's requirements)."
            ) from exc
        torch.manual_seed(int(seed))
        np.random.seed(int(seed))
        self._torch = torch
        self.tier = tier
        self.seed = int(seed)
        self.samples = max(1, int(samples))
        self.temperature = float(temperature)
        self.top_p = float(top_p)
        self.max_context = int(context_bars or spec["max_context"])
        self.device = device
        self.kronos_repo = str(repo)
        self.name = f"kronos-{tier}"
        tokenizer = KronosTokenizer.from_pretrained(str(tokenizer_path))
        model = Kronos.from_pretrained(str(checkpoint_path))
        tokenizer.eval()
        model.eval()
        self._predictor = KronosPredictor(
            model, tokenizer, device=device, max_context=spec["max_context"]
        )
        self._calendar = market.calendar()

    def _future_stamps(self, decision_at, horizon):
        sessions = self._calendar.sessions_in_range(
            pd.Timestamp(decision_at).date() + pd.Timedelta(days=1),
            pd.Timestamp(decision_at).date() + pd.Timedelta(days=10 + 3 * horizon),
        )[:horizon]
        return pd.Series(
            [self._calendar.session_open(s).tz_convert(None) for s in sessions]
        )

    def forecast(self, context, decision_at, horizon, nominal_coverage):
        alpha = 1.0 - nominal_coverage
        y_stamp = self._future_stamps(decision_at, horizon)
        out = {}
        for symbol in sorted(context):
            frame = context[symbol].iloc[-self.max_context :]
            x = frame[["open", "high", "low", "close", "volume"]].astype(float).copy()
            x["amount"] = x["volume"] * x["close"]
            x = x.reset_index(drop=True)
            x_stamp = pd.Series(pd.DatetimeIndex(frame.index).tz_convert(None))
            last = float(frame["close"].iloc[-1])
            terminal = []
            with self._torch.no_grad():
                for _ in range(self.samples):
                    pred = self._predictor.predict(
                        df=x,
                        x_timestamp=x_stamp,
                        y_timestamp=y_stamp,
                        pred_len=horizon,
                        T=self.temperature,
                        top_p=self.top_p,
                        sample_count=1,
                        verbose=False,
                    )
                    terminal.append(float(pred["close"].iloc[-1]) / last - 1.0)
            values = np.asarray(terminal, dtype=float)
            out[symbol] = {
                "predicted_return": float(np.mean(values)),
                "lower": float(np.quantile(values, alpha / 2)),
                "upper": float(np.quantile(values, 1 - alpha / 2)),
            }
        return out

    def provenance(self):
        commit = None
        try:
            commit = subprocess.run(
                ["git", "-C", self.kronos_repo, "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            commit = None
        return {
            "adapter": "kronos-local",
            "tier": self.tier,
            "model": KRONOS_TIERS[self.tier]["model"],
            "tokenizer_model": KRONOS_TIERS[self.tier]["tokenizer"],
            "kronos_repo": self.kronos_repo,
            "kronos_repo_commit": commit,
            "checkpoint": self.pins["checkpoint"],
            "tokenizer": self.pins["tokenizer"],
            "checkpoint_sha256": self.pins["checkpoint_sha256"],
            "tokenizer_sha256": self.pins["tokenizer_sha256"],
            "pins_checked": self.pins["pins_checked"],
            "seed": self.seed,
            "torch_version": getattr(self._torch, "__version__", None),
            "device": self.device,
            "parameters": {
                "samples": self.samples,
                "temperature": self.temperature,
                "top_p": self.top_p,
                "context_bars": self.max_context,
            },
        }


# ----------------------------------------------------------------------------- signals


def forecasts_to_weights(
    predicted_returns,
    top_k,
    absolute_filter=True,
    *,
    available_at=None,
    decision_at=None,
    execution_at=None,
):
    """Long-only, cash-allowed target weights from per-symbol predicted returns.

    The ``top_k`` highest finite forecasts get ``1 / top_k`` each (ties broken by symbol); with
    ``absolute_filter`` a name is held only when its forecast is positive, and its slot stays in
    cash. When timestamps are given they must satisfy
    ``available_at <= decision_at < execution_at``: a forecast may only use data known at the
    decision bar's close, and its orders may only fill on a later bar.
    """
    if available_at is not None and decision_at is not None:
        if pd.Timestamp(available_at) > pd.Timestamp(decision_at):
            raise ValueError("Forecast uses data after the decision bar (look-ahead)")
    if decision_at is not None and execution_at is not None:
        if not pd.Timestamp(decision_at) < pd.Timestamp(execution_at):
            raise ValueError("Execution must happen on a bar after the decision bar")
    symbols = list(predicted_returns)
    if not symbols:
        return {}
    k = max(1, min(int(top_k), len(symbols)))
    finite = [
        s for s in symbols
        if predicted_returns[s] is not None and math.isfinite(float(predicted_returns[s]))
    ]
    ranked = sorted(finite, key=lambda s: (-float(predicted_returns[s]), s))[:k]
    if absolute_filter:
        ranked = [s for s in ranked if float(predicted_returns[s]) > 0]
    return {s: (1.0 / k if s in ranked else 0.0) for s in symbols}


# ----------------------------------------------------------------------------- statistics


def evaluate_calibration(realized, lower, upper, nominal_coverage=0.90):
    """Empirical coverage of forecast bands against realized outcomes.

    ``calibration_ratio`` is nominal / empirical coverage (1.0 is calibrated; Kronos issue #375
    reported roughly 2.7x). A band whose empirical coverage falls more than ten points short of
    nominal is ``under_calibrated`` and must not be used as a risk estimate.
    """
    r, lo, hi = (np.asarray(x, dtype=float) for x in (realized, lower, upper))
    if not (r.shape == lo.shape == hi.shape):
        raise ValueError("realized, lower and upper must have the same length")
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
            "do_not_use_spread_as_risk": True,
        }
    r, lo, hi = r[mask], lo[mask], hi[mask]
    inside = (r >= np.minimum(lo, hi)) & (r <= np.maximum(lo, hi))
    empirical = float(inside.mean())
    under = bool(empirical < nominal_coverage - CALIBRATION_TOLERANCE)
    return {
        "status": "ok",
        "observations": n,
        "nominal_coverage": float(nominal_coverage),
        "empirical_coverage": empirical,
        "calibration_ratio": float(nominal_coverage / empirical) if empirical > 0 else None,
        "under_calibrated": under,
        "do_not_use_spread_as_risk": under,
        "mean_band_width": float(np.mean(np.abs(hi - lo))),
        "below_band_share": float(np.mean(r < np.minimum(lo, hi))),
        "above_band_share": float(np.mean(r > np.maximum(lo, hi))),
    }


def newey_west_tstat(values, lags):
    """t-statistic of the mean with a Bartlett-kernel Newey-West (HAC) standard error."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return None, None
    d = x - x.mean()
    lags = max(0, min(int(lags), n - 1))
    s = float(d @ d) / n
    for lag in range(1, lags + 1):
        s += 2 * (1 - lag / (lags + 1)) * float(d[lag:] @ d[:-lag]) / n
    if s <= 1e-18:
        return None, None
    se = math.sqrt(s / n)
    return float(x.mean() / se), float(se)


def information_coefficient(decisions, prices, horizon, rebalance_every):
    """Cross-sectional Spearman IC between forecasts and realized horizon returns.

    The realized return runs from the decision bar's close to the close ``horizon`` bars later;
    the mean IC's t-statistic uses Newey-West lags covering the overlap of those windows.
    """
    index = {ts: i for i, ts in enumerate(prices.index)}
    values = prices.to_numpy(float)
    columns = list(prices.columns)
    per_date = []
    for d in decisions:
        i = index.get(d["decision_at"])
        if i is None or i + horizon >= len(values):
            continue
        preds, real = [], []
        for s, f in d["forecasts"].items():
            p = f.get("predicted_return")
            if p is None or not math.isfinite(p):
                continue
            j = columns.index(s)
            preds.append(p)
            real.append(values[i + horizon, j] / values[i, j] - 1)
        if len(preds) < 3 or np.ptp(preds) <= 0 or np.ptp(real) <= 0:
            continue
        per_date.append(float(spearmanr(preds, real).statistic))
    lags = max(1, math.ceil(horizon / max(1, rebalance_every)))
    if len(per_date) < 3:
        return {
            "status": "insufficient_sample",
            "observations": len(per_date),
            "reason": "Need at least three decision dates with three or more forecastable symbols.",
        }
    t, se = newey_west_tstat(per_date, lags)
    return {
        "status": "ok",
        "method": "cross_sectional_spearman",
        "mean_ic": float(np.mean(per_date)),
        "ic_std": float(np.std(per_date, ddof=1)),
        "newey_west_t": t,
        "newey_west_se": se,
        "newey_west_lags": lags,
        "observations": len(per_date),
        "positive_share": float(np.mean(np.array(per_date) > 0)),
    }


def _realized_band_rows(decisions, prices, horizon):
    index = {ts: i for i, ts in enumerate(prices.index)}
    values = prices.to_numpy(float)
    columns = list(prices.columns)
    realized, lower, upper = [], [], []
    for d in decisions:
        i = index.get(d["decision_at"])
        if i is None or i + horizon >= len(values):
            continue
        for s, f in d["forecasts"].items():
            j = columns.index(s)
            realized.append(values[i + horizon, j] / values[i, j] - 1)
            lower.append(f.get("lower", float("nan")))
            upper.append(f.get("upper", float("nan")))
    return realized, lower, upper


def peak_rss_mb():
    """Peak resident memory of this process in MB, or None when it cannot be measured."""
    try:
        psutil = importlib.import_module("psutil")
        info = psutil.Process().memory_info()
        peak = getattr(info, "peak_wset", None) or info.rss
        return float(peak) / (1024 * 1024)
    except Exception:  # noqa: BLE001 - optional measurement only
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(counters), counters.cb
            ):
                return float(counters.PeakWorkingSetSize) / (1024 * 1024)
        except Exception:  # noqa: BLE001
            return None
        return None
    try:
        resource = importlib.import_module("resource")
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return float(peak) / (1024 * 1024 if sys.platform == "darwin" else 1024)
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------------------- data


def synthetic_dataset(
    symbols=("AAA", "BBB", "CCC", "DDD"),
    benchmark="SPY",
    start="2023-05-01",
    end="2025-06-30",
    seed=7,
):
    """Seeded multi-asset daily bars on real NYSE sessions (session-open UTC timestamps)."""
    cal = market.calendar()
    sessions = cal.sessions_in_range(start, end)
    rng = np.random.default_rng(seed)
    names = list(dict.fromkeys(list(symbols) + [benchmark]))
    drifts = np.linspace(0.0006, -0.0002, len(names))
    prices = {s: 100.0 + 20.0 * i for i, s in enumerate(names)}
    bars = []
    for day in sessions:
        ts = cal.session_open(day).to_pydatetime()
        common = rng.normal(0.0002, 0.006)
        for i, s in enumerate(names):
            opening = prices[s] * math.exp(rng.normal(0, 0.002))
            close = opening * math.exp(common + drifts[i] + rng.normal(0, 0.011))
            spread = abs(rng.normal(0, 0.004))
            bars.append(
                Bar(
                    timestamp=ts,
                    symbol=s,
                    open=opening,
                    high=max(opening, close) * (1 + spread),
                    low=min(opening, close) * (1 - spread),
                    close=close,
                    volume=5_000_000,
                )
            )
            prices[s] = close
    return Dataset(
        name="Kronos bake-off synthetic dataset",
        interval="1d",
        source=f"synthetic:kronos-bakeoff:seed{seed}",
        coverage=f"{start} to {end}, {len(names)} symbols, seeded random walks",
        fixture=True,
        bars=bars,
    )


def _ohlcv_frames(dataset, symbols):
    rows = [b.model_dump() for b in dataset.bars if b.symbol in symbols]
    frame = pd.DataFrame(rows)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    return {
        s: g.set_index("timestamp").sort_index()[["open", "high", "low", "close", "volume"]]
        for s, g in frame.groupby("symbol")
    }


def _iso(stamp):
    return None if stamp is None else pd.Timestamp(stamp).isoformat()


# ----------------------------------------------------------------------------- bake-off


def run_bakeoff(
    dataset,
    forecaster,
    *,
    eval_start=MIN_EVAL_START,
    eval_end=None,
    symbols=None,
    benchmark="SPY",
    horizon=5,
    rebalance_every=5,
    top_k=None,
    absolute_filter=True,
    capital=100_000.0,
    commission=0.0,
    slippage_bps=5.0,
    spread_bps=2.0,
    participation=0.01,
    risk_policy=None,
    seed=42,
    nominal_coverage=0.90,
    context_bars=512,
    bootstrap_resamples=400,
    max_latency_s=2.0,
    min_net_sharpe_lift=0.10,
    mode="dry-run",
):
    """Run the forecaster and the locked baselines through one costed engine and gate the result."""
    start = validate_eval_window(eval_start)
    end = _as_utc(eval_end) if eval_end is not None else None
    if symbols is None:
        symbols = sorted({b.symbol for b in dataset.bars} - {benchmark})
    symbols = list(symbols)
    if not symbols:
        raise ValueError("No tradable symbols besides the benchmark")
    k = top_k or max(1, len(symbols) // 2)
    config = Backtest(
        dataset_id="kronos-bakeoff",
        strategy_id="kronos-bakeoff",
        capital=capital,
        commission=commission,
        slippage_bps=slippage_bps,
        spread_bps=spread_bps,
        participation=participation,
        benchmark=benchmark,
        start=start.to_pydatetime(),
        end=end.to_pydatetime() if end is not None else None,
        evaluation="full",
        risk_policy=risk_policy,
    )
    ohlcv = _ohlcv_frames(dataset, symbols)
    decisions = []
    timing = {"wall": 0.0, "cpu": 0.0, "symbol_forecasts": 0}

    def policy(history, state):
        if (state["steps"] - 1) % rebalance_every:
            return None
        decision_at = pd.Timestamp(history.index[-1])
        context = {}
        for s in symbols:
            frame = ohlcv[s].loc[:decision_at].iloc[-context_bars:]
            if len(frame) and frame.index[-1] > decision_at:
                raise RuntimeError("Look-ahead: context extends past the decision bar")
            context[s] = frame
        available_at = max(f.index[-1] for f in context.values())
        wall, cpu = time.perf_counter(), time.process_time()
        forecasts = forecaster.forecast(context, decision_at, horizon, nominal_coverage)
        timing["wall"] += time.perf_counter() - wall
        timing["cpu"] += time.process_time() - cpu
        timing["symbol_forecasts"] += len(symbols)
        predicted = {s: forecasts.get(s, {}).get("predicted_return") for s in symbols}
        weights = forecasts_to_weights(
            predicted,
            k,
            absolute_filter,
            available_at=available_at,
            decision_at=decision_at,
        )
        decisions.append(
            {
                "decision_at": decision_at,
                "available_at": available_at,
                "forecasts": {s: dict(forecasts.get(s, {})) for s in symbols},
                "weights": weights,
            }
        )
        return weights

    strategy = Strategy(
        name=f"forecaster:{forecaster.name}",
        type="rl",
        model_id=f"bakeoff:{forecaster.name}",
        symbols=symbols,
        rebalance_every=rebalance_every,
        top_k=min(k, 30),
    )
    target_run = simulation.run(dataset, strategy, config, policy=policy)
    target_returns = bot_eval._daily_returns(target_run)
    target = {
        "name": strategy.name,
        "type": "forecaster",
        **bot_eval._metrics(target_run),
    }

    # Causality audit: every decision's data precede it and its orders fill on a later bar.
    executed = sorted(
        pd.Timestamp(ts) for ts, _ in simulation.execution_groups(dataset, config)[0]
    )
    later = {ts: (executed[i + 1] if i + 1 < len(executed) else None) for i, ts in enumerate(executed)}
    violations, unexecuted = 0, 0
    for d in decisions:
        d["execution_at"] = later.get(d["decision_at"])
        if d["execution_at"] is None:
            unexecuted += 1
            continue
        if not d["available_at"] <= d["decision_at"] < d["execution_at"]:
            violations += 1
    if violations:
        raise RuntimeError(f"{violations} forecast decisions violated causality")
    first_fill = min((pd.Timestamp(f["timestamp"]) for f in target_run["state"]["fills"]), default=None)
    first_decision = decisions[0]["decision_at"] if decisions else None

    # Locked baselines through the same engine and config.
    prices = market.aligned_prices(dataset, symbols)
    if end is not None:
        prices = prices[prices.index <= end]
    daily_bars = len(simulation._daily(prices, symbols))
    template = Strategy(name="bakeoff", symbols=symbols)
    plans = bot_eval._baselines(template, seed)
    baselines, returns, skipped = {}, {}, []
    for name in LOCKED_BASELINES:
        reason = bot_eval._skip_reason(name, len(symbols), daily_bars)
        if reason is None:
            try:
                run = simulation.run(dataset, plans[name], config)
                baselines[name] = {
                    "name": plans[name].name,
                    "type": plans[name].type,
                    "baseline_only": name == "reversal_5d",
                    **bot_eval._metrics(run),
                }
                returns[name] = bot_eval._daily_returns(run)
            except Exception as exc:  # noqa: BLE001 - a baseline that cannot run is reported
                reason = f"Could not run on this dataset: {exc}"[:240]
        if reason is not None:
            skipped.append({"name": name, "reason": reason})

    ranked = sorted(
        (n for n in baselines if baselines[n].get("sharpe") is not None),
        key=lambda n: (-baselines[n]["sharpe"], n),
    )
    best = ranked[0] if ranked else None
    best_baseline = {"name": best, "sharpe": baselines[best]["sharpe"] if best else None}
    if best:
        paired = bot_eval.paired_sharpe_bootstrap(
            target_returns, returns[best], resamples=bootstrap_resamples, seed=seed
        )
        paired["against"] = best
    else:
        paired = {"status": "no_baseline", "reason": "No locked baseline produced a Sharpe ratio"}
    lift = (
        target["sharpe"] - best_baseline["sharpe"]
        if target.get("sharpe") is not None and best_baseline["sharpe"] is not None
        else None
    )

    ic = information_coefficient(decisions, prices, horizon, rebalance_every)
    calibration = evaluate_calibration(
        *_realized_band_rows(decisions, prices, horizon), nominal_coverage
    )
    seconds_per = (
        timing["wall"] / timing["symbol_forecasts"] if timing["symbol_forecasts"] else None
    )
    evaluated_start = pd.Timestamp(target_run["period"]["start"])
    warnings = []
    if calibration.get("under_calibrated"):
        warnings.append(
            f"Forecast bands are under-calibrated: {calibration['empirical_coverage']:.0%} empirical "
            f"vs {nominal_coverage:.0%} nominal coverage (ratio {calibration['calibration_ratio']:.2f}x). "
            "Do not use the sample spread as a risk estimate."
        )
    elif calibration.get("status") != "ok":
        warnings.append("Band calibration could not be measured; do not use the spread as risk.")
    if unexecuted:
        warnings.append(f"{unexecuted} decision(s) on the final bar had no later bar to execute on.")

    provenance = {
        **forecaster.provenance(),
        "dataset_version": market.version(dataset),
        "dataset_source": dataset.source,
        "engine_version": simulation.ENGINE_VERSION,
        "script_version": SCRIPT_VERSION,
        "script_sha256": _file_sha256(Path(__file__)),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "bootstrap_seed": seed,
    }
    provenance.setdefault("seed", seed)
    report = {
        "spike": "kronos_bakeoff",
        "milestone": "M4",
        "mode": mode,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "forecaster": forecaster.name,
        "symbols": symbols,
        "benchmark": benchmark,
        "settings": {
            "horizon_bars": horizon,
            "rebalance_every": rebalance_every,
            "top_k": k,
            "absolute_filter": absolute_filter,
            "nominal_coverage": nominal_coverage,
            "context_bars": context_bars,
            "bootstrap_resamples": bootstrap_resamples,
        },
        "leakage_guard": {
            "kronos_pretrain_cutoff": KRONOS_PRETRAIN_CUTOFF,
            "min_eval_start": MIN_EVAL_START,
            "requested_eval_start": start.isoformat(),
            "evaluated_start": evaluated_start.isoformat(),
            "evaluated_end": target_run["period"]["end"],
            "post_cutoff_clean": evaluated_start.date() >= date.fromisoformat(MIN_EVAL_START),
            "context_policy": (
                "Lookback context may include bars before the evaluation start; every scored "
                "decision, fill and realized return is on or after it."
            ),
        },
        "causality_audit": {
            "rule": "available_at <= decision_at < execution_at",
            "decisions": len(decisions),
            "violations": violations,
            "unexecuted_final_bar_decisions": unexecuted,
            "first_decision_at": _iso(first_decision),
            "first_fill_at": _iso(first_fill),
        },
        "costs": {
            "engine": "quantara.simulation.run",
            "capital": capital,
            "commission": commission,
            "slippage_bps": slippage_bps,
            "spread_bps": spread_bps,
            "participation": participation,
            "risk_policy_applied": risk_policy is not None,
            "identical_for_all_strategies": True,
        },
        "period": target_run["period"],
        "target": target,
        "baselines": baselines,
        "skipped_baselines": skipped,
        "best_baseline": best_baseline,
        "net_sharpe_lift": lift,
        "paired_vs_best_baseline": paired,
        "forecast_quality": {"ic": ic, "calibration": calibration},
        "resources": {
            "seconds_per_symbol_rebalance": seconds_per,
            "cpu_seconds_per_symbol_rebalance": (
                timing["cpu"] / timing["symbol_forecasts"] if timing["symbol_forecasts"] else None
            ),
            "total_forecast_seconds": timing["wall"],
            "forecast_calls": len(decisions),
            "symbol_forecasts": timing["symbol_forecasts"],
            "peak_rss_mb": peak_rss_mb(),
            "device": "cpu",
        },
        "provenance": provenance,
        "warnings": warnings,
        "do_not_use_spread_as_risk": bool(calibration.get("do_not_use_spread_as_risk", True)),
        "limitations": [
            "Research spike on one historical path; nothing here is investment advice and trading is virtual.",
            "Bands from a few sampled paths are crude quantiles; the calibration audit, not the model, decides whether they mean anything.",
            "The best baseline is chosen after the fact, which makes the comparison stricter, not looser.",
        ]
        + bot_eval.LIMITATIONS,
    }
    report["kill_gate"] = evaluate_kill_gate(report, max_latency_s, min_net_sharpe_lift)
    return clean(report)


def evaluate_kill_gate(report, max_latency_s=2.0, min_net_sharpe_lift=0.10):
    """Promote only when all five checks pass; otherwise archive the spike.

    The report's facts are re-checked here rather than trusted as booleans: the evaluated start
    is re-validated, the Sharpe lift recomputed and the hashes checked for shape.
    """
    guard = report.get("leakage_guard") or {}
    resources = report.get("resources") or {}
    target = report.get("target") or {}
    best = report.get("best_baseline") or {}
    paired = report.get("paired_vs_best_baseline") or {}
    provenance = report.get("provenance") or {}
    calibration = (report.get("forecast_quality") or {}).get("calibration") or {}
    checks, reasons = {}, []

    try:
        validate_eval_window(guard.get("evaluated_start"))
        checks["post_cutoff_clean"] = True
    except ValueError as exc:
        checks["post_cutoff_clean"] = False
        reasons.append(f"post_cutoff_clean: {exc}")

    latency = resources.get("seconds_per_symbol_rebalance")
    ok = latency is not None and math.isfinite(latency) and latency <= max_latency_s
    checks["cpu_latency_ok"] = bool(ok)
    if not ok:
        reasons.append(
            f"cpu_latency_ok: {latency if latency is not None else 'unmeasured'} s per symbol "
            f"rebalance exceeds the {max_latency_s} s budget"
        )

    target_sharpe, best_sharpe = target.get("sharpe"), best.get("sharpe")
    lift = (
        target_sharpe - best_sharpe
        if target_sharpe is not None and best_sharpe is not None
        else None
    )
    ci = paired.get("ci_95") if paired.get("status") == "ok" else None
    ci_low = ci[0] if ci else None
    lift_ok = lift is not None and lift + 1e-12 >= min_net_sharpe_lift
    ci_ok = ci_low is not None and ci_low > 0
    checks["beats_best_baseline_net"] = bool(lift_ok and ci_ok)
    if not lift_ok:
        reasons.append(
            f"beats_best_baseline_net: net Sharpe lift {lift if lift is not None else 'n/a'} over "
            f"{best.get('name')} is below {min_net_sharpe_lift}"
        )
    if not ci_ok:
        reasons.append(
            "beats_best_baseline_net: the paired block-bootstrap 95% interval "
            f"{ci if ci else paired.get('reason', 'n/a')} does not exclude zero"
        )

    share = target.get("top_5_day_profit_share")
    ok = share is not None and math.isfinite(share) and share < MAX_TOP5_PROFIT_SHARE
    checks["not_lottery_ticket"] = bool(ok)
    if not ok:
        reasons.append(
            f"not_lottery_ticket: top-5-day profit share {share if share is not None else 'n/a'} "
            f"is not below {MAX_TOP5_PROFIT_SHARE}"
        )

    seed = provenance.get("seed")
    pins_checked = provenance.get("pins_checked") or []
    missing_pins = [name for name in ("checkpoint", "tokenizer") if name not in pins_checked]
    ok = (
        _is_sha256(provenance.get("checkpoint_sha256"))
        and _is_sha256(provenance.get("tokenizer_sha256"))
        and isinstance(seed, int)
        and not isinstance(seed, bool)
        and not missing_pins
    )
    checks["provenance_pinned"] = bool(ok)
    if not ok:
        reasons.append(
            "provenance_pinned: checkpoint and tokenizer SHA-256 hashes and an integer seed must all be recorded"
            + (
                f", and the {' and '.join(missing_pins)} hash(es) must be verified against "
                "expected pins (--checkpoint-sha256 / --tokenizer-sha256); not verified: "
                + ", ".join(missing_pins)
                if missing_pins
                else ""
            )
        )

    warnings = []
    spread_unsafe = bool(
        calibration.get("under_calibrated") or calibration.get("status") != "ok"
    )
    if calibration.get("under_calibrated"):
        warnings.append(
            "Forecast bands are under-calibrated; do_not_use_spread_as_risk is set."
        )
    passed = all(checks[name] for name in GATE_CHECKS)
    return {
        "verdict": PROMOTE if passed else KILL,
        "checks": checks,
        "reasons": reasons,
        "warnings": warnings,
        "do_not_use_spread_as_risk": spread_unsafe,
        "thresholds": {
            "max_latency_s": max_latency_s,
            "min_net_sharpe_lift": min_net_sharpe_lift,
            "max_top_5_day_profit_share": MAX_TOP5_PROFIT_SHARE,
            "min_eval_start": MIN_EVAL_START,
        },
        "values": {
            "evaluated_start": guard.get("evaluated_start"),
            "seconds_per_symbol_rebalance": latency,
            "net_sharpe_lift": lift,
            "paired_ci_95_low": ci_low,
            "top_5_day_profit_share": share,
        },
    }


# ----------------------------------------------------------------------------- reporting


def _fmt(value, digits=3):
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_markdown(report):
    gate = report["kill_gate"]
    lines = [
        f"# Kronos bake-off ({report['mode']}): {gate['verdict']}",
        "",
        f"Forecaster `{report['forecaster']}` on {', '.join(report['symbols'])}; evaluated "
        f"{report['leakage_guard']['evaluated_start']} to {report['leakage_guard']['evaluated_end']} "
        f"(pretraining cutoff {report['leakage_guard']['kronos_pretrain_cutoff']}).",
        "",
        "Research only: virtual trading, one historical path, not investment advice.",
        "",
        "## Kill gate",
        "",
        "| Check | Passed |",
        "| --- | --- |",
    ]
    lines += [f"| {name} | {_fmt(gate['checks'].get(name))} |" for name in GATE_CHECKS]
    if gate["reasons"]:
        lines += ["", "Reasons:", ""] + [f"- {r}" for r in gate["reasons"]]
    lines += [
        "",
        "## Costed results (same engine and costs for every row)",
        "",
        "| Strategy | Net Sharpe | Sharpe 95% CI | Ann. return | Max DD | Turnover | Break-even bps | Top-5-day share |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    rows = [("forecaster", report["target"])] + list(report["baselines"].items())
    for name, m in rows:
        ci = m.get("sharpe_ci_95")
        lines.append(
            f"| {name} | {_fmt(m.get('sharpe'))} | "
            f"{(_fmt(ci[0]) + ' to ' + _fmt(ci[1])) if ci else 'n/a'} | {_fmt(m.get('annualized_return'))} | "
            f"{_fmt(m.get('max_drawdown'))} | {_fmt(m.get('annualized_turnover'))} | "
            f"{_fmt(m.get('break_even_cost_bps'), 1)} | {_fmt(m.get('top_5_day_profit_share'))} |"
        )
    for item in report["skipped_baselines"]:
        lines.append(f"| {item['name']} | skipped: {item['reason']} | | | | | | |")
    paired = report["paired_vs_best_baseline"]
    ic = report["forecast_quality"]["ic"]
    cal = report["forecast_quality"]["calibration"]
    res = report["resources"]
    lines += [
        "",
        "## Comparison and forecast quality",
        "",
        f"- Best locked baseline: {report['best_baseline']['name']} (Sharpe {_fmt(report['best_baseline']['sharpe'])}); "
        f"net Sharpe lift {_fmt(report['net_sharpe_lift'])}.",
        f"- Paired block bootstrap vs best: {paired.get('status')}, difference {_fmt(paired.get('diff_sharpe'))}, "
        f"95% CI {(_fmt(paired['ci_95'][0]) + ' to ' + _fmt(paired['ci_95'][1])) if paired.get('ci_95') else 'n/a'}.",
        f"- IC: mean {_fmt(ic.get('mean_ic'))}, Newey-West t {_fmt(ic.get('newey_west_t'))} "
        f"over {ic.get('observations')} decision dates ({ic.get('status')}).",
        f"- Bands: {_fmt(cal.get('empirical_coverage'))} empirical vs {_fmt(cal.get('nominal_coverage'))} nominal "
        f"coverage, ratio {_fmt(cal.get('calibration_ratio'))}, under-calibrated {_fmt(cal.get('under_calibrated'))}.",
        f"- do_not_use_spread_as_risk: {_fmt(report['do_not_use_spread_as_risk'])}",
        f"- Latency: {_fmt(res.get('seconds_per_symbol_rebalance'), 5)} s per symbol rebalance; "
        f"peak RSS {_fmt(res.get('peak_rss_mb'), 1)} MB.",
        "",
        "## Provenance",
        "",
    ]
    prov = report["provenance"]
    for key in (
        "adapter",
        "model",
        "checkpoint_sha256",
        "tokenizer_sha256",
        "seed",
        "kronos_repo_commit",
        "dataset_version",
        "engine_version",
        "script_sha256",
    ):
        if key in prov:
            lines.append(f"- {key}: {_fmt(prov.get(key))}")
    if report["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in report["warnings"]]
    return "\n".join(lines) + "\n"


def write_report(report, output_dir):
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"kronos_bakeoff_{report['mode'].replace('-', '_')}"
    json_path, md_path = folder / f"{stem}.json", folder / f"{stem}.md"
    json_path.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False), encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


# ----------------------------------------------------------------------------- CLI


def _parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--mode", choices=["dry-run", "kronos"], default="dry-run")
    p.add_argument("--kronos-repo", help="Local clone of the Kronos repository (kronos mode)")
    p.add_argument("--tier", choices=sorted(KRONOS_TIERS), default="small")
    p.add_argument("--checkpoint", help="Local Kronos checkpoint folder or file")
    p.add_argument("--tokenizer", help="Local Kronos tokenizer folder or file")
    p.add_argument("--checkpoint-sha256", help="Expected checkpoint SHA-256 pin")
    p.add_argument("--tokenizer-sha256", help="Expected tokenizer SHA-256 pin")
    p.add_argument("--samples", type=int, default=8, help="Sampled paths per forecast (kronos)")
    p.add_argument("--dataset", help="Dataset JSON (Quantara Dataset schema); default synthetic")
    p.add_argument("--symbols", help="Comma-separated tradable symbols (default: all but benchmark)")
    p.add_argument("--benchmark", default="SPY")
    p.add_argument("--synthetic-start", default="2023-05-01", help="First synthetic bar (warm-up)")
    p.add_argument("--synthetic-end", default="2025-06-30", help="Last synthetic bar")
    p.add_argument("--eval-start", default=MIN_EVAL_START)
    p.add_argument("--eval-end")
    p.add_argument("--horizon", type=int, default=5)
    p.add_argument("--rebalance-every", type=int, default=5)
    p.add_argument("--top-k", type=int)
    p.add_argument("--no-absolute-filter", action="store_true")
    p.add_argument("--capital", type=float, default=100_000.0)
    p.add_argument("--commission", type=float, default=0.0)
    p.add_argument("--slippage-bps", type=float, default=5.0)
    p.add_argument("--spread-bps", type=float, default=2.0)
    p.add_argument("--participation", type=float, default=0.01)
    p.add_argument("--risk-policy", action="store_true", help="Apply the default RiskPolicy to every run")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--nominal-coverage", type=float, default=0.90)
    p.add_argument("--context-bars", type=int, default=400)
    p.add_argument("--bootstrap-resamples", type=int, default=400)
    p.add_argument("--max-latency-s", type=float, default=2.0)
    p.add_argument("--min-net-sharpe-lift", type=float, default=0.10)
    p.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))
    return p


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        validate_eval_window(args.eval_start)
    except ValueError as exc:
        parser.error(str(exc))
    if args.mode == "kronos" and not args.kronos_repo:
        parser.error("--mode kronos needs --kronos-repo <path to a local Kronos clone>")
    try:
        if args.mode == "kronos":
            forecaster = KronosLocalAdapter(
                args.kronos_repo,
                args.checkpoint,
                args.tokenizer,
                tier=args.tier,
                seed=args.seed,
                samples=args.samples,
                context_bars=args.context_bars,
                expected_hashes={
                    "checkpoint": args.checkpoint_sha256,
                    "tokenizer": args.tokenizer_sha256,
                },
            )
        else:
            forecaster = SyntheticForecastAdapter(seed=args.seed)
    except (KronosSetupError, ValueError, FileNotFoundError) as exc:
        print(f"Kronos setup failed: {exc}", file=sys.stderr)
        return 2
    if args.dataset:
        dataset = Dataset.model_validate_json(Path(args.dataset).read_text(encoding="utf-8"))
    else:
        dataset = synthetic_dataset(
            benchmark=args.benchmark, start=args.synthetic_start, end=args.synthetic_end
        )
    report = run_bakeoff(
        dataset,
        forecaster,
        eval_start=args.eval_start,
        eval_end=args.eval_end,
        symbols=args.symbols.split(",") if args.symbols else None,
        benchmark=args.benchmark,
        horizon=args.horizon,
        rebalance_every=args.rebalance_every,
        top_k=args.top_k,
        absolute_filter=not args.no_absolute_filter,
        capital=args.capital,
        commission=args.commission,
        slippage_bps=args.slippage_bps,
        spread_bps=args.spread_bps,
        participation=args.participation,
        risk_policy=RiskPolicy() if args.risk_policy else None,
        seed=args.seed,
        nominal_coverage=args.nominal_coverage,
        context_bars=args.context_bars,
        bootstrap_resamples=args.bootstrap_resamples,
        max_latency_s=args.max_latency_s,
        min_net_sharpe_lift=args.min_net_sharpe_lift,
        mode=args.mode,
    )
    json_path, md_path = write_report(report, args.output_dir)
    gate = report["kill_gate"]
    print(f"Verdict: {gate['verdict']}")
    for name in GATE_CHECKS:
        print(f"  {name}: {'pass' if gate['checks'][name] else 'FAIL'}")
    print(f"Report: {json_path}")
    print(f"Summary: {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
