"""Standing statistical monitors: evaluated on the tick, quiet unless the condition holds."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from quantara import monitors, timeline
from quantara.db import Store
from quantara.schemas import Bar, Dataset

ALICE, BOB = "alice", "bob"
NOON = datetime(2025, 3, 5, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    db = Store("sqlite:///" + str(tmp_path / "monitors.db"))
    for name in (ALICE, BOB):
        db.create("user", "system", {"username": name}, "user:" + name)
    return db


def dataset_from_prices(prices):
    length = len(next(iter(prices.values())))
    days = pd.bdate_range("2023-01-02", periods=length, tz="UTC")
    bars = [
        Bar(
            timestamp=day.to_pydatetime(),
            symbol=symbol,
            open=float(values[i]),
            high=float(values[i]),
            low=float(values[i]),
            close=float(values[i]),
            volume=1000,
        )
        for symbol, values in prices.items()
        for i, day in enumerate(days)
    ]
    return Dataset(name="synthetic", source="test:monitors", coverage="synthetic", bars=bars)


def prices_from_returns(returns, start=100.0):
    return start * np.r_[1.0, np.cumprod(1 + np.asarray(returns, dtype=float))]


def returns_dataset(columns):
    return dataset_from_prices({s: prices_from_returns(r) for s, r in columns.items()})


def save(store, data, owner=ALICE):
    return store.create("dataset", owner, data.model_dump(mode="json"))["id"]


def correlated(high=True):
    """HELDA/HELDB/TWIN move together; LOWCORR is independent. ``high=False`` makes all independent."""
    rng = np.random.default_rng(7)
    n = 160
    factor = rng.normal(0.0004, 0.01, n)
    if not high:
        return returns_dataset({s: rng.normal(0.0003, 0.01, n) for s in ("HELDA", "HELDB", "TWIN", "LOWCORR")})
    return returns_dataset(
        {
            "HELDA": factor + rng.normal(0, 0.002, n),
            "HELDB": factor + rng.normal(0, 0.002, n),
            "TWIN": factor + rng.normal(0, 0.003, n),
            "LOWCORR": rng.normal(0.0003, 0.01, n),
        }
    )


def volatility(loud_last=True):
    """Calm for 160 days, then 20 loud days; or the reverse."""
    rng = np.random.default_rng(3)
    quiet, loud = 160, 20
    scale = np.r_[np.full(quiet, 0.004), np.full(loud, 0.03)]
    if not loud_last:
        scale = scale[::-1]
    factor = rng.normal(0, 1, quiet + loud) * scale
    return returns_dataset(
        {"UP": factor + rng.normal(0, 0.001, quiet + loud), "DOWN": factor * 0.9 + rng.normal(0, 0.001, quiet + loud)}
    )


def pair(stretch=3.0):
    rng = np.random.default_rng(11)
    n = 300
    base = np.cumsum(rng.normal(0.0002, 0.01, n))
    noise = np.zeros(n)
    for t in range(1, n):
        noise[t] = 0.6 * noise[t - 1] + rng.normal(0, 0.01)
    noise[-1] = stretch * noise[:-1].std()
    log_b = 4.0 + base
    log_a = 0.3 + log_b + noise
    return dataset_from_prices({"AAA": np.exp(log_a), "BBB": np.exp(log_b)})


def alerts(store, owner=ALICE):
    return [e for e in timeline.page(store, owner, limit=100)["entries"] if e["key"].startswith("monitor:")]


def make(store, kind, data, threshold, symbols=None, owner=ALICE, **kwargs):
    return monitors.create_monitor(
        store, owner, "My monitor", kind, save(store, data, owner), threshold, symbols, **kwargs
    )


# --- create / list / update / delete ------------------------------------------------------


def test_create_stores_the_documented_shape(store):
    dataset = save(store, correlated())
    saved = monitors.create_monitor(
        store, ALICE, " Core correlation ", "correlation_threshold", dataset, 0.8, ["helda", "HELDB"]
    )
    assert saved["name"] == "Core correlation"
    assert saved["kind"] == "correlation_threshold"
    assert saved["dataset_id"] == dataset
    assert saved["threshold"] == 0.8
    assert saved["symbols"] == ["HELDA", "HELDB"]
    assert saved["enabled"] is True and saved["status"] == "Watching"
    assert saved["last_checked_at"] is None
    assert saved["last_triggered_at"] is None
    assert saved["last_period"] is None
    assert monitors.list_monitors(store, ALICE) == [saved]
    assert monitors.list_monitors(store, BOB) == []


def test_defaults_and_disabled_creation(store):
    dataset = save(store, volatility())
    vol = monitors.create_monitor(store, ALICE, "Vol", "volatility_regime", dataset)
    assert vol["threshold"] == 75.0 and vol["symbols"] is None
    both = save(store, pair())
    z = monitors.create_monitor(store, ALICE, "Pair", "cointegration_zscore", both, None, ["AAA", "BBB"], enabled=False)
    assert z["threshold"] == 2.0
    assert z["enabled"] is False and z["status"] == "Paused"


@pytest.mark.parametrize(
    "kind, threshold, symbols",
    [
        ("nonsense", 0.5, None),
        ("correlation_threshold", None, None),  # no default for correlation
        ("correlation_threshold", 0, None),
        ("correlation_threshold", 1.1, None),
        ("correlation_threshold", "high", None),
        ("correlation_threshold", 0.5, ["HELDA"]),
        ("volatility_regime", 0, None),
        ("volatility_regime", 100.5, None),
        ("volatility_regime", float("nan"), None),
        ("cointegration_zscore", 2.0, None),
        ("cointegration_zscore", 2.0, ["HELDA"]),
        ("cointegration_zscore", 2.0, ["HELDA", "HELDA"]),
        ("cointegration_zscore", 2.0, ["HELDA", "HELDB", "TWIN"]),
        ("cointegration_zscore", -1, ["HELDA", "HELDB"]),
        ("volatility_regime", 50, ["MISSING"]),
    ],
)
def test_invalid_monitors_are_rejected(store, kind, threshold, symbols):
    dataset = save(store, correlated())
    with pytest.raises(ValueError):
        monitors.create_monitor(store, ALICE, "Bad", kind, dataset, threshold, symbols)
    assert monitors.list_monitors(store, ALICE) == []


def test_a_dataset_must_belong_to_the_owner_and_a_name_is_required(store):
    mine = save(store, correlated())
    with pytest.raises(ValueError, match="Dataset not found"):
        monitors.create_monitor(store, BOB, "X", "volatility_regime", mine)
    with pytest.raises(ValueError, match="Dataset not found"):
        monitors.create_monitor(store, ALICE, "X", "volatility_regime", "missing")
    with pytest.raises(ValueError, match="name"):
        monitors.create_monitor(store, ALICE, "  ", "volatility_regime", mine)


def test_update_changes_fields_validates_and_keeps_the_kind(store):
    monitor = make(store, "correlation_threshold", correlated(), 0.8, ["HELDA", "HELDB"])
    updated = monitors.update_monitor(
        store, ALICE, monitor["id"], {"name": "Renamed", "threshold": 0.5, "symbols": ["HELDA", "TWIN"]}
    )
    assert (updated["name"], updated["threshold"], updated["symbols"]) == ("Renamed", 0.5, ["HELDA", "TWIN"])
    paused = monitors.update_monitor(store, ALICE, monitor["id"], {"enabled": False})
    assert paused["enabled"] is False and paused["status"] == "Paused"
    resumed = monitors.update_monitor(store, ALICE, monitor["id"], {"enabled": True})
    assert resumed["status"] == "Watching"
    for bad in ({"kind": "volatility_regime"}, {"id": "x"}, {"last_period": "2025-01-01"}):
        with pytest.raises(ValueError, match="Cannot change"):
            monitors.update_monitor(store, ALICE, monitor["id"], bad)
    for bad in ({"threshold": 2}, {"symbols": ["HELDA"]}, {"name": ""}, {"dataset_id": "missing"}):
        with pytest.raises(ValueError):
            monitors.update_monitor(store, ALICE, monitor["id"], bad)
    assert store.get("monitor", monitor["id"], ALICE)["threshold"] == 0.5  # failed updates change nothing


def test_delete_removes_the_monitor(store):
    monitor = make(store, "volatility_regime", volatility(), 75)
    monitors.delete_monitor(store, ALICE, monitor["id"])
    assert monitors.list_monitors(store, ALICE) == []
    with pytest.raises(KeyError):
        monitors.delete_monitor(store, ALICE, monitor["id"])


def test_monitors_are_isolated_between_accounts(store):
    mine = make(store, "volatility_regime", volatility(), 75, owner=ALICE)
    other = make(store, "volatility_regime", volatility(), 75, owner=BOB)
    assert [m["id"] for m in monitors.list_monitors(store, ALICE)] == [mine["id"]]
    assert [m["id"] for m in monitors.list_monitors(store, BOB)] == [other["id"]]
    for call in (
        lambda: monitors.update_monitor(store, BOB, mine["id"], {"name": "hijack"}),
        lambda: monitors.delete_monitor(store, BOB, mine["id"]),
    ):
        with pytest.raises(KeyError):
            call()
    # Reading another account's dataset is refused, and nothing is posted for either account.
    with pytest.raises(ValueError, match="dataset"):
        monitors.evaluate_monitor(store, BOB, mine, NOON)
    assert alerts(store, ALICE) == [] and alerts(store, BOB) == []
    assert monitors.tick(store, NOON) == 2
    assert [e["meta"]["monitor_id"] for e in alerts(store, ALICE)] == [mine["id"]]
    assert [e["meta"]["monitor_id"] for e in alerts(store, BOB)] == [other["id"]]
    assert store.get("monitor", mine["id"], ALICE)["name"] == "My monitor"


# --- each kind triggers when the threshold is crossed, and is silent below it ----------------


def test_correlation_monitor_triggers_and_suggests_a_diversifier(store):
    monitor = make(store, "correlation_threshold", correlated(), 0.7, ["HELDA", "HELDB", "TWIN"])
    entry = monitors.evaluate_monitor(store, ALICE, monitor, NOON)
    assert entry["role"] == "watch"
    assert entry["key"] == f"monitor:{monitor['id']}:2025-03-05"
    assert entry["created_at"] == NOON.isoformat()
    meta = entry["meta"]
    assert meta["monitor_id"] == monitor["id"]
    assert meta["monitor_kind"] == "correlation_threshold"
    assert meta["metric_value"] >= 0.9 and meta["threshold"] == 0.7
    assert meta["as_of"] == NOON.isoformat()
    assert "average pairwise correlation" in entry["content"]
    assert f"{meta['metric_value']:.2f}" in entry["content"]
    # The diversifier comes from the dataset's other symbols; the monitor's own basket is excluded.
    assert meta["diversifier"]["symbols"] == ["LOWCORR"]
    assert meta["diversifier"]["kind"] == "diversifier"
    assert "LOWCORR" in entry["content"] and "Worth a look" in entry["content"]
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["status"] == "Triggered"
    assert saved["last_checked_at"] == NOON.isoformat()
    assert saved["last_triggered_at"] == NOON.isoformat()
    assert saved["last_period"] == "2025-03-05"
    assert saved["last_value"] == meta["metric_value"]


def test_correlation_monitor_without_a_diversifier_still_alerts(store):
    # Every dataset symbol is in the basket, so there is nothing to suggest.
    monitor = make(store, "correlation_threshold", correlated(), 0.1, None)
    entry = monitors.evaluate_monitor(store, ALICE, monitor, NOON)
    assert entry and "diversifier" not in entry["meta"]
    assert "Worth a look" not in entry["content"]


def test_correlation_monitor_is_silent_below_the_threshold(store):
    monitor = make(store, "correlation_threshold", correlated(high=False), 0.8)
    assert monitors.evaluate_monitor(store, ALICE, monitor, NOON) is None
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["status"] == "Watching"
    assert saved["last_checked_at"] == NOON.isoformat()
    assert saved["last_value"] < 0.8
    assert saved["last_triggered_at"] is None and saved["last_period"] is None
    assert alerts(store) == []


def test_volatility_monitor_triggers_when_the_regime_is_elevated(store):
    monitor = make(store, "volatility_regime", volatility(loud_last=True), 75)
    entry = monitors.evaluate_monitor(store, ALICE, monitor, NOON)
    assert entry["meta"]["monitor_kind"] == "volatility_regime"
    assert entry["meta"]["metric_value"] >= 75
    assert "percentile" in entry["content"] and "annualized" in entry["content"]


def test_volatility_monitor_is_silent_when_volatility_is_low(store):
    monitor = make(store, "volatility_regime", volatility(loud_last=False), 75)
    assert monitors.evaluate_monitor(store, ALICE, monitor, NOON) is None
    assert store.get("monitor", monitor["id"], ALICE)["last_value"] < 75


def test_cointegration_monitor_triggers_on_a_stretched_spread(store):
    monitor = make(store, "cointegration_zscore", pair(3.0), 2.0, ["AAA", "BBB"])
    entry = monitors.evaluate_monitor(store, ALICE, monitor, NOON)
    assert entry["meta"]["monitor_kind"] == "cointegration_zscore"
    assert abs(entry["meta"]["metric_value"]) >= 2.0
    assert "AAA/BBB" in entry["content"] and "standard deviations above" in entry["content"]


def test_cointegration_monitor_triggers_on_a_negative_stretch_and_is_silent_when_calm(store):
    below = make(store, "cointegration_zscore", pair(-3.0), 2.0, ["AAA", "BBB"])
    entry = monitors.evaluate_monitor(store, ALICE, below, NOON)
    assert entry["meta"]["metric_value"] <= -2.0
    assert "standard deviations below" in entry["content"]
    calm = make(store, "cointegration_zscore", pair(0.0), 2.0, ["AAA", "BBB"])
    assert monitors.evaluate_monitor(store, ALICE, calm, NOON) is None


# --- once per day -------------------------------------------------------------------------


def test_an_alert_is_posted_once_per_utc_day_across_repeated_ticks(store):
    monitor = make(store, "volatility_regime", volatility(), 75)
    assert monitors.tick(store, NOON, min_interval=timedelta(0)) == 1
    assert monitors.tick(store, NOON, min_interval=timedelta(0)) == 0
    assert monitors.tick(store, NOON + timedelta(hours=6), min_interval=timedelta(0)) == 0
    assert len(alerts(store)) == 1
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["status"] == "Triggered"  # still true, still quiet
    assert saved["last_checked_at"] == (NOON + timedelta(hours=6)).isoformat()
    assert saved["last_triggered_at"] == NOON.isoformat()
    # The next UTC day reports again, under its own key.
    assert monitors.tick(store, NOON + timedelta(days=1), min_interval=timedelta(0)) == 1
    assert [e["key"] for e in alerts(store)] == [
        f"monitor:{monitor['id']}:2025-03-05",
        f"monitor:{monitor['id']}:2025-03-06",
    ]


def test_a_second_scheduler_cannot_duplicate_the_alert(store):
    monitor = make(store, "volatility_regime", volatility(), 75)
    stale = dict(monitor)  # a worker holding the monitor before the other one saved its period
    assert monitors.evaluate_monitor(store, ALICE, monitor, NOON)
    assert monitors.evaluate_monitor(store, ALICE, stale, NOON) is None
    assert len(alerts(store)) == 1


def test_naive_times_are_read_as_utc(store):
    make(store, "volatility_regime", volatility(), 75)
    assert monitors.tick(store, datetime(2025, 3, 5, 23, 59)) == 1
    assert alerts(store)[0]["key"].endswith(":2025-03-05")


def test_a_recently_checked_monitor_is_skipped_by_the_tick(store):
    monitor = make(store, "volatility_regime", volatility(loud_last=False), 75)
    monitors.tick(store, NOON)
    # Make it trigger; within the minimum interval the tick does not even look.
    monitors.update_monitor(store, ALICE, monitor["id"], {"threshold": 1})
    assert monitors.tick(store, NOON + timedelta(minutes=1)) == 0
    assert monitors.tick(store, NOON + monitors.MIN_CHECK_INTERVAL) == 1


# --- tick ---------------------------------------------------------------------------------


def test_tick_only_evaluates_enabled_monitors(store):
    make(store, "volatility_regime", volatility(), 75, enabled=False)
    assert monitors.tick(store, NOON) == 0
    assert alerts(store) == []
    [saved] = monitors.list_monitors(store, ALICE)
    assert saved["last_checked_at"] is None


def test_one_failing_monitor_does_not_stop_the_others(store):
    broken = make(store, "correlation_threshold", correlated(), 0.7, ["HELDA", "HELDB"])
    good = make(store, "volatility_regime", volatility(), 75)
    store.delete("dataset", broken["dataset_id"], ALICE)  # its data disappears
    assert monitors.tick(store, NOON) == 1
    failed = store.get("monitor", broken["id"], ALICE)
    assert failed["status"] == "Unavailable"
    assert failed["last_checked_at"] == NOON.isoformat()
    assert "dataset" in failed["last_error"]
    assert store.get("monitor", good["id"], ALICE)["status"] == "Triggered"
    assert [e["meta"]["monitor_id"] for e in alerts(store)] == [good["id"]]
    # The failure clears once the monitor can be evaluated again.
    fixed = monitors.update_monitor(
        store, ALICE, broken["id"], {"dataset_id": save(store, correlated())}
    )
    assert fixed["status"] == "Watching" and fixed["last_error"] is None
    assert monitors.tick(store, NOON + timedelta(hours=1)) == 1


def test_a_dataset_too_short_for_the_statistic_is_unavailable_not_fatal(store):
    rng = np.random.default_rng(1)
    tiny = returns_dataset({"A": rng.normal(0, 0.01, 3), "B": rng.normal(0, 0.01, 3)})
    short = make(store, "correlation_threshold", tiny, 0.5)
    good = make(store, "volatility_regime", volatility(), 75)
    assert monitors.tick(store, NOON) == 1
    assert store.get("monitor", short["id"], ALICE)["status"] == "Unavailable"
    assert store.get("monitor", good["id"], ALICE)["status"] == "Triggered"


def test_a_failure_in_one_account_does_not_block_another(store, monkeypatch):
    make(store, "volatility_regime", volatility(), 75, owner=ALICE)
    make(store, "volatility_regime", volatility(), 75, owner=BOB)
    real = store.list

    def flaky(kind, owner):
        if kind == "monitor" and owner == ALICE:
            raise RuntimeError("database hiccup")
        return real(kind, owner)

    monkeypatch.setattr(store, "list", flaky)
    assert monitors.tick(store, NOON) == 1
    monkeypatch.undo()
    assert alerts(store, ALICE) == [] and len(alerts(store, BOB)) == 1


def test_tick_defaults_to_now(store):
    make(store, "volatility_regime", volatility(), 75)
    assert monitors.tick(store) == 1
    [entry] = alerts(store)
    assert entry["meta"]["as_of"][:10] == datetime.now(timezone.utc).date().isoformat()
