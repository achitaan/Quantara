"""Portfolio P&L, cost drag, Brinson-Fachler and Newey-West factor attribution (paper only).

Three layers over one saved backtest or paper account, all computed in Python from the
recorded fills, corporate actions and dataset bars:

1. ``pnl_decomposition``: an average-cost lot ledger at gross (bar-open) prices that splits the
   account's net P&L into realized and unrealized price P&L, dividends, cash interest,
   commissions and slippage, and reconciles it to the recorded equity to the cent.
2. ``brinson_fachler`` / ``compute_brinson``: Brinson & Fachler (1985) allocation, selection and
   interaction against a policy benchmark (equal weight by default), whose three effects sum
   exactly to the active return; the gap to the actual net active return (fills inside a bar,
   costs) is reported as ``trading_and_timing_residual`` instead of being hidden.
3. ``factor_attribution``: a single-index (CAPM-style) regression and a multi-factor regression
   on investable proxies built only from the dataset, with Newey & West (1987) Bartlett HAC
   standard errors and Student-t inference.

References: Brinson & Fachler (1985), JPM 11(3) 73-76; Brinson, Hood & Beebower (1986), FAJ 42(4);
Newey & West (1987), Econometrica 55(3) 703-708; Fama & French (1993, 2015); Carhart (1997).
Nothing here places, routes or simulates a real order.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

from . import market
from .serialization import clean

TRADING_DAYS = 252
RECONCILE_TOLERANCE = 1e-2
CASH = "CASH"
MIN_CAPM_OBSERVATIONS = 20
MIN_FACTOR_OBSERVATIONS = 30
MOMENTUM_MIN_SYMBOLS = 4
MOMENTUM_MIN_BARS = 265
PROXY_DISCLOSURE = (
    "Factors are investable proxies built only from this dataset's own symbols (benchmark excess "
    "return, IWM minus SPY, TLT and GLD excess returns, and a causal 12-1 cross-sectional "
    "momentum spread). They are not the Kenneth French academic factors (Fama-French 1993/2015, "
    "Carhart 1997), which are long-short portfolios over the full CRSP universe; loadings on "
    "these proxies are descriptive and are not comparable with published factor betas."
)


# --------------------------------------------------------------------------- helpers


def _ts(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def _action_key(action):
    return f"{action.timestamp.isoformat()}:{action.symbol}:{action.type}:{action.amount}"


def _executed_entries(state):
    """Equity points of executed bars only: a replay's synthetic baseline point is dropped."""
    entries = [e for e in state.get("equity") or [] if isinstance(e, dict)]
    steps = int(state.get("steps") or 0)
    if steps and len(entries) == steps + 1:
        entries = entries[1:]
    return entries


def _events(state, dataset):
    """Applied corporate actions and fills in the exact order ``simulation.execute`` used.

    An action dated ``t_a`` is applied on the first executed bar at or after ``t_a``, before
    that bar's fills, and no fill happens between ``t_a`` and that bar. Sorting by timestamp
    with actions ahead of fills (splits before dividends) therefore reproduces the engine.
    """
    last = state.get("last_timestamp")
    applied = set(state.get("actions") or [])
    events = []
    if last:
        last_ts = _ts(last)
        for i, action in enumerate(dataset.actions):
            ts = _ts(action.timestamp)
            if ts <= last_ts and _action_key(action) in applied:
                events.append(((ts, 0, action.type != "split", i), "action", action))
    for i, fill in enumerate(state.get("fills") or []):
        events.append(((_ts(fill["timestamp"]), 1, False, i), "fill", fill))
    events.sort(key=lambda item: item[0])
    return events


def _bar_index(dataset):
    return {(_ts(b.timestamp), b.symbol): b for b in dataset.bars}


def _f(value):
    return None if value is None else float(value)


# --------------------------------------------------------------------------- layer 1: P&L


