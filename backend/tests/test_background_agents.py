"""Background companion agents: standing research watches, job watcher, quiet hours,
cooldowns, retry/backoff, stale-data provenance, restart deduplication and owner isolation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os

from fastapi.testclient import TestClient
import pytest

from quantara import monitors, routine_settings, timeline
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.schemas import Bar, Dataset, Portfolio, Transaction

ALICE, BOB = "alice", "bob"
# 2025-03-05 14:00 UTC is 09:00 America/Toronto (outside default 22:00-07:00 quiet hours).
DAYTIME = datetime(2025, 3, 5, 14, 0, tzinfo=timezone.utc)
# 2025-03-06 04:00 UTC is 23:00 America/Toronto (inside default 22:00-07:00 quiet hours).
QUIET_NIGHT = datetime(2025, 3, 6, 4, 0, tzinfo=timezone.utc)
AFTER_QUIET = datetime(2025, 3, 6, 13, 0, tzinfo=timezone.utc)


def make_store(db_path):
    store = Store("sqlite:///" + str(db_path))
    for name in (ALICE, BOB):
        try:
            store.get("user", "user:" + name, "system")
        except KeyError:
            store.create("user", "system", {"username": name}, "user:" + name)
    return store


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "bg_agents.db"


@pytest.fixture
def store(db_path):
    return make_store(db_path)


def save_dataset(store, owner, name, latest_day, prices=None, fixture=False):
    prices = prices or {"AAPL": 200.0, "MSFT": 400.0}
    bars = []
    for offset in (2, 1, 0):
        ts = latest_day - timedelta(days=offset)
        for sym, px in prices.items():
            bars.append(
                Bar(
                    timestamp=ts,
                    symbol=sym,
                    open=px,
                    high=px,
                    low=px,
                    close=px,
                    volume=1000,
                )
            )
    ds = Dataset(
        name=name,
        source="fixture:test" if fixture else "yahoo:1d",
        coverage="synthetic",
        fixture=fixture,
        bars=bars,
    )
    return store.create("dataset", owner, ds.model_dump(mode="json"))["id"]


def save_portfolio(store, owner, name, trades):
    txs = [
        Transaction(
            external_id="dep-1",
            timestamp=datetime(2025, 1, 1, 15, 0, tzinfo=timezone.utc),
            type="deposit",
            amount=10000.0,
        )
    ]
    for i, (sym, qty, price) in enumerate(trades, start=1):
        txs.append(
            Transaction(
                external_id=f"buy-{i}",
                timestamp=datetime(2025, 1, 1 + i, 15, 0, tzinfo=timezone.utc),
                type="buy",
                symbol=sym,
                quantity=qty,
                price=price,
                amount=qty * price,
            )
        )
    pf = Portfolio(name=name, currency="USD", transactions=txs)
    return store.create("portfolio", owner, pf.model_dump(mode="json"))["id"]


def save_job(store, owner, operation, status, *, updated_at, error=None, result=None):
    return store.create(
        "job",
        owner,
        {
            "operation": operation,
            "arguments": {},
            "status": status,
            "progress": 1.0 if status == "completed" else 0.0,
            "message": status,
            "created_at": updated_at.isoformat(),
            "updated_at": updated_at.isoformat(),
            "result": result,
            "error": error,
            "details": {},
        },
    )["id"]


def alerts(store, owner=ALICE):
    return [
        e
        for e in timeline.page(store, owner, limit=100)["entries"]
        if e["key"].startswith("monitor:")
    ]


# --- 1. Dataset freshness + stale-data provenance + no alert if unchanged ----------------


def test_dataset_freshness_alerts_on_stale_and_stays_quiet_if_unchanged(store, db_path):
    fresh_id = save_dataset(store, ALICE, "Fresh US", DAYTIME)
    stale_id = save_dataset(store, ALICE, "Stale US", DAYTIME - timedelta(days=6))

    fresh_mon = monitors.create_monitor(
        store, ALICE, "Freshness OK", "dataset_freshness", fresh_id, threshold=5
    )
    stale_mon = monitors.create_monitor(
        store, ALICE, "Stale feed watch", "dataset_freshness", stale_id, threshold=3
    )

    assert monitors.tick(store, DAYTIME) == 1
    entries = alerts(store, ALICE)
    assert len(entries) == 1
    entry = entries[0]
    assert f"[dataset:{stale_id}]" in entry["content"]
    assert entry["meta"]["stale_data"] is True
    assert entry["meta"]["as_of"] == DAYTIME.isoformat()
    assert entry["meta"]["suggested_actions"][0]["tool"] == "market"

    saved_fresh = store.get("monitor", fresh_mon["id"], ALICE)
    assert saved_fresh["status"] == "Watching"
    assert saved_fresh["stale_data"] is False
    assert saved_fresh["next_check_at"] is not None

    # No alert if unchanged: even after schedule + cooldown + simulated restart!
    restarted = make_store(db_path)
    assert monitors.tick(restarted, DAYTIME + timedelta(days=2)) == 0
    assert len(alerts(restarted, ALICE)) == 1
    trace = restarted.get("monitor", stale_mon["id"], ALICE)["trace"]
    assert trace[-1]["outcome"] == "unchanged"


# --- 2. Portfolio concentration + stale valuation flag + non-executing follow-up ---------


def test_portfolio_concentration_flags_stale_basis_and_suggests_read_only_study(store):
    # Latest close is 15 days old -> valuation must carry stale_data=True.
    save_dataset(
        store,
        ALICE,
        "Old Closes",
        DAYTIME - timedelta(days=15),
        prices={"AAPL": 200.0, "MSFT": 100.0},
    )
    pf_id = save_portfolio(store, ALICE, "Core Research", [("AAPL", 30, 200.0), ("MSFT", 10, 100.0)])
    mon = monitors.create_monitor(
        store,
        ALICE,
        "Single-name concentration",
        "portfolio_concentration",
        portfolio_id=pf_id,
        threshold=50,
    )
    assert monitors.tick(store, DAYTIME) == 1
    [entry] = alerts(store, ALICE)
    assert f"[portfolio:{pf_id}]" in entry["content"]
    assert "AAPL" in entry["content"]
    assert entry["meta"]["stale_data"] is True
    assert len(entry["meta"]["suggested_actions"]) >= 1
    assert store.get("monitor", mon["id"], ALICE)["stale_data"] is True


# --- 3. Research job / experiment watcher ------------------------------------------------


def test_job_watcher_reports_failed_and_completed_studies_and_deduplicates_across_restarts(store, db_path):
    save_job(store, ALICE, "backtest", "failed", updated_at=DAYTIME - timedelta(minutes=10), error="No overlapping bars")
    save_job(
        store,
        ALICE,
        "backtest",
        "completed",
        updated_at=DAYTIME - timedelta(minutes=5),
        result={"id": "bt-42"},
    )
    mon = monitors.create_monitor(
        store, ALICE, "Experiment watcher", "job_watcher", threshold=7, cooldown_minutes=0
    )

    assert monitors.tick(store, DAYTIME) == 1
    [first] = alerts(store, ALICE)
    assert "No overlapping bars" in first["content"]
    assert "[backtest:bt-42]" in first["content"]
    assert first["meta"]["suggested_actions"]

    # Restart + later tick with nothing new -> zero new alerts.
    restarted = make_store(db_path)
    assert monitors.tick(restarted, DAYTIME + timedelta(hours=2)) == 0
    assert len(alerts(restarted, ALICE)) == 1

    # A new failed simulation arrives -> wakes once and summarizes the change.
    save_job(restarted, ALICE, "paper_poll", "failed", updated_at=DAYTIME + timedelta(hours=3), error="Feed gap")
    assert monitors.tick(restarted, DAYTIME + timedelta(hours=4)) == 1
    assert len(alerts(restarted, ALICE)) == 2
    assert "Feed gap" in alerts(restarted, ALICE)[-1]["content"]
    assert len(restarted.get("monitor", mon["id"], ALICE)["trace"]) >= 3


# --- 4. Quiet hours, cooldowns and silent notification mode ------------------------------


def test_quiet_hours_defers_scheduled_alert_until_window_ends_while_manual_runs_now(store):
    routine_settings.update(
        store,
        ALICE,
        {"timezone": "America/Toronto", "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"}},
    )
    stale_id = save_dataset(store, ALICE, "Night Watch Data", QUIET_NIGHT - timedelta(days=5))
    mon = monitors.create_monitor(
        store,
        ALICE,
        "Quiet-hours freshness",
        "dataset_freshness",
        stale_id,
        threshold=3,
        respect_quiet_hours=True,
    )

    # Scheduled tick during quiet hours -> deferred, zero timeline posts.
    assert monitors.tick(store, QUIET_NIGHT) == 0
    assert alerts(store, ALICE) == []
    saved = store.get("monitor", mon["id"], ALICE)
    assert saved["trace"][-1]["outcome"] == "quiet_hours"

    # Once quiet hours end, the scheduled tick delivers the deferred alert.
    assert monitors.tick(store, AFTER_QUIET) == 1
    assert len(alerts(store, ALICE)) == 1


def test_silent_notify_mode_records_trace_without_posting_to_timeline(store):
    stale_id = save_dataset(store, ALICE, "Silent Data", DAYTIME - timedelta(days=5))
    mon = monitors.create_monitor(
        store, ALICE, "Silent watch", "dataset_freshness", stale_id, threshold=3, notify_mode="silent"
    )
    assert monitors.tick(store, DAYTIME) == 0
    assert alerts(store, ALICE) == []
    saved = store.get("monitor", mon["id"], ALICE)
    assert saved["status"] == "Triggered"
    assert saved["trace"][-1]["outcome"] == "silent"


def test_cooldown_suppresses_repeat_alerts_even_when_state_changes(store):
    save_job(store, ALICE, "backtest", "failed", updated_at=DAYTIME, error="Err 1")
    monitors.create_monitor(
        store, ALICE, "Cooldown watcher", "job_watcher", threshold=7, schedule_minutes=60, cooldown_minutes=240
    )
    assert monitors.tick(store, DAYTIME) == 1
    save_job(store, ALICE, "backtest", "failed", updated_at=DAYTIME + timedelta(hours=1), error="Err 2")
    # 2h later: state changed, schedule elapsed, but still within 4h cooldown -> suppressed.
    assert monitors.tick(store, DAYTIME + timedelta(hours=2)) == 0
    assert len(alerts(store, ALICE)) == 1
    # 5h later: past cooldown -> alerts cleanly.
    assert monitors.tick(store, DAYTIME + timedelta(hours=5)) == 1
    assert len(alerts(store, ALICE)) == 2


# --- 5. Retry / exponential backoff on failure -------------------------------------------


def test_failing_monitor_backs_off_exponentially_and_recovers_on_edit(store):
    ds_id = save_dataset(store, ALICE, "Vanishing Data", DAYTIME - timedelta(days=5))
    mon = monitors.create_monitor(
        store, ALICE, "Backoff test", "dataset_freshness", ds_id, threshold=3, schedule_minutes=5
    )
    store.delete("dataset", ds_id, ALICE)

    # First failure -> retry_count=1, next_retry_at = +5m
    assert monitors.tick(store, DAYTIME) == 0
    s1 = store.get("monitor", mon["id"], ALICE)
    assert s1["status"] == "Unavailable" and s1["retry_count"] == 1
    assert s1["trace"][-1]["outcome"] == "error"

    # 2 minutes later -> skipped due to backoff (retry_count unchanged).
    assert monitors.tick(store, DAYTIME + timedelta(minutes=2)) == 0
    assert store.get("monitor", mon["id"], ALICE)["retry_count"] == 1

    # 6 minutes later -> second failure -> retry_count=2, backoff grows to 15m.
    assert monitors.tick(store, DAYTIME + timedelta(minutes=6)) == 0
    s2 = store.get("monitor", mon["id"], ALICE)
    assert s2["retry_count"] == 2
    assert datetime.fromisoformat(s2["next_retry_at"]) == DAYTIME + timedelta(minutes=21)

    # Editing to a valid dataset resets backoff cleanly.
    new_ds = save_dataset(store, ALICE, "Recovered Data", DAYTIME - timedelta(days=5))
    updated = monitors.update_monitor(store, ALICE, mon["id"], {"dataset_id": new_ds})
    assert updated["retry_count"] == 0 and updated["next_retry_at"] is None and updated["status"] == "Watching"


# --- 6. Owner isolation + HTTP end-to-end ------------------------------------------------


def test_owner_isolation_for_research_watches_and_job_watcher(store):
    alice_ds = save_dataset(store, ALICE, "Alice Data", DAYTIME - timedelta(days=10))
    alice_pf = save_portfolio(store, ALICE, "Alice Pf", [("AAPL", 10, 200.0)])
    save_job(store, ALICE, "backtest", "failed", updated_at=DAYTIME, error="Alice secret error")

    with pytest.raises(ValueError, match="Dataset not found"):
        monitors.create_monitor(store, BOB, "Steal ds", "dataset_freshness", alice_ds, threshold=3)
    with pytest.raises(ValueError, match="Portfolio not found"):
        monitors.create_monitor(store, BOB, "Steal pf", "portfolio_concentration", portfolio_id=alice_pf, threshold=30)

    bob_watcher = monitors.create_monitor(store, BOB, "Bob watcher", "job_watcher", threshold=7)
    assert monitors.tick(store, DAYTIME) == 0
    assert alerts(store, BOB) == []
    assert store.get("monitor", bob_watcher["id"], BOB)["status"] == "Watching"


def test_background_agent_http_crud_edit_and_check_end_to_end(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "api.db"))
    with TestClient(create_app(config)) as client:
        client.post(
            "/api/v1/auth/login",
            json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]},
        ).raise_for_status()
        store = client.app.state.store
        ds_id = save_dataset(store, "demo", "Stale Fixture", datetime.now(timezone.utc) - timedelta(days=10))

        created = client.post(
            "/api/v1/companion/monitors",
            json={
                "name": "Freshness agent",
                "kind": "dataset_freshness",
                "dataset_id": ds_id,
                "threshold": 3,
                "schedule_minutes": 120,
                "cooldown_minutes": 720,
                "notify_mode": "timeline",
                "respect_quiet_hours": True,
            },
        )
        assert created.status_code == 200
        body = created.json()
        assert body["schedule_minutes"] == 120
        assert body["cooldown_minutes"] == 720
        assert body["notify_mode"] == "timeline"

        checked = client.post(f"/api/v1/companion/monitors/{body['id']}/check")
        assert checked.status_code == 200
        res = checked.json()
        assert res["entry"] is not None
        assert res["monitor"]["stale_data"] is True
        assert len(res["monitor"]["trace"]) == 1

        edited = client.put(
            f"/api/v1/companion/monitors/{body['id']}",
            json={"notify_mode": "silent", "schedule_minutes": 360, "enabled": False},
        )
        assert edited.status_code == 200
        assert edited.json()["notify_mode"] == "silent"
        assert edited.json()["status"] == "Paused"
