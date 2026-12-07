"""Read-only costed baseline and walk-forward evaluation of a strategy (M2b).

The target strategy and a locked set of baselines all run through the same costed
``simulation.run`` engine with identical capital, costs, dates and risk policy, so a costed
strategy is never compared with a costless benchmark. The module places no orders, never talks
to a broker, and every figure comes from the simulated equity curve and fills.
"""

from itertools import combinations
import math

import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata

from . import risk_gate, simulation
from .analytics import TRADING_DAYS, _sharpe_uncertainty, performance
from .market import aligned_prices, version
from .schemas import Backtest, Strategy
from .serialization import clean

RISK_FREE = 0.02
EULER_GAMMA = 0.5772156649015329
MIN_PAIRED_OBSERVATIONS = 20
PBO_MIN_CONFIGS, PBO_MIN_BLOCKS, PBO_MIN_BLOCK_BARS, PBO_MAX_BLOCKS = 4, 8, 20, 12
BASELINE_ORDER = (
    "buy_hold",
    "equal_weight",
    "min_volatility",
    "hrp",
    "momentum_12_1",
    "tsmom",
    "reversal_5d",
    "random_control",
)
PAIRED_AGAINST = ("equal_weight", "buy_hold")

ASSUMPTIONS = [
    "Every strategy and baseline runs through the same simulation.run engine with identical capital, commission, slippage, spread, participation, dates and risk policy.",
    "Returns are daily, net of simulated costs; Sharpe uses a 2% annual risk-free rate and 252 trading days.",
    "Walk-forward parameter choices use only the training slice; strategies are causal, so slicing one full run per candidate is equivalent to refitting at each fold.",
    "Trial count N covers this account's saved backtests plus the configurations evaluated here; it is a lower bound on research degrees of freedom.",
]
LIMITATIONS = [
    "One historical path: results describe the past and are not a forecast or investment advice.",
    "Long-only fractional shares, no market-impact, borrow, margin or tax model; trading is virtual.",
    "The circular block bootstrap keeps short-range dependence only; long memory and regime shifts are not modelled.",
    "The deflated Sharpe ratio assumes the trial count is known; untracked experiments make it optimistic.",
    "Baselines marked baseline_only are comparison controls, not candidate edges.",
]


# ----------------------------------------------------------------------------- statistics


def sharpe(returns, rf=RISK_FREE):
    """Annualized Sharpe of daily returns, or None when the series is flat or too short."""
    r = np.asarray(returns, dtype=float)
    if len(r) < 2:
        return None
    std = float(r.std(ddof=1))
    if std <= 1e-12:
        return None
    return float((r.mean() - rf / TRADING_DAYS) / std * math.sqrt(TRADING_DAYS))


def annualized_turnover(traded_notional, avg_equity, trading_days):
    """Traded notional (buys plus sells) per unit of average equity, annualized."""
    if avg_equity is None or avg_equity <= 0:
        return 0.0
    return float(traded_notional / avg_equity * (TRADING_DAYS / max(1, trading_days)))


def break_even_cost_bps(annual_return, turnover, rf=RISK_FREE):
    """One-way cost (bps of traded notional) that would erase the net excess return."""
    excess = annual_return - rf
    if turnover is None or turnover <= 0 or excess <= 0:
        return None
    return float(excess / max(turnover, 1e-9) * 10000)


def top_day_profit_share(daily_equity, k=5):
    """Share of profit made on the ``k`` best days.

    The denominator is the total net PnL when it is positive; otherwise the sum of the positive
    days; None when nothing was ever gained. A value near one means the edge is a few lucky days.
    """
    pnl = pd.Series(daily_equity, dtype=float).diff().dropna().to_numpy()
    if not len(pnl):
        return None, None
    top = float(np.sort(pnl)[::-1][:k].sum())
    net, gross = float(pnl.sum()), float(pnl[pnl > 0].sum())
    if net > 0:
        return top / net, "net_pnl"
    if gross > 0:
        return top / gross, "gross_positive_pnl"
    return None, None