def pnl_decomposition(state, dataset, capital):
    """Exact gross/net P&L by symbol from an average-cost ledger at gross (bar-open) prices."""
    capital = float(capital)
    bars = _bar_index(dataset)
    rows = {}

    def row(symbol):
        return rows.setdefault(
            symbol,
            {
                "symbol": symbol,
                "shares": 0.0,
                "cost_basis": 0.0,
                "gross_realized_pnl": 0.0,
                "dividends": 0.0,
                "commission": 0.0,
                "slippage": 0.0,
                "buys": 0,
                "sells": 0,
                "traded_notional": 0.0,
            },
        )

    for _key, kind, item in _events(state, dataset):
        if kind == "action":
            if item.symbol not in rows:
                continue  # never traded before this action: no shares to split or pay on
            r = rows[item.symbol]
            if item.type == "split":
                # Shares multiply; the total cost basis is unchanged, so the average cost divides.
                r["shares"] = r["shares"] * item.amount
            else:
                r["dividends"] += r["shares"] * item.amount
            continue
        r = row(item["symbol"])
        quantity, price = float(item["quantity"]), float(item["price"])
        sign = 1.0 if item["side"] == "buy" else -1.0
        bar = bars.get((_ts(item["timestamp"]), item["symbol"]))
        if bar is not None:
            gross = float(bar.open)
        else:  # Fallback stated in the spec: undo the recorded slippage around the fill price.
            gross = price - sign * float(item.get("slippage_cost", 0.0)) / quantity
        # Signed execution shortfall against the open: equals ``slippage_cost`` for market fills
        # and is negative (an improvement) for a limit fill better than the open.
        r["slippage"] += sign * (price - gross) * quantity
        r["commission"] += float(item.get("commission", 0.0))
        r["traded_notional"] += quantity * price
        if sign > 0:
            r["buys"] += 1
            r["cost_basis"] += quantity * gross
            r["shares"] = r["shares"] + quantity
        else:
            r["sells"] += 1
            average = r["cost_basis"] / r["shares"] if r["shares"] > 0 else gross
            r["gross_realized_pnl"] += quantity * (gross - average)
            r["cost_basis"] -= quantity * average
            r["shares"] = r["shares"] + -quantity
            if abs(r["shares"]) < 1e-12:
                r["shares"], r["cost_basis"] = 0.0, 0.0

    marks = state.get("marks") or {}
    holdings = state.get("holdings") or {}
    cash_interest = float(state.get("cash_interest", 0.0))
    table = []
    for symbol, r in rows.items():
        mark = marks.get(symbol)
        if mark is None and r["shares"]:
            last = _ts(state["last_timestamp"])
            prior = [b for (ts, s), b in bars.items() if s == symbol and ts <= last]
            mark = max(prior, key=lambda b: b.timestamp).close if prior else 0.0
        mark = float(mark or 0.0)
        unrealized = r["shares"] * mark - r["cost_basis"] if r["shares"] else 0.0
        net = r["gross_realized_pnl"] + unrealized + r["dividends"] - r["commission"] - r["slippage"]
        table.append(
            {
                "symbol": symbol,
                "shares_held": r["shares"],
                "ledger_matches_state": abs(r["shares"] - float(holdings.get(symbol, 0.0))) < 1e-6,
                "average_cost": r["cost_basis"] / r["shares"] if r["shares"] > 1e-12 else None,
                "mark": mark,
                "market_value": r["shares"] * mark,
                "gross_realized_pnl": r["gross_realized_pnl"],
                "gross_unrealized_pnl": unrealized,
                "dividends": r["dividends"],
                "commission": r["commission"],
                "slippage": r["slippage"],
                "net_pnl": net,
                "contribution_pct": net / capital,
                "buys": r["buys"],
                "sells": r["sells"],
                "traded_notional": r["traded_notional"],
            }
        )
    table.sort(key=lambda r: (-abs(r["net_pnl"]), r["symbol"]))

    ending = float(state.get("cash", capital)) + sum(
        float(q) * float(marks.get(s, 0.0)) for s, q in holdings.items()
    )
    realized = sum(r["gross_realized_pnl"] for r in table)
    unrealized = sum(r["gross_unrealized_pnl"] for r in table)
    dividends = sum(r["dividends"] for r in table)
    commission = sum(r["commission"] for r in table)
    slippage = sum(r["slippage"] for r in table)
    total_gross = realized + unrealized + dividends + cash_interest
    total_costs = commission + slippage
    total_net = ending - capital
    error = abs((total_gross - total_costs) - total_net)
    return {
        "starting_capital": capital,
        "ending_equity": ending,
        "total_net_pnl": total_net,
        "total_gross_pnl": total_gross,
        "gross_realized_pnl": realized,
        "gross_unrealized_pnl": unrealized,
        "dividends": dividends,
        "cash_interest": cash_interest,
        "total_commission": commission,
        "total_slippage": slippage,
        "total_costs": total_costs,
        "gross_return": total_gross / capital,
        "net_return": total_net / capital,
        "cost_drag_bps": total_costs / capital * 10000,
        "cost_share_of_gross_pnl": total_costs / total_gross if total_gross > 0 else None,
        "reconciliation_error": error,
        "reconciled": bool(error < RECONCILE_TOLERANCE),
        "fills": len(state.get("fills") or []),
        "by_symbol": table,
        "method": (
            "Average-cost lots at gross bar-open prices; splits multiply shares and divide the "
            "average cost; dividends credit shares held x amount when applied. net = gross "
            "realized + unrealized + dividends + cash interest - commission - slippage."
        ),
    }


# --------------------------------------------------------------------------- layer 2: Brinson


