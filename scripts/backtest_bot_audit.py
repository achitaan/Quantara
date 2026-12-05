"""Reproducible, honest backtest audit of the Quantara paper-trading bot on real Yahoo data.

Everything runs through Quantara's own code: ``market.fetch_market`` (Yahoo), ``simulation.run``
and ``simulation.replay_step`` (costed next-bar engine), ``risk_gate`` (breaker and no-trade band)
and ``bot_eval`` (paired bootstrap, deflated Sharpe, CSCV PBO, purged walk-forward). Nothing here
computes performance itself except small, clearly labelled cross-checks.

    .\\.venv\\Scripts\\python.exe scripts\\backtest_bot_audit.py [--refresh] [--workers 4]

Fetched datasets are cached in ``runtime/bot-audit/cache_*.json`` so re-runs are instant and
reproducible; ``--refresh`` downloads them again. Reports go to ``runtime/bot-audit/``
(``audit_report.json`` and ``audit_report.md``). All trading is virtual and every figure is
research output, not investment advice.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from quantara import bot_eval, market, risk_gate, simulation  # noqa: E402
from quantara.analytics import TRADING_DAYS  # noqa: E402
from quantara.schemas import (  # noqa: E402
    Backtest,
    BotEvalRequest,
    Dataset,
    MarketFetch,
    Strategy,
)
from quantara.serialization import clean  # noqa: E402

OUT = ROOT / "runtime" / "bot-audit"
CAPITAL = 100_000
FETCH_START = datetime(2019, 1, 2, tzinfo=timezone.utc)
FETCH_END = datetime(2026, 11, 30, tzinfo=timezone.utc)
WARM_START = "2020-01-02T00:00:00+00:00"  # first bar on which every factor strategy has a signal
DEFAULT_SLIP, DEFAULT_SPREAD = 5.0, 2.0  # one-way cost 5 + 2/2 = 6 bps

UNIVERSES = {
    "A": {
        "label": "Multi-asset ETFs",
        "symbols": ["SPY", "QQQ", "IWM", "EFA", "TLT", "IEF", "GLD", "DBC"],
    },
    "B": {
        "label": "US sector ETFs + SPY",
        "symbols": ["XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLU", "XLY", "XLB", "SPY"],
    },
}

STRATS = {
    "tsmom": dict(type="tsmom", target_vol=0.12, rebalance_every=20),
    "momentum_12_1_dual": dict(
        type="momentum_12_1", absolute_filter=True, top_k=4, rebalance_every=20
    ),
    "momentum_12_1_rel": dict(
        type="momentum_12_1", absolute_filter=False, top_k=4, rebalance_every=20
    ),
    "hrp": dict(type="rebalance", method="hrp", rebalance_every=20),
    "min_volatility": dict(type="rebalance", method="min_volatility", rebalance_every=20),
    "equal_weight": dict(type="rebalance", method="equal_weight", rebalance_every=20),
    "buy_hold": dict(type="buy_hold"),
    "reversal_5d": dict(type="reversal_5d", rebalance_every=5),
    "random_control": dict(type="random_control", seed=42, rebalance_every=20),
}
CANDIDATES = [n for n in STRATS if n not in ("equal_weight", "buy_hold", "random_control")]
BASELINES = ("equal_weight", "buy_hold")

BREAKER = dict(
    d_reduce=0.40, d_halt=0.60, daily_loss_limit=0.25
)  # effectively never fires: isolates the no-trade band
RISKS = {
    "ungated": None,
    "band_2pct": dict(rebalance_band=0.02, **BREAKER),
    "band_5pct": dict(rebalance_band=0.05, **BREAKER),
    "tight_breaker_5_10": dict(
        max_weight=0.50,
        d_reduce=0.05,
        d_halt=0.10,
        daily_loss_limit=0.03,
        rebalance_band=0.02,
        replay_reset_policy="cooldown_bars",
        cooldown_bars=20,
    ),
    "moderate_breaker_10_20": dict(
        max_weight=0.50,
        d_reduce=0.10,
        d_halt=0.20,
        daily_loss_limit=0.05,
        rebalance_band=0.02,
        replay_reset_policy="cooldown_bars",
        cooldown_bars=20,
    ),
}
COST_LEVELS = [0, 5, 15, 30]  # one-way total cost in bps
COST_STRATS = ["tsmom", "momentum_12_1_dual", "hrp", "equal_weight", "reversal_5d"]
RISK_STRATS = ["tsmom", "momentum_12_1_dual", "hrp", "equal_weight"]
REPLAY_STRATS = ["tsmom", "momentum_12_1_dual", "hrp", "equal_weight", "reversal_5d"]
REPLAY_RISKS = [None, "moderate_breaker_10_20"]
PERIODS = {
    "covid_2020": ("COVID crash and rebound", "2020-01-02", "2020-12-31"),
    "bear_2022": ("2022 inflation / rate bear market", "2022-01-03", "2022-12-30"),
    "recent_oos": ("Recent out-of-sample", "2024-07-01", "2026-11-30"),
}
GRIDS = {
    "tsmom": (
        "tsmom",
        [
            {"target_vol": v, "rebalance_every": r}
            for v in (0.08, 0.12, 0.16)
            for r in (10, 20)
        ],
    ),
    "momentum_12_1_dual": (
        "momentum_12_1_dual",
        [{"top_k": k, "rebalance_every": r} for k in (2, 4, 6) for r in (10, 20)],
    ),
}


# ----------------------------------------------------------------------------- instrumentation


class Probe:
    """Per-run invariant and breaker-state recorder, fed by thin wrappers around the engine."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.bars = 0
        self.min_cash = math.inf
        self.min_holding = math.inf
        self.nonfinite = 0
        self.hwm_violations = 0
        self.hwm_decreases = 0
        self.last_hwm = None
        self.states = {"normal": 0, "reduce": 0, "halt": 0}
        self.transitions = {"reduce": 0, "halt": 0, "normal": 0}
        self.halt_reasons = {"daily_loss": 0, "drawdown": 0}


PROBE = Probe()
_INSTALLED = False


