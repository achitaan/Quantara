"""Read-only anomaly research summaries with Benjamini-Hochberg false-discovery control.

Every detector evaluates the latest completed bar ``T`` of a saved dataset against
strictly earlier observations (``< T``), using a robust median/MAD scale that tolerates the
fat tails of financial returns (Rousseeuw & Croux 1993). All tests run in one scan are
treated as one family, and the Benjamini-Hochberg (1995) step-up procedure controls the
expected share of false discoveries among the reported findings. The number of tests run is
always reported (Harvey, Liu & Zhu 2016), and so are the raw ``p < 0.05`` results that the
correction filtered out.

The module only reads the dataset it is given. It never touches strategies, risk limits,
paper accounts, orders or any broker connection; its output is advisory research.
"""

from datetime import datetime, timezone
import math

import numpy as np
import pandas as pd

from . import market
from .serialization import clean

DETECTORS = (
    "return_outlier",
    "volatility_spike",
    "volume_surge",
    "overnight_gap",
    "correlation_break",
)
MIN_LOOKBACK = 20
VOL_WINDOW = 5
CORR_WINDOW = 20
MAD_TO_SIGMA = 1.4826
RAW_ALPHA = 0.05
BASKET = "basket"
# Relative tolerance on the textbook comparison p_(k) <= k q / m, so a p-value that equals its
# threshold in exact arithmetic is not lost to binary rounding.
BH_TOLERANCE = 1e-12

ASSUMPTIONS = [
    "Each detector compares the latest completed bar with the strictly earlier trailing window; "
    "no later bar is read.",
    "Scale is the median absolute deviation times 1.4826 (consistent with the standard deviation "
    "under normality), falling back to the sample standard deviation only when the MAD is zero.",
    "p-values use a normal reference for the robust z-score; two-sided for returns, gaps and "
    "correlation, one-sided (upper tail) for volatility and volume.",
    "All tests in one scan form one family; Benjamini-Hochberg (1995) controls the false "
    "discovery rate at the stated q under independence or positive dependence of the tests.",
    "Daily bars stored in a dataset are treated as completed bars.",
]
LIMITATIONS = [
    "Robust z-scores against a normal reference are approximate for fat-tailed or autocorrelated "
    "data; treat p-values as screening scores, not exact probabilities.",
    "Rolling windows overlap, so neighbouring observations in a baseline are dependent.",
    "Overnight gaps use recorded opens and closes; a split or dividend on the latest bar can "
    "distort the gap even though returns are point-in-time total returns.",
    "An anomaly is a statistical surprise relative to recent history, not a forecast, a cause "
    "or a trading signal.",
    "Advisory research only: nothing here changes a strategy, a risk limit, a paper account or "
    "an order.",
]
EXPLANATIONS = {
    "return_outlier": "{symbol}'s latest return of {observed_pct} is {z_abs:.1f} robust standard "
    "deviations {direction} its recent median of {baseline_pct}.",
    "volatility_spike": "{symbol}'s {window}-bar realized volatility of {observed_pct} per bar is "
    "{z_abs:.1f} robust standard deviations above its recent median of {baseline_pct}.",
    "volume_surge": "{symbol} traded {volume_ratio:.1f}x its recent median volume "
    "({z_abs:.1f} robust standard deviations above it on a log scale).",
    "overnight_gap": "{symbol} opened {observed_pct} from the prior close, {z_abs:.1f} robust "
    "standard deviations {direction} its recent median gap of {baseline_pct}.",
    "correlation_break": "The {window}-bar average pairwise correlation across {count} symbols is "
    "{observed:.2f}, {z_abs:.1f} robust standard deviations {direction} its recent median of "
    "{baseline:.2f} (Fisher z scale).",
}


# --- multiple testing -----------------------------------------------------------------