def brinson_fachler(portfolio_weights, benchmark_weights, portfolio_returns, benchmark_returns):
    """Single-period Brinson-Fachler (1985) allocation, selection and interaction.

    ``allocation_i = (w_i - W_i)(b_i - B)``, ``selection_i = W_i (r_i - b_i)`` and
    ``interaction_i = (w_i - W_i)(r_i - b_i)``. When both weight sets sum to the same total
    (normally one, with a cash bucket) the three sums equal ``R - B`` exactly.
    A bucket the portfolio does not hold takes ``r_i = b_i``; a bucket without a benchmark
    return takes ``b_i = r_i``.
    """
    buckets = list(dict.fromkeys([*benchmark_weights, *portfolio_weights]))
    w = {k: float(portfolio_weights.get(k, 0.0)) for k in buckets}
    W = {k: float(benchmark_weights.get(k, 0.0)) for k in buckets}
    b, r = {}, {}
    for k in buckets:
        if k in benchmark_returns:
            b[k] = float(benchmark_returns[k])
        elif k in portfolio_returns:
            b[k] = float(portfolio_returns[k])
        else:
            raise ValueError(f"No return supplied for bucket {k}")
        r[k] = float(portfolio_returns[k]) if k in portfolio_returns else b[k]
    R = math.fsum(w[k] * r[k] for k in buckets)
    B = math.fsum(W[k] * b[k] for k in buckets)
    rows = []
    for k in buckets:
        allocation = (w[k] - W[k]) * (b[k] - B)
        selection = W[k] * (r[k] - b[k])
        interaction = (w[k] - W[k]) * (r[k] - b[k])
        rows.append(
            {
                "bucket": k,
                "portfolio_weight": w[k],
                "benchmark_weight": W[k],
                "portfolio_return": r[k],
                "benchmark_return": b[k],
                "allocation": allocation,
                "selection": selection,
                "interaction": interaction,
                "total_effect": allocation + selection + interaction,
            }
        )
    allocation = math.fsum(x["allocation"] for x in rows)
    selection = math.fsum(x["selection"] for x in rows)
    interaction = math.fsum(x["interaction"] for x in rows)
    return {
        "portfolio_return": R,
        "benchmark_return": B,
        "allocation_effect": allocation,
        "selection_effect": selection,
        "interaction_effect": interaction,
        "total_active_return": R - B,
        "reconciliation_error": abs(allocation + selection + interaction - (R - B)),
        "weight_sums": {"portfolio": math.fsum(w.values()), "benchmark": math.fsum(W.values())},
        "by_bucket": rows,
    }


def _policy_weights(universe, benchmark_weights, available):
    if benchmark_weights:
        missing = sorted(set(benchmark_weights) - set(available))
        if missing:
            raise ValueError("Benchmark weights name symbols without dataset bars: " + ", ".join(missing))
        total = float(sum(benchmark_weights.values()))
        if total <= 0:
            raise ValueError("Benchmark weights must have a positive sum")
        return {s: float(v) / total for s, v in benchmark_weights.items() if v > 0}, "custom"
    if not universe:
        return {}, "equal_weight"
    return {s: 1.0 / len(universe) for s in universe}, "equal_weight"