def install():
    """Wrap engine entry points (observation only) and memoize the pure price/session helpers."""
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    orig_execute, orig_post = simulation.execute, risk_gate.post_bar_gate

    def execute(state, bars, timestamp, config, actions=()):
        done = orig_execute(state, bars, timestamp, config, actions)
        if done:
            PROBE.bars += 1
            row = state["equity"][-1]
            values = [state["cash"], row["equity"], *state["holdings"].values()]
            if not all(math.isfinite(v) for v in values):
                PROBE.nonfinite += 1
            PROBE.min_cash = min(PROBE.min_cash, state["cash"])
            if state["holdings"]:
                PROBE.min_holding = min(PROBE.min_holding, min(state["holdings"].values()))
        return done

    def post_bar_gate(state, bars, timestamp, raw_targets, policy, **kwargs):
        weights, decisions = orig_post(
            state, bars, timestamp, raw_targets, policy, **kwargs
        )
        risk = state["risk"]
        PROBE.states[risk["breaker_state"]] += 1
        if float(risk["reporting_hwm"]) < float(risk["equity"]) - 1e-9:
            PROBE.hwm_violations += 1
        if PROBE.last_hwm is not None and float(risk["reporting_hwm"]) < PROBE.last_hwm - 1e-9:
            PROBE.hwm_decreases += 1
        PROBE.last_hwm = float(risk["reporting_hwm"])
        for d in decisions:
            if d.get("action") == "transition":
                PROBE.transitions[d["to"]] += 1
                if d["to"] == "halt":
                    daily = str(d.get("reason", "")).startswith("Daily loss")
                    PROBE.halt_reasons["daily_loss" if daily else "drawdown"] += 1
        return weights, decisions

    simulation.execute = execute
    risk_gate.post_bar_gate = post_bar_gate

    cache = {}
    orig_aligned, orig_validate = simulation.aligned_prices, simulation.validate_sessions

    def aligned_prices(dataset, symbols=None):
        key = (id(dataset), tuple(symbols) if symbols else None)
        if key not in cache:
            cache[key] = orig_aligned(dataset, symbols)
        return cache[key]

    seen = set()

    def validate_sessions(dataset):
        if id(dataset) not in seen:
            orig_validate(dataset)
            seen.add(id(dataset))
        return dataset

    simulation.aligned_prices = aligned_prices
    bot_eval.aligned_prices = aligned_prices
    simulation.validate_sessions = validate_sessions


_DATASETS = {}


def dataset_for(universe):
    if universe not in _DATASETS:
        payload = json.loads((OUT / f"cache_{universe}.json").read_text(encoding="utf-8"))
        _DATASETS[universe] = Dataset.model_validate(payload["dataset"])
    return _DATASETS[universe]


# ----------------------------------------------------------------------------- jobs


def run_job(universe, name, *, slip=DEFAULT_SLIP, spread=DEFAULT_SPREAD, risk=None,
            start=None, end=None, **override):
    params = dict(STRATS[name])
    params.update(override)
    return {"kind": "run", "u": universe, "name": name, "params": params,
            "slip": float(slip), "spread": float(spread), "risk": risk,
            "start": start, "end": end}


def job_key(job):
    body = {k: v for k, v in job.items() if k != "name"}
    return json.dumps(body, sort_keys=True)


def _config(job, universe):
    risk = RISKS.get(job.get("risk")) if job.get("risk") else None
    return Backtest(
        dataset_id=f"audit:{universe}",
        strategy_id=f"audit:{job.get('name', 'x')}",
        capital=CAPITAL,
        commission=0,
        slippage_bps=job.get("slip", DEFAULT_SLIP),
        spread_bps=job.get("spread", DEFAULT_SPREAD),
        benchmark="SPY",
        start=pd.Timestamp(job["start"]).to_pydatetime() if job.get("start") else None,
        end=pd.Timestamp(job["end"]).to_pydatetime() if job.get("end") else None,
        risk_policy=risk,
    )


def _series(series):
    return {"index": [t.date().isoformat() for t in series.index],
            "values": [float(v) for v in series.to_numpy()]}


def _probe_summary():
    states = dict(PROBE.states)
    total = sum(states.values())
    return {
        "bars": PROBE.bars,
        "min_cash": None if PROBE.min_cash == math.inf else PROBE.min_cash,
        "min_holding": None if PROBE.min_holding == math.inf else PROBE.min_holding,
        "nonfinite_bars": PROBE.nonfinite,
        "hwm_violations": PROBE.hwm_violations,
        "hwm_decreases": PROBE.hwm_decreases,
        "breaker_bars": states,
        "breaker_pct": {k: (v / total if total else None) for k, v in states.items()},
        "transitions": dict(PROBE.transitions),
        "halt_reasons": dict(PROBE.halt_reasons),
    }


def _finite_scan(value, path=""):
    """Count non-finite floats and missing required numbers in a nested structure."""
    bad = 0
    if isinstance(value, dict):
        for k, v in value.items():
            bad += _finite_scan(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for v in value:
            bad += _finite_scan(v, path)
    elif isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
        bad += 1
    return bad


def do_run(job):
    universe = job["u"]
    dataset = dataset_for(universe)
    strategy = Strategy(name=job.get("name", "x"), symbols=UNIVERSES[universe]["symbols"],
                        **job["params"])
    config = _config(job, universe)
    PROBE.reset()
    began = time.time()
    result = simulation.run(dataset, strategy, config)
    state = result["state"]
    metrics = bot_eval._metrics(result)
    daily = bot_eval._daily_returns(result)
    bench_curve = pd.Series(
        [c["equity"] for c in result["benchmark_curve"]],
        index=pd.to_datetime([c["timestamp"] for c in result["benchmark_curve"]], utc=True),
    )
    bench_daily = bench_curve.resample("1D").last().dropna().pct_change().dropna()
    rows = state["equity"][1:]
    cash_pct = float(np.mean([r["cash"] / r["equity"] for r in rows])) if rows else None
    fills = state["fills"]
    marks = state.get("marks", {})
    reconstructed = state["cash"] + sum(q * marks[s] for s, q in state["holdings"].items())
    risk = state.get("risk") or {}
    probe = _probe_summary()
    out = {
        "kind": "run",
        "key": job_key(job),
        "seconds": time.time() - began,
        "metrics": clean(metrics),
        "fills_count": len(fills),
        "total_cost_usd": float(sum(f["slippage_cost"] + f["commission"] for f in fills)),
        "avg_cash_pct": cash_pct,
        "final_equity": float(state["equity"][-1]["equity"]),
        "equity_identity_error": float(abs(reconstructed - state["equity"][-1]["equity"])),
        "benchmark_metrics": clean(result["benchmark_metrics"]),
        "period": result["period"],
        "dividend_events": sum(1 for e in state["events"] if e["type"] == "dividend"),
        "split_events": sum(1 for e in state["events"] if e["type"] == "split"),
        "risk_resets": int(risk.get("resets", 0)) if risk else None,
        "final_breaker": risk.get("breaker_state") if risk else None,
        "probe": probe,
        "daily": _series(daily),
        "bench_daily": _series(bench_daily),
        "nonfinite_metric_fields": _finite_scan(metrics),
    }
    return out


def do_eval(job):
    universe = job["u"]
    dataset = dataset_for(universe)
    base = STRATS[job["base"]]
    strategy = Strategy(name=f"audit:{job['base']}", symbols=UNIVERSES[universe]["symbols"], **base)
    request = BotEvalRequest(
        dataset_id=f"audit:{universe}", strategy_id=f"audit:{job['base']}",
        capital=CAPITAL, commission=0, slippage_bps=DEFAULT_SLIP, spread_bps=DEFAULT_SPREAD,
        benchmark="SPY", risk_policy=None, include_baselines=True,
        parameter_grid=job["grid"], purge_bars=5, embargo_bars=5, seed=42,
    )
    began = time.time()
    result = bot_eval.evaluate(dataset, strategy, request, prior_trials=0)
    return {"kind": "eval", "key": job_key(job), "seconds": time.time() - began,
            "result": result}


def _jsonable(value):
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"not JSON serializable: {type(value)}")


