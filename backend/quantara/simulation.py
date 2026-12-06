"""One deterministic, serializable execution engine for replay, paper and RL."""

from copy import deepcopy
from hashlib import sha256
import math

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.spatial.distance import squareform

from . import risk_gate
from .analytics import optimize, performance
from .market import aligned_prices, validate_sessions, version
from .quant_stats import _ewma_vol, _recursive_bisection
from .telemetry import publish

ENGINE_VERSION = 2
EXECUTION_ASSUMPTIONS = {
    "timing": "Close signals; earliest fill is a later bar's open or intrabar limit crossing",
    "costs": "Fixed commission per partial fill; slippage plus half-spread per side",
    "liquidity": "Per-bar volume participation cap; no queue, order-book or market-impact model",
    "dividends": "Cash credited on the supplied action date (normally ex-date), not pay-date; no withholding tax",
    "holdings": "Long-only fractional shares; no borrowing or margin",
    "ending": "Open positions marked at final close; no forced liquidation or exit charges",
}


def initial_state(capital):
    return {
        "cash": capital,
        "holdings": {},
        "orders": [],
        "fills": [],
        "events": [],
        "equity": [],
        "last_timestamp": None,
        "steps": 0,
        "actions": [],
        "target": {},
        "marks": {},
    }


def groups(dataset):
    grouped = {}
    for bar in dataset.bars:
        grouped.setdefault(bar.timestamp, {})[bar.symbol] = bar
    return sorted(grouped.items())


def equity(state, bars):
    return state["cash"] + sum(q * bars[s].close for s, q in state["holdings"].items())


def submit_targets(state, bars, weights, strategy, timestamp, *, market_sells=False):
    if (
        any(w < 0 or not math.isfinite(w) for w in weights.values())
        or sum(weights.values()) > 1 + 1e-8
    ):
        raise ValueError("Targets must be finite, nonnegative and sum to at most one")
    # Replace unfilled rebalancing orders, preserving their audit trail.
    for order in state["orders"]:
        if order["status"] in ("pending", "partial"):
            order["status"] = "cancelled"
    value = equity(state, bars)
    for symbol in strategy.symbols:
        change = weights.get(symbol, 0) * value / bars[symbol].close - state[
            "holdings"
        ].get(symbol, 0)
        if abs(change) * bars[symbol].close < 1:
            continue
        side = "buy" if change > 0 else "sell"
        limit = None
        if strategy.limit_offset_bps is not None and not (market_sells and side == "sell"):
            limit = bars[symbol].close * (
                1 + (1 if side == "sell" else -1) * strategy.limit_offset_bps / 10000
            )
        key = f"{timestamp.isoformat()}:{symbol}:{side}"
        state["orders"].append(
            {
                "id": sha256(key.encode()).hexdigest()[:24],
                "symbol": symbol,
                "side": side,
                "quantity": abs(change),
                "remaining": abs(change),
                "limit": limit,
                "submitted_at": timestamp.isoformat(),
                "status": "pending",
            }
        )
    state["target"] = weights