def compute_brinson(state, dataset, symbols=None, benchmark_weights=None, cash_yield=0.0):
    """Average-weight Brinson-Fachler over every executed bar against a fixed policy benchmark.

    Beginning-of-bar weights come from the replayed holdings at the prior bar's close
    (cash included). Each bar's holdings return uses the symbols' total returns (splits and
    dividends included) and the cash yield actually credited. Effects are arithmetic sums over
    bars: with ``w_i`` the average weight, ``r_i = sum_t w_it b_it / w_i`` is the return the
    portfolio earned on symbol ``i``, so ``selection`` measures weight timing within a symbol
    (per-bar selection is zero because both sides hold the same instrument).
    """
    entries = _executed_entries(state)
    universe = list(symbols or sorted(
        {f["symbol"] for f in state.get("fills") or []}
        | {o["symbol"] for o in state.get("orders") or []}
    ))
    available = {b.symbol for b in dataset.bars}
    policy, policy_kind = _policy_weights(universe, benchmark_weights, available)
    base = {
        "method": "Brinson-Fachler (1985) on bar-by-bar average weights, arithmetic sum over bars",
        "benchmark_kind": policy_kind,
        "benchmark_weights": policy,
    }
    if len(entries) < 2 or not policy:
        return {**base, "status": "insufficient_sample", "reason": "Needs at least two executed bars and a benchmark universe"}

    stamps = [_ts(e["timestamp"]) for e in entries]
    bars = _bar_index(dataset)
    events = _events(state, dataset)
    held_symbols = sorted({f["symbol"] for f in state.get("fills") or []})
    names = list(dict.fromkeys([*universe, *policy, *held_symbols]))
    frame = market.return_frame(dataset)
    missing = sorted(set(names) - set(frame.columns))
    if missing:
        raise ValueError("Missing symbols: " + ", ".join(missing))
    tr = frame[names].reindex(stamps)
    if tr.isna().any().any():
        raise ValueError("Benchmark or held symbols lack bars on executed timestamps")
    tr_values = tr.to_numpy(dtype=float)

    shares, cursor = {}, 0
    snapshots = []
    for stamp in stamps:
        while cursor < len(events) and events[cursor][0][0] <= stamp:
            _key, kind, item = events[cursor]
            if kind == "action":
                if item.type == "split" and item.symbol in shares:
                    shares[item.symbol] = shares[item.symbol] * item.amount
            else:
                sign = 1.0 if item["side"] == "buy" else -1.0
                shares[item["symbol"]] = shares.get(item["symbol"], 0.0) + sign * float(item["quantity"])
            cursor += 1
        snapshots.append(dict(shares))

    T = len(stamps) - 1
    weights = np.zeros((T, len(names)))
    cash_w, cash_r = np.zeros(T), np.zeros(T)
    sym_ret = np.zeros((T, len(names)))
    actual = np.zeros(T)
    for t in range(1, len(stamps)):
        previous, current = entries[t - 1], entries[t]
        equity_prev = float(previous["equity"])
        for j, name in enumerate(names):
            q = snapshots[t - 1].get(name, 0.0)
            if q:
                close = bars[(stamps[t - 1], name)].close
                weights[t - 1, j] = q * close / equity_prev
            sym_ret[t - 1, j] = tr_values[t, j] / tr_values[t - 1, j] - 1.0
        cash_prev = float(previous.get("cash", 0.0))
        cash_w[t - 1] = cash_prev / equity_prev
        if cash_yield > 0 and cash_prev > 0:
            days = min(30.0, max(0.0, (stamps[t] - stamps[t - 1]).total_seconds() / 86400.0))
            cash_r[t - 1] = cash_yield * days / 365.0
        actual[t - 1] = float(current["equity"]) / equity_prev - 1.0

    avg_w = weights.mean(axis=0)
    W = np.array([policy.get(n, 0.0) for n in names])
    bench_per_bar = sym_ret @ W
    hold_per_bar = (weights * sym_ret).sum(axis=1) + cash_w * cash_r
    port_w, port_r, bench_r, bench_w = {}, {}, {}, {}
    for j, name in enumerate(names):
        port_w[name] = float(avg_w[j])
        bench_w[name] = float(W[j])
        bench_r[name] = float(sym_ret[:, j].sum())
        if avg_w[j] > 1e-12:
            port_r[name] = float((weights[:, j] * sym_ret[:, j]).sum() / avg_w[j])
    avg_cash = float(cash_w.mean())
    port_w[CASH], bench_w[CASH] = avg_cash, 0.0
    bench_r[CASH] = float(cash_r.sum())
    if avg_cash > 1e-12:
        port_r[CASH] = float((cash_w * cash_r).sum() / avg_cash)
    core = brinson_fachler(port_w, bench_w, port_r, bench_r)
    actual_active = float(actual.sum() - bench_per_bar.sum())
    residual = actual_active - core["total_active_return"]
    rows = sorted(core["by_bucket"], key=lambda r: (-abs(r["total_effect"]), r["bucket"]))
    return {
        **base,
        "status": "computed",
        "periods": T,
        "allocation_effect": core["allocation_effect"],
        "selection_effect": core["selection_effect"],
        "interaction_effect": core["interaction_effect"],
        "total_active_return": core["total_active_return"],
        "holdings_return": core["portfolio_return"],
        "benchmark_return": core["benchmark_return"],
        "holdings_return_check": float(hold_per_bar.sum()),
        "actual_net_return": float(actual.sum()),
        "actual_net_active_return": actual_active,
        "trading_and_timing_residual": residual,
        "reconciliation_error": core["reconciliation_error"],
        "compounded": {
            "portfolio_net_return": float(np.prod(1.0 + actual) - 1.0),
            "benchmark_return": float(np.prod(1.0 + bench_per_bar) - 1.0),
        },
        "by_bucket": rows,
        "interpretation": (
            "Allocation: average over/underweight versus the policy weights times the symbol's "
            "return relative to the benchmark. Selection: weight timing inside each symbol "
            "(holding more of it in bars where it did well). The trading and timing residual is "
            "the actual net return minus the beginning-of-bar holdings return: fills at the open "
            "inside a bar, commissions and slippage. Effects are arithmetic sums of per-bar "
            "returns; compounded figures are shown separately and are not linked."
        ),
    }


# --------------------------------------------------------------------------- layer 3: factors


def newey_west_lags(nobs):
    return int(math.floor(4.0 * (nobs / 100.0) ** (2.0 / 9.0)))