def do_replay(job):
    """replay_step in batches of 50 with a JSON round trip must equal simulation.run."""
    universe = job["u"]
    dataset = dataset_for(universe)
    strategy = Strategy(name=job["name"], symbols=UNIVERSES[universe]["symbols"], **job["params"])
    config = _config(job, universe)
    PROBE.reset()
    began = time.time()
    run = simulation.run(dataset, strategy, config)
    run_probe = _probe_summary()
    account = {"status": "running", "mode": "replay",
               "config": config.model_dump(mode="json"),
               "state": simulation.initial_state(CAPITAL)}
    batches = 0
    while True:
        account = simulation.replay_step(account, dataset, strategy, batch=50)
        account = json.loads(json.dumps(account, default=_jsonable))
        batches += 1
        if account["replay_complete"] or batches > 1000:
            break
    a = json.loads(json.dumps(run["state"], default=_jsonable))
    b = account["state"]
    eq_a = np.array([r["equity"] for r in a["equity"]], dtype=float)
    eq_b = np.array([r["equity"] for r in b["equity"]], dtype=float)
    same_len = len(eq_a) == len(eq_b)
    max_diff = float(np.max(np.abs(eq_a - eq_b))) if same_len else None
    fills_a = [(f["timestamp"], f["symbol"], f["side"]) for f in a["fills"]]
    fills_b = [(f["timestamp"], f["symbol"], f["side"]) for f in b["fills"]]
    qty_diff = (
        float(max((abs(x["quantity"] - y["quantity"]) for x, y in zip(a["fills"], b["fills"])),
                  default=0.0))
        if fills_a == fills_b else None
    )
    hold_diff = float(max(
        (abs(a["holdings"].get(s, 0) - b["holdings"].get(s, 0))
         for s in set(a["holdings"]) | set(b["holdings"])), default=0.0))
    risk_a, risk_b = a.get("risk") or {}, b.get("risk") or {}
    risk_same = all(risk_a.get(k) == risk_b.get(k) for k in
                    ("breaker_state", "resets", "halt_bars", "reporting_hwm", "breaker_hwm"))
    return {
        "kind": "replay", "key": job_key(job), "name": job["name"], "risk": job.get("risk"),
        "seconds": time.time() - began, "batches": batches,
        "equity_points": [len(eq_a), len(eq_b)], "fills": [len(fills_a), len(fills_b)],
        "exact_state_equal": a == b,
        "max_abs_equity_diff": max_diff, "fills_identical_sequence": fills_a == fills_b,
        "max_fill_qty_diff": qty_diff, "max_holding_diff": hold_diff,
        "cash_diff": float(abs(a["cash"] - b["cash"])), "risk_fields_equal": risk_same,
        "match": bool(same_len and max_diff is not None and max_diff < 1e-6
                      and fills_a == fills_b and hold_diff < 1e-9 and risk_same),
        "probe": run_probe,
    }


def do_bh_reference(job):
    """Independent buy-and-hold replication (zero cost) against the engine's accounting."""
    universe = job["u"]
    dataset = dataset_for(universe)
    symbols = UNIVERSES[universe]["symbols"]
    strategy = Strategy(name="bh", symbols=symbols, type="buy_hold")
    config = _config({**job, "slip": 0.0, "spread": 0.0, "name": "bh"}, universe)
    PROBE.reset()
    result = simulation.run(dataset, strategy, config)
    engine_equity = float(result["state"]["equity"][-1]["equity"])
    grouped = simulation.groups(dataset)
    (_, bars0), (ts1, bars1) = grouped[0], grouped[1]
    last_bars = grouped[-1][1]
    n = len(symbols)
    # Orders are sized at the signal bar's close and fill at the next open (cash-capped, in
    # symbol order), exactly as the engine documents: "close signals, later-bar open fills".
    cash, qty = float(CAPITAL), {}
    for s in symbols:
        wanted = CAPITAL / n / bars0[s].close
        qty[s] = min(wanted, max(0.0, cash / bars1[s].open))
        cash -= qty[s] * bars1[s].open
    for action in sorted(dataset.actions, key=lambda x: (x.timestamp, x.type != "split")):
        if action.timestamp <= ts1:
            continue
        if action.type == "split":
            qty[action.symbol] *= action.amount
        else:
            cash += qty[action.symbol] * action.amount
    reference = cash + sum(qty[s] * last_bars[s].close for s in symbols)
    return {"kind": "bh_ref", "key": job_key(job), "engine_final_equity": engine_equity,
            "reference_final_equity": float(reference),
            "relative_error": float(abs(engine_equity - reference) / reference),
            "dividends_in_dataset": sum(1 for a in dataset.actions if a.type == "dividend"),
            "dividends_credited_by_engine": sum(
                1 for e in result["state"]["events"] if e["type"] == "dividend"),
            "probe": _probe_summary()}


def _init_worker():
    install()


def execute_job(job):
    try:
        install()
        handler = {"run": do_run, "eval": do_eval, "replay": do_replay,
                   "bh_ref": do_bh_reference}[job["kind"]]
        return handler(job)
    except Exception:  # noqa: BLE001 - surface the failure in the report, keep auditing
        return {"kind": "error", "key": job_key(job), "job": job,
                "error": traceback.format_exc()[-1500:]}


def run_all(jobs, workers):
    unique = {}
    for job in jobs:
        unique.setdefault(job_key(job), job)
    weight = {"eval": 0, "replay": 1, "bh_ref": 2, "run": 3}
    ordered = sorted(unique.values(), key=lambda j: weight[j["kind"]])
    results, total, began = {}, len(ordered), time.time()
    print(f"Running {total} unique jobs on {workers} worker(s)...", flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker) as pool:
        futures = {pool.submit(execute_job, j): j for j in ordered}
        for done, future in enumerate(as_completed(futures), 1):
            out = future.result()
            results[out["key"]] = out
            job = futures[future]
            label = job.get("name") or job.get("base")
            flag = "ERROR" if out["kind"] == "error" else f"{out.get('seconds', 0):.0f}s"
            print(f"  [{done}/{total}] {job['kind']} {job['u']} {label} {flag} "
                  f"(elapsed {time.time() - began:.0f}s)", flush=True)
    return results


