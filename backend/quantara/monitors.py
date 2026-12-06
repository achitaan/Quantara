"""Standing background research agents & statistical monitors.

A monitor is an owner-scoped, read-only background watch evaluated deterministically
in Python on the scheduler tick (and on demand via "Run now"). Supported kinds:

Statistical dataset monitors (existing):
    correlation_threshold   average pairwise correlation >= threshold
    volatility_regime       realized volatility percentile >= threshold
    cointegration_zscore    |spread z-score| >= threshold

Standing research watches & experiment watcher:
    dataset_freshness       saved dataset latest bar age >= threshold days (stale data)
    portfolio_concentration saved portfolio top holding share >= threshold %
    job_watcher             newly failed/completed research jobs or stale datasets
    anomaly_summary         Benjamini-Hochberg FDR-controlled anomaly scan (threshold = FDR q)

Every number comes from Python over recorded owner-scoped data; no trades,
portfolio edits, external purchases, arbitrary commands/MCP or paid API calls are
ever executed. Alerts carry provenance (`as_of`, `data_through`, `stale_data`) and
non-executing `suggested_actions` for follow-up studies. Monitors that respect quiet
hours also respect the account's weekdays-only setting, and every kind honours its
cooldown after an alert (manual "Run now" checks bypass both).
"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging

from sqlalchemy import select

from . import anomalies, routine_settings, routines, timeline
from .db import now
from .quant_stats import (
    cointegration_analysis,
    covariance_analysis,
    regime_analysis,
)
from .schemas import DatasetView
from .screener import screen_research_ideas
from .timeline import Entry

log = logging.getLogger(__name__)

STAT_KINDS = ("correlation_threshold", "volatility_regime", "cointegration_zscore")
RESEARCH_KINDS = ("dataset_freshness", "portfolio_concentration", "job_watcher", "anomaly_summary")
KINDS = STAT_KINDS + RESEARCH_KINDS

NOTIFY_MODES = ("timeline", "silent")
WATCHED_JOB_OPS = ("backtest", "paper_step", "paper_poll", "market", "train")

DEFAULT_THRESHOLDS = {
    "volatility_regime": 75.0,
    "cointegration_zscore": 2.0,
    "dataset_freshness": 3.0,
    "portfolio_concentration": 35.0,
    "job_watcher": 7.0,
    "anomaly_summary": 0.10,
}
THRESHOLD_LABELS = {
    "correlation_threshold": "average correlation between 0 and 1",
    "volatility_regime": "volatility percentile between 0 and 100",
    "cointegration_zscore": "z-score above 0",
    "dataset_freshness": "max age in days between 0 and 365",
    "portfolio_concentration": "position share percent between 0 and 100",
    "job_watcher": "stale dataset age in days between 0 and 365",
    "anomaly_summary": "false discovery rate q above 0 and at most 0.5",
}
EDITABLE = (
    "name",
    "threshold",
    "symbols",
    "enabled",
    "dataset_id",
    "portfolio_id",
    "schedule_minutes",
    "cooldown_minutes",
    "notify_mode",
    "respect_quiet_hours",
)
# The tick runs every minute; legacy stat monitors default to 5 min, research watches to 60 min.
MIN_CHECK_INTERVAL = timedelta(minutes=5)
BACKOFF_MINUTES = (5, 15, 60)
MAX_TRACE = 8
STALE_VALUATION_DAYS = 7.0


def _aware(at):
    at = at or datetime.now(timezone.utc)
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(
        timezone.utc
    )


def _iso(moment):
    return None if moment is None else _aware(moment).isoformat()


def _parse_iso(value):
    if not value:
        return None
    return _aware(datetime.fromisoformat(value))


def _default_schedule(kind):
    return 5 if kind in STAT_KINDS else 60


def _default_quiet(kind):
    return kind in RESEARCH_KINDS


def _schedule_minutes(value, kind):
    if value is None:
        return _default_schedule(kind)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("schedule_minutes must be a whole number of minutes")
    if not 5 <= value <= 10080:
        raise ValueError("schedule_minutes must be between 5 and 10080")
    return value


def _cooldown_minutes(value):
    if value is None:
        return 1440
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("cooldown_minutes must be a whole number of minutes")
    if not 0 <= value <= 10080:
        raise ValueError("cooldown_minutes must be between 0 and 10080")
    return value


def _notify_mode(value):
    if value is None:
        return "timeline"
    if value not in NOTIFY_MODES:
        raise ValueError("notify_mode must be 'timeline' or 'silent'")
    return value


def _threshold(kind, value):
    if value is None:
        value = DEFAULT_THRESHOLDS.get(kind)
    if value is None:
        raise ValueError("A threshold is required for this monitor")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("The threshold must be a number")
    value = float(value)
    ok = {
        "correlation_threshold": 0 < value <= 1,
        "volatility_regime": 0 < value <= 100,
        "cointegration_zscore": value > 0,
        "dataset_freshness": 0 < value <= 365,
        "portfolio_concentration": 0 < value <= 100,
        "job_watcher": 0 < value <= 365,
        "anomaly_summary": 0 < value <= 0.5,
    }[kind]
    if not ok or value != value or value == float("inf"):
        raise ValueError(f"The threshold must be {THRESHOLD_LABELS[kind]}")
    return value


def _symbols(kind, symbols):
    if kind in RESEARCH_KINDS and kind != "anomaly_summary":
        return None
    if symbols is None:
        if kind == "cointegration_zscore":
            raise ValueError("A cointegration monitor needs exactly two symbols")
        return None
    if isinstance(symbols, str) or not isinstance(symbols, (list, tuple)):
        raise ValueError("symbols must be a list of tickers")
    unique = list(dict.fromkeys(str(s).strip().upper() for s in symbols))
    if not all(unique):
        raise ValueError("symbols must not contain empty tickers")
    if kind == "cointegration_zscore" and len(unique) != 2:
        raise ValueError("A cointegration monitor needs exactly two different symbols")
    if kind == "correlation_threshold" and len(unique) < 2:
        raise ValueError("A correlation monitor needs at least two symbols")
    if kind == "volatility_regime" and not unique:
        raise ValueError("Give at least one symbol, or none to use the whole dataset")
    return unique


def _name(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("A monitor name is required")
    return text[:80]


def _check(store, owner, kind, dataset_id, portfolio_id, threshold, symbols):
    """Validated ``(dataset_id, portfolio_id, threshold, symbols)`` scoped to owner."""
    if kind not in KINDS:
        raise ValueError(
            f"Unsupported monitor kind {kind!r}; use one of " + ", ".join(KINDS)
        )
    threshold = _threshold(kind, threshold)
    symbols = _symbols(kind, symbols)
    if kind in STAT_KINDS or kind == "dataset_freshness":
        if not dataset_id:
            raise ValueError("Choose a dataset for this monitor")
        try:
            record = store.get("dataset", dataset_id, owner)
        except KeyError:
            raise ValueError("Dataset not found") from None
        if symbols:
            available = {bar["symbol"] for bar in record["bars"]}
            missing = [s for s in symbols if s not in available]
            if missing:
                raise ValueError("The dataset has no data for " + ", ".join(missing))
        return dataset_id, None, threshold, symbols
    if kind == "portfolio_concentration":
        if not portfolio_id:
            raise ValueError("Choose a portfolio for this monitor")
        try:
            store.get("portfolio", portfolio_id, owner)
        except KeyError:
            raise ValueError("Portfolio not found") from None
        return None, portfolio_id, threshold, None
    if kind == "anomaly_summary":
        # Optional dataset: without one, each check scans the newest saved non-fixture dataset.
        if dataset_id:
            try:
                record = store.get("dataset", dataset_id, owner)
            except KeyError:
                raise ValueError("Dataset not found") from None
            if symbols:
                available = {bar["symbol"] for bar in record["bars"]}
                missing = [s for s in symbols if s not in available]
                if missing:
                    raise ValueError("The dataset has no data for " + ", ".join(missing))
        return dataset_id or None, None, threshold, symbols or None
    # job_watcher: optional dataset_id scope (validates ownership if supplied).
    if dataset_id:
        try:
            store.get("dataset", dataset_id, owner)
        except KeyError:
            raise ValueError("Dataset not found") from None
    return dataset_id or None, None, threshold, None


def _normalize(record):
    """Ensure older saved monitor records expose the new fields with safe defaults."""
    kind = record["kind"]
    out = dict(record)
    out.setdefault("dataset_id", None)
    out.setdefault("portfolio_id", None)
    out.setdefault("schedule_minutes", _default_schedule(kind))
    out.setdefault("cooldown_minutes", 1440)
    out.setdefault("notify_mode", "timeline")
    out.setdefault("respect_quiet_hours", _default_quiet(kind))
    out.setdefault("last_event_hash", None)
    out.setdefault("next_check_at", None)
    out.setdefault("retry_count", 0)
    out.setdefault("next_retry_at", None)
    out.setdefault("stale_data", False)
    out.setdefault("trace", [])
    return out


def create_monitor(
    store,
    owner,
    name,
    kind,
    dataset_id=None,
    threshold=None,
    symbols=None,
    enabled=True,
    *,
    portfolio_id=None,
    schedule_minutes=None,
    cooldown_minutes=None,
    notify_mode=None,
    respect_quiet_hours=None,
):
    name = _name(name)
    dataset_id, portfolio_id, threshold, symbols = _check(
        store, owner, kind, dataset_id, portfolio_id, threshold, symbols
    )
    enabled = bool(enabled)
    schedule = _schedule_minutes(schedule_minutes, kind)
    cooldown = _cooldown_minutes(cooldown_minutes)
    mode = _notify_mode(notify_mode)
    quiet = _default_quiet(kind) if respect_quiet_hours is None else bool(respect_quiet_hours)
    return _normalize(
        store.create(
            "monitor",
            owner,
            {
                "name": name,
                "kind": kind,
                "dataset_id": dataset_id,
                "portfolio_id": portfolio_id,
                "threshold": threshold,
                "symbols": symbols,
                "enabled": enabled,
                "schedule_minutes": schedule,
                "cooldown_minutes": cooldown,
                "notify_mode": mode,
                "respect_quiet_hours": quiet,
                "status": "Watching" if enabled else "Paused",
                "last_checked_at": None,
                "next_check_at": None,
                "last_triggered_at": None,
                "last_period": None,
                "last_event_hash": None,
                "last_value": None,
                "last_error": None,
                "retry_count": 0,
                "next_retry_at": None,
                "stale_data": False,
                "trace": [],
                "created_at": now(),
            },
        )
    )


def list_monitors(store, owner):
    return [_normalize(r) for r in store.list("monitor", owner)]


def update_monitor(store, owner, identifier, updates):
    """Change editable monitor fields; kind is fixed."""
    unknown = sorted(set(updates) - set(EDITABLE))
    if unknown:
        raise ValueError("Cannot change " + ", ".join(unknown))
    with store.edit("monitor", identifier, owner) as saved:
        current = _normalize(saved)
        merged = {**current, **updates}
        if "name" in updates:
            merged["name"] = _name(updates["name"])
        kind = current["kind"]
        (
            merged["dataset_id"],
            merged["portfolio_id"],
            merged["threshold"],
            merged["symbols"],
        ) = _check(
            store,
            owner,
            kind,
            merged.get("dataset_id"),
            merged.get("portfolio_id"),
            merged.get("threshold"),
            merged.get("symbols"),
        )
        merged["enabled"] = bool(merged["enabled"])
        merged["schedule_minutes"] = _schedule_minutes(merged.get("schedule_minutes"), kind)
        merged["cooldown_minutes"] = _cooldown_minutes(merged.get("cooldown_minutes"))
        merged["notify_mode"] = _notify_mode(merged.get("notify_mode"))
        merged["respect_quiet_hours"] = bool(merged.get("respect_quiet_hours"))
        scope_changed = any(
            merged.get(k) != current.get(k)
            for k in ("threshold", "symbols", "dataset_id", "portfolio_id")
        )
        if merged["enabled"] != current["enabled"] or scope_changed:
            merged["status"] = "Watching" if merged["enabled"] else "Paused"
            merged["last_error"] = None
            merged["retry_count"] = 0
            merged["next_retry_at"] = None
            if scope_changed:
                merged["last_event_hash"] = None
        if not merged["enabled"]:
            merged["next_check_at"] = None
        saved.update(merged)
    return _normalize(store.get("monitor", identifier, owner))


def delete_monitor(store, owner, identifier):
    store.delete("monitor", identifier, owner)


# --- evaluation ---------------------------------------------------------------------


def _dataset(store, owner, dataset_id):
    try:
        record = store.get("dataset", dataset_id, owner)
    except KeyError:
        raise ValueError("The monitor's dataset is no longer available") from None
    return DatasetView.model_validate(record)


def _portfolio(store, owner, portfolio_id):
    try:
        return store.get("portfolio", portfolio_id, owner)
    except KeyError:
        raise ValueError("The monitor's portfolio is no longer available") from None


def _latest_bar_time(dataset):
    if not dataset.bars:
        raise ValueError("The dataset has no recorded bars")
    return _aware(max(bar.timestamp for bar in dataset.bars))


def _data_date(dataset):
    return _latest_bar_time(dataset).date().isoformat()


def _event_hash(parts):
    raw = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()[:12]


def _append_trace(saved, at, outcome, summary, stale_data=False, value=None):
    items = list(saved.get("trace") or [])
    items.append(
        {
            "at": at.isoformat(),
            "outcome": outcome,
            "summary": summary[:220],
            "stale_data": bool(stale_data),
            "value": value,
        }
    )
    saved["trace"] = items[-MAX_TRACE:]


def _diversifier(dataset, monitor, result):
    """The best low-correlation candidate outside the monitored basket, if any."""
    held = monitor["symbols"] or result["symbols"]
    try:
        ideas = screen_research_ideas([dataset], portfolio_holdings=held)["ideas"]
    except Exception:
        log.exception("Diversifier screen failed for monitor %s", monitor["id"])
        return None
    found = [i for i in ideas if i["kind"] == "diversifier"]
    return found[0] if found else None


def _eval_stat(store, owner, monitor, at):
    dataset = _dataset(store, owner, monitor["dataset_id"])
    kind, threshold, symbols = monitor["kind"], monitor["threshold"], monitor["symbols"]
    latest = _latest_bar_time(dataset)
    age_days = max(0.0, (at - latest).total_seconds() / 86400.0)
    stale = age_days > STALE_VALUATION_DAYS
    through = latest.date().isoformat()
    if kind == "correlation_threshold":
        result = covariance_analysis(dataset, symbols)
        value = float(result["average_correlation"])
        triggered = value >= threshold
        idea = _diversifier(dataset, monitor, result) if triggered else None
        text = (
            f"{monitor['name']}: average pairwise correlation across {', '.join(result['symbols'])} "
            f"is {value:.2f}, at or above your {threshold:g} threshold (data through {through}). "
            "Holdings that move together add less diversification."
        )
        if idea:
            text += f" Worth a look: {idea['summary']}"
        actions = [
            {
                "label": "Run HRP allocation study",
                "prompt": f"Run an HRP allocation analysis on dataset {dataset.name} and compare diversification.",
                "tool": "quant_hrp",
            }
        ]
        meta = {
            "monitor_id": monitor["id"],
            "monitor_kind": kind,
            "metric_value": value,
            "threshold": threshold,
            "as_of": at.isoformat(),
            "dataset_id": monitor["dataset_id"],
            "symbols": result["symbols"],
            "data_through": through,
            "stale_data": stale,
            "suggested_actions": actions,
        }
        if idea:
            meta["diversifier"] = idea
    elif kind == "volatility_regime":
        result = regime_analysis(dataset, symbols)
        value = float(result["vol_percentile"])
        triggered = value >= threshold
        text = (
            f"{monitor['name']}: current volatility is {result['current_vol'] * 100:.1f}% annualized, "
            f"at the {value:.0f}th percentile of its own history, at or above your "
            f"{threshold:g}th percentile threshold (data through {through})."
        )
        actions = [
            {
                "label": "Run tail-risk study",
                "prompt": f"Run distribution and tail-risk stats on dataset {dataset.name} to check drawdown exposure.",
                "tool": "quant_distribution",
            }
        ]
        meta = {
            "monitor_id": monitor["id"],
            "monitor_kind": kind,
            "metric_value": value,
            "threshold": threshold,
            "as_of": at.isoformat(),
            "dataset_id": monitor["dataset_id"],
            "symbols": result.get("symbols"),
            "data_through": through,
            "stale_data": stale,
            "suggested_actions": actions,
        }
    else:
        result = cointegration_analysis(dataset, symbols[0], symbols[1])
        value = float(result["current_zscore"])
        triggered = abs(value) >= threshold
        side = "above" if value > 0 else "below"
        text = (
            f"{monitor['name']}: the {result['symbol_a']}/{result['symbol_b']} spread is "
            f"{abs(value):.2f} standard deviations {side} its mean, beyond your "
            f"{threshold:g} threshold (data through {through})."
        )
        actions = [
            {
                "label": "Inspect pair cointegration",
                "prompt": f"Inspect the cointegration half-life and stability of {result['symbol_a']} and {result['symbol_b']}.",
                "tool": "quant_cointegration",
            }
        ]
        meta = {
            "monitor_id": monitor["id"],
            "monitor_kind": kind,
            "metric_value": value,
            "threshold": threshold,
            "as_of": at.isoformat(),
            "dataset_id": monitor["dataset_id"],
            "symbols": [result["symbol_a"], result["symbol_b"]],
            "data_through": through,
            "stale_data": stale,
            "suggested_actions": actions,
        }
    return {
        "value": value,
        "triggered": triggered,
        "stale_data": stale,
        "event_hash": _event_hash([kind, monitor["dataset_id"], round(value, 2), through]),
        "content": text,
        "meta": meta,
        "summary": f"{kind} = {value:.2f} (threshold {threshold:g})",
    }


def _eval_dataset_freshness(store, owner, monitor, at):
    dataset = _dataset(store, owner, monitor["dataset_id"])
    latest = _latest_bar_time(dataset)
    age_days = round(max(0.0, (at - latest).total_seconds() / 86400.0), 1)
    threshold = monitor["threshold"]
    triggered = age_days >= threshold
    through = latest.date().isoformat()
    text = (
        f"{monitor['name']}: {dataset.name} [dataset:{monitor['dataset_id']}] is "
        f"{age_days:g} days old (latest bar {through}), at or past your {threshold:g}-day "
        "freshness limit. Recorded analyses on this dataset are working from stale data."
    )
    meta = {
        "monitor_id": monitor["id"],
        "monitor_kind": "dataset_freshness",
        "metric_value": age_days,
        "threshold": threshold,
        "as_of": at.isoformat(),
        "dataset_id": monitor["dataset_id"],
        "data_through": through,
        "stale_data": triggered,
        "suggested_actions": [
            {
                "label": "Fetch updated market data",
                "prompt": f"Prepare a market data refresh for dataset {dataset.name}.",
                "tool": "market",
            }
        ],
    }
    return {
        "value": age_days,
        "triggered": triggered,
        "stale_data": triggered,
        "event_hash": _event_hash(["dataset_freshness", monitor["dataset_id"], through, triggered]),
        "content": text,
        "meta": meta,
        "summary": f"{dataset.name} age {age_days:g}d (limit {threshold:g}d, through {through})",
    }


def _eval_portfolio_concentration(store, owner, monitor, at):
    portfolio = _portfolio(store, owner, monitor["portfolio_id"])
    v = routines.valuation(
        portfolio, lambda syms: routines.dataset_closes(store, owner, syms, at)
    )
    threshold = monitor["threshold"]
    total = float(v["total"] or 0.0)
    positions = v["positions"]
    top_symbol, top_pct = None, 0.0
    if total > 0 and positions:
        for sym, pos in sorted(positions.items()):
            pct = (float(pos["value"]) / total) * 100.0
            if pct > top_pct:
                top_symbol, top_pct = sym, pct
    top_pct = round(top_pct, 2)
    triggered = bool(top_symbol) and top_pct >= threshold
    price_as_of = v.get("oldest_price")
    stale = bool(v["unvalued"]) or any(
        pos["basis"] == "trade" for pos in positions.values()
    )
    if price_as_of:
        age = (at - _parse_iso(price_as_of)).total_seconds() / 86400.0
        if age > STALE_VALUATION_DAYS:
            stale = True
    through = price_as_of[:10] if price_as_of else None
    stale_note = " Note: valuation includes stale or fallback prices." if stale else ""
    text = (
        f"{monitor['name']}: {top_symbol} is {top_pct:.1f}% of {portfolio['name']} "
        f"[portfolio:{portfolio['id']}], at or above your {threshold:g}% concentration limit "
        f"(basis: {routines.basis_sentence(v)}).{stale_note}"
    )
    meta = {
        "monitor_id": monitor["id"],
        "monitor_kind": "portfolio_concentration",
        "metric_value": top_pct,
        "threshold": threshold,
        "as_of": at.isoformat(),
        "portfolio_id": portfolio["id"],
        "symbols": [top_symbol] if top_symbol else [],
        "data_through": through,
        "stale_data": stale,
        "suggested_actions": [
            {
                "label": "Run concentration & covariance study",
                "prompt": f"Analyze concentration risk and correlation for {portfolio['name']} around {top_symbol}.",
                "tool": "quant_covariance",
            },
            {
                "label": "Compare HRP allocation",
                "prompt": f"Run an HRP diversification study for {portfolio['name']} without placing any trades.",
                "tool": "quant_hrp",
            },
        ],
    }
    return {
        "value": top_pct,
        "triggered": triggered,
        "stale_data": stale,
        "event_hash": _event_hash(
            ["portfolio_concentration", portfolio["id"], top_symbol, round(top_pct, 1), through, stale]
        ),
        "content": text,
        "meta": meta,
        "summary": (
            f"Top holding {top_symbol} at {top_pct:.1f}% (limit {threshold:g}%)"
            if top_symbol
            else "No valued holdings"
        ),
    }


def _eval_job_watcher(store, owner, monitor, at):
    threshold = monitor["threshold"]
    scoped_dataset = monitor.get("dataset_id")
    jobs = store.list("job", owner)
    failed = []
    completed = []
    for job in jobs:
        op = job.get("operation")
        if op not in WATCHED_JOB_OPS:
            continue
        status = job.get("status")
        stamp = job.get("updated_at") or job.get("created_at") or ""
        if status == "failed":
            failed.append((job["id"], op, stamp, (job.get("error") or "failed")[:120]))
        elif status == "completed" and op in ("backtest", "paper_step", "paper_poll", "train"):
            res = job.get("result") or {}
            res_id = res.get("id") if isinstance(res, dict) else None
            completed.append((job["id"], op, stamp, res_id))

    stale_datasets = []
    datasets = (
        [store.get("dataset", scoped_dataset, owner)]
        if scoped_dataset
        else store.list("dataset", owner)
    )
    for row in datasets:
        if not scoped_dataset and row.get("fixture"):
            continue
        bars = row.get("bars") or []
        if not bars:
            continue
        latest = _parse_iso(max(b["timestamp"] for b in bars))
        age_days = round(max(0.0, (at - latest).total_seconds() / 86400.0), 1)
        if age_days >= threshold:
            stale_datasets.append((row["id"], row.get("name") or row["id"], age_days, latest.date().isoformat()))

    failed.sort(key=lambda x: (x[2], x[0]))
    completed.sort(key=lambda x: (x[2], x[0]))
    stale_datasets.sort(key=lambda x: x[0])

    total_events = len(failed) + len(completed) + len(stale_datasets)
    triggered = total_events > 0
    stale_flag = bool(stale_datasets)

    lines = [f"{monitor['name']}: research activity update as of {at.date().isoformat()}:"]
    actions = []
    if failed:
        lines.append(
            "- Failed jobs: "
            + "; ".join(f"{op} ({err})" for _, op, _, err in failed[-3:])
        )
        actions.append(
            {
                "label": "Review failed research jobs",
                "prompt": "Summarize my failed research jobs and what inputs need fixing.",
            }
        )
    if completed:
        parts = []
        for _, op, _, res_id in completed[-3:]:
            cite = f" [backtest:{res_id}]" if op == "backtest" and res_id else ""
            parts.append(f"{op}{cite}")
        lines.append("- Completed studies: " + ", ".join(parts))
        actions.append(
            {
                "label": "Inspect latest backtest metrics",
                "prompt": "Summarize the latest completed backtest or simulation and suggest one non-executing robustness check.",
                "tool": "backtest",
            }
        )
    if stale_datasets:
        lines.append(
            "- Stale datasets: "
            + "; ".join(
                f"{name} [dataset:{did}] ({age:g}d old, through {through})"
                for did, name, age, through in stale_datasets[:3]
            )
        )
        actions.append(
            {
                "label": "Refresh stale market data",
                "prompt": "List my stale datasets and propose a market data refresh.",
                "tool": "market",
            }
        )

    event_fingerprint = {
        "failed": [(jid, stamp) for jid, _, stamp, _ in failed],
        "completed": [(jid, stamp) for jid, _, stamp, _ in completed],
        "stale": [(did, through) for did, _, _, through in stale_datasets],
    }
    meta = {
        "monitor_id": monitor["id"],
        "monitor_kind": "job_watcher",
        "metric_value": float(total_events),
        "threshold": threshold,
        "as_of": at.isoformat(),
        "stale_data": stale_flag,
        "failed_jobs": [jid for jid, *_ in failed],
        "completed_jobs": [jid for jid, *_ in completed],
        "stale_datasets": [did for did, *_ in stale_datasets],
        "suggested_actions": actions[:3],
    }
    return {
        "value": float(total_events),
        "triggered": triggered,
        "stale_data": stale_flag,
        "event_hash": _event_hash(event_fingerprint),
        "content": "\n".join(lines),
        "meta": meta,
        "summary": (
            f"{len(failed)} failed, {len(completed)} completed, {len(stale_datasets)} stale datasets"
        ),
    }


def _anomaly_dataset(store, owner, dataset_id):
    """``(id, DatasetView)``: the chosen dataset, else the newest non-fixture one, else the newest."""
    if dataset_id:
        return dataset_id, _dataset(store, owner, dataset_id)
    rows = store.list("dataset", owner)
    real = [r for r in rows if not r.get("fixture")]
    chosen = (real or rows)[-1:]
    if not chosen:
        raise ValueError("No saved dataset is available to scan for anomalies")
    return chosen[0]["id"], DatasetView.model_validate(chosen[0])


def _eval_anomaly_summary(store, owner, monitor, at):
    """Read-only BH-FDR anomaly scan of the latest completed bar; never changes any record."""
    dataset_id, dataset = _anomaly_dataset(store, owner, monitor.get("dataset_id"))
    fdr_q = float(monitor.get("threshold") or DEFAULT_THRESHOLDS["anomaly_summary"])
    scan = anomalies.scan_anomalies(
        dataset,
        symbols=monitor.get("symbols") or None,
        fdr_q=fdr_q,
        as_of=at,
        dataset_id=dataset_id,
    )
    findings = scan["findings"]
    triggered = bool(findings)
    through = (scan["data_through"] or "")[:10]
    found_keys = [(f["symbol"], f["detector"]) for f in findings]
    lines = [
        f"{monitor['name']}: {scan['summary']} "
        f"(Dataset {dataset.name} [dataset:{dataset_id}], as of {at.isoformat()}.)"
    ]
    for finding in findings[:5]:
        lines.append(f"- {finding['plain_explanation']}")
    actions = []
    if findings:
        first = findings[0]
        subject = first["symbol"] if first["symbol"] != anomalies.BASKET else "the basket"
        actions = [
            {
                "label": "Diagnose the market regime",
                "prompt": f"Run read-only regime diagnostics on dataset {dataset.name} around {subject}'s latest bar.",
                "tool": "regime_diagnostics",
            },
            {
                "label": "Check tail risk",
                "prompt": f"Analyze tail risk and non-normality for {subject} on dataset {dataset.name}, without changing any strategy or risk limit.",
                "tool": "quant_distribution",
            },
            {
                "label": "Audit the data point in time",
                "prompt": f"Run a point-in-time audit of dataset {dataset.name} to rule out a data error behind this anomaly.",
                "tool": "pit_audit",
            },
        ]
    meta = {
        "monitor_id": monitor["id"],
        "monitor_kind": "anomaly_summary",
        "metric_value": float(len(findings)),
        "threshold": fdr_q,
        "as_of": scan["as_of"],
        "dataset_id": dataset_id,
        "dataset_version": scan["dataset_version"],
        "data_through": scan["data_through"],
        "stale_data": scan["stale_data"],
        "fixture": scan["fixture"],
        "source": scan["source"],
        "symbols": scan["symbols"],
        "tests_run": scan["tests_run"],
        "fdr_q": scan["fdr_q"],
        "lookback": scan["lookback"],
        "suppressed_by_fdr_count": scan["suppressed_by_fdr_count"],
        "findings": [
            {
                k: f.get(k)
                for k in (
                    "symbol", "detector", "bar_timestamp", "observed", "baseline", "robust_scale",
                    "z_score", "p_value", "q_value", "fdr_significant", "plain_explanation",
                )
            }
            for f in findings[:10]
        ],
        "advisory_only": True,
        "read_only": True,
        "suggested_actions": actions,
    }
    return {
        "value": float(len(findings)),
        "triggered": triggered,
        "stale_data": bool(scan["stale_data"]),
        "event_hash": _event_hash(
            ["anomaly_summary", scan["dataset_version"], scan["data_through"], found_keys]
        ),
        "content": "\n".join(lines),
        "meta": meta,
        "summary": (
            f"{len(findings)} of {scan['tests_run']} tests survived BH-FDR q={fdr_q:g} "
            f"({scan['suppressed_by_fdr_count']} raw p<=0.05 suppressed; through {through})"
        ),
    }


def _evaluate_payload(store, owner, monitor, at):
    kind = monitor["kind"]
    if kind in STAT_KINDS:
        return _eval_stat(store, owner, monitor, at)
    if kind == "dataset_freshness":
        return _eval_dataset_freshness(store, owner, monitor, at)
    if kind == "portfolio_concentration":
        return _eval_portfolio_concentration(store, owner, monitor, at)
    if kind == "anomaly_summary":
        return _eval_anomaly_summary(store, owner, monitor, at)
    return _eval_job_watcher(store, owner, monitor, at)


def _in_quiet_hours(store, owner, monitor, at):
    if not monitor.get("respect_quiet_hours"):
        return False
    settings = routine_settings.load(store, owner)
    tz = routine_settings.zone(settings.timezone)
    return routine_settings.in_quiet(settings.quiet_hours, at.astimezone(tz))


def _is_weekend_deferred(store, owner, monitor, at):
    """A quiet-hours-respecting monitor waits for a weekday when the account is weekdays-only."""
    if not monitor.get("respect_quiet_hours"):
        return False
    settings = routine_settings.load(store, owner)
    if not settings.weekdays_only:
        return False
    tz = routine_settings.zone(settings.timezone)
    return at.astimezone(tz).weekday() >= 5


def _in_cooldown(monitor, at):
    cooldown = int(monitor.get("cooldown_minutes") or 0)
    last_trig = _parse_iso(monitor.get("last_triggered_at"))
    if cooldown <= 0 or not last_trig:
        return False
    return timedelta(0) <= (at - last_trig) < timedelta(minutes=cooldown)


def _post(store, owner, key, content, meta, at):
    timeline.import_history(store, owner)
    with store.lock, store.sessions.begin() as session:
        created = timeline.append(
            session, owner, key, "watch", content, meta, at.isoformat()
        )
        if not created:
            return None
        row = session.scalar(select(Entry).where(Entry.owner == owner, Entry.key == key))
        return timeline.serialize(row)


def evaluate_monitor(store, owner, monitor, at, *, manual=False):
    """Check one monitor; return the posted timeline entry, or ``None`` when silent.

    Raises when the underlying resource cannot be evaluated; ``tick`` handles backoff.
    """
    monitor = _normalize(monitor)
    at = _aware(at)
    period = at.date().isoformat()
    outcome = _evaluate_payload(store, owner, monitor, at)
    value = outcome["value"]
    triggered = outcome["triggered"]
    stale_data = outcome["stale_data"]
    event_hash = outcome["event_hash"]
    is_research = monitor["kind"] in RESEARCH_KINDS

    entry = None
    trace_outcome = "ok"
    trace_note = outcome["summary"]
    deferred = False

    if not triggered:
        trace_outcome = "unchanged" if monitor.get("last_value") == value else "ok"
    elif monitor.get("notify_mode") == "silent":
        trace_outcome = "silent"
        trace_note = f"Triggered (silent): {outcome['summary']}"
    elif is_research and monitor.get("last_event_hash") == event_hash:
        trace_outcome = "unchanged"
        trace_note = f"No change since last alert: {outcome['summary']}"
    elif not is_research and monitor.get("last_period") == period:
        trace_outcome = "deduped"
        trace_note = f"Already alerted today: {outcome['summary']}"
    elif not manual and _in_quiet_hours(store, owner, monitor, at):
        deferred = True
        trace_outcome = "quiet_hours"
        trace_note = f"Deferred during quiet hours: {outcome['summary']}"
    elif not manual and _is_weekend_deferred(store, owner, monitor, at):
        deferred = True
        trace_outcome = "weekend_deferred"
        trace_note = f"Deferred to a weekday (weekdays only): {outcome['summary']}"
    elif not manual and _in_cooldown(monitor, at):
        # Every kind honours its cooldown after an alert; _in_cooldown is False until one was posted.
        # A cooldown defers rather than consumes the day, so a stat alert can follow once it ends.
        deferred = True
        trace_outcome = "cooldown"
        trace_note = f"Within cooldown: {outcome['summary']}"
    else:
        key = (
            f"monitor:{monitor['id']}:{event_hash}"
            if is_research
            else f"monitor:{monitor['id']}:{period}"
        )
        entry = _post(store, owner, key, outcome["content"], outcome["meta"], at)
        trace_outcome = "alerted" if entry else "deduped"
        trace_note = outcome["summary"]

    next_at = at + timedelta(minutes=int(monitor.get("schedule_minutes") or _default_schedule(monitor["kind"])))
    with store.edit("monitor", monitor["id"], owner) as saved:
        saved.update(
            last_checked_at=at.isoformat(),
            next_check_at=next_at.isoformat() if saved.get("enabled", True) else None,
            last_value=value,
            last_error=None,
            retry_count=0,
            next_retry_at=None,
            stale_data=stale_data,
            status="Triggered" if triggered else "Watching",
        )
        if triggered:
            if entry:
                saved["last_triggered_at"] = at.isoformat()
                saved["last_event_hash"] = event_hash
            if not deferred:
                saved["last_period"] = period
        _append_trace(saved, at, trace_outcome, trace_note, stale_data=stale_data, value=value)
    return entry


def _due(monitor, at, min_interval):
    monitor = _normalize(monitor)
    retry_at = _parse_iso(monitor.get("next_retry_at"))
    if retry_at and at < retry_at:
        return False
    last = _parse_iso(monitor.get("last_checked_at"))
    if not last:
        return True
    if min_interval == timedelta(0):
        return True
    sched = timedelta(minutes=int(monitor.get("schedule_minutes") or _default_schedule(monitor["kind"])))
    interval = max(sched, min_interval) if min_interval else sched
    elapsed = at - last
    return not timedelta(0) <= elapsed < interval


def tick(store, at=None, min_interval=MIN_CHECK_INTERVAL):
    """Evaluate every due enabled monitor of every account; return alerts posted.

    A failing monitor backs off exponentially (5m -> 15m -> 60m) and is logged;
    all other monitors and accounts continue unaffected.
    """
    at = _aware(at)
    posted = 0
    for user in store.list("user", "system"):
        owner = user["username"]
        try:
            items = [m for m in list_monitors(store, owner) if m["enabled"]]
        except Exception:
            log.exception("Monitors could not be listed for one account")
            continue
        for monitor in items:
            if not _due(monitor, at, min_interval):
                continue
            try:
                if evaluate_monitor(store, owner, monitor, at, manual=False):
                    posted += 1
            except Exception as exc:
                log.warning(
                    "Monitor %s unavailable (%s)", monitor["id"], type(exc).__name__
                )
                try:
                    with store.edit("monitor", monitor["id"], owner) as saved:
                        retries = int(saved.get("retry_count") or 0) + 1
                        delay = BACKOFF_MINUTES[min(retries - 1, len(BACKOFF_MINUTES) - 1)]
                        next_retry = at + timedelta(minutes=delay)
                        saved.update(
                            status="Unavailable",
                            last_checked_at=at.isoformat(),
                            last_error=str(exc)[:300],
                            retry_count=retries,
                            next_retry_at=next_retry.isoformat(),
                            next_check_at=next_retry.isoformat(),
                        )
                        _append_trace(saved, at, "error", str(exc)[:220], stale_data=False)
                except Exception:
                    log.exception("Could not record a monitor failure")
    return posted