def execute(state, bars, timestamp, config, actions=()):
    stamp = timestamp.isoformat()
    if state["last_timestamp"] and timestamp <= pd.Timestamp(state["last_timestamp"]):
        return False
    if state["last_timestamp"] and any(
        action.timestamp <= pd.Timestamp(state["last_timestamp"])
        and f"{action.timestamp.isoformat()}:{action.symbol}:{action.type}:{action.amount}"
        not in state["actions"]
        for action in actions
    ):
        raise ValueError(
            "Late corporate action would rewrite executed history; rebuild the account"
        )
    # Idle cash earns the configured risk-free rate for the calendar time since the last bar,
    # credited before this bar's actions and fills. Off (and state untouched) by default.
    cash_yield = getattr(config, "cash_yield", 0.0) or 0.0
    if cash_yield > 0 and state["last_timestamp"] and state["cash"] > 0:
        elapsed = (timestamp - pd.Timestamp(state["last_timestamp"])).total_seconds()
        # Capped so a long gap in the data cannot mint interest the account never saw.
        days = min(30.0, max(0.0, elapsed / 86400.0))
        interest = state["cash"] * cash_yield * (days / 365.0)
        state["cash"] += interest
        state["cash_interest"] = float(state.get("cash_interest", 0.0) + interest)
    # Actions are applied exactly once before this bar's orders. Stable keys survive restarts.
    for action in sorted(actions, key=lambda a: (a.timestamp, a.type != "split")):
        key = f"{action.timestamp.isoformat()}:{action.symbol}:{action.type}:{action.amount}"
        if action.timestamp > timestamp or key in state["actions"]:
            continue
        symbol = action.symbol
        if action.type == "split":
            state["holdings"][symbol] = state["holdings"].get(symbol, 0) * action.amount
            for order in state["orders"]:
                if order["symbol"] == symbol and order["status"] in (
                    "pending",
                    "partial",
                ):
                    order["remaining"] *= action.amount
                    order["quantity"] *= action.amount
                    if order["limit"]:
                        order["limit"] /= action.amount
        else:
            state["cash"] += state["holdings"].get(symbol, 0) * action.amount
        state["actions"].append(key)
        state["events"].append(
            {
                "timestamp": stamp,
                "type": action.type,
                "symbol": symbol,
                "amount": action.amount,
            }
        )
    available = {s: b.volume * config.participation for s, b in bars.items()}
    # Sell first so a rebalance may fund purchases without borrowing.
    for order in sorted(state["orders"], key=lambda o: o["side"] == "buy"):
        if (
            order["status"] not in ("pending", "partial")
            or pd.Timestamp(order["submitted_at"]) >= timestamp
        ):
            continue
        symbol, side = order["symbol"], order["side"]
        b = bars[symbol]
        sign = 1 if side == "buy" else -1
        cost = (config.slippage_bps + config.spread_bps / 2) / 10000
        price = b.open * (1 + sign * cost)
        limit = order["limit"]
        if limit is not None:
            # A touch is insufficient. A bar must trade through the limit after costs.
            if (side == "buy" and b.low * (1 + cost) >= limit) or (
                side == "sell" and b.high * (1 - cost) <= limit
            ):
                continue
            price = min(price, limit) if side == "buy" else max(price, limit)
        quantity = min(order["remaining"], available[symbol])
        if side == "buy":
            quantity = min(
                quantity, max(0, (state["cash"] - config.commission) / price)
            )
        else:
            quantity = min(quantity, state["holdings"].get(symbol, 0))
            if quantity * price <= config.commission:
                quantity = 0
        if quantity <= 1e-10:
            continue
        state["cash"] -= sign * quantity * price + config.commission
        state["cash"] = (
            max(0, state["cash"]) if state["cash"] > -1e-7 else state["cash"]
        )
        state["holdings"][symbol] = state["holdings"].get(symbol, 0) + sign * quantity
        available[symbol] -= quantity
        order["remaining"] -= quantity
        order["status"] = "filled" if order["remaining"] < 1e-8 else "partial"
        state["fills"].append(
            {
                "id": f"{order['id']}:{stamp}",
                "order_id": order["id"],
                "timestamp": stamp,
                "symbol": symbol,
                "side": side,
                "quantity": quantity,
                "price": price,
                "commission": config.commission,
                "slippage_cost": abs(price - b.open) * quantity,
            }
        )
    if state["cash"] < -1e-6 or any(q < -1e-6 for q in state["holdings"].values()):
        raise ValueError("Execution violated cash or long-only constraints")
    state["marks"] = {symbol: bar.close for symbol, bar in bars.items()}
    state["last_timestamp"], state["steps"] = stamp, state["steps"] + 1
    state["equity"].append(
        {"timestamp": stamp, "equity": equity(state, bars), "cash": state["cash"]}
    )
    return True


def _daily(history, symbols):
    """Last complete row per calendar day (``resample("1D").last().dropna()``), as numpy."""
    frame = history if list(history.columns) == list(symbols) else history[symbols]
    values = frame.to_numpy(dtype=float)
    finite = np.isfinite(values).all(axis=1)
    values, days = values[finite], frame.index[finite].normalize().asi8
    if not len(values):
        return values
    last = np.r_[days[1:] != days[:-1], True]
    return values[last]


