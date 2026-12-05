"""M1 scheduler and API: calendar-gated polling, idempotent ticks, crash recovery, merge safety,
feed-outage handling, the explicit breaker reset and import isolation."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from quantara import market, paper_bots, risk_gate
from quantara.api import create_app
from quantara.config import Settings
from quantara.jobs import Jobs
from quantara.schemas import RiskPolicy
from quantara.timeline import Entry

OWNER = "demo"
LAST_DAILY = "2024-01-08T14:30:00+00:00"
POLL_AT = "2024-01-09T15:00:00+00:00"  # Tuesday: the Jan 8 session has completed.


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


@pytest.fixture
def client(tmp_path):
    settings = replace(
        Settings(),
        runtime=tmp_path,
        database_url="sqlite:///" + str(tmp_path / "m1.db"),
    )
    with TestClient(create_app(settings)) as c:
        response = c.post(
            "/api/v1/auth/login",
            json={"username": OWNER, "password": os.environ["TEAM_PASSWORD"]},
        )
        assert response.status_code == 200
        yield c


def raw_fixture():
    return market.fixture().model_copy(update={"fixture": False, "source": "test:raw"})


def make_account(client, risk=False, started=True):
    """A forward account warmed up on the first three fixture sessions (Jan 2-4)."""
    fixture = raw_fixture()
    warmup = fixture.model_copy(update={"bars": fixture.bars[:9]})
    dataset = client.post(
        "/api/v1/market/import", json=warmup.model_dump(mode="json")
    ).json()
    strategy = client.post(
        "/api/v1/strategies", json={"name": "Forward rule", "symbols": ["AAPL", "MSFT"]}
    ).json()
    body = {
        "name": "M1 account",
        "mode": "forward",
        "feed": "alpaca",
        "config": {"dataset_id": dataset["id"], "strategy_id": strategy["id"]},
    }
    if risk:
        body["risk_policy"] = RiskPolicy().model_dump(mode="json")
    created = client.post("/api/v1/paper-accounts", json=body)
    assert created.status_code == 200, created.text
    account = created.json()
    if started:
        control = client.post(
            f"/api/v1/paper-accounts/{account['id']}/control", json={"action": "start"}
        )
        assert control.status_code == 200
    return account["id"], dataset["id"], fixture


def poll(client, identifier, at=POLL_AT):
    services = client.app.state.services
    return services.execute("paper_poll", {"paper_id": identifier, "at": at}, OWNER)


def provider(monkeypatch, bars_by_call):
    """Stub the provider; the argument is a callable returning the incoming dataset."""
    monkeypatch.setattr(market, "fetch_market", lambda request: bars_by_call())


def store_of(client):
    return client.app.state.store


# --- calendar due-ness ---------------------------------------------------------------------


def test_poll_buckets_are_canonical_per_interval():
    assert paper_bots.poll_bucket("1d", utc(2024, 1, 9, 15, 7, 30)) == "2024-01-09"
    assert paper_bots.poll_bucket("5m", utc(2024, 1, 9, 15, 7, 30)) == "2024-01-09T15:05"
    assert paper_bots.poll_bucket("1m", utc(2024, 1, 9, 15, 7, 30)) == "2024-01-09T15:07"
    assert paper_bots.poll_bucket("1h", utc(2024, 1, 9, 15, 59)) == "2024-01-09T15:00"
    assert paper_bots.poll_bucket("1d", utc(2024, 1, 9, 15)) == paper_bots.poll_bucket(
        "1d", utc(2024, 1, 9, 23, 59)
    )


def running(**changes):
    return {"status": "running", "mode": "forward", **changes}


def test_daily_poll_is_due_only_after_a_new_session_completes():
    seen = running(last_feed_timestamp=LAST_DAILY)  # Monday Jan 8 already observed
    # Same session, grace period, overnight and the next session in progress: nothing new.
    for at in (utc(2024, 1, 8, 21, 1), utc(2024, 1, 8, 22), utc(2024, 1, 9, 3), utc(2024, 1, 9, 15)):
        assert not paper_bots.is_poll_due(seen, "1d", at), at
    # The Jan 9 session closes at 21:00 UTC; the provider gets a 2 minute grace.
    assert not paper_bots.is_poll_due(seen, "1d", utc(2024, 1, 9, 21, 1))
    assert paper_bots.is_poll_due(seen, "1d", utc(2024, 1, 9, 21, 3))
    # A weekend (Jan 13-14) after Friday's session.
    friday = running(last_feed_timestamp="2024-01-12T14:30:00+00:00")
    assert not paper_bots.is_poll_due(friday, "1d", utc(2024, 1, 13, 15))
    assert not paper_bots.is_poll_due(friday, "1d", utc(2024, 1, 14, 15))
    assert paper_bots.is_poll_due(seen, "1d", utc(2024, 1, 13, 15))  # missed sessions catch up


def test_a_daily_account_polls_about_once_per_session_not_every_minute():
    account = running(last_feed_timestamp="2024-01-05T14:30:00+00:00")
    due = [
        paper_bots.is_poll_due(account, "1d", utc(2024, 1, 8, 12) + timedelta(minutes=minute))
        for minute in range(0, 1440)
    ]
    # Jan 8 closes 21:00 UTC; with grace the first due minute is 21:02 and it stays due until
    # the account has caught up (polling is then throttled by its own polled_at).
    assert not any(due[: 9 * 60 + 2])
    assert due[9 * 60 + 2]


def test_poll_throttles_a_lagging_provider_and_ignores_other_accounts():
    base = running(last_feed_timestamp="2024-01-05T14:30:00+00:00")
    at = utc(2024, 1, 8, 21, 9)
    assert paper_bots.is_poll_due(base, "1d", at)
    polled = {**base, "polled_at": utc(2024, 1, 8, 21, 6).isoformat()}
    assert not paper_bots.is_poll_due(polled, "1d", at)
    assert paper_bots.is_poll_due(polled, "1d", utc(2024, 1, 8, 21, 14))
    for other in ({"status": "paused"}, {"status": "created"}, {"mode": "replay"}):
        assert not paper_bots.is_poll_due({**base, **other}, "1d", at)


def test_intraday_poll_follows_session_hours_and_published_bars():
    last = running(last_feed_timestamp="2024-01-09T20:55:00+00:00")  # last bar of Jan 9
    # Overnight, pre-market and until the first Jan 10 bar (14:30-14:35 UTC) is published.
    for at in (utc(2024, 1, 9, 22), utc(2024, 1, 10, 9), utc(2024, 1, 10, 14, 36)):
        assert not paper_bots.is_poll_due(last, "5m", at), at
    assert paper_bots.is_poll_due(last, "5m", utc(2024, 1, 10, 14, 38))
    # The 5m bucket already polled is not polled again while a lagging feed is stale.
    polled = {**last, "polled_at": utc(2024, 1, 10, 14, 37).isoformat(), "stale": True}
    assert not paper_bots.is_poll_due(polled, "5m", utc(2024, 1, 10, 14, 38))
    assert paper_bots.is_poll_due(polled, "5m", utc(2024, 1, 10, 14, 41))
    # The session's last bar (20:55) completes at the 21:00 close, plus grace.
    caught = running(last_feed_timestamp="2024-01-10T20:50:00+00:00")
    assert not paper_bots.is_poll_due(caught, "5m", utc(2024, 1, 10, 21, 1))
    assert paper_bots.is_poll_due(caught, "5m", utc(2024, 1, 10, 21, 3))


# --- overlapping ticks ------------------------------------------------------------------------


def test_overlapping_ticks_create_one_stable_poll_job(client):
    identifier, _dataset, _fixture = make_account(client)
    store = store_of(client)
    with store.edit("paper", identifier, OWNER) as saved:
        saved["last_feed_timestamp"] = "2024-01-05T14:30:00+00:00"
    jobs = Jobs(store, lambda *_args, **_kwargs: {}, "local")
    try:
        at = utc(2024, 1, 8, 21, 10)
        assert paper_bots.tick(store, jobs, at) == 1
        assert paper_bots.tick(store, jobs, at.replace(minute=11)) == 1  # a second scheduler
        polls = [j for j in store.list("job", OWNER) if j["operation"] == "paper_poll"]
        assert len(polls) == 1
        assert polls[0]["arguments"] == {"paper_id": identifier, "as_of": "2024-01-08"}
        from quantara.timeline import stable_key

        assert polls[0]["id"] == stable_key(OWNER, "paper_poll", identifier, "2024-01-08")
        # An account that is not due (or not running) is not submitted.
        assert paper_bots.tick(store, jobs, utc(2024, 1, 8, 15)) == 0
        control = client.post(
            f"/api/v1/paper-accounts/{identifier}/control", json={"action": "pause"}
        )
        assert control.status_code == 200
        assert paper_bots.tick(store, jobs, utc(2024, 1, 9, 21, 10)) == 0
    finally:
        jobs.close()


def test_the_manual_poll_route_still_submits_a_plain_poll_job(client, monkeypatch):
    identifier, _dataset, _fixture = make_account(client)
    submitted = []
    jobs = client.app.state.jobs

    def capture(operation, arguments, owner, identifier=None):
        submitted.append((operation, arguments, owner))
        return {"id": "job-1", "operation": operation, "arguments": arguments, "status": "queued", "progress": 0,
                "message": "", "created_at": "x", "updated_at": "x", "result": None,
                "error": None, "details": {}}

    monkeypatch.setattr(jobs, "submit", capture)
    response = client.post(f"/api/v1/paper-accounts/{identifier}/poll")
    assert response.status_code == 200, response.text
    assert submitted == [("paper_poll", {"paper_id": identifier}, OWNER)]


# --- paper_poll: recovery and merge safety ------------------------------------------------


def test_poll_advances_the_account_with_completed_bars_only(client, monkeypatch):
    identifier, dataset_id, fixture = make_account(client)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})  # through Jan 10
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert result["last_feed_timestamp"].startswith("2024-01-08")
    assert result["state"]["steps"] == 3
    assert result["run_mode"] == "forward_observed"
    assert not result["stale"] and result["polled_at"] == POLL_AT.replace("Z", "+00:00")
    assert max(b["timestamp"] for b in store_of(client).get("dataset", dataset_id, OWNER)["bars"]).startswith("2024-01-08")


def test_crash_between_dataset_and_account_commit_recovers_with_an_empty_feed(
    client, monkeypatch
):
    identifier, dataset_id, fixture = make_account(client)
    store = store_of(client)
    # A previous poll committed the Jan 5 and Jan 8 bars to the dataset, then died.
    with store.edit("dataset", dataset_id, OWNER) as saved:
        saved["bars"] = [b.model_dump(mode="json") for b in fixture.bars[:15]]
    before = store.get("paper", identifier, OWNER)
    assert before["last_feed_timestamp"].startswith("2024-01-04")
    # The provider now returns nothing newer than what the dataset already holds.
    stale_feed = fixture.model_copy(update={"bars": fixture.bars[:9]})
    provider(monkeypatch, lambda: stale_feed)
    result = poll(client, identifier)
    assert result["last_feed_timestamp"].startswith("2024-01-08")
    assert result["state"]["steps"] == 3  # warm-up bar plus Jan 5 and Jan 8


def test_bars_added_during_the_fetch_are_not_overwritten(client, monkeypatch):
    identifier, dataset_id, fixture = make_account(client)
    store = store_of(client)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})  # through Jan 10
    concurrent = [b.model_dump(mode="json") for b in fixture.bars[21:24]]  # Jan 11

    def fetch():
        with store.edit("dataset", dataset_id, OWNER) as saved:
            saved["bars"] = saved["bars"] + concurrent
        return incoming

    provider(monkeypatch, fetch)
    result = poll(client, identifier, at="2024-01-12T22:00:00+00:00")
    stored = store.get("dataset", dataset_id, OWNER)
    stamps = {b["timestamp"][:10] for b in stored["bars"]}
    assert "2024-01-11" in stamps and "2024-01-10" in stamps
    assert result["last_feed_timestamp"].startswith("2024-01-11")


def test_late_arriving_bars_are_noted_but_never_filled_retroactively(client, monkeypatch):
    identifier, dataset_id, fixture = make_account(client)
    store = store_of(client)
    # The dataset skipped Jan 3 (a gap); the provider supplies it only after the cursor moved on.
    with store.edit("dataset", dataset_id, OWNER) as saved:
        saved["bars"] = [b for b in saved["bars"] if not b["timestamp"].startswith("2024-01-03")]
    fills_before = list(store.get("paper", identifier, OWNER)["state"]["fills"])
    incoming = fixture.model_copy(update={"bars": fixture.bars[:15]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert result["late_bars"][-1]["count"] == 3
    assert result["late_bars"][-1]["newest"].startswith("2024-01-03")
    assert [f for f in result["state"]["fills"] if f not in fills_before and f["timestamp"] < "2024-01-05"] == []


# --- feed outage ------------------------------------------------------------------------------


def seed_orders(store, identifier):
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        for side in ("buy", "sell"):
            saved["state"]["orders"].append(
                {
                    "id": "o-" + side,
                    "symbol": "AAPL",
                    "side": side,
                    "quantity": 1.0,
                    "remaining": 1.0,
                    "limit": None,
                    "submitted_at": "2024-01-04T14:30:00+00:00",
                    "status": "pending",
                }
            )


def order_status(store, identifier):
    orders = store.get("paper", identifier, OWNER)["state"]["orders"]
    return {o["id"]: o["status"] for o in orders if o["id"].startswith("o-")}


def test_feed_outage_cancels_pending_buys_only_for_risk_policy_accounts(client, monkeypatch):
    store = store_of(client)
    guarded, _d, _f = make_account(client, risk=True)
    plain, _d2, _f2 = make_account(client, risk=False)
    for identifier in (guarded, plain):
        seed_orders(store, identifier)

    def down():
        raise ValueError("Test feed disconnected")

    provider(monkeypatch, down)
    for identifier in (guarded, plain):
        with pytest.raises(ValueError, match="disconnected"):
            poll(client, identifier)
        assert store.get("paper", identifier, OWNER)["stale"] is True
    assert order_status(store, guarded) == {"o-buy": "cancelled", "o-sell": "pending"}
    assert order_status(store, plain) == {"o-buy": "pending", "o-sell": "pending"}


# --- breaker reset route ----------------------------------------------------------------------


def halt(store, identifier, stale=False, hwm=100_000.0):
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        risk = saved["state"].setdefault(
            "risk", risk_gate.initial_risk_state(hwm, RiskPolicy())
        )
        risk.update(breaker_state="halt", breaker_hwm=hwm, reporting_hwm=hwm)
        for order in saved["state"]["orders"]:
            if order["status"] in ("pending", "partial"):
                order["status"] = "cancelled"
        saved["stale"] = stale


def breaker_entries(store, identifier):
    with store.sessions() as session:
        rows = session.scalars(
            select(Entry).where(Entry.owner == OWNER, Entry.key.like("paper_breaker_reset:%"))
        ).all()
    return [r for r in rows if r.key.split(":")[1] == identifier]


def test_reset_breaker_rebases_the_breaker_and_posts_one_audit_entry(client):
    store = store_of(client)
    identifier, _d, _f = make_account(client, risk=True)
    path = f"/api/v1/paper-accounts/{identifier}/reset-breaker"
    # Not halted: refused.
    assert client.post(path).status_code == 422
    halt(store, identifier)
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        saved["state"]["equity"].append(
            {"timestamp": "2024-01-04T21:00:00+00:00", "equity": 87_000.0, "cash": 87_000.0}
        )
        saved["state"]["cash"] = 87_000.0
        saved["state"]["holdings"] = {}
    response = client.post(path)
    assert response.status_code == 200, response.text
    risk = response.json()["state"]["risk"]
    assert risk["breaker_state"] == "normal" and risk["resets"] == 1
    assert risk["breaker_hwm"] == pytest.approx(87_000.0)
    assert risk["reporting_hwm"] == pytest.approx(100_000.0)
    entries = breaker_entries(store, identifier)
    assert len(entries) == 1 and entries[0].role == "action"
    assert entries[0].key == f"paper_breaker_reset:{identifier}:1"
    assert entries[0].meta["reporting_hwm"] == pytest.approx(100_000.0)
    # Already re-armed: a second reset is refused and adds nothing.
    assert client.post(path).status_code == 422
    assert len(breaker_entries(store, identifier)) == 1


def test_reset_breaker_refuses_stale_pending_buys_and_unguarded_accounts(client):
    store = store_of(client)
    identifier, _d, _f = make_account(client, risk=True)
    path = f"/api/v1/paper-accounts/{identifier}/reset-breaker"
    halt(store, identifier, stale=True)
    assert client.post(path).status_code == 422
    halt(store, identifier, stale=False)
    seed_orders(store, identifier)
    assert client.post(path).status_code == 422  # a pending buy order is outstanding
    plain, _d2, _f2 = make_account(client, risk=False)
    assert client.post(f"/api/v1/paper-accounts/{plain}/reset-breaker").status_code == 422
    assert breaker_entries(store, identifier) == []


def test_reset_breaker_is_owner_scoped(client):
    store = store_of(client)
    foreign = store.create(
        "paper", "someone-else", {"name": "Theirs", "state": {}, "status": "running", "mode": "forward"}
    )
    assert client.post(f"/api/v1/paper-accounts/{foreign['id']}/reset-breaker").status_code == 404
    client.cookies.clear()
    assert client.post(f"/api/v1/paper-accounts/{foreign['id']}/reset-breaker").status_code == 401


# --- lock hold time and import isolation ---------------------------------------------------


class TimedLock:
    """A re-entrant lock that records how long the outermost hold lasted."""

    def __init__(self, inner):
        self.inner, self.local, self.longest = inner, threading.local(), 0.0

    def __enter__(self):
        self.inner.acquire()
        depth = getattr(self.local, "depth", 0)
        if depth == 0:
            self.local.started = time.perf_counter()
        self.local.depth = depth + 1
        return self

    def __exit__(self, *_exc):
        self.local.depth -= 1
        if self.local.depth == 0:
            self.longest = max(self.longest, time.perf_counter() - self.local.started)
        self.inner.release()


def test_a_single_bar_forward_poll_never_holds_the_store_lock_for_long(client, monkeypatch):
    identifier, _dataset, fixture = make_account(client)
    store = store_of(client)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:15]})

    def slow_feed():
        time.sleep(0.3)  # network I/O must happen outside the lock
        return incoming

    provider(monkeypatch, slow_feed)
    poll(client, identifier, at="2024-01-05T22:00:00+00:00")  # warm caches; one bar (Jan 5)
    # Now a second single-bar poll (Jan 8) with the lock timed.
    timed = TimedLock(store.lock)
    monkeypatch.setattr(store, "lock", timed)
    result = poll(client, identifier, at="2024-01-08T22:00:00+00:00")
    assert result["last_feed_timestamp"].startswith("2024-01-08")
    assert timed.longest < 0.05, f"store.lock was held for {timed.longest * 1000:.1f} ms"


def test_paper_bots_risk_gate_and_simulation_import_without_plaid_or_brokers():
    backend = str(Path(__file__).resolve().parents[1])
    code = (
        "import quantara.paper_bots, quantara.risk_gate, quantara.simulation; "
        "import sys; assert 'quantara.plaid' not in sys.modules, 'plaid imported'"
    )
    env = {**os.environ, "PYTHONPATH": backend + os.pathsep + os.environ.get("PYTHONPATH", "")}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120
    )
    assert done.returncode == 0, done.stderr


def test_first_fresh_poll_after_outage_steps_without_stale_lag(client, monkeypatch):
    identifier, _dataset, fixture = make_account(client, risk=True)
    store = store_of(client)
    # Mark account stale from a prior outage, then supply fresh Jan 5 bars.
    with store.edit("paper", identifier, OWNER) as saved:
        saved["stale"] = True
    incoming = fixture.model_copy(update={"bars": fixture.bars[:12]})
    provider(monkeypatch, lambda: incoming)
    after = poll(client, identifier, at="2024-01-05T22:00:00+00:00")
    assert after["stale"] is False
    # No spurious stale_block should be recorded when the merged bars are fresh.
    assert not any(
        d.get("action") == "stale_block" for d in after["state"].get("decisions", [])
    )


def test_failed_daily_poll_job_advances_to_retry_bucket_on_next_tick(client):
    identifier, _dataset, _fixture = make_account(client, risk=False)
    store = store_of(client)
    at = utc(2024, 1, 5, 22, 10)
    canonical = paper_bots.poll_bucket("1d", at)
    canonical_id = paper_bots.stable_key(OWNER, "paper_poll", identifier, canonical)
    # Simulate a failed canonical-day job where polled_at was never stamped.
    store.create_once(
        "job",
        OWNER,
        {
            "operation": "paper_poll",
            "arguments": {"paper_id": identifier, "as_of": canonical},
            "status": "failed",
            "progress": 0,
            "message": "Simulated crash",
            "result": None,
            "error": "crash",
        },
        canonical_id,
    )
    submitted = []

    class FakeJobs:
        def submit(self, operation, arguments, owner, identifier=None):
            submitted.append((operation, arguments, owner, identifier))
            return {"id": identifier, "status": "queued"}

    count = paper_bots.tick(store, FakeJobs(), at=at)
    assert count == 1 and len(submitted) == 1
    _op, args, _owner, job_id = submitted[0]
    assert job_id != canonical_id
    assert args["as_of"] == paper_bots.poll_bucket("5m", at)