# ----------------------------------------------------------------------------- data


def fetch(universe, refresh):
    path = OUT / f"cache_{universe}.json"
    symbols = UNIVERSES[universe]["symbols"]
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))["fetched_at"]
    dataset = market.fetch_market(MarketFetch(
        symbols=symbols, start=FETCH_START, end=FETCH_END, interval="1d", provider="yahoo"))
    stamp = datetime.now(timezone.utc).isoformat()
    payload = {"fetched_at": stamp, "request": {"symbols": symbols, "interval": "1d",
               "provider": "yahoo", "start": FETCH_START.isoformat(),
               "end": FETCH_END.isoformat()},
               "dataset": json.loads(dataset.model_dump_json())}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return stamp


def data_report(universe):
    dataset = dataset_for(universe)
    symbols = UNIVERSES[universe]["symbols"]
    market.validate_sessions(dataset)
    prices = market.aligned_prices(dataset, symbols)
    per_symbol = {}
    for s in symbols:
        bars = [b for b in dataset.bars if b.symbol == s]
        per_symbol[s] = {
            "bars": len(bars),
            "first": bars[0].timestamp.date().isoformat(),
            "last": bars[-1].timestamp.date().isoformat(),
            "splits": sum(1 for a in dataset.actions if a.symbol == s and a.type == "split"),
            "dividends": sum(1 for a in dataset.actions if a.symbol == s and a.type == "dividend"),
        }
    daily = prices.pct_change().dropna()
    biggest = daily.abs().stack().sort_values(ascending=False).head(3)
    return {
        "symbols": symbols, "bars_total": len(dataset.bars),
        "sessions": int(prices.shape[0]),
        "span": [prices.index[0].date().isoformat(), prices.index[-1].date().isoformat()],
        "actions_total": len(dataset.actions),
        "splits": sum(1 for a in dataset.actions if a.type == "split"),
        "dividends": sum(1 for a in dataset.actions if a.type == "dividend"),
        "per_symbol": per_symbol, "dataset_version": market.version(dataset)[:16],
        "sessions_validated": True, "aligned_shape": list(prices.shape),
        "largest_total_return_daily_moves": [
            {"date": d.date().isoformat(), "symbol": s, "move": float(daily.loc[d, s])}
            for (d, s) in biggest.index],
        "source": dataset.source,
    }


# ----------------------------------------------------------------------------- assembly


def to_series(blob):
    return pd.Series(blob["values"], index=pd.to_datetime(blob["index"]), dtype=float)


def row_of(run):
    m = run["metrics"]
    return {
        "cagr": m.get("cagr"), "total_return": m.get("total_return"),
        "volatility": m.get("volatility"), "sharpe": m.get("sharpe"),
        "sharpe_ci_95": m.get("sharpe_ci_95"), "sortino": m.get("sortino"),
        "max_drawdown": m.get("max_drawdown"),
        "annualized_turnover": m.get("annualized_turnover"),
        "break_even_cost_bps": m.get("break_even_cost_bps"),
        "top_5_day_profit_share": m.get("top_5_day_profit_share"),
        "fills_count": run["fills_count"], "total_cost_usd": run["total_cost_usd"],
        "avg_cash_pct": run["avg_cash_pct"], "final_equity": run["final_equity"],
        "observations": m.get("observations"),
    }


def calmar(row):
    if row["cagr"] is None or not row["max_drawdown"]:
        return None
    return row["cagr"] / row["max_drawdown"]


