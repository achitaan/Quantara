"""Deterministic statistical screener that suggests things worth researching.

The screener reads recorded datasets (and, optionally, the symbols an account
holds or watches), runs the exact functions in ``quant_stats`` and turns the
few notable results into short "research ideas". Every figure comes from
Python arithmetic over recorded bars; no model is involved, so the output is
reproducible. Ideas are statistical observations about past data, never
buy/sell calls or investment advice. Screens that lack enough data are skipped
silently, so a thin account simply gets no ideas.

Score scale (comparable across kinds, higher = stronger):

* ``diversifier``       1 - correlation to the held basket (0.65 to 2)
* ``cointegrated_pair`` |z| / 2 (0.75 at the 1.5 threshold)
* ``regime_alert``      volatility percentile / 100, plus 0.15 when correlations spike
* ``hrp_opportunity``   5 x relative volatility reduction (0.4 at the 8% threshold)
* ``fat_tails``         excess kurtosis / 4 (0.375 at the 1.5 threshold)
"""

from itertools import combinations

import numpy as np

from .market import daily_prices, return_frame
from .quant_stats import (
    cointegration_analysis,
    distribution_stats,
    hrp_allocation,
    regime_analysis,
)

DISCLAIMER = "Statistical observations from recorded data; not investment advice."

MIN_RETURN_OBSERVATIONS = 30
MAX_DIVERSIFIER_CORRELATION = 0.35
MAX_PAIR_SYMBOLS = 8
MAX_PAIRS = 28
MIN_PAIR_ZSCORE = 1.5
MIN_HRP_REDUCTION = 0.08
MIN_FAT_TAIL_KURTOSIS = 1.5
MAX_CANDIDATES = 10
MAX_BASKET_SYMBOLS = 12

TOOL_PROMPTS = {
    "diversifier": "covariance",
    "cointegrated_pair": "cointegration",
    "regime_alert": "regime",
    "hrp_opportunity": "hrp",
    "fat_tails": "distribution",
}
# Short pill labels for the quantitative tools, keyed by the ids used in ``action.tool``.
TOOL_LABELS = {
    "covariance": "Check correlations",
    "distribution": "Check tail risk",
    "cointegration": "Test a pair",
    "regime": "Check volatility regime",
    "monte_carlo": "Simulate outcomes",
    "hrp": "Compare HRP weights",
}


def suggested_actions(ideas, limit=3):
    """Up to ``limit`` ``{label, tool, prompt}`` chips from ideas, one per tool, strongest first."""
    chips, used = [], set()
    for idea in ideas or []:
        action = idea.get("action") or {}
        tool = action.get("tool")
        if not tool or tool in used or not action.get("prompt"):
            continue
        used.add(tool)
        chips.append(
            {"label": TOOL_LABELS.get(tool, tool), "tool": tool, "prompt": action["prompt"]}
        )
        if len(chips) >= limit:
            break
    return chips


def _norm(symbol):
    return str(symbol).strip().upper()


def _dataset_id(dataset):
    value = getattr(dataset, "id", None)
    return None if value is None else str(value)


def _dataset_symbols(dataset):
    try:
        return sorted({bar.symbol for bar in dataset.bars})
    except Exception:
        return []


def _idea(kind, dataset_id, symbols, title, summary, metric, score, prompt):
    return {
        "id": f"{kind}:{dataset_id or 'none'}:{'-'.join(symbols)}",
        "kind": kind,
        "title": title[:65],
        "summary": summary,
        "metric_label": metric,
        "symbols": list(symbols),
        "dataset_id": dataset_id,
        "score": round(float(score), 4),
        "action": {"tool": TOOL_PROMPTS[kind], "prompt": prompt},
    }


def _signed(value, digits=2):
    return f"{value:+.{digits}f}"


def _held_in(symbols, held):
    return [s for s in symbols if _norm(s) in held]


# --------------------------------------------------------------------------
# individual screens; each returns a list of ideas and may raise on bad data
# --------------------------------------------------------------------------


def _diversifiers(dataset, held, watch):
    symbols = _dataset_symbols(dataset)
    held_here = _held_in(symbols, held)
    others = [s for s in symbols if _norm(s) not in held]
    if not held_here or not others:
        return []
    preferred = [s for s in others if _norm(s) in watch]
    candidates = (preferred or others)[:MAX_CANDIDATES]
    prices = daily_prices(return_frame(dataset))
    dataset_id = _dataset_id(dataset)
    ideas = []
    for candidate in candidates:
        frame = prices[[*held_here, candidate]].dropna()
        returns = frame.pct_change().dropna()
        if len(returns) < MIN_RETURN_OBSERVATIONS:
            continue
        basket = returns[held_here].mean(axis=1)
        series = returns[candidate]
        if basket.std(ddof=1) < 1e-12 or series.std(ddof=1) < 1e-12:
            continue
        corr = float(np.corrcoef(basket.to_numpy(), series.to_numpy())[0, 1])
        if not np.isfinite(corr) or corr > MAX_DIVERSIFIER_CORRELATION:
            continue
        held_text = ", ".join(held_here)
        ideas.append(
            _idea(
                "diversifier",
                dataset_id,
                [candidate],
                f"{candidate} moves differently from your holdings",
                f"{candidate}'s daily returns have a correlation of {corr:.2f} with an "
                f"equal-weight basket of {held_text} over {len(returns)} observations, "
                "which is worth studying for diversification.",
                f"Corr {_signed(corr)}",
                1 - corr,
                f"Run a covariance and HRP analysis adding {candidate} to my portfolio",
            )
        )
    return ideas


