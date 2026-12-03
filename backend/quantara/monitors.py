"""Standing statistical monitors.

A monitor is a user-defined watch on a statistic of a recorded dataset: average
correlation, volatility regime or a cointegrated pair's spread. The scheduler tick
evaluates each enabled monitor with the exact functions in ``quant_stats`` and, when
its condition holds, posts one ``watch`` entry to the timeline per UTC day.
Figures come from Python arithmetic over recorded bars; no model is involved, and a
message is a statistical observation, never a trade call.

Monitor record (the dict the functions return also carries ``id``)::

    name, kind      kind is "correlation_threshold" | "volatility_regime" | "cointegration_zscore"
    dataset_id      the recorded dataset it reads
    threshold       correlation in (0, 1]; volatility percentile in (0, 100]; |z| > 0
    symbols         list of tickers, or None for every symbol in the dataset
    enabled         tick only evaluates enabled monitors
    status          "Watching" | "Triggered" | "Paused" | "Unavailable"
    last_checked_at, last_triggered_at, last_period (UTC date of the last alert), last_value
    last_error      why the last check failed, else None
    created_at
"""

from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select

from . import timeline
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

KINDS = ("correlation_threshold", "volatility_regime", "cointegration_zscore")
DEFAULT_THRESHOLDS = {"volatility_regime": 75.0, "cointegration_zscore": 2.0}
THRESHOLD_LABELS = {
    "correlation_threshold": "average correlation between 0 and 1",
    "volatility_regime": "volatility percentile between 0 and 100",
    "cointegration_zscore": "z-score above 0",
}
EDITABLE = ("name", "threshold", "symbols", "enabled", "dataset_id")
# The tick runs every minute but datasets change rarely; skip a monitor checked this recently.
MIN_CHECK_INTERVAL = timedelta(minutes=5)


def _aware(at):
    at = at or datetime.now(timezone.utc)
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(
        timezone.utc
    )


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
    }[kind]
    if not ok or value != value or value == float("inf"):
        raise ValueError(f"The threshold must be {THRESHOLD_LABELS[kind]}")
    return value


def _symbols(kind, symbols):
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


def _check(store, owner, kind, dataset_id, threshold, symbols):
    """Validated ``(threshold, symbols)``; the dataset must exist for this owner."""
    if kind not in KINDS:
        raise ValueError(f"Unsupported monitor kind {kind!r}; use one of " + ", ".join(KINDS))
    threshold = _threshold(kind, threshold)
    symbols = _symbols(kind, symbols)
    try:
        record = store.get("dataset", dataset_id, owner)
    except KeyError:
        raise ValueError("Dataset not found") from None
    if symbols:
        available = {bar["symbol"] for bar in record["bars"]}
        missing = [s for s in symbols if s not in available]
        if missing:
            raise ValueError("The dataset has no data for " + ", ".join(missing))
    return threshold, symbols


def create_monitor(
    store, owner, name, kind, dataset_id, threshold=None, symbols=None, enabled=True
):
    name = _name(name)
    threshold, symbols = _check(store, owner, kind, dataset_id, threshold, symbols)
    enabled = bool(enabled)
    return store.create(
        "monitor",
        owner,
        {
            "name": name,
            "kind": kind,
            "dataset_id": dataset_id,
            "threshold": threshold,
            "symbols": symbols,
            "enabled": enabled,
            "status": "Watching" if enabled else "Paused",
            "last_checked_at": None,
            "last_triggered_at": None,
            "last_period": None,
            "last_value": None,
            "last_error": None,
            "created_at": now(),
        },
    )


def list_monitors(store, owner):
    return store.list("monitor", owner)


def update_monitor(store, owner, identifier, updates):
    """Change name, threshold, symbols, enabled or dataset_id; kind is fixed."""
    unknown = sorted(set(updates) - set(EDITABLE))
    if unknown:
        raise ValueError("Cannot change " + ", ".join(unknown))
    with store.edit("monitor", identifier, owner) as saved:
        merged = {**saved, **updates}
        if "name" in updates:
            merged["name"] = _name(updates["name"])
        merged["threshold"], merged["symbols"] = _check(
            store,
            owner,
            saved["kind"],
            merged["dataset_id"],
            merged["threshold"],
            merged["symbols"],
        )
        merged["enabled"] = bool(merged["enabled"])
        if merged["enabled"] != saved["enabled"] or any(
            merged[k] != saved[k] for k in ("threshold", "symbols", "dataset_id")
        ):
            merged["status"] = "Watching" if merged["enabled"] else "Paused"
            merged["last_error"] = None
        saved.update(merged)
    return store.get("monitor", identifier, owner)


def delete_monitor(store, owner, identifier):
    store.delete("monitor", identifier, owner)


# --- evaluation ---------------------------------------------------------------------