def benjamini_hochberg(p_values, q=0.10):
    """Benjamini-Hochberg (1995) step-up procedure over ``m`` simultaneous tests.

    Returns one dict per input p-value, in the original order, with its rank among the sorted
    p-values, its threshold ``rank * q / m``, the adjusted q-value
    ``q_(i) = min(q_(i+1), m / i * p_(i))`` (capped at 1), and whether it is rejected: tests
    ranked at or below ``k* = max{k: p_(k) <= k q / m}`` are significant.
    """
    q = float(q)
    if not 0 < q <= 1 or not math.isfinite(q):
        raise ValueError("The false discovery rate q must be in (0, 1]")
    values = []
    for value in p_values:
        p = float(value)
        if not math.isfinite(p) or p < 0 or p > 1:
            raise ValueError("p-values must be finite numbers between 0 and 1")
        values.append(p)
    m = len(values)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: (values[i], i))
    rank = [0] * m
    for position, index in enumerate(order, start=1):
        rank[index] = position
    k_star = 0
    for position, index in enumerate(order, start=1):
        if values[index] * m <= position * q * (1 + BH_TOLERANCE):
            k_star = position
    adjusted = [1.0] * m
    running = 1.0
    for position in range(m, 0, -1):
        index = order[position - 1]
        running = min(running, values[index] * m / position)
        adjusted[index] = min(1.0, running)
    return [
        {
            "index": i,
            "p_value": values[i],
            "rank": rank[i],
            "threshold": rank[i] * q / m,
            "q_value": adjusted[i],
            "significant": rank[i] <= k_star,
        }
        for i in range(m)
    ]


# --- robust statistics ------------------------------------------------------------------


def robust_scale(values):
    """``(median, sigma)``: 1.4826 x MAD, or the sample standard deviation when the MAD is 0."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return float("nan"), 0.0
    median = float(np.median(x))
    mad = float(np.median(np.abs(x - median)))
    sigma = MAD_TO_SIGMA * mad
    if mad == 0:
        sigma = float(np.std(x, ddof=1)) if len(x) > 1 else 0.0
    return median, sigma


def _phi_lower(z):
    """Standard normal lower tail Phi(-z) for z >= 0 (accurate far into the tail)."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _p_value(z, tail):
    if tail == "two":
        return min(1.0, math.erfc(abs(z) / math.sqrt(2.0)))
    return _phi_lower(z) if z > 0 else 1.0


def _robust_test(current, history, tail):
    """Robust z-score and p-value of ``current`` against ``history``; None when degenerate."""
    if not np.isfinite(current):
        return None
    median, sigma = robust_scale(history)
    if not np.isfinite(median) or not np.isfinite(sigma) or sigma <= 1e-12:
        return None
    z = (float(current) - median) / sigma
    return {
        "baseline": median,
        "robust_scale": sigma,
        "z_score": z,
        "p_value": _p_value(z, tail),
        "tail": tail,
    }


# --- data access -----------------------------------------------------------------------


def _utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def point_in_time(dataset, as_of):
    """The dataset as known at ``as_of``: later bars and corporate actions do not exist."""
    if as_of is None:
        return dataset
    return dataset.model_copy(
        update={
            "bars": [b for b in dataset.bars if b.timestamp <= as_of],
            "actions": [a for a in dataset.actions if a.timestamp <= as_of],
        }
    )


def _bars_by_symbol(dataset, symbols):
    rows = {s: [] for s in symbols}
    for bar in sorted(dataset.bars, key=lambda b: (b.timestamp, b.symbol)):
        if bar.symbol in rows:
            rows[bar.symbol].append(bar)
    return rows


def _stamp(value):
    return _utc(value).isoformat()


# --- detectors -------------------------------------------------------------------------


def _windowed(series, lookback):
    """``(current, prior window)`` when ``series`` has ``lookback`` values before its last."""
    values = series.dropna()
    if len(values) < lookback + 1:
        return None
    return values.iloc[-1], values.iloc[-lookback - 1 : -1], values.index[-1]