def build_report(jobs_by_part, results, data, meta):
    def get(job):
        out = results[job_key(job)]
        if out["kind"] == "error":
            raise RuntimeError(out["error"])
        return out

    trials = {}
    for job in jobs_by_part["trials"]:
        trials[job_key(job)] = job
    n_total = len(trials)
    n_by_universe = {u: sum(1 for j in trials.values() if j["u"] == u) for u in UNIVERSES}
    var_sr = {}
    for u in UNIVERSES:
        daily = []
        for key, job in trials.items():
            if job["u"] != u or results.get(key, {}).get("kind") != "run":
                continue
            s = bot_eval.sharpe(to_series(results[key]["daily"]).to_numpy())
            if s is not None:
                daily.append(s / math.sqrt(TRADING_DAYS))
        var_sr[u] = float(np.var(daily, ddof=1)) if len(daily) > 1 else None

    def dsr(u, series, n):
        out = bot_eval.deflated_sharpe_from_returns(
            series.to_numpy(), n, var_sr[u] if n > 1 else None)
        return out.get("dsr")

    report = {"meta": meta, "data": data, "trial_counts": {
        "total_distinct_trials": n_total, "by_universe": n_by_universe,
        "cross_trial_daily_sharpe_variance": var_sr,
        "definition": ("Distinct (universe, strategy parameters, cost, risk policy) full-period "
                       "configurations evaluated anywhere in this audit, including every grid "
                       "candidate. Sub-period and warm-window slices of the same configuration "
                       "are not new trials. A lower bound on researcher degrees of freedom.")}}

    # ---- Part 1 (full sample) and 1b (warm window)
    def scorecard(universe, start):
        rows, series = {}, {}
        for name in STRATS:
            run = get(run_job(universe, name, start=start))
            series[name] = to_series(run["daily"])
            rows[name] = row_of(run)
            rows[name]["benchmark_spy_total_return_costless"] = run["benchmark_metrics"].get(
                "total_return")
        spy = get(run_job(universe, "buy_hold", start=start))["benchmark_metrics"]
        for name in STRATS:
            r = rows[name]
            r["calmar"] = calmar(r)
            r["paired"] = {}
            for base in BASELINES:
                if name == base:
                    continue
                p = bot_eval.paired_sharpe_bootstrap(series[name], series[base])
                r["paired"][base] = (
                    {"diff_sharpe": p["diff_sharpe"], "ci_95": p["ci_95"],
                     "beats_baseline_95pct": p["beats_baseline_95pct"],
                     "block_length": p["block_length"]}
                    if p["status"] == "ok" else p)
            r["dsr_n1"] = dsr(universe, series[name], 1)
            r["dsr_n_total"] = dsr(universe, series[name], n_total)
        return {"rows": rows, "spy_costless": {
            "cagr": spy.get("cagr"), "total_return": spy.get("total_return"),
            "sharpe": spy.get("sharpe"), "max_drawdown": spy.get("max_drawdown"),
            "volatility": spy.get("volatility")}}

    report["part1"] = {u: scorecard(u, None) for u in UNIVERSES}
    report["part1b_warm"] = {u: scorecard(u, WARM_START) for u in UNIVERSES}

    # ---- Part 2 cost stress (Universe A)
    part2 = {}
    for name in COST_STRATS:
        part2[name] = {}
        for c in COST_LEVELS:
            part2[name][str(c)] = row_of(get(run_job("A", name, slip=c, spread=0)))
        base = part2[name]["0"]
        for c in COST_LEVELS:
            r = part2[name][str(c)]
            r["d_sharpe_vs_0bps"] = (None if r["sharpe"] is None or base["sharpe"] is None
                                     else r["sharpe"] - base["sharpe"])
            r["d_cagr_vs_0bps"] = (None if r["cagr"] is None or base["cagr"] is None
                                   else r["cagr"] - base["cagr"])
    report["part2"] = part2

    # ---- Part 3 risk ablation (Universe A)
    part3 = {}
    for name in RISK_STRATS:
        part3[name] = {}
        for rname in RISKS:
            run = get(run_job("A", name, risk=rname))
            row = row_of(run)
            probe = run["probe"]
            row["calmar"] = calmar(row)
            if rname == "ungated":
                row.update(halts=None, reduces=None, resets=None, pct_normal=None,
                           pct_reduce=None, pct_halt=None, final_breaker=None)
            else:
                pct = probe["breaker_pct"]
                row.update(halts=probe["transitions"]["halt"], reduces=probe["transitions"]["reduce"],
                           halts_drawdown=probe["halt_reasons"]["drawdown"],
                           halts_daily_loss=probe["halt_reasons"]["daily_loss"],
                           resets=run["risk_resets"], pct_normal=pct["normal"],
                           pct_reduce=pct["reduce"], pct_halt=pct["halt"],
                           final_breaker=run["final_breaker"])
            part3[name][rname] = row
        base = part3[name]["ungated"]
        for rname, r in part3[name].items():
            for k in ("sharpe", "cagr", "max_drawdown", "total_cost_usd"):
                r[f"d_{k}_vs_ungated"] = (None if r[k] is None or base[k] is None
                                          else r[k] - base[k])
    report["part3"] = part3

    # ---- Part 4 walk-forward + CSCV (Universe A)
    part4 = {}
    ew = to_series(get(run_job("A", "equal_weight"))["daily"])
    bh = to_series(get(run_job("A", "buy_hold"))["daily"])
    spy_b = to_series(get(run_job("A", "equal_weight"))["bench_daily"])
    for label, (base, grid) in GRIDS.items():
        out = get({"kind": "eval", "u": "A", "base": base, "grid": grid})["result"]
        walk = out["walk_forward_selection"]
        entry = {
            "grid": grid, "target": {k: out["target"].get(k) for k in (
                "cagr", "sharpe", "sharpe_ci_95", "max_drawdown", "annualized_turnover",
                "break_even_cost_bps", "top_5_day_profit_share", "trade_count")},
            "baselines": {n: {k: b.get(k) for k in ("sharpe", "cagr", "max_drawdown")}
                          for n, b in out["baselines"].items()},
            "paired": out["paired_comparisons"],
            "trial_count_used_by_evaluate": out["trial_count_used"],
            "deflated_sharpe_evaluate": out["overfitting"]["deflated_sharpe"],
            "pbo": out["overfitting"]["pbo"], "walk_forward": walk,
            "takeaways": out["statistical_takeaways"],
        }
        if walk.get("status") == "ok":
            lo, hi = walk["folds"][0]["test_start"], walk["folds"][-1]["test_end"]

            def window(s):
                dates = s.index.strftime("%Y-%m-%d")
                return s[(dates >= lo) & (dates <= hi)]
            entry["oos_window"] = [lo, hi]
            entry["oos_reference_sharpe"] = {
                "equal_weight": bot_eval.sharpe(window(ew).to_numpy()),
                "buy_hold": bot_eval.sharpe(window(bh).to_numpy()),
                "spy_costless": bot_eval.sharpe(window(spy_b).to_numpy()),
            }
        entry["dsr_audit_total"] = bot_eval.deflated_sharpe_from_returns(
            to_series(get(run_job("A", base))["daily"]).to_numpy(), n_total, var_sr["A"]
        ).get("dsr")
        part4[label] = entry
    report["part4"] = part4

    # ---- Part 5 stress regimes + invariants
    regimes = {}
    for key, (label, start, end) in PERIODS.items():
        end_ts = f"{end}T23:59:59+00:00"
        regimes[key] = {"label": label, "start": start, "end": end, "rows": {}}
        for name in STRATS:
            run = get(run_job("A", name, start=f"{start}T00:00:00+00:00", end=end_ts))
            row = row_of(run)
            row["spy_total_return_costless"] = run["benchmark_metrics"].get("total_return")
            regimes[key]["rows"][name] = row
    report["part5_regimes"] = regimes

    replays = [get({**run_job("A", n, risk=r), "kind": "replay"}) for n in REPLAY_STRATS
               for r in REPLAY_RISKS]
    all_runs = [r for r in results.values() if r["kind"] == "run"]
    probes = [r["probe"] for r in all_runs]
    report["invariants"] = {
        "replay_vs_run": [{k: v for k, v in r.items() if k != "probe"} for r in replays],
        "replay_all_match": all(r["match"] for r in replays),
        "replay_all_exact": all(r["exact_state_equal"] for r in replays),
        "buy_hold_reference": get({"kind": "bh_ref", "u": "A"}),
        "engine_runs_checked": len(all_runs),
        "bars_checked": int(sum(p["bars"] for p in probes)),
        "min_cash_any_bar": min((p["min_cash"] for p in probes if p["min_cash"] is not None),
                                default=None),
        "min_holding_any_bar": min((p["min_holding"] for p in probes
                                    if p["min_holding"] is not None), default=None),
        "nonfinite_bars": int(sum(p["nonfinite_bars"] for p in probes)),
        "nonfinite_metric_fields": int(sum(r["nonfinite_metric_fields"] for r in all_runs)),
        "hwm_below_equity_violations": int(sum(p["hwm_violations"] for p in probes)),
        "reporting_hwm_decreases": int(sum(p["hwm_decreases"] for p in probes)),
        "max_equity_identity_error_usd": max((r["equity_identity_error"] for r in all_runs),
                                             default=None),
        "gated_runs_checked": sum(1 for r in all_runs if r["final_breaker"] is not None),
    }
    ref = report["invariants"]["buy_hold_reference"]
    report["invariants"]["buy_hold_reference"] = {k: v for k, v in ref.items() if k != "probe"}
    report["findings"] = findings(report)
    report["errors"] = [r for r in results.values() if r["kind"] == "error"]
    return report