def ols_newey_west(y, X, lags=None):
    """OLS with Newey-West (1987) Bartlett HAC covariance and Student-t(T-k) inference.

    ``X`` is the full design matrix (include a column of ones for an intercept).
    ``Omega = (1/T)[sum u_t u_t' + sum_j (1 - j/(m+1)) sum_t (u_t u_{t-j}' + u_{t-j} u_t')]``
    with ``u_t = x_t e_t`` and ``Var(beta) = T (X'X)^-1 Omega (X'X)^-1``.
    """
    y = np.asarray(y, dtype=float).reshape(-1)
    X = np.asarray(X, dtype=float)
    if X.ndim == 1:
        X = X.reshape(-1, 1)
    T, k = X.shape
    if T != len(y) or T <= k:
        raise ValueError("Need more observations than regressors")
    if not (np.isfinite(y).all() and np.isfinite(X).all()):
        raise ValueError("Regression inputs must be finite")
    if np.linalg.matrix_rank(X) < k:
        raise np.linalg.LinAlgError("Design matrix is rank deficient")
    m = newey_west_lags(T) if lags is None else int(lags)
    m = max(0, min(m, T - 1))
    xtx_inv = np.linalg.inv(X.T @ X)
    beta = xtx_inv @ X.T @ y
    resid = y - X @ beta
    u = X * resid[:, None]
    S = u.T @ u
    for j in range(1, m + 1):
        gamma = u[j:].T @ u[:-j]
        S += (1.0 - j / (m + 1.0)) * (gamma + gamma.T)
    omega = S / T
    cov = T * xtx_inv @ omega @ xtx_inv
    cov = (cov + cov.T) / 2.0
    se = np.sqrt(np.clip(np.diag(cov), 0.0, None))
    df = T - k
    sigma2 = float(resid @ resid) / df
    naive_se = np.sqrt(np.clip(np.diag(sigma2 * xtx_inv), 0.0, None))
    with np.errstate(divide="ignore", invalid="ignore"):
        tstat = np.where(se > 0, beta / se, np.nan)
    pvalue = 2.0 * stats.t.sf(np.abs(tstat), df)
    crit = float(stats.t.ppf(0.975, df))
    has_const = bool(np.any(np.all(np.isclose(X, X[:1]), axis=0)))
    centered = y - y.mean() if has_const else y
    sst = float(centered @ centered)
    ssr = float(resid @ resid)
    r2 = 1.0 - ssr / sst if sst > 0 else float("nan")
    adj = 1.0 - (1.0 - r2) * (T - (1 if has_const else 0)) / df if sst > 0 else float("nan")
    return {
        "params": beta,
        "se": se,
        "naive_se": naive_se,
        "tstat": tstat,
        "pvalue": pvalue,
        "ci_95": np.column_stack([beta - crit * se, beta + crit * se]),
        "cov": cov,
        "residuals": resid,
        "residual_std": math.sqrt(sigma2),
        "r_squared": r2,
        "adj_r_squared": adj,
        "nobs": T,
        "k": k,
        "df": df,
        "lags": m,
        "t_critical": crit,
    }


def _daily_returns(frame):
    daily = frame.groupby(frame.index.normalize()).last()
    return daily.pct_change(fill_method=None)


def _total_return_daily(dataset):
    frame = market.return_frame(dataset)
    return frame.groupby(frame.index.normalize()).last()


def momentum_factor(dataset, symbols=None):
    """Causal 12-1 cross-sectional momentum spread from the dataset (None if not buildable).

    On each day ``t`` the sort uses closes up to ``t-1`` only: signal = P[t-22]/P[t-252] - 1,
    top half long and bottom half short, equally weighted, applied to day ``t``'s return.
    """
    daily = _total_return_daily(dataset)
    if symbols is not None:
        daily = daily[[s for s in symbols if s in daily.columns]]
    daily = daily.dropna()
    n = daily.shape[1]
    if n < MOMENTUM_MIN_SYMBOLS or len(daily) < MOMENTUM_MIN_BARS:
        return None
    prices = daily.to_numpy(dtype=float)
    half = n // 2
    values, index = [], []
    for t in range(252, len(prices)):
        s = t - 1
        signal = prices[s - 21] / prices[s - 251] - 1.0
        order = sorted(range(n), key=lambda i: (-signal[i], i))
        ret = prices[t] / prices[t - 1] - 1.0
        values.append(float(ret[order[:half]].mean() - ret[order[-half:]].mean()))
        index.append(daily.index[t])
    return pd.Series(values, index=pd.DatetimeIndex(index), name="momentum_proxy")


def _portfolio_daily_returns(equity_curve):
    points = [p for p in equity_curve if isinstance(p, dict)]
    series = pd.Series(
        [float(p["equity"]) for p in points],
        index=pd.to_datetime([p["timestamp"] for p in points], utc=True),
    )
    daily = series.groupby(series.index.normalize()).last()
    return daily.pct_change(fill_method=None).dropna()


def _coef(fit, i, scale=1.0):
    lo, hi = fit["ci_95"][i]
    return {
        "estimate": float(fit["params"][i] * scale),
        "se": float(fit["se"][i] * scale),
        "naive_se": float(fit["naive_se"][i] * scale),
        "tstat": _f(fit["tstat"][i]),
        "pvalue": _f(fit["pvalue"][i]),
        "ci_95": [float(lo * scale), float(hi * scale)],
    }