def _symbol_tests(symbol, closes, bars, lookback):
    """Single-symbol detectors at the symbol's latest bar, each against strictly earlier bars."""
    tests = []
    returns = closes.dropna().pct_change().dropna()

    window = _windowed(returns, lookback)
    if window:
        current, prior, stamp = window
        result = _robust_test(current, prior.to_numpy(), "two")
        if result:
            tests.append(
                {"symbol": symbol, "detector": "return_outlier", "bar_timestamp": _stamp(stamp),
                 "observed": float(current), "tested_scale": "simple total return per bar", **result}
            )

    vol = returns.rolling(VOL_WINDOW).std(ddof=1).dropna()
    window = _windowed(vol, lookback)
    if window:
        current, prior, stamp = window
        result = _robust_test(current, prior.to_numpy(), "upper")
        if result:
            tests.append(
                {"symbol": symbol, "detector": "volatility_spike", "bar_timestamp": _stamp(stamp),
                 "observed": float(current),
                 "tested_scale": f"{VOL_WINDOW}-bar realized volatility (standard deviation per bar)",
                 **result}
            )

    if len(bars) >= lookback + 1:
        volume = np.array([float(b.volume) for b in bars])
        latest, prior = volume[-1], volume[-lookback - 1 : -1]
        if latest > 0 and prior.max() > 0 and np.ptp(prior) > 0:
            result = _robust_test(math.log1p(latest), np.log1p(prior), "upper")
            if result:
                tests.append(
                    {"symbol": symbol, "detector": "volume_surge",
                     "bar_timestamp": _stamp(bars[-1].timestamp),
                     "observed": math.log1p(latest), "observed_raw": latest,
                     "baseline_raw": float(math.expm1(result["baseline"])),
                     "tested_scale": "log(1 + volume)", **result}
                )

    if len(bars) >= lookback + 2:
        gaps = np.array(
            [bars[i].open / bars[i - 1].close - 1.0 for i in range(1, len(bars))], dtype=float
        )
        result = _robust_test(gaps[-1], gaps[-lookback - 1 : -1], "two")
        if result:
            tests.append(
                {"symbol": symbol, "detector": "overnight_gap",
                 "bar_timestamp": _stamp(bars[-1].timestamp),
                 "observed": float(gaps[-1]), "tested_scale": "open / prior close - 1", **result}
            )
    return tests


def _average_correlation(block):
    corr = np.corrcoef(block, rowvar=False)
    upper = corr[np.triu_indices_from(corr, k=1)]
    upper = upper[np.isfinite(upper)]
    return float(np.mean(upper)) if len(upper) else float("nan")


def _correlation_test(frame, symbols, lookback):
    """Latest rolling average pairwise correlation (Fisher z) against its strictly earlier values."""
    aligned = frame[symbols].dropna().pct_change().dropna()
    needed = CORR_WINDOW + lookback
    if len(aligned) < needed:
        return None
    values = aligned.to_numpy()
    n = len(values)
    averages = []
    for end in range(n - lookback, n + 1):
        averages.append(_average_correlation(values[end - CORR_WINDOW : end]))
    averages = np.array(averages)
    fisher = np.arctanh(np.clip(averages, -0.999, 0.999))
    if not np.isfinite(fisher[-1]) or np.isfinite(fisher[:-1]).sum() < MIN_LOOKBACK:
        return None
    result = _robust_test(fisher[-1], fisher[:-1], "two")
    if not result:
        return None
    return {
        "symbol": BASKET,
        "symbols": list(symbols),
        "detector": "correlation_break",
        "bar_timestamp": _stamp(aligned.index[-1]),
        "observed": float(fisher[-1]),
        "observed_raw": float(averages[-1]),
        "baseline_raw": float(math.tanh(result["baseline"])),
        "tested_scale": f"Fisher z of the {CORR_WINDOW}-bar average pairwise correlation",
        **result,
    }


# --- explanations ----------------------------------------------------------------------