def findings(rep):
    """Mechanical, number-backed observations; no claim is made beyond what is measured."""
    out = []
    for u in UNIVERSES:
        for tag, key in (("full sample", "part1"), ("warm window", "part1b_warm")):
            rows = rep[key][u]["rows"]
            for name in CANDIDATES:
                r = rows[name]
                wins = [b for b in BASELINES if r["paired"].get(b, {}).get("beats_baseline_95pct")]
                if wins:
                    out.append(f"[{u} {tag}] {name} beats {', '.join(wins)} on net Sharpe with 95% "
                               f"bootstrap confidence (single path, before multiple-testing).")
            beaten = [n for n in CANDIDATES if all(
                rows[n]["paired"].get(b, {}).get("diff_sharpe") is not None
                and rows[n]["paired"][b]["diff_sharpe"] < 0 for b in BASELINES)]
            sig = [n for n in CANDIDATES if any(
                rows[n]["paired"].get(b, {}).get("ci_95") is not None
                and rows[n]["paired"][b]["ci_95"][1] < 0 for b in BASELINES)]
            if sig:
                out.append(f"[{u} {tag}] {', '.join(sig)} significantly TRAIL a costed baseline "
                           f"(95% CI of the Sharpe difference entirely below zero).")
            if beaten:
                out.append(f"[{u} {tag}] {', '.join(beaten)} trail both equal_weight and buy_hold "
                           f"on net Sharpe (point estimate).")
            cand_dsr = {n: rows[n]["dsr_n_total"] for n in CANDIDATES
                        if rows[n]["dsr_n_total"] is not None}
            if cand_dsr:
                best = max(cand_dsr, key=cand_dsr.get)
                out.append(f"[{u} {tag}] best deflated Sharpe over {rep['trial_counts']['total_distinct_trials']} "
                           f"trials: {best} = {cand_dsr[best]:.2f} (>= 0.95 needed for confidence).")
    for name, rows in rep["part3"].items():
        t, base = rows["tight_breaker_5_10"], rows["ungated"]
        verdict = "hurts" if (t["sharpe"] or 0) < (base["sharpe"] or 0) else "helps"
        out.append(
            f"[A breaker 5/10] {name}: Sharpe {fmt(base['sharpe'])} -> {fmt(t['sharpe'])}, CAGR "
            f"{pct(base['cagr'])} -> {pct(t['cagr'])}, max DD {pct(base['max_drawdown'])} -> "
            f"{pct(t['max_drawdown'])}, halts {t['halts']}, bars in halt {pct(t['pct_halt'])}, "
            f"reduce {pct(t['pct_reduce'])}: net {verdict} risk-adjusted return.")
    inv = rep["invariants"]
    out.append(f"Engine invariants over {inv['engine_runs_checked']} runs / {inv['bars_checked']} bars: "
               f"min cash {inv['min_cash_any_bar']}, min holding {inv['min_holding_any_bar']}, "
               f"non-finite {inv['nonfinite_bars']}, hwm<equity violations "
               f"{inv['hwm_below_equity_violations']}; replay_step==run for all "
               f"{len(inv['replay_vs_run'])} cases: {inv['replay_all_match']}.")
    return out


# ----------------------------------------------------------------------------- markdown


def pct(v, d=1):
    return "n/a" if v is None else f"{100 * v:.{d}f}%"


def fmt(v, d=2):
    return "n/a" if v is None else f"{v:.{d}f}"


def money(v):
    return "n/a" if v is None else f"${v:,.0f}"


def ci(v):
    return "n/a" if not v else f"[{v[0]:.2f}, {v[1]:.2f}]"


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def paired_cell(p):
    if not p or p.get("status") == "insufficient_sample":
        return "n/a"
    flag = "BEATS" if p["beats_baseline_95pct"] else ("trails" if p["ci_95"][1] < 0 else "tie")
    return f"{p['diff_sharpe']:+.2f} {ci(p['ci_95'])} {flag}"