def _dataset(store, owner, dataset_id):
    try:
        record = store.get("dataset", dataset_id, owner)
    except KeyError:
        raise ValueError("The monitor's dataset is no longer available") from None
    return DatasetView.model_validate(record)


def _metric(monitor, dataset):
    """The monitored figure, whether it triggers and the statistic's own result."""
    kind, threshold, symbols = monitor["kind"], monitor["threshold"], monitor["symbols"]
    if kind == "correlation_threshold":
        result = covariance_analysis(dataset, symbols)
        value = float(result["average_correlation"])
        return value, value >= threshold, result
    if kind == "volatility_regime":
        result = regime_analysis(dataset, symbols)
        value = float(result["vol_percentile"])
        return value, value >= threshold, result
    result = cointegration_analysis(dataset, symbols[0], symbols[1])
    value = float(result["current_zscore"])
    return value, abs(value) >= threshold, result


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


def _data_date(dataset):
    return max(bar.timestamp for bar in dataset.bars).date().isoformat()


def _message(monitor, value, dataset, result, idea):
    threshold = monitor["threshold"]
    through = f"(data through {_data_date(dataset)})"
    name = monitor["name"]
    if monitor["kind"] == "correlation_threshold":
        text = (
            f"{name}: average pairwise correlation across {', '.join(result['symbols'])} "
            f"is {value:.2f}, at or above your {threshold:g} threshold {through}. "
            "Holdings that move together add less diversification."
        )
        if idea:
            text += f" Worth a look: {idea['summary']}"
        return text
    if monitor["kind"] == "volatility_regime":
        return (
            f"{name}: current volatility is {result['current_vol'] * 100:.1f}% annualized, "
            f"at the {value:.0f}th percentile of its own history, at or above your "
            f"{threshold:g}th percentile threshold {through}."
        )
    side = "above" if value > 0 else "below"
    return (
        f"{name}: the {result['symbol_a']}/{result['symbol_b']} spread is "
        f"{abs(value):.2f} standard deviations {side} its mean, beyond your "
        f"{threshold:g} threshold {through}."
    )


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


def evaluate_monitor(store, owner, monitor, at):
    """Check one monitor; the posted timeline entry, or ``None`` when silent.

    Raises when the dataset cannot support the statistic; ``tick`` handles that.
    """
    at = _aware(at)
    period = at.date().isoformat()
    dataset = _dataset(store, owner, monitor["dataset_id"])
    value, triggered, result = _metric(monitor, dataset)
    key = f"monitor:{monitor['id']}:{period}"
    entry = None
    if triggered and monitor.get("last_period") != period:
        idea = (
            _diversifier(dataset, monitor, result)
            if monitor["kind"] == "correlation_threshold"
            else None
        )
        meta = {
            "monitor_id": monitor["id"],
            "monitor_kind": monitor["kind"],
            "metric_value": value,
            "threshold": monitor["threshold"],
            "as_of": at.isoformat(),
            "dataset_id": monitor["dataset_id"],
            "symbols": result.get("symbols") or [result.get("symbol_a"), result.get("symbol_b")],
            "data_through": _data_date(dataset),
        }
        if idea:
            meta["diversifier"] = idea
        entry = _post(
            store, owner, key, _message(monitor, value, dataset, result, idea), meta, at
        )
    with store.edit("monitor", monitor["id"], owner) as saved:
        saved.update(
            last_checked_at=at.isoformat(),
            last_value=value,
            last_error=None,
            status="Triggered" if triggered else "Watching",
        )
        if triggered:
            if entry:
                saved["last_triggered_at"] = at.isoformat()
            saved["last_period"] = period
    return entry


def _due(monitor, at, min_interval):
    last = monitor.get("last_checked_at")
    if not last or not min_interval:
        return True
    elapsed = at - datetime.fromisoformat(last)
    return not timedelta(0) <= elapsed < min_interval


def tick(store, at=None, min_interval=MIN_CHECK_INTERVAL):
    """Evaluate every enabled monitor of every account; the number of alerts posted.

    A monitor that fails is marked ``Unavailable`` and logged; the others still run.
    """
    at = _aware(at)
    posted = 0
    for user in store.list("user", "system"):
        owner = user["username"]
        try:
            monitors = [m for m in store.list("monitor", owner) if m["enabled"]]
        except Exception:
            log.exception("Monitors could not be listed for one account")
            continue
        for monitor in monitors:
            if not _due(monitor, at, min_interval):
                continue
            try:
                if evaluate_monitor(store, owner, monitor, at):
                    posted += 1
            except Exception as exc:
                log.warning(
                    "Monitor %s unavailable (%s)", monitor["id"], type(exc).__name__
                )
                try:
                    with store.edit("monitor", monitor["id"], owner) as saved:
                        saved.update(
                            status="Unavailable",
                            last_checked_at=at.isoformat(),
                            last_error=str(exc)[:300],
                        )
                except Exception:
                    log.exception("Could not record a monitor failure")
    return posted