def factor_attribution(equity_curve, dataset, benchmark_symbol, risk_free_rate=0.02):
    """Single-index (benchmark) and multi-factor proxy regressions with Newey-West HAC errors."""
    rf = float(risk_free_rate) / TRADING_DAYS
    portfolio = _portfolio_daily_returns(equity_curve)
    assets = _daily_returns(_total_return_daily(dataset))
    out = {"risk_free_rate": float(risk_free_rate), "daily_risk_free": rf}

    # ---- single-index benchmark regression
    if benchmark_symbol not in assets.columns:
        out["benchmark_regression"] = {
            "status": "benchmark_unavailable",
            "reason": f"{benchmark_symbol} has no bars in this dataset",
        }
        bench = None
    else:
        bench = assets[benchmark_symbol]
        joined = pd.concat([portfolio.rename("p"), bench.rename("b")], axis=1, join="inner").dropna()
        out["benchmark_regression"] = _capm(joined, rf, benchmark_symbol)

    # ---- multi-factor proxy regression
    candidates, excluded = {}, []
    if bench is not None:
        candidates["market"] = (bench - rf, f"{benchmark_symbol} excess return")
    else:
        excluded.append({"factor": "market", "reason": "benchmark not in dataset"})
    if {"IWM", "SPY"} <= set(assets.columns):
        candidates["size_proxy"] = (assets["IWM"] - assets["SPY"], "IWM minus SPY daily return")
    else:
        excluded.append({"factor": "size_proxy", "reason": "needs IWM and SPY in the dataset"})
    for name, symbol in (("bonds_proxy", "TLT"), ("commodities_proxy", "GLD")):
        if symbol == benchmark_symbol:
            excluded.append({"factor": name, "reason": f"{symbol} is already the market factor"})
        elif symbol in assets.columns:
            candidates[name] = (assets[symbol] - rf, f"{symbol} excess return")
        else:
            excluded.append({"factor": name, "reason": f"{symbol} not in dataset"})
    momentum = momentum_factor(dataset)
    if momentum is not None:
        candidates["momentum_proxy"] = (momentum, "Causal 12-1 top-half minus bottom-half spread over dataset symbols")
    else:
        excluded.append(
            {
                "factor": "momentum_proxy",
                "reason": f"needs >= {MOMENTUM_MIN_SYMBOLS} symbols and >= {MOMENTUM_MIN_BARS} aligned daily bars",
            }
        )

    def aligned(names):
        cols = [portfolio.rename("portfolio")] + [candidates[n][0].rename(n) for n in names]
        return pd.concat(cols, axis=1, join="inner").dropna()

    names = list(candidates)
    if "momentum_proxy" in names and len(aligned(names)) < MIN_FACTOR_OBSERVATIONS:
        without = [n for n in names if n != "momentum_proxy"]
        if len(aligned(without)) >= MIN_FACTOR_OBSERVATIONS:
            names = without
            excluded.append({"factor": "momentum_proxy", "reason": "too little overlap with the portfolio's dates"})
    data = aligned(names) if names else pd.DataFrame()
    multi = {
        "proxy_disclosure": PROXY_DISCLOSURE,
        "factors_considered": {n: candidates[n][1] for n in candidates},
        "excluded_factors": excluded,
    }
    if len(names) < 2 or len(data) < MIN_FACTOR_OBSERVATIONS:
        multi.update(
            status="single_factor_only",
            factors=names,
            observations=int(len(data)),
            reason=(
                f"A multi-factor fit needs >= 2 factors and >= {MIN_FACTOR_OBSERVATIONS} aligned "
                f"daily observations; found {len(names)} factor(s) and {len(data)} observation(s)."
            ),
        )
    else:
        y = data["portfolio"].to_numpy() - rf
        F = data[names].to_numpy()
        X = np.column_stack([np.ones(len(y)), F])
        try:
            fit = ols_newey_west(y, X)
        except np.linalg.LinAlgError:
            multi.update(status="rank_deficient", factors=names, observations=int(len(y)),
                         reason="The proxy factors are collinear over this window.")
        else:
            means = F.mean(axis=0)
            factors = []
            for i, name in enumerate(names, start=1):
                c = _coef(fit, i)
                factors.append(
                    {
                        "factor": name,
                        "description": candidates[name][1],
                        "beta": c["estimate"],
                        "se": c["se"],
                        "naive_se": c["naive_se"],
                        "tstat": c["tstat"],
                        "pvalue": c["pvalue"],
                        "ci_95": c["ci_95"],
                        "factor_mean_annualized": float(means[i - 1] * TRADING_DAYS),
                        "return_contribution_annualized": float(fit["params"][i] * means[i - 1] * TRADING_DAYS),
                    }
                )
            alpha = _coef(fit, 0, TRADING_DAYS)
            multi.update(
                status="estimated",
                observations=int(fit["nobs"]),
                newey_west_lags=int(fit["lags"]),
                factors=factors,
                alpha_annualized=alpha["estimate"],
                alpha_se_annualized=alpha["se"],
                alpha_tstat=alpha["tstat"],
                alpha_pvalue=alpha["pvalue"],
                alpha_ci_95=alpha["ci_95"],
                r_squared=_f(fit["r_squared"]),
                adj_r_squared=_f(fit["adj_r_squared"]),
                idiosyncratic_vol_annualized=float(fit["residual_std"] * math.sqrt(TRADING_DAYS)),
                portfolio_excess_return_annualized=float(y.mean() * TRADING_DAYS),
            )
    out["factor_attribution"] = multi
    return out