def _pct(value):
    return f"{value * 100:+.2f}%" if value is not None and np.isfinite(value) else "n/a"


def _explain(test):
    z = test["z_score"]
    detector = test["detector"]
    fields = {
        "symbol": test["symbol"],
        "z_abs": abs(z),
        "direction": "above" if z > 0 else "below",
        "observed_pct": _pct(test["observed"]),
        "baseline_pct": _pct(test["baseline"]),
        "window": VOL_WINDOW,
    }
    if detector == "volatility_spike":
        fields["observed_pct"] = f"{test['observed'] * 100:.2f}%"
        fields["baseline_pct"] = f"{test['baseline'] * 100:.2f}%"
    if detector == "volume_surge":
        base = test.get("baseline_raw") or 0.0
        fields["volume_ratio"] = (test["observed_raw"] / base) if base > 0 else float("inf")
    if detector == "correlation_break":
        fields.update(
            window=CORR_WINDOW,
            count=len(test.get("symbols") or []),
            observed=test["observed_raw"],
            baseline=test["baseline_raw"],
        )
    text = EXPLANATIONS[detector].format(**fields)
    return (
        f"{text} Raw p = {test['p_value']:.2g}; Benjamini-Hochberg q = {test['q_value']:.2g}."
    )


def _summary(result):
    findings = result["findings"]
    through = (result["data_through"] or "")[:10] or "n/a"
    parts = [
        f"I ran {result['tests_run']} simultaneous anomaly tests across "
        f"{len(result['symbols'])} symbol(s), on data through {through}, and controlled the "
        f"false discovery rate with Benjamini-Hochberg at q = {result['fdr_q']:g}."
    ]
    if findings:
        top = "; ".join(f["plain_explanation"].split(" Raw p")[0] for f in findings[:3])
        parts.append(f"{len(findings)} result(s) survived the correction. {top}")
    else:
        parts.append("Nothing survived the correction, so no anomaly is reported.")
    suppressed = result["suppressed_by_fdr_count"]
    if suppressed:
        parts.append(
            f"{suppressed} test(s) had a raw p-value at or below 0.05 but did not survive the "
            "correction; with this many tests some of those are expected by chance alone."
        )
    if result["tests_run"] == 0:
        parts.append(
            f"No detector had enough history (each needs {result['lookback']} earlier bars) or "
            "every baseline was constant, so nothing could be tested."
        )
    if result["fixture"]:
        parts.append("The dataset is a synthetic fixture, not market history.")
    if result["stale_data"]:
        parts.append("The data feed looks stale relative to the scan time.")
    parts.append(
        "These are statistical surprises against recent history under normal-reference robust "
        "z-scores, not forecasts or trading signals. No strategy, risk limit, paper account or "
        "order was modified; this is advisory research only."
    )
    return " ".join(parts)


def _takeaways(result):
    lines = [
        f"{result['tests_run']} anomaly tests were run at once; Benjamini-Hochberg kept the "
        f"expected false discovery rate at or below q = {result['fdr_q']:g}.",
    ]
    for finding in result["findings"][:5]:
        lines.append(finding["plain_explanation"])
    if result["suppressed_by_fdr_count"]:
        lines.append(
            f"{result['suppressed_by_fdr_count']} raw p <= 0.05 result(s) were filtered out by the "
            "false discovery rate correction."
        )
    if not result["findings"]:
        lines.append("No test survived the false discovery rate correction.")
    lines.append("Advisory, read-only research: no strategy, risk limit or order was changed.")
    return lines


# --- scan ------------------------------------------------------------------------------