def _cointegrated_pairs(dataset, preferred):
    symbols = _dataset_symbols(dataset)
    if len(symbols) < 2:
        return []
    ordered = [s for s in symbols if _norm(s) in preferred] + [
        s for s in symbols if _norm(s) not in preferred
    ]
    pool = ordered[:MAX_PAIR_SYMBOLS]
    dataset_id = _dataset_id(dataset)
    ideas = []
    for a, b in list(combinations(pool, 2))[:MAX_PAIRS]:
        try:
            result = cointegration_analysis(dataset, a, b)
        except Exception:
            continue
        z = result.get("current_zscore")
        if not result.get("cointegrated_5pct") or z is None or abs(z) < MIN_PAIR_ZSCORE:
            continue
        half_life = result.get("half_life_days")
        metric = f"z = {_signed(z, 1)}" + (
            f" · {half_life:.0f}d half-life" if half_life is not None else ""
        )
        life_text = (
            f" and an estimated half-life of {half_life:.1f} trading days"
            if half_life is not None
            else ""
        )
        side = "above" if z > 0 else "below"
        ideas.append(
            _idea(
                "cointegrated_pair",
                dataset_id,
                [a, b],
                f"{a} and {b} look cointegrated and stretched",
                f"The {a}/{b} spread passes the 5% Engle-Granger test "
                f"(statistic {result['adf_statistic']:.2f}) and sits {abs(z):.2f} standard "
                f"deviations {side} its mean{life_text}.",
                metric,
                abs(z) / 2,
                f"Analyze cointegration and mean-reversion between {a} and {b}",
            )
        )
    return ideas


def _regime(dataset, held):
    symbols = _held_in(_dataset_symbols(dataset), held) or _dataset_symbols(dataset)
    symbols = symbols[:MAX_BASKET_SYMBOLS]
    if not symbols:
        return []
    result = regime_analysis(dataset, symbols)
    spiking = bool(result.get("correlation_spiking"))
    if result.get("regime") != "elevated" and not spiking:
        return []
    percentile = float(result["vol_percentile"])
    if result.get("regime") == "elevated":
        title = "Volatility looks elevated versus its own history"
        summary = (
            f"The {result['window']}-day annualized volatility of {', '.join(symbols)} is "
            f"{result['current_vol'] * 100:.1f}%, at the {percentile:.0f}th percentile of "
            f"its own history (full-sample {result['full_sample_vol'] * 100:.1f}%)."
        )
    else:
        title = "Correlations are spiking across your symbols"
        summary = (
            f"Average pairwise correlation over the last {result['window']} days is "
            f"{result['rolling_avg_correlation_current']:.2f} versus "
            f"{result['full_sample_avg_correlation']:.2f} for the full sample."
        )
    if spiking and result.get("regime") == "elevated":
        summary += (
            f" Average pairwise correlation is also rising "
            f"({result['rolling_avg_correlation_current']:.2f} versus "
            f"{result['full_sample_avg_correlation']:.2f})."
        )
    metric = (
        f"{percentile:.0f}th pct vol"
        if result["regime"] == "elevated"
        else (
            f"Corr {result['rolling_avg_correlation_current']:.2f} vs "
            f"{result['full_sample_avg_correlation']:.2f}"
        )
    )
    return [
        _idea(
            "regime_alert",
            _dataset_id(dataset),
            symbols,
            title,
            summary,
            metric,
            percentile / 100 + (0.15 if spiking else 0.0),
            "Analyze the current volatility regime and correlation breakdown",
        )
    ]


def _hrp(dataset, held):
    symbols = _held_in(_dataset_symbols(dataset), held)
    if len(symbols) < 2:
        symbols = _dataset_symbols(dataset)[:MAX_BASKET_SYMBOLS]
    if len(symbols) < 2:
        return []
    result = hrp_allocation(dataset, symbols)
    equal = result.get("equal_weight_volatility")
    hrp = result.get("portfolio_volatility")
    if not equal or equal <= 0 or hrp is None:
        return []
    reduction = (equal - hrp) / equal
    if reduction < MIN_HRP_REDUCTION:
        return []
    return [
        _idea(
            "hrp_opportunity",
            _dataset_id(dataset),
            symbols,
            "HRP weights would have cut volatility versus equal weights",
            f"In-sample, Hierarchical Risk Parity gives {hrp * 100:.1f}% annualized "
            f"volatility versus {equal * 100:.1f}% for equal weights across "
            f"{len(symbols)} symbols, a {reduction * 100:.0f}% reduction.",
            f"-{reduction * 100:.0f}% vol via HRP",
            reduction * 5,
            "Compare Hierarchical Risk Parity against equal weights on my dataset",
        )
    ]