def _capm(joined, rf, benchmark_symbol):
    T = len(joined)
    if T < MIN_CAPM_OBSERVATIONS:
        return {
            "status": "insufficient_sample",
            "observations": int(T),
            "reason": f"Needs >= {MIN_CAPM_OBSERVATIONS} aligned daily returns; found {T}.",
        }
    p, b = joined["p"].to_numpy(), joined["b"].to_numpy()
    y, x = p - rf, b - rf
    X = np.column_stack([np.ones(T), x])
    try:
        fit = ols_newey_west(y, X)
    except np.linalg.LinAlgError:
        return {"status": "rank_deficient", "observations": int(T),
                "reason": "The benchmark return is constant over this window."}
    alpha, beta = _coef(fit, 0, TRADING_DAYS), _coef(fit, 1)
    active = p - b
    te = float(active.std(ddof=1) * math.sqrt(TRADING_DAYS))
    active_ann = float(active.mean() * TRADING_DAYS)
    mean_fit = ols_newey_west(active, np.ones((T, 1)))
    return {
        "status": "estimated",
        "benchmark": benchmark_symbol,
        "observations": int(T),
        "newey_west_lags": int(fit["lags"]),
        "alpha_annualized": alpha["estimate"],
        "alpha_se_annualized": alpha["se"],
        "alpha_tstat": alpha["tstat"],
        "alpha_pvalue": alpha["pvalue"],
        "alpha_ci_95": alpha["ci_95"],
        "beta": beta["estimate"],
        "beta_se": beta["se"],
        "beta_tstat": beta["tstat"],
        "beta_pvalue": beta["pvalue"],
        "beta_ci_95": beta["ci_95"],
        "r_squared": _f(fit["r_squared"]),
        "residual_vol_annualized": float(fit["residual_std"] * math.sqrt(TRADING_DAYS)),
        "active_return_annualized": active_ann,
        "tracking_error_annualized": te,
        "information_ratio": active_ann / te if te > 0 else None,
        "information_ratio_tstat": _f(mean_fit["tstat"][0]),
        "information_ratio_pvalue": _f(mean_fit["pvalue"][0]),
    }


# --------------------------------------------------------------------------- full report


ASSUMPTIONS = [
    "Gross prices are the bar opens the engine filled against; slippage is the signed gap between fill price and open.",
    "Splits multiply shares and divide the average cost; dividends credit shares held x amount on the bar they are applied (normally the ex-date).",
    "Open positions are marked at the final recorded close; no exit costs are charged.",
    "The Brinson benchmark is a fixed-weight policy portfolio rebalanced every bar (equal weight across the strategy's symbols unless custom weights are given), fully invested, with no costs.",
    "Regressions use daily returns, a constant daily risk-free rate (annual rate / 252), Newey-West Bartlett HAC errors with m = floor(4 (T/100)^(2/9)) lags and Student-t(T-k) inference.",
]
LIMITATIONS = [
    "Simulated (virtual) fills: the record's cost model, not a real order book, sets slippage; results are research, not investment advice.",
    "Brinson effects are arithmetic sums over bars and are not geometrically linked; compounding differences are shown separately.",
    "At security level per-bar selection is zero by construction; the reported selection reflects weight timing within symbols.",
    "Factor proxies come from the dataset's own symbols and are not the Kenneth French factors; short samples give wide intervals.",
    "One backtest or account path: statistics describe this path and do not establish that an edge will persist.",
]


def _pct(value):
    return "n/a" if value is None else f"{value * 100:.2f}%"


def _money(value):
    return f"${value:,.2f}" if value >= 0 else f"-${-value:,.2f}"