def _block_indices(t, resamples, seed):
    block = max(2, min(10, int(round(t ** (1.0 / 3.0)))))
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(t / block))
    starts = rng.integers(0, t, size=(resamples, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % t
    return block, idx.reshape(resamples, n_blocks * block)[:, :t]


def _row_sharpe(samples, rf=RISK_FREE):
    std = samples.std(axis=1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        value = (
            (samples.mean(axis=1) - rf / TRADING_DAYS) / std * math.sqrt(TRADING_DAYS)
        )
    return np.where(std > 1e-12, value, np.nan)


def paired_sharpe_bootstrap(target, baseline, resamples=400, seed=42, rf=RISK_FREE):
    """Circular block bootstrap of Sharpe(target) - Sharpe(baseline) on aligned daily returns."""
    frame = pd.concat(
        [pd.Series(target), pd.Series(baseline)], axis=1, join="inner"
    ).dropna()
    t = len(frame)
    if t < MIN_PAIRED_OBSERVATIONS:
        return {
            "status": "insufficient_sample",
            "observations": t,
            "reason": f"Need at least {MIN_PAIRED_OBSERVATIONS} aligned daily returns; have {t}.",
        }
    a, b = frame.iloc[:, 0].to_numpy(float), frame.iloc[:, 1].to_numpy(float)
    block, idx = _block_indices(t, resamples, seed)
    diffs = _row_sharpe(a[idx], rf) - _row_sharpe(b[idx], rf)
    diffs = diffs[np.isfinite(diffs)]
    point_a, point_b = sharpe(a, rf), sharpe(b, rf)
    if len(diffs) < resamples // 2 or point_a is None or point_b is None:
        return {
            "status": "insufficient_sample",
            "observations": t,
            "reason": "A return series is flat, so the Sharpe difference is undefined.",
        }
    low, high = float(np.quantile(diffs, 0.025)), float(np.quantile(diffs, 0.975))
    return {
        "status": "ok",
        "diff_sharpe": point_a - point_b,
        "ci_95": [low, high],
        "beats_baseline_95pct": bool(low > 0),
        "observations": t,
        "block_length": block,
        "resamples": resamples,
        "seed": seed,
    }


def deflated_sharpe(sr, n_obs, skew, kurt, n_trials, var_sr=None):
    """Deflated Sharpe ratio (Bailey and Lopez de Prado, 2014), per-period units.

    ``sr`` is the observed per-period excess Sharpe, ``kurt`` the raw (not excess) kurtosis and
    ``var_sr`` the variance of Sharpe estimates across trials; the larger of it and the estimator
    variance of this Sharpe is used, so a tight grid never weakens the deflation. The result is the probability, in [0, 1], that the true Sharpe is positive
    after deflating for the expected maximum Sharpe of ``n_trials`` unskilled trials.
    """
    n_trials = max(1, int(n_trials))
    if n_obs < 4:
        return {
            "status": "insufficient_sample",
            "dsr": None,
            "trial_count_used": n_trials,
        }
    var_est = (1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr**2) / (n_obs - 1)
    if not math.isfinite(var_est) or var_est <= 0:
        return {
            "status": "insufficient_sample",
            "dsr": None,
            "trial_count_used": n_trials,
        }
    spread = max(
        var_est, var_sr if var_sr is not None and math.isfinite(var_sr) else 0.0
    )
    sr0 = 0.0
    if n_trials > 1:
        sr0 = math.sqrt(spread) * (
            (1 - EULER_GAMMA) * norm.ppf(1 - 1.0 / n_trials)
            + EULER_GAMMA * norm.ppf(1 - 1.0 / (n_trials * math.e))
        )
    value = float(norm.cdf((sr - sr0) / math.sqrt(var_est)))
    return {
        "status": "ok",
        "dsr": min(1.0, max(0.0, value)),
        "trial_count_used": n_trials,
        "expected_max_sharpe_annualized": sr0 * math.sqrt(TRADING_DAYS),
        "observed_sharpe_annualized": sr * math.sqrt(TRADING_DAYS),
        "observations": int(n_obs),
        "skewness": float(skew),
        "kurtosis": float(kurt),
    }


def deflated_sharpe_from_returns(returns, n_trials, var_sr=None, rf=RISK_FREE):
    r = np.asarray(returns, dtype=float)
    std = float(r.std(ddof=1)) if len(r) > 1 else 0.0
    if len(r) < 4 or std <= 1e-12:
        return {
            "status": "insufficient_sample",
            "dsr": None,
            "trial_count_used": max(1, int(n_trials)),
        }
    z = (r - r.mean()) / std
    sr = float((r.mean() - rf / TRADING_DAYS) / std)
    return deflated_sharpe(
        sr, len(r), float(np.mean(z**3)), float(np.mean(z**4)), n_trials, var_sr
    )


def cscv_pbo(returns):
    """Probability of backtest overfitting by combinatorially symmetric cross-validation.

    ``returns`` is a (days x configurations) frame. Gated: at least four configurations and at
    least eight even blocks of twenty bars; otherwise no probability is reported.
    """
    matrix = np.asarray(returns, dtype=float)
    if matrix.ndim == 1:
        matrix = matrix[:, None]
    t, n = matrix.shape
    if n < PBO_MIN_CONFIGS:
        return {
            "status": "insufficient_sample",
            "pbo": None,
            "reason": f"CSCV needs at least {PBO_MIN_CONFIGS} candidate configurations; have {n}.",
        }
    blocks = min(PBO_MAX_BLOCKS, (t // PBO_MIN_BLOCK_BARS) // 2 * 2)
    if blocks < PBO_MIN_BLOCKS:
        return {
            "status": "insufficient_sample",
            "pbo": None,
            "reason": (
                f"CSCV needs at least {PBO_MIN_BLOCKS} blocks of {PBO_MIN_BLOCK_BARS} daily bars "
                f"({PBO_MIN_BLOCKS * PBO_MIN_BLOCK_BARS}); have {t}."
            ),
        }
    size = t // blocks
    matrix = matrix[
        t - blocks * size :
    ]  # keep the most recent bars, drop the oldest remainder
    shaped = matrix.reshape(blocks, size, n)
    s1, s2 = shaped.sum(axis=1), (shaped**2).sum(axis=1)

    def scores(chosen):
        m = size * len(chosen)
        mean = s1[list(chosen)].sum(axis=0) / m
        var = s2[list(chosen)].sum(axis=0) / m - mean**2
        return np.where(var > 1e-18, mean / np.sqrt(np.maximum(var, 1e-18)), 0.0)

    logits = []
    for train in combinations(range(blocks), blocks // 2):
        test = [b for b in range(blocks) if b not in train]
        best = int(np.argmax(scores(train)))
        rank = float(rankdata(scores(test))[best])
        omega = rank / (n + 1)
        logits.append(math.log(omega / (1.0 - omega)))
    logits = np.array(logits)
    return {
        "status": "ok",
        "pbo": float(np.mean(logits <= 0)),
        "n_configs": n,
        "n_blocks": blocks,
        "block_bars": size,
        "n_combinations": len(logits),
        "median_logit": float(np.median(logits)),
    }


def _return_summary(returns, rf=RISK_FREE):
    r = pd.Series(returns, dtype=float)
    if len(r) < 2:
        return {"observations": len(r)}
    equity = (1.0 + r).cumprod()
    se, ci = _sharpe_uncertainty(r.to_numpy(), rf=rf)
    return {
        "observations": len(r),
        "total_return": float(equity.iloc[-1] - 1),
        "annualized_return": float(r.mean() * TRADING_DAYS),
        "volatility": float(r.std(ddof=1) * math.sqrt(TRADING_DAYS)),
        "sharpe": sharpe(r, rf),
        "sharpe_se": se,
        "sharpe_ci_95": ci,
        "max_drawdown": float(-(equity / equity.cummax() - 1).min()),
    }


def walk_forward_select(returns, purge_bars=5, embargo_bars=5, rf=RISK_FREE, folds=3):
    """Purged chronological walk-forward over candidate return columns.

    Each fold selects the column with the best train-only Sharpe. The training window ends
    ``purge_bars + embargo_bars`` bars before its test window starts, test windows are contiguous
    and disjoint, and the stitched out-of-sample series is their concatenation.
    Returns ``(summary, stitched_oos_series)``.
    """
    frame = pd.DataFrame(returns).dropna()
    t, k = frame.shape
    gap = int(purge_bars) + int(embargo_bars)
    first_test = int(round(0.4 * t))
    test_len = (t - first_test) // folds if folds else 0
    if k < 2 or first_test - gap < 30 or test_len < 10:
        return {
            "status": "insufficient_sample",
            "reason": (
                "Need at least two candidate configurations, 30 training bars before the first "
                f"purge gap ({gap} bars) and 10 test bars per fold; have {t} daily returns."
            ),
            "observations": t,
        }, pd.Series(dtype=float)
    values = frame.to_numpy(float)
    out, parts = [], []
    for i in range(folds):
        test_start = first_test + i * test_len
        test_end = t if i == folds - 1 else test_start + test_len
        train_end = test_start - gap
        train_scores = [sharpe(values[:train_end, j], rf) for j in range(k)]
        scored = [(-math.inf if s is None else s) for s in train_scores]
        choice = int(np.argmax(scored))
        oos = frame.iloc[test_start:test_end, choice]
        parts.append(oos)
        out.append(
            {
                "fold": i + 1,
                "train_start_index": 0,
                "train_end_index": train_end,
                "test_start_index": test_start,
                "test_end_index": test_end,
                "purged_gap_bars": test_start - train_end,
                "train_start": _day(frame.index[0]),
                "train_end": _day(frame.index[train_end - 1]),
                "test_start": _day(frame.index[test_start]),
                "test_end": _day(frame.index[test_end - 1]),
                "selected_config": choice,
                "train_sharpe": train_scores[choice],
                "test_sharpe": sharpe(oos, rf),
            }
        )
    stitched = pd.concat(parts)
    return {
        "status": "ok",
        "folds": out,
        "purge_bars": int(purge_bars),
        "embargo_bars": int(embargo_bars),
        "stitched_oos": _return_summary(stitched, rf),
        "oos_observations": len(stitched),
        "selection": "Best net Sharpe on the training slice only; test slices are never used to choose",
    }, stitched


def _day(stamp):
    return pd.Timestamp(stamp).date().isoformat()


# ----------------------------------------------------------------------------- engine glue


def _curve(state):
    rows = state["equity"]
    return pd.Series(
        [v["equity"] for v in rows],
        index=pd.to_datetime([v["timestamp"] for v in rows], utc=True),
    )


def _daily_equity(curve):
    return curve.resample("1D").last().dropna()


def _daily_returns(result):
    return _daily_equity(_curve(result["state"])).pct_change().dropna()


def _metrics(result, rf=RISK_FREE):
    state = result["state"]
    curve = _curve(state)
    daily = _daily_equity(curve)
    perf = performance(curve, rf)
    notional = float(sum(f["quantity"] * f["price"] for f in state["fills"]))
    turnover = annualized_turnover(notional, float(curve.mean()), perf["observations"])
    share, basis = top_day_profit_share(daily, 5)
    metrics = {
        **perf,
        "annualized_turnover": turnover,
        "break_even_cost_bps": break_even_cost_bps(
            perf["annualized_return"], turnover, rf
        ),
        "top_5_day_profit_share": share,
        "top_5_day_profit_share_basis": basis,
        "total_traded_notional": notional,
        "trade_count": len(state["fills"]),
        "halted_in_backtest": result.get("halted_in_backtest"),
        "final_equity": float(curve.iloc[-1]),
    }
    return metrics


def _baselines(strategy, seed):
    symbols = list(strategy.symbols)
    plan = {
        "buy_hold": dict(type="buy_hold"),
        "equal_weight": dict(
            type="rebalance", method="equal_weight", rebalance_every=20
        ),
        "min_volatility": dict(
            type="rebalance", method="min_volatility", rebalance_every=20
        ),
        "hrp": dict(type="rebalance", method="hrp", rebalance_every=20),
        "momentum_12_1": dict(
            type="momentum_12_1", absolute_filter=True, rebalance_every=20
        ),
        "tsmom": dict(type="tsmom", target_vol=0.12, rebalance_every=20),
        "reversal_5d": dict(type="reversal_5d", rebalance_every=5),
        "random_control": dict(type="random_control", seed=seed, rebalance_every=20),
    }
    return {
        name: Strategy(name=f"baseline:{name}", symbols=symbols, **options)
        for name, options in plan.items()
    }


def _skip_reason(name, symbols, daily_bars):
    if name in ("min_volatility", "hrp") and symbols < 2:
        return "Needs at least two symbols"
    if name in ("momentum_12_1", "tsmom") and daily_bars < 252:
        return f"Needs at least 252 daily bars of history; dataset has {daily_bars}"
    return None


ALLOWED_GRID_KEYS = frozenset(
    {
        "fast",
        "slow",
        "rsi_window",
        "oversold",
        "overbought",
        "rebalance_every",
        "method",
        "limit_offset_bps",
        "top_k",
        "target_vol",
        "absolute_filter",
        "seed",
        "max_weight",
    }
)


def _grid_strategies(strategy, grid):
    base = strategy.model_dump()
    out = []
    for override in grid:
        disallowed = sorted(set(override) - ALLOWED_GRID_KEYS)
        if disallowed:
            raise ValueError(
                f"parameter_grid may only vary strategy parameters, not: {', '.join(disallowed)}"
            )
        out.append(Strategy.model_validate({**base, **override}))
    return out


def _fmt(value, digits=2):
    return "n/a" if value is None else f"{value:.{digits}f}"


def evaluate(
    dataset,
    strategy,
    request,
    news=(),
    policy=None,
    prior_trials=0,
    progress=lambda *_: None,
):
    """Evaluate ``strategy`` against locked costed baselines. Pure: it reads and returns."""
    config = Backtest(
        dataset_id=request.dataset_id,
        strategy_id=request.strategy_id,
        capital=request.capital,
        commission=request.commission,
        slippage_bps=request.slippage_bps,
        spread_bps=request.spread_bps,
        participation=request.participation,
        benchmark=request.benchmark,
        start=request.start,
        end=request.end,
        evaluation="full",
        risk_policy=request.risk_policy,
        cash_yield=request.cash_yield,
        impact_model=getattr(request, "impact_model", "fixed"),
    )
    symbols = list(strategy.symbols)
    prices = aligned_prices(dataset, symbols)
    if request.end is not None:
        prices = prices[prices.index <= pd.Timestamp(request.end)]
    daily_bars = len(simulation._daily(prices, symbols))
    grid = _grid_strategies(strategy, request.parameter_grid or [])
    baselines = _baselines(strategy, request.seed) if request.include_baselines else {}
    steps = 1 + len(baselines) + len(grid)
    done = 0

    def tick(message):
        nonlocal done
        done += 1
        progress(done / steps, message)

    target_run = simulation.run(dataset, strategy, config, news=news, policy=policy)
    tick("Evaluated target strategy")
    target_returns = _daily_returns(target_run)
    target = {
        "name": strategy.name,
        "type": strategy.type,
        "baseline_only": False,
        **_metrics(target_run),
    }

    results, returns, skipped = {}, {"target": target_returns}, []
    for name, baseline in baselines.items():
        reason = _skip_reason(name, len(symbols), daily_bars)
        if reason is None:
            try:
                run = simulation.run(dataset, baseline, config, news=news)
                results[name] = {
                    "name": baseline.name,
                    "type": baseline.type,
                    "baseline_only": name == "reversal_5d",
                    **_metrics(run),
                }
                returns[name] = _daily_returns(run)
            except (
                Exception
            ) as exc:  # a baseline that cannot run must not sink the evaluation
                reason = f"Could not run on this dataset: {exc}"[:240]
        if reason is not None:
            skipped.append({"name": name, "reason": reason})
        tick(f"Evaluated baseline {name}")

    paired = {}
    for name in PAIRED_AGAINST:
        if name in returns:
            paired[name] = paired_sharpe_bootstrap(
                target_returns, returns[name], seed=request.seed
            )

    grid_returns = []
    for candidate in grid:
        run = simulation.run(dataset, candidate, config, news=news, policy=policy)
        grid_returns.append(_daily_returns(run))
        tick("Evaluated parameter candidate")
    grid_frame = (
        pd.concat(grid_returns, axis=1, join="inner").set_axis(range(len(grid)), axis=1)
        if grid_returns
        else pd.DataFrame()
    )

    # Multiple-testing safeguards: every saved backtest and every configuration here is a trial.
    existing = max(0, int(prior_trials))
    current = 1 + len(grid)
    trials = max(1, existing + current)
    var_sr = None
    if len(grid) >= 2:
        daily_sr = [
            s / math.sqrt(TRADING_DAYS)
            for s in (sharpe(grid_frame[c]) for c in grid_frame.columns)
            if s is not None
        ]
        if len(daily_sr) >= 2:
            var_sr = float(np.var(daily_sr, ddof=1))
    dsr = deflated_sharpe_from_returns(target_returns, trials, var_sr)
    if grid:
        pbo = cscv_pbo(grid_frame)
        walk, stitched = walk_forward_select(
            grid_frame, request.purge_bars, request.embargo_bars
        )
        if walk["status"] == "ok":
            # A frozen, config-by-config comparison: report the grid so choices stay inspectable.
            walk["candidates"] = [
                {
                    "index": i,
                    "overrides": request.parameter_grid[i],
                    "full_sample_sharpe": sharpe(grid_frame[i]),
                }
                for i in range(len(grid))
            ]
    else:
        pbo = {
            "status": "insufficient_sample",
            "pbo": None,
            "reason": "No candidate grid supplied: a single strategy has no selection to overfit.",
        }
        walk = {"status": "not_requested", "reason": "No parameter_grid supplied"}
    overfitting = {
        "trial_count_used": trials,
        "existing_backtest_trials": existing,
        "current_eval_trials": current,
        "deflated_sharpe": dsr,
        "pbo": pbo,
    }

    takeaways = _takeaways(target, results, paired, overfitting, walk)
    return clean(
        {
            "dataset_id": request.dataset_id,
            "dataset_version": version(dataset),
            "strategy_id": request.strategy_id,
            "strategy_name": strategy.name,
            "engine_version": simulation.ENGINE_VERSION,
            "risk_gate_version": risk_gate.RISK_GATE_VERSION,
            "seed": request.seed,
            "trial_count_used": trials,
            "period": target_run["period"],
            "costs": {
                "capital": request.capital,
                "commission": request.commission,
                "slippage_bps": request.slippage_bps,
                "spread_bps": request.spread_bps,
                "participation": request.participation,
                "cash_yield": request.cash_yield,
                "impact_model": config.impact_model,
                "risk_policy_applied": request.risk_policy is not None,
            },
            "target": target,
            "baselines": results,
            "skipped_baselines": skipped,
            "paired_comparisons": paired,
            "overfitting": overfitting,
            "walk_forward_selection": walk,
            "statistical_takeaways": takeaways,
            "assumptions": ASSUMPTIONS
            + list(simulation.EXECUTION_ASSUMPTIONS.values()),
            "limitations": LIMITATIONS,
        }
    )


def _takeaways(target, baselines, paired, overfitting, walk):
    lines = []
    ci = target.get("sharpe_ci_95")
    lines.append(
        f"After simulated costs the strategy's Sharpe ratio is {_fmt(target.get('sharpe'))}"
        + (f" (95% interval {_fmt(ci[0])} to {_fmt(ci[1])})." if ci else ".")
    )
    for name, result in paired.items():
        if result.get("status") != "ok":
            lines.append(
                f"Comparison with {name} was not possible: {result.get('reason')}"
            )
            continue
        low, high = result["ci_95"]
        verdict = (
            "beats it with 95% confidence"
            if result["beats_baseline_95pct"]
            else "cannot be told apart from it at 95% confidence"
            if high >= 0
            else "trails it with 95% confidence"
        )
        lines.append(
            f"Against costed {name}, the Sharpe difference is {_fmt(result['diff_sharpe'])} "
            f"(95% interval {_fmt(low)} to {_fmt(high)}); the strategy {verdict}."
        )
    dsr = overfitting["deflated_sharpe"]
    if dsr.get("dsr") is not None:
        lines.append(
            f"Counting {overfitting['trial_count_used']} trial(s), the deflated Sharpe ratio is "
            f"{dsr['dsr']:.2f}: the chance the true Sharpe is positive after allowing for "
            "multiple testing."
        )
    share = target.get("top_5_day_profit_share")
    if share is not None and share > 0.5:
        lines.append(
            f"Fragile: the best 5 days produced {share:.0%} of the profit, which looks like a "
            "few lucky days rather than a steady edge."
        )
    if target.get("break_even_cost_bps") is not None:
        lines.append(
            f"The edge disappears at roughly {target['break_even_cost_bps']:.0f} bps one-way "
            f"cost per traded dollar (annualized turnover {_fmt(target['annualized_turnover'])}x)."
        )
    elif (
        target.get("annualized_return") is not None
        and target["annualized_return"] <= RISK_FREE
    ):
        lines.append(
            "Net of costs the strategy did not earn more than the risk-free rate."
        )
    pbo = overfitting["pbo"]
    if pbo.get("pbo") is not None:
        lines.append(
            f"Cross-validated probability of backtest overfitting is {pbo['pbo']:.0%}."
        )
    else:
        lines.append(f"Overfitting probability not estimated: {pbo['reason']}")
    if walk.get("status") == "ok":
        oos = walk["stitched_oos"]
        lines.append(
            f"Purged walk-forward selection earned an out-of-sample Sharpe of "
            f"{_fmt(oos.get('sharpe'))} over {walk['oos_observations']} days."
        )
    if target.get("halted_in_backtest"):
        lines.append("The risk policy halted trading during this backtest.")
    return lines