def _fat_tails(dataset, held):
    symbols = _held_in(_dataset_symbols(dataset), held) or _dataset_symbols(dataset)
    symbols = symbols[:MAX_BASKET_SYMBOLS]
    if not symbols:
        return []
    result = distribution_stats(dataset, symbols)
    row = result["series"]["PORTFOLIO"]
    kurtosis = row.get("excess_kurtosis")
    if not row.get("normal_rejected_5pct") or kurtosis is None:
        return []
    if kurtosis < MIN_FAT_TAIL_KURTOSIS:
        return []
    return [
        _idea(
            "fat_tails",
            _dataset_id(dataset),
            symbols,
            "Returns look fat-tailed, not normal",
            f"The equal-weight return series rejects normality at 5% "
            f"(Jarque-Bera p={row['jarque_bera_pvalue']:.3f}) with excess kurtosis "
            f"{kurtosis:.2f} over {row['observations']} observations.",
            f"Kurt {_signed(kurtosis, 1)}",
            kurtosis / 4,
            "Analyze tail risk and non-normality in my returns",
        )
    ]


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------


def _safe(screen, *args):
    try:
        return screen(*args)
    except Exception:
        return []


def _long_enough(dataset):
    """Whether the dataset has enough daily bars for the multi-symbol screens."""
    try:
        days = len(daily_prices(return_frame(dataset)))
    except Exception:
        return False
    return days > MIN_RETURN_OBSERVATIONS


def _primary(pool):
    """The dataset with the most symbols, then the most bars; first wins ties."""
    best, best_key = None, None
    for dataset in pool:
        key = (len(_dataset_symbols(dataset)), len(getattr(dataset, "bars", [])))
        if best_key is None or key > best_key:
            best, best_key = dataset, key
    return best


def screen_research_ideas(
    datasets,
    portfolio_holdings=None,
    watchlist=None,
    max_ideas=5,
):
    """Return up to ``max_ideas`` ranked research ideas from recorded datasets."""
    datasets = [d for d in (datasets or []) if d is not None]
    real = [d for d in datasets if not getattr(d, "fixture", False)]
    pool = real or datasets
    uses_fixture = bool(pool) and not real
    result = {
        "ideas": [],
        "uses_fixture": uses_fixture,
        "screened_datasets": len(pool),
        "disclaimer": DISCLAIMER,
    }
    limit = max(0, int(max_ideas))
    if not pool or limit == 0:
        return result

    held = {_norm(s) for s in (portfolio_holdings or []) if _norm(s)}
    watch = {_norm(s) for s in (watchlist or []) if _norm(s)}

    diversifiers = {}
    if held:
        for dataset in pool:
            for idea in _safe(_diversifiers, dataset, held, watch):
                known = diversifiers.get(idea["symbols"][0])
                if known is None or idea["score"] > known["score"]:
                    diversifiers[idea["symbols"][0]] = idea
    ideas = sorted(diversifiers.values(), key=lambda i: (-i["score"], i["id"]))[:2]

    primary = _primary(pool)
    if _long_enough(primary):
        pairs = _safe(_cointegrated_pairs, primary, held | watch)
        ideas += sorted(pairs, key=lambda i: (-i["score"], i["id"]))[:2]
        ideas += _safe(_regime, primary, held)[:1]
        ideas += _safe(_hrp, primary, held)[:1]
        ideas += _safe(_fat_tails, primary, held)[:1]

    ideas.sort(key=lambda i: (-i["score"], i["id"]))
    result["ideas"] = ideas[:limit]
    return result


def format_ideas_brief(result, tone="brief"):
    """Render ideas as short markdown; ``None`` when there is nothing to say."""
    ideas = (result or {}).get("ideas") or []
    if not ideas:
        return None
    lines = ["**Worth a closer look** (statistical observations to research):", ""]
    for idea in ideas:
        lines.append(
            f"- **{idea['title']}** ({idea['metric_label']}): {idea['summary']}"
        )
        if tone != "brief":
            lines.append(f"  - Next step: {idea['action']['prompt']}")
    lines.append("")
    if result.get("uses_fixture"):
        lines.append(
            "_Note: these ideas come from synthetic fixture data, not market history._"
        )
    lines.append(f"_{result.get('disclaimer') or DISCLAIMER}_")
    return "\n".join(lines)