def _takeaways(pnl, brinson, capm, multi):
    lines = [
        f"Net P&L was {_money(pnl['total_net_pnl'])} ({_pct(pnl['net_return'])} of starting capital): "
        f"gross price P&L {_money(pnl['gross_realized_pnl'] + pnl['gross_unrealized_pnl'])} "
        f"(realized {_money(pnl['gross_realized_pnl'])}, unrealized {_money(pnl['gross_unrealized_pnl'])}), "
        f"dividends {_money(pnl['dividends'])} and cash interest {_money(pnl['cash_interest'])}, "
        f"minus commissions {_money(pnl['total_commission'])} and slippage {_money(pnl['total_slippage'])}. "
        f"The ledger reconciles to the recorded equity within {_money(pnl['reconciliation_error'])}."
    ]
    share = pnl["cost_share_of_gross_pnl"]
    lines.append(
        f"Trading costs took {pnl['cost_drag_bps']:.1f} bps of starting capital"
        + (f", about {share * 100:.1f}% of gross P&L." if share is not None else "; gross P&L was not positive, so costs deepened the loss.")
    )
    if pnl["by_symbol"]:
        top = pnl["by_symbol"][0]
        lines.append(
            f"The largest contributor was {top['symbol']} at {_money(top['net_pnl'])} net "
            f"({_pct(top['contribution_pct'])} of capital)."
        )
    if brinson.get("status") == "computed":
        lines.append(
            f"Against the {brinson['benchmark_kind'].replace('_', ' ')} policy benchmark, the held positions' active return was "
            f"{_pct(brinson['total_active_return'])}: allocation {_pct(brinson['allocation_effect'])}, "
            f"selection (weight timing) {_pct(brinson['selection_effect'])}, interaction "
            f"{_pct(brinson['interaction_effect'])}. Fills inside bars and costs add a trading and timing "
            f"residual of {_pct(brinson['trading_and_timing_residual'])}, disclosed rather than spread over the effects."
        )
    if capm.get("status") == "estimated":
        significant = capm["alpha_pvalue"] is not None and capm["alpha_pvalue"] < 0.05
        lines.append(
            f"Versus {capm['benchmark']}, beta was {capm['beta']:.2f} (HAC SE {capm['beta_se']:.2f}) and annualized "
            f"alpha {_pct(capm['alpha_annualized'])} with a Newey-West p-value of {capm['alpha_pvalue']:.3f} over "
            f"{capm['observations']} days: "
            + ("statistically distinguishable from zero at 5%, on this single path." if significant
               else "not distinguishable from zero at 5%, so the excess return may be noise.")
        )
    elif capm.get("reason"):
        lines.append("The benchmark regression was not fitted: " + capm["reason"])
    if multi.get("status") == "estimated":
        loads = ", ".join(f"{f['factor']} {f['beta']:.2f} (p {f['pvalue']:.3f})" for f in multi["factors"])
        lines.append(
            f"On dataset-built factor proxies the loadings were {loads}, with alpha "
            f"{_pct(multi['alpha_annualized'])} (p {multi['alpha_pvalue']:.3f}) and R-squared {multi['r_squared']:.2f}. "
            "These proxies are investable stand-ins, not the Kenneth French academic factors."
        )
    else:
        lines.append("A multi-factor fit was not run: " + multi.get("reason", "too few proxies or observations."))
    lines.append("All figures come from a virtual account and recorded data; they are research, not investment advice.")
    return lines


def attribute_record(
    record_kind,
    record_data,
    dataset,
    *,
    benchmark_weights=None,
    risk_free_rate=0.02,
    symbols=None,
):
    """Full attribution report for one saved backtest or paper account."""
    state = record_data.get("state") or {}
    config = record_data.get("config") or {}
    entries = _executed_entries(state)
    if not entries or not state.get("last_timestamp"):
        raise ValueError(f"The {record_kind} has not executed any bars yet")
    capital = float(config.get("capital", entries[0]["equity"]))
    benchmark = config.get("benchmark", "SPY")
    cash_yield = float(config.get("cash_yield", 0.0) or 0.0)

    pnl = pnl_decomposition(state, dataset, capital)
    brinson = compute_brinson(state, dataset, symbols, benchmark_weights, cash_yield)
    factors = factor_attribution(entries, dataset, benchmark, risk_free_rate)
    capm, multi = factors["benchmark_regression"], factors["factor_attribution"]
    dataset_version = market.version(dataset)
    recorded_version = record_data.get("dataset_version")
    result = {
        "provenance": {
            "source_kind": record_kind,
            "source_id": record_data.get("id"),
            "source_name": record_data.get("name"),
            "dataset_id": config.get("dataset_id"),
            "dataset_version": dataset_version,
            "dataset_version_matches_record": None if recorded_version is None else recorded_version == dataset_version,
            "fixture": bool(dataset.fixture),
            "benchmark": benchmark,
            "observations": len(entries),
            "period": {"start": entries[0]["timestamp"], "end": entries[-1]["timestamp"]},
            "risk_free_rate": float(risk_free_rate),
            "cash_yield": cash_yield,
        },
        "pnl_decomposition": pnl,
        "brinson_fachler": brinson,
        "benchmark_regression": capm,
        "factor_attribution": multi,
        "assumptions": ASSUMPTIONS,
        "limitations": LIMITATIONS,
        "statistical_takeaways": _takeaways(pnl, brinson, capm, multi),
        "paper_only": True,
        "advisory_only": True,
    }
    return clean(result)