def render(rep):
    L = []
    m, tc = rep["meta"], rep["trial_counts"]
    L += ["# Quantara paper-trading bot: backtest audit on real Yahoo data", "",
          f"Generated {m['generated_at']} | commit `{m['git_commit']}` | engine v{m['engine_version']} "
          f"| risk gate v{m['risk_gate_version']} | runtime {m['runtime_seconds']:.0f}s", "",
          "All figures are measured outputs of Quantara's own engine. Costs: slippage 5 bps + "
          "spread 2 bps (half per side, so 6 bps one-way) unless stated, zero commission, "
          f"${CAPITAL:,} capital, long-only, next-bar-open fills, 1% volume participation cap. "
          "Sharpe uses a 2% risk-free rate on daily returns. Research only, not investment advice.",
          ""]
    L += ["## Data", ""]
    for u, d in rep["data"].items():
        L += [f"**Universe {u}** ({UNIVERSES[u]['label']}): {d['bars_total']:,} bars, "
              f"{d['sessions']:,} aligned sessions {d['span'][0]} to {d['span'][1]}, "
              f"{d['splits']} splits, {d['dividends']} dividends, sessions validated against the "
              f"XNYS calendar, dataset hash `{d['dataset_version']}`. Symbols: "
              f"{', '.join(d['symbols'])}.", ""]
        L += [table(["Symbol", "Bars", "First", "Last", "Splits", "Dividends"],
                    [[s, v["bars"], v["first"], v["last"], v["splits"], v["dividends"]]
                     for s, v in d["per_symbol"].items()]), ""]
    L += [f"Trial count for the deflated Sharpe ratio: **{tc['total_distinct_trials']}** distinct "
          f"configurations ({tc['by_universe']}). {tc['definition']}", ""]

    def score_table(block):
        spy = block["spy_costless"]
        rows = []
        for name, r in block["rows"].items():
            rows.append([name, pct(r["cagr"]), pct(r["total_return"]), pct(r["volatility"]),
                         fmt(r["sharpe"]), ci(r["sharpe_ci_95"]), fmt(r["sortino"]),
                         pct(r["max_drawdown"]), fmt(r["annualized_turnover"]) + "x",
                         "n/a" if r["break_even_cost_bps"] is None else f"{r['break_even_cost_bps']:.0f}",
                         pct(r["top_5_day_profit_share"], 0), r["fills_count"],
                         money(r["total_cost_usd"]), pct(r["avg_cash_pct"], 0),
                         fmt(r["dsr_n1"]), fmt(r["dsr_n_total"])])
        rows.append(["SPY costless benchmark", pct(spy["cagr"]), pct(spy["total_return"]),
                     pct(spy["volatility"]), fmt(spy["sharpe"]), "", "", pct(spy["max_drawdown"]),
                     "", "", "", "", "", "", "", ""])
        out = [table(["Strategy", "CAGR", "Total ret", "Vol", "Sharpe", "Sharpe 95% CI", "Sortino",
                      "Max DD", "Turnover", "BE cost bps", "Top-5 day share", "Fills", "Costs $",
                      "Avg cash", "DSR N=1", f"DSR N={tc['total_distinct_trials']}"], rows), "",
               "Paired circular-block-bootstrap Sharpe difference (point, 95% CI, verdict) vs costed "
               "baselines:", ""]
        out.append(table(["Strategy", "vs equal_weight", "vs buy_hold"],
                         [[n, paired_cell(r["paired"].get("equal_weight")),
                           paired_cell(r["paired"].get("buy_hold"))]
                          for n, r in block["rows"].items()]))
        return out + [""]

    L += ["## Part 1: costed strategy scorecard", ""]
    for u in UNIVERSES:
        L += [f"### Universe {u}, full sample (includes the ~252-bar signal warm-up spent in cash by "
              "momentum/tsmom strategies)", ""] + score_table(rep["part1"][u])
    L += ["### Part 1b (extra): signal-warm window from 2020-01-02", "",
          "Same configurations, evaluated only once every factor strategy has a signal, so cash "
          "drag from the warm-up year does not distort comparisons with always-invested baselines.",
          ""]
    for u in UNIVERSES:
        L += [f"**Universe {u}, warm window**", ""] + score_table(rep["part1b_warm"][u])

    L += ["## Part 2: transaction-cost stress (Universe A, one-way total cost)", ""]
    rows = []
    for name, by in rep["part2"].items():
        for c, r in by.items():
            rows.append([name, f"{c} bps", fmt(r["sharpe"]), pct(r["cagr"]),
                         fmt(r["d_sharpe_vs_0bps"]), pct(r["d_cagr_vs_0bps"]),
                         fmt(r["annualized_turnover"]) + "x", money(r["total_cost_usd"]),
                         r["fills_count"]])
    L += [table(["Strategy", "Cost", "Net Sharpe", "CAGR", "dSharpe vs 0", "dCAGR vs 0", "Turnover",
                 "Costs $", "Fills"], rows), ""]

    L += ["## Part 3: risk gate and rebalance-band ablation (Universe A, 6 bps)", ""]
    for name, by in rep["part3"].items():
        L += [f"**{name}**", ""]
        rows = []
        for rname, r in by.items():
            rows.append([rname, fmt(r["sharpe"]), pct(r["cagr"]), pct(r["max_drawdown"]),
                         fmt(r["calmar"]), fmt(r["annualized_turnover"]) + "x",
                         money(r["total_cost_usd"]), r["fills_count"],
                         "-" if r["halts"] is None else (
                             f"{r['halts']} ({r['halts_drawdown']}dd/{r['halts_daily_loss']}day)"
                             f"/{r['reduces']}/{r['resets']}"),
                         "-" if r["pct_normal"] is None else
                         f"{pct(r['pct_normal'], 0)}/{pct(r['pct_reduce'], 0)}/{pct(r['pct_halt'], 0)}",
                         fmt(r["d_sharpe_vs_ungated"]), pct(r["d_cagr_vs_ungated"])])
        L += [table(["Risk config", "Sharpe", "CAGR", "Max DD", "Calmar", "Turnover", "Costs $",
                     "Fills", "Halts (dd/day-loss)/Reduces/Resets", "% normal/reduce/halt",
                     "dSharpe", "dCAGR"],
                    rows), ""]

    L += ["## Part 4: purged walk-forward and CSCV PBO (Universe A, via bot_eval.evaluate)", ""]
    for label, e in rep["part4"].items():
        w, pbo, d = e["walk_forward"], e["pbo"], e["deflated_sharpe_evaluate"]
        L += [f"### {label}: 6-config grid {json.dumps(e['grid'])}", ""]
        t = e["target"]
        L += [f"Default config full-sample: Sharpe {fmt(t['sharpe'])} {ci(t['sharpe_ci_95'])}, CAGR "
              f"{pct(t['cagr'])}, max DD {pct(t['max_drawdown'])}.", ""]
        if w.get("status") == "ok":
            L += [table(["Fold", "Train", "Test", "Chosen cfg", "Train Sharpe", "Test Sharpe"],
                        [[f["fold"], f"{f['train_start']}..{f['train_end']}",
                          f"{f['test_start']}..{f['test_end']}", f["selected_config"],
                          fmt(f["train_sharpe"]), fmt(f["test_sharpe"])] for f in w["folds"]]), ""]
            o = w["stitched_oos"]
            ref = e["oos_reference_sharpe"]
            L += [f"Stitched out-of-sample ({e['oos_window'][0]}..{e['oos_window'][1]}, "
                  f"{w['oos_observations']} days): Sharpe **{fmt(o.get('sharpe'))}** "
                  f"{ci(o.get('sharpe_ci_95'))}, total return {pct(o.get('total_return'))}, max DD "
                  f"{pct(o.get('max_drawdown'))}. Same window: equal_weight Sharpe "
                  f"{fmt(ref['equal_weight'])}, buy_hold {fmt(ref['buy_hold'])}, SPY (costless) "
                  f"{fmt(ref['spy_costless'])}.", ""]
        else:
            L += [f"Walk-forward not run: {w.get('reason')}", ""]
        L += [f"CSCV PBO: **{pct(pbo.get('pbo'), 0) if pbo.get('pbo') is not None else 'n/a'}** "
              f"({pbo.get('n_combinations', 'n/a')} combinations, {pbo.get('n_blocks', 'n/a')} blocks). "
              f"DSR from evaluate (N={e['trial_count_used_by_evaluate']}): {fmt(d.get('dsr'))}; "
              f"DSR counting the audit's {tc['total_distinct_trials']} trials: "
              f"{fmt(e['dsr_audit_total'])}.", ""]
        L += [table(["Candidate", "Overrides", "Full-sample Sharpe"],
                    [[c["index"], json.dumps(c["overrides"]), fmt(c["full_sample_sharpe"])]
                     for c in w.get("candidates", [])]), ""] if w.get("candidates") else []
        L += ["Evaluate takeaways:", ""] + [f"- {t_}" for t_ in e["takeaways"]] + [""]

    L += ["## Part 5: stress regimes and engine correctness (Universe A)", ""]
    for key, reg in rep["part5_regimes"].items():
        L += [f"### {reg['label']} ({reg['start']} to {reg['end']})", ""]
        spy = next(iter(reg["rows"].values()))["spy_total_return_costless"]
        L += [table(["Strategy", "Total ret", "CAGR (ann.)", "Sharpe", "Max DD", "Turnover", "Avg cash"],
                    [[n, pct(r["total_return"]), pct(r["cagr"]), fmt(r["sharpe"]),
                      pct(r["max_drawdown"]), fmt(r["annualized_turnover"]) + "x",
                      pct(r["avg_cash_pct"], 0)] for n, r in reg["rows"].items()]),
              "", f"SPY costless total return in window: {pct(spy)}. Short windows: Sharpe is noisy.", ""]
    inv = rep["invariants"]
    ref = inv["buy_hold_reference"]
    L += ["### Real-data engine invariants", "",
          f"- replay_step (batches of 50, JSON round trip) vs simulation.run: "
          f"{'all ' + str(len(inv['replay_vs_run'])) + ' cases match' if inv['replay_all_match'] else 'MISMATCH'}"
          f"; byte-exact state equality in all cases: {inv['replay_all_exact']}.",
          f"- Independent zero-cost buy-and-hold replication (with {ref['dividends_in_dataset']} real "
          f"dividends): engine {ref['engine_final_equity']:.4f} vs reference "
          f"{ref['reference_final_equity']:.4f}, relative error {ref['relative_error']:.2e}; "
          f"dividends credited {ref['dividends_credited_by_engine']}.",
          f"- Across {inv['engine_runs_checked']} runs ({inv['bars_checked']:,} bar executions): "
          f"min cash {inv['min_cash_any_bar']}, min holding {inv['min_holding_any_bar']}, "
          f"non-finite bars {inv['nonfinite_bars']}, non-finite metric fields "
          f"{inv['nonfinite_metric_fields']}, max |final equity - (cash + marks)| "
          f"${inv['max_equity_identity_error_usd']:.2e}.",
          f"- Risk gate ({inv['gated_runs_checked']} gated runs): reporting_hwm < equity violations "
          f"{inv['hwm_below_equity_violations']}, reporting_hwm decreases "
          f"{inv['reporting_hwm_decreases']}.", "",
          table(["Strategy", "Risk", "Equity pts (run/replay)", "Fills", "Max |equity diff|",
                 "Exact state", "Match"],
                [[r["name"], r["risk"] or "none", f"{r['equity_points'][0]}/{r['equity_points'][1]}",
                  f"{r['fills'][0]}/{r['fills'][1]}", r["max_abs_equity_diff"],
                  r["exact_state_equal"], r["match"]] for r in inv["replay_vs_run"]]), ""]
    L += ["## Mechanical findings", ""] + [f"- {f}" for f in rep["findings"]] + [""]
    L += ["## Caveats (read before trusting any number)", "",
          "- One historical path per universe (2019-2026, mostly a bull market with two shocks). "
          "Nothing here is a forecast.",
          "- Universes are today's largest liquid ETFs, chosen with hindsight; there is no "
          "survivorship bias inside them, but the choice of liquid winners is not neutral.",
          "- The audit tested many configurations; a deflated Sharpe near or below 0.95 means a "
          "positive true Sharpe is not established.",
          "- Dividends are credited on the ex-date with no withholding; no market impact, borrow, "
          "tax, or margin model; fractional shares.",
          "- The engine pays no interest on idle cash (0%) while the Sharpe ratio subtracts a 2% "
          "risk-free rate, which penalizes cash-heavy strategies (tsmom, dual momentum, breaker "
          "halts) relative to always-invested baselines, especially in the 2022-2026 rate regime.",
          "- Orders are sized at the signal bar's close and filled at the next open (cash-capped), "
          "so overnight gaps leave small weight errors; this is documented engine behaviour.",
          "- Yahoo data can be revised; datasets are cached with a content hash for reproducibility.",
          "- Factor strategies need 252 daily bars before the first signal, so the full-sample "
          "numbers include a cash-only warm-up year; Part 1b removes it.", ""]
    if rep["errors"]:
        L += ["## Errors", ""] + [f"```\n{e['error']}\n```" for e in rep["errors"]]
    return "\n".join(L)