def scan_anomalies(dataset, *, symbols=None, fdr_q=0.10, lookback=60, as_of=None, dataset_id=None):
    """Scan the latest completed bar of ``dataset`` for anomalies with BH-FDR control.

    ``as_of`` (default: now) bounds the data: bars and corporate actions after it are ignored,
    so a scan at a past moment sees exactly what was known then. Read-only and JSON-safe.
    """
    lookback = int(lookback)
    if lookback < MIN_LOOKBACK:
        raise ValueError(f"lookback must be at least {MIN_LOOKBACK} bars")
    fdr_q = float(fdr_q)
    if not 0 < fdr_q <= 0.5:
        raise ValueError("fdr_q must be greater than 0 and at most 0.5")
    scan_time = _utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    known = point_in_time(dataset, _utc(as_of) if as_of is not None else None)
    if not known.bars:
        raise ValueError("The dataset has no bars at or before the scan time")
    available = sorted({b.symbol for b in known.bars})
    if symbols:
        chosen = list(dict.fromkeys(str(s).upper() for s in symbols))
        missing = [s for s in chosen if s not in available]
        if missing:
            raise ValueError("The dataset has no data for " + ", ".join(missing))
    else:
        chosen = available

    frame = market.return_frame(known)
    bars = _bars_by_symbol(known, chosen)
    tests = []
    for symbol in chosen:
        tests.extend(_symbol_tests(symbol, frame[symbol], bars[symbol], lookback))
    if len(chosen) >= 2:
        corr = _correlation_test(frame, chosen, lookback)
        if corr:
            tests.append(corr)

    adjusted = benjamini_hochberg([t["p_value"] for t in tests], q=fdr_q)
    for test, bh in zip(tests, adjusted):
        test["q_value"] = bh["q_value"]
        test["bh_rank"] = bh["rank"]
        test["bh_threshold"] = bh["threshold"]
        test["fdr_significant"] = bh["significant"]
        test["plain_explanation"] = _explain(test)

    ordered = sorted(tests, key=lambda t: (t["p_value"], t["symbol"], t["detector"]))
    findings = sorted(
        (t for t in tests if t["fdr_significant"]),
        key=lambda t: (t["q_value"], t["p_value"], t["symbol"], t["detector"]),
    )
    near = [t for t in ordered if not t["fdr_significant"]][:3]
    suppressed = sum(1 for t in tests if t["p_value"] <= RAW_ALPHA and not t["fdr_significant"])
    data_through = max(b.timestamp for b in known.bars)
    try:
        stale = bool(market.feed_stale(known.interval, data_through.isoformat(), scan_time))
    except Exception:  # calendar range or data problems: fall back to wall-clock age
        stale = (scan_time - data_through).total_seconds() > 7 * 86400
    by_detector = {d: 0 for d in DETECTORS}
    for t in tests:
        by_detector[t["detector"]] += 1

    result = {
        "dataset_id": dataset_id,
        "dataset_name": dataset.name,
        "dataset_version": market.version(known),
        "fixture": bool(dataset.fixture),
        "source": dataset.source,
        "interval": dataset.interval,
        "as_of": scan_time.isoformat(),
        "data_through": data_through.isoformat(),
        "stale_data": stale,
        "symbols": chosen,
        "tests_run": len(tests),
        "tests_by_detector": by_detector,
        "fdr_q": fdr_q,
        "fdr_method": "Benjamini-Hochberg (1995) step-up",
        "lookback": lookback,
        "raw_alpha": RAW_ALPHA,
        "findings": findings,
        "near_misses": near,
        "suppressed_by_fdr_count": suppressed,
        "all_tests": ordered,
        "read_only": True,
        "advisory_only": True,
        "assumptions": ASSUMPTIONS,
        "limitations": LIMITATIONS,
        "references": [
            "Benjamini & Hochberg (1995), JRSS-B 57(1):289-300, doi:10.1111/j.2517-6161.1995.tb02031.x",
            "Harvey, Liu & Zhu (2016), Review of Financial Studies 29(1), doi:10.1093/rfs/hhv059",
            "Rousseeuw & Croux (1993), JASA 88(424):1273-1283",
        ],
    }
    result["summary"] = _summary(result)
    result["statistical_takeaways"] = _takeaways(result)
    return clean(result)