def _top_k(strategy):
    n = len(strategy.symbols)
    return min(n, strategy.top_k or max(1, n // 2))


def _hrp_weights(history, symbols):
    """Hierarchical risk parity on past daily returns (single linkage, long-only)."""
    if len(symbols) == 1:
        return {symbols[0]: 1.0}
    prices = _daily(history, symbols)
    returns = prices[1:] / prices[:-1] - 1
    if len(returns) < 2:
        return None
    cov = np.atleast_2d(np.cov(returns.T, ddof=1))
    variance = np.diag(cov)
    if not np.isfinite(cov).all() or (variance <= 1e-18).any():
        return None
    std = np.sqrt(variance)
    corr = np.clip(cov / np.outer(std, std), -1.0, 1.0)
    distance = np.sqrt((1 - corr) / 2)
    np.fill_diagonal(distance, 0.0)
    order = leaves_list(linkage(squareform(distance, checks=False), method="single"))
    weights = _recursive_bisection(cov, [int(i) for i in order])
    weights = weights / weights.sum()
    return {s: float(w) for s, w in zip(symbols, weights)}


def _factor_targets(history, strategy, state):
    """Scheduled momentum, reversal, trend and random-control baselines (past data only)."""
    if (state["steps"] - 1) % strategy.rebalance_every:
        return None
    symbols, n = list(strategy.symbols), len(strategy.symbols)
    if strategy.type == "random_control":
        rng = np.random.default_rng(strategy.seed + state["steps"])
        draw = rng.dirichlet(np.ones(n))
        return {s: float(w) for s, w in zip(symbols, draw / draw.sum())}
    prices = _daily(history, symbols)
    k = _top_k(strategy)
    if strategy.type == "reversal_5d":
        if len(prices) < 6:
            return None
        change = prices[-1] / prices[-6] - 1
        chosen = sorted(range(n), key=lambda i: (change[i], i))[:k]
        return {s: (1 / k if i in chosen else 0.0) for i, s in enumerate(symbols)}
    if len(prices) < 252:
        return None
    # 12-1 return: skip the most recent month (21 trading days).
    trend = prices[-22] / prices[-252] - 1
    if strategy.type == "momentum_12_1":
        chosen = sorted(range(n), key=lambda i: (-trend[i], i))[:k]
        if strategy.absolute_filter:
            chosen = [i for i in chosen if trend[i] > 0]
        return {s: (1 / k if i in chosen else 0.0) for i, s in enumerate(symbols)}
    if strategy.type == "tsmom":
        return _tsmom_weights(prices, trend, strategy, symbols)
    raise ValueError("Unsupported strategy")


def _tsmom_weights(prices, trend, strategy, symbols):
    """Portfolio-level volatility targeting over positive-trend assets (past data only).

    Inverse-volatility weights across assets with a positive 12-1 trend, scaled so the
    portfolio's ex-ante volatility (trailing 60-day covariance shrunk towards the EWMA
    variances) meets ``target_vol``. Long-only, gross at most one, and each asset at most
    ``min(1, 2 / n)`` so a lone trending asset cannot take over a multi-asset book.
    """
    n = len(symbols)
    returns = np.diff(prices, axis=0) / prices[:-1]
    ewma_vols = np.array([_ewma_vol(returns[:, i], 20) for i in range(n)], dtype=float)
    active = [
        i
        for i in range(n)
        if trend[i] > 0 and math.isfinite(ewma_vols[i]) and ewma_vols[i] > 1e-8
    ]
    if not active:
        return {s: 0.0 for s in symbols}
    raw = np.zeros(n)
    raw[active] = 1.0 / ewma_vols[active]
    raw /= raw.sum()
    # Covariance over the qualifying assets only: zero weights elsewhere add nothing.
    diag = np.diag(ewma_vols[active] ** 2)
    window = returns[-60:]
    cov = diag
    if len(window) >= 5:
        sample = (np.atleast_2d(np.cov(window.T, ddof=1)) * 252.0)[np.ix_(active, active)]
        if np.isfinite(sample).all():
            cov = 0.8 * sample + 0.2 * diag

    def vol(w):
        variance = float(w[active] @ cov @ w[active])
        return math.sqrt(variance) if variance > 0 else 0.0

    port_vol = vol(raw)
    gross = min(1.0, strategy.target_vol / port_vol) if port_vol > 1e-8 else 0.0
    scaled = raw * gross
    per_asset_cap = min(1.0, 2.0 / n) if n >= 2 else 1.0
    scaled = np.minimum(scaled, per_asset_cap)
    total = float(scaled.sum())
    if total > 1.0:
        scaled /= total
    # Capping can raise risk only through negative correlations; keep the ex-ante target.
    capped_vol = vol(scaled)
    if capped_vol > strategy.target_vol:
        scaled *= strategy.target_vol / capped_vol
    return {s: float(scaled[i]) for i, s in enumerate(symbols)}


def targets(history, strategy, state, news=(), policy=None):
    n = len(strategy.symbols)
    if strategy.type == "rl":
        if policy is None:
            raise ValueError("A trained local policy is required")
        return policy(history, state)
    if strategy.type == "buy_hold":
        return {s: 1 / n for s in strategy.symbols} if state["steps"] == 1 else None
    if strategy.type in ("momentum_12_1", "reversal_5d", "tsmom", "random_control"):
        return _factor_targets(history, strategy, state)
    if strategy.type == "rebalance":
        if (state["steps"] - 1) % strategy.rebalance_every:
            return None
        if strategy.method == "equal_weight":
            return {s: 1 / n for s in strategy.symbols}
        if strategy.method == "hrp":
            # Needs at least three daily closes (two returns), like the other optimizers.
            return _hrp_weights(history, list(strategy.symbols))
        if (
            strategy.method != "equal_weight"
            and len(history.resample("1D").last().dropna()) < 3
        ):
            return None
        return optimize(history, method=strategy.method)
    active = []
    for symbol in strategy.symbols:
        series = history[symbol]
        if strategy.type == "sentiment":
            latest = [
                x
                for x in news
                if symbol in x["symbols"]
                and pd.Timestamp(x["available_at"]) <= history.index[-1]
            ]
            newest = (
                max(latest, key=lambda x: pd.Timestamp(x["available_at"]))
                if latest
                else None
            )
            if newest and newest["score"] >= strategy.sentiment_threshold:
                active.append(symbol)
            continue
        if len(series) < strategy.slow:
            continue
        if strategy.type == "sma":
            include = (
                series.iloc[-strategy.fast :].mean()
                > series.iloc[-strategy.slow :].mean()
            )
        elif strategy.type == "momentum":
            include = series.iloc[-1] > series.iloc[-strategy.slow]
        elif strategy.type == "rsi":
            delta = series.diff().iloc[-strategy.fast :]
            up, down = delta.clip(lower=0).mean(), -delta.clip(upper=0).mean()
            rsi = (
                50
                if up == down == 0
                else 100
                if down == 0
                else 100 - 100 / (1 + up / down)
            )
            include = rsi <= strategy.rsi_buy or (
                state["holdings"].get(symbol, 0) > 0 and rsi < strategy.rsi_sell
            )
        else:
            raise ValueError("Unsupported strategy")
        if include:
            active.append(symbol)
    weights = {s: 1 / n if s in active else 0 for s in strategy.symbols}
    # Compare with the strategy's own last signal; a risk-gated (scaled) target must not churn.
    return (
        None if weights == state.get("signal_target", state["target"]) else weights
    )


def advance(
    state,
    timestamp,
    bars,
    history,
    strategy,
    config,
    actions=(),
    news=(),
    policy=None,
    risk=None,
    stale=False,
    mode="replay",
):
    if risk is None:
        if not execute(state, bars, timestamp, config, actions):
            return state
        weights = targets(
            history.loc[:timestamp, strategy.symbols], strategy, state, news, policy
        )
        if weights is not None:
            submit_targets(state, bars, weights, strategy, timestamp)
        return state
    risk = risk_gate.as_policy(risk)
    if not state["last_timestamp"] or timestamp > pd.Timestamp(state["last_timestamp"]):
        risk_gate.pre_execute_gate(state, bars, timestamp, risk, stale=stale)
    if not execute(state, bars, timestamp, config, actions):
        return False
    raw = targets(
        history.loc[:timestamp, strategy.symbols], strategy, state, news, policy
    )
    weights, decisions = risk_gate.post_bar_gate(
        state, bars, timestamp, raw, risk, mode=mode, stale=stale
    )
    if weights is not None:
        # Halt flattens and breaker de-risking exits execute at market, never passive above-market limits.
        breaker_now = (state.get("risk") or {}).get("breaker_state")
        market_sells = breaker_now == "halt" or any(
            d.get("action") == "transition" and d.get("to") == "reduce"
            for d in decisions
        )
        submit_targets(
            state, bars, weights, strategy, timestamp, market_sells=market_sells
        )
    return state


def execution_groups(dataset, config):
    """One immutable date/split selection for historical simulation and replay."""
    grouped = [
        (ts, bars)
        for ts, bars in groups(dataset)
        if (config.start is None or ts >= config.start)
        and (config.end is None or ts <= config.end)
    ]
    if len(grouped) < 3:
        raise ValueError("At least three aligned execution bars are required")
    dates = sorted({ts.date() for ts, _ in grouped})
    if len(dates) < 3:
        raise ValueError(
            "At least three sessions are required for chronological partitions"
        )
    train_end = max(1, int(len(dates) * config.train_fraction))
    val_end = max(
        train_end + 1,
        int(len(dates) * (config.train_fraction + config.validation_fraction)),
    )
    val_end = min(val_end, len(dates) - 1)
    if not train_end < val_end < len(dates):
        raise ValueError(
            "Training, validation and test partitions must each contain a session"
        )
    test_start = dates[val_end]
    if config.evaluation in ("test", "walk_forward"):
        grouped = [(ts, bars) for ts, bars in grouped if ts.date() >= test_start]
    elif config.evaluation == "train":
        grouped = [(ts, bars) for ts, bars in grouped if ts.date() < dates[train_end]]
    elif config.evaluation == "validation":
        grouped = [
            (ts, bars)
            for ts, bars in grouped
            if dates[train_end] <= ts.date() < test_start
        ]
    return grouped, {
        "train_end": str(dates[train_end - 1]),
        "validation_end": str(dates[val_end - 1]),
        "test_start": str(test_start),
    }


def run(dataset, strategy, config, progress=lambda *_: None, news=(), policy=None):
    validate_sessions(dataset)
    prices = aligned_prices(dataset, strategy.symbols)
    benchmark_prices = aligned_prices(dataset, [config.benchmark])[config.benchmark]
    grouped, partitions = execution_groups(dataset, config)
    state = initial_state(config.capital)
    # A prior instant preserves the initial capital and execution costs in total return.
    baseline_ts = pd.Timestamp(grouped[0][0]) - pd.Timedelta(days=1)
    state["equity"].append(
        {
            "timestamp": baseline_ts.isoformat(),
            "equity": config.capital,
            "cash": config.capital,
        }
    )
    for i, (ts, bars) in enumerate(grouped):
        advance(
            state,
            ts,
            bars,
            prices.loc[:ts],
            strategy,
            config,
            dataset.actions,
            news,
            policy,
            risk=config.risk_policy,
            mode="replay",
        )
        if i % max(1, len(grouped) // 100) == 0:
            progress((i + 1) / len(grouped), f"Executed {i + 1}/{len(grouped)} bars")
            if hasattr(progress, "snapshot"):
                equity = state["equity"]
                stride = max(1, math.ceil(len(equity) / 199))
                sampled = equity[::stride]
                if sampled[-1] != equity[-1]:
                    sampled = sampled + [equity[-1]]
                publish(progress, {"phase": "backtest", "bars_executed": i + 1, "total_bars": len(grouped), "equity": deepcopy(sampled)})
    curve = pd.Series(
        [v["equity"] for v in state["equity"]],
        index=pd.to_datetime([v["timestamp"] for v in state["equity"]], utc=True),
    )
    benchmark = benchmark_prices.reindex([ts for ts, _ in grouped])
    bench = config.capital * benchmark / benchmark.iloc[0]
    bench.loc[baseline_ts] = config.capital
    bench = bench.sort_index()
    result = {
        "state": state,
        "metrics": performance(curve),
        "period": {
            "start": grouped[0][0].isoformat(),
            "end": grouped[-1][0].isoformat(),
        },
        "benchmark_metrics": performance(bench),
        "benchmark_curve": [
            {"timestamp": ts.isoformat(), "equity": float(v)} for ts, v in bench.items()
        ],
        "dataset_version": version(dataset),
        "fixture": dataset.fixture,
        "source": dataset.source,
        "partitions": partitions,
        "execution": "Signals at bar close; orders eligible only on a later bar. Long-only, fractional shares.",
        "evaluation": config.evaluation,
        "engine_version": ENGINE_VERSION,
        "execution_assumptions": EXECUTION_ASSUMPTIONS,
    }
    if config.risk_policy is not None:
        risk = deepcopy(state.get("risk") or {})
        result.update(
            risk_gate_version=risk_gate.RISK_GATE_VERSION,
            risk_config_hash=risk_gate.config_hash(config.risk_policy),
            halted_in_backtest=risk.get("breaker_state") == "halt",
            risk_summary=risk,
        )
    result["benchmark_comparison"] = {
        "strategy_return": result["metrics"]["total_return"],
        "benchmark_return": result["benchmark_metrics"]["total_return"],
        "outperformed": result["metrics"]["total_return"]
        > result["benchmark_metrics"]["total_return"],
        "benchmark": config.benchmark,
        "scope": "Same evaluation dates. Benchmark total-return curve excludes simulated trading costs. Compare with other strategies only when dates match.",
    }
    if config.evaluation == "walk_forward":
        folds = []
        for chunk in np.array_split(
            np.array(sorted({ts.date() for ts, _ in grouped}), dtype=object), 3
        ):
            if not len(chunk):
                continue
            sub = curve[[ts.date() in chunk for ts in curve.index]]
            if len(sub):
                # Include the prior valuation so the first return of every fold counts.
                prior = curve[curve.index < sub.index[0]].iloc[-1:]
                sub = pd.concat([prior, sub])
                folds.append(
                    {
                        "start": str(chunk[0]),
                        "end": str(chunk[-1]),
                        "metrics": performance(sub),
                    }
                )
        result["walk_forward"] = {
            "folds": folds,
            "policy": "Fixed strategy/policy; past-only decisions, consecutive test folds; no retraining or test-set tuning",
        }
    return result


def replay_step(
    account,
    dataset,
    strategy,
    batch=1,
    news=(),
    policy=None,
    risk=None,
    stale=False,
    mode=None,
):
    from .schemas import Backtest

    value = deepcopy(account)
    if value["status"] != "running":
        raise ValueError("Paper account is not running")
    config = Backtest.model_validate(value["config"])
    # The same risk policy a backtest of this config would use, unless one is passed explicitly.
    if risk is None:
        risk = value.get("risk_policy") or config.risk_policy
    if risk is not None:
        risk = risk_gate.as_policy(risk)
    mode = mode or value.get("mode", "replay")
    validate_sessions(dataset)
    frame = aligned_prices(dataset, strategy.symbols)
    if value.get("mode", "replay") == "replay":
        selected, _ = execution_groups(dataset, config)
        if not value["state"]["equity"]:
            value["state"]["equity"].append(
                {
                    "timestamp": (
                        pd.Timestamp(selected[0][0]) - pd.Timedelta(days=1)
                    ).isoformat(),
                    "equity": config.capital,
                    "cash": config.capital,
                }
            )
    else:
        selected = groups(dataset)
    remaining = [
        (ts, bars)
        for ts, bars in selected
        if not value["state"]["last_timestamp"]
        or ts > pd.Timestamp(value["state"]["last_timestamp"])
    ]
    for ts, bars in remaining[:batch]:
        advance(
            value["state"],
            ts,
            bars,
            frame.loc[:ts],
            strategy,
            config,
            dataset.actions,
            news,
            policy,
            risk=risk,
            stale=stale,
            mode=mode,
        )
    value["last_feed_timestamp"] = value["state"]["last_timestamp"]
    value["replay_complete"] = len(remaining) <= batch
    return value