# ----------------------------------------------------------------------------- main


def collect_jobs():
    jobs = {"run": [], "other": [], "trials": []}
    for u in UNIVERSES:
        for name in STRATS:
            jobs["run"] += [run_job(u, name), run_job(u, name, start=WARM_START)]
            jobs["trials"].append(run_job(u, name))
    for name in COST_STRATS:
        for c in COST_LEVELS:
            job = run_job("A", name, slip=c, spread=0)
            jobs["run"].append(job)
            jobs["trials"].append(job)
    for name in RISK_STRATS:
        for rname in RISKS:
            job = run_job("A", name, risk=rname)
            jobs["run"].append(job)
            jobs["trials"].append(job)
    for key, (label, start, end) in PERIODS.items():
        for name in STRATS:
            jobs["run"].append(run_job("A", name, start=f"{start}T00:00:00+00:00",
                                       end=f"{end}T23:59:59+00:00"))
    for base, grid in GRIDS.values():
        jobs["other"].append({"kind": "eval", "u": "A", "base": base, "grid": grid})
        for override in grid:
            job = run_job("A", base, **override)
            jobs["run"].append(job)
            jobs["trials"].append(job)
    for name in REPLAY_STRATS:
        for risk in REPLAY_RISKS:
            jobs["other"].append({**run_job("A", name, risk=risk), "kind": "replay"})
    jobs["other"].append({"kind": "bh_ref", "u": "A"})
    return jobs


def git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True,
                              capture_output=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--refresh", action="store_true", help="re-download Yahoo data")
    parser.add_argument("--workers", type=int, default=max(1, min(4, (os.cpu_count() or 2) - 2)))
    args = parser.parse_args()
    began = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    install()
    fetched = {u: fetch(u, args.refresh) for u in UNIVERSES}
    data = {u: data_report(u) for u in UNIVERSES}
    for u, d in data.items():
        print(f"Universe {u}: {d['bars_total']} bars, {d['sessions']} sessions "
              f"{d['span'][0]}..{d['span'][1]}, {d['splits']} splits, {d['dividends']} dividends")
    jobs = collect_jobs()
    results = run_all(jobs["run"] + jobs["other"], args.workers)
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": git_commit(), "python": platform.python_version(),
            "pandas": pd.__version__, "numpy": np.__version__,
            "engine_version": simulation.ENGINE_VERSION,
            "risk_gate_version": risk_gate.RISK_GATE_VERSION, "data_fetched_at": fetched,
            "capital": CAPITAL, "default_slippage_bps": DEFAULT_SLIP,
            "default_spread_bps": DEFAULT_SPREAD, "risk_free": bot_eval.RISK_FREE,
            "random_seed": 42, "workers": args.workers}
    try:
        report = build_report(jobs, results, data, meta)
    except RuntimeError as exc:
        print("Audit failed:\n" + str(exc))
        return 1
    meta["runtime_seconds"] = time.time() - began
    (OUT / "audit_report.json").write_text(json.dumps(clean(report), indent=2), encoding="utf-8")
    (OUT / "audit_report.md").write_text(render(report), encoding="utf-8")
    print(f"Wrote {OUT / 'audit_report.md'} and audit_report.json in {meta['runtime_seconds']:.0f}s")
    for line in report["findings"]:
        print(" -", line)
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
