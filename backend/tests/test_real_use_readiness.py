"""Real day-to-day use: removing paper bots, the shadow-versus-deadband report, proactive forward
bot alerts on the timeline, event-driven Qwen shadow reviews queued from paper_poll, and the
one-command local launcher."""

from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from quantara import bot_agent, market, risk_gate, service
from quantara.api import create_app
from quantara.config import Settings
from quantara.schemas import RiskPolicy
from quantara.timeline import Entry, stable_key

OWNER = "demo"
POLL_AT = "2024-01-09T15:00:00+00:00"  # Tuesday: the Jan 8 session has completed.
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def client(tmp_path):
    settings = replace(
        Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "real-use.db")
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


def make_account(client, risk=False, supervisor=None, status="running", name="Daily bot"):
    """A forward account warmed up on the first three fixture sessions (Jan 2-4)."""
    fixture = raw_fixture()
    warmup = fixture.model_copy(update={"bars": fixture.bars[:9]})
    dataset = client.post("/api/v1/market/import", json=warmup.model_dump(mode="json")).json()
    strategy = client.post(
        "/api/v1/strategies", json={"name": "Forward rule", "symbols": ["AAPL", "MSFT"]}
    ).json()
    body = {
        "name": name,
        "mode": "forward",
        "feed": "alpaca",
        "config": {"dataset_id": dataset["id"], "strategy_id": strategy["id"]},
    }
    if risk:
        policy = RiskPolicy(**risk) if isinstance(risk, dict) else RiskPolicy()
        body["risk_policy"] = policy.model_dump(mode="json")
    if supervisor is not None:
        body["supervisor_policy"] = supervisor
    created = client.post("/api/v1/paper-accounts", json=body)
    assert created.status_code == 200, created.text
    identifier = created.json()["id"]
    steps = {"created": [], "running": ["start"], "paused": ["start", "pause"], "stopped": ["stop"]}
    for action in steps[status]:
        control = client.post(
            f"/api/v1/paper-accounts/{identifier}/control", json={"action": action}
        )
        assert control.status_code == 200, control.text
    return identifier, fixture


def store_of(client):
    return client.app.state.store


def poll(client, identifier, at=POLL_AT):
    return client.app.state.services.execute(
        "paper_poll", {"paper_id": identifier, "at": at}, OWNER
    )


def provider(monkeypatch, feed):
    monkeypatch.setattr(market, "fetch_market", lambda request: feed())


def entries(store, key):
    with store.sessions() as session:
        return session.scalars(select(Entry).where(Entry.owner == OWNER, Entry.key == key)).all()


def watch_entries(store, operation, identifier):
    with store.sessions() as session:
        rows = session.scalars(
            select(Entry).where(Entry.owner == OWNER, Entry.role == "watch")
        ).all()
    return [
        r for r in rows
        if r.meta.get("operation") == operation and r.meta.get("paper_id") == identifier
    ]


def foreign_account(store):
    return store.create(
        "paper",
        "someone-else",
        {"name": "Theirs", "state": {}, "status": "paused", "mode": "forward"},
    )["id"]


class FakeJobs:
    """Records submissions instead of running them, so no review reaches a model."""

    def __init__(self, raises=None):
        self.submitted, self.raises = [], raises

    def submit(self, operation, arguments, owner, identifier=None):
        if self.raises:
            raise self.raises
        self.submitted.append((operation, arguments, owner, identifier))
        return {"id": identifier, "status": "queued"}


# --- DELETE /api/v1/paper-accounts/{id} ------------------------------------------------------


def listed(client):
    response = client.get("/api/v1/paper-accounts")
    assert response.status_code == 200
    return {a["id"] for a in response.json()}


def test_delete_refuses_a_running_bot(client):
    identifier, _fixture = make_account(client, status="running")
    response = client.delete(f"/api/v1/paper-accounts/{identifier}")
    assert response.status_code == 400
    assert "Pause or stop" in response.json()["detail"]
    assert identifier in listed(client)


@pytest.mark.parametrize("status", ["created", "paused", "stopped"])
def test_delete_removes_an_idle_bot(client, status):
    identifier, _fixture = make_account(client, status=status)
    assert store_of(client).get("paper", identifier, OWNER)["status"] == status
    response = client.delete(f"/api/v1/paper-accounts/{identifier}")
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted": identifier}
    assert identifier not in listed(client)
    # Already gone: a second delete is a 404, not an error.
    assert client.delete(f"/api/v1/paper-accounts/{identifier}").status_code == 404


def test_delete_is_owner_scoped(client):
    store = store_of(client)
    foreign = foreign_account(store)
    assert client.delete(f"/api/v1/paper-accounts/{foreign}").status_code == 404
    assert store.get("paper", foreign, "someone-else")["name"] == "Theirs"
    client.cookies.clear()
    assert client.delete(f"/api/v1/paper-accounts/{foreign}").status_code == 401
    assert store.get("paper", foreign, "someone-else")["name"] == "Theirs"


# --- GET /api/v1/paper-accounts/{id}/shadow-eval ---------------------------------------------


def json_safe(body):
    json.dumps(body, allow_nan=False)  # raises on NaN or infinity
    return body


def test_shadow_eval_with_no_verdicts(client):
    identifier, _fixture = make_account(client)
    response = client.get(f"/api/v1/paper-accounts/{identifier}/shadow-eval")
    assert response.status_code == 200, response.text
    body = json_safe(response.json())
    assert body["paper_id"] == identifier
    assert body["verdicts_total"] == 0 and body["verdicts_used"] == 0
    assert body["qwen_beats_deadband"] is False
    assert body["qwen_shadow"] == body["baseline"]
    for key in ("baseline", "qwen_shadow", "deadband"):
        assert set(body[key]) >= {"net_return", "sharpe_per_bar", "turnover", "max_drawdown"}
    # An account with no recorded equity at all still answers.
    empty = store_of(client).create(
        "paper", OWNER, {"name": "Empty", "state": {}, "status": "created", "mode": "forward"}
    )["id"]
    response = client.get(f"/api/v1/paper-accounts/{empty}/shadow-eval")
    assert response.status_code == 200, response.text
    assert json_safe(response.json())["bars"] == 0


def test_shadow_eval_compares_logged_verdicts_with_the_deadband(client):
    identifier, _fixture = make_account(client, risk=True)
    store = store_of(client)
    stamps = [f"2024-01-{day:02d}T21:00:00+00:00" for day in (2, 3, 4, 5, 8, 9, 10)]
    curve = [100_000.0, 101_000.0, 97_970.0, 99_929.4, 101_928.0, 100_908.7, 101_917.8]
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        saved["state"]["equity"] = [
            {"timestamp": t, "equity": e, "cash": e} for t, e in zip(stamps, curve)
        ]
        saved["supervisor_verdicts"] = [
            {"verdict": "hold", "available_at": stamps[1], "expires_at": stamps[2], "degraded": False},
            {"verdict": "reduce", "available_at": stamps[4], "degraded": False, "reduce_scale": 0.5},
            {"verdict": "hold", "available_at": stamps[0], "degraded": True},
        ]
    response = client.get(f"/api/v1/paper-accounts/{identifier}/shadow-eval")
    assert response.status_code == 200, response.text
    body = json_safe(response.json())
    assert body["verdicts_total"] == 3
    assert body["verdicts_used"] == 2 and body["degraded_ignored"] == 1
    assert body["bars"] == len(curve) - 1
    # The risk policy's band is 0 by default, so the documented 2% deadband applies.
    assert body["deadband_params"]["deadband"] == pytest.approx(0.02)
    assert body["qwen_shadow"]["net_return"] != body["baseline"]["net_return"]
    assert isinstance(body["qwen_beats_deadband"], bool)


def test_shadow_eval_is_owner_scoped(client):
    foreign = foreign_account(store_of(client))
    assert client.get(f"/api/v1/paper-accounts/{foreign}/shadow-eval").status_code == 404
    client.cookies.clear()
    assert client.get(f"/api/v1/paper-accounts/{foreign}/shadow-eval").status_code == 401


# --- paper_poll: proactive alerts ------------------------------------------------------------


def arm_halt(store, identifier, hwm=200_000.0):
    """A breaker high-water mark far above equity, so the next bar crosses d_halt."""
    with store.edit("paper", identifier, OWNER) as saved:
        saved["state"] = deepcopy(saved["state"])
        risk = saved["state"].setdefault("risk", risk_gate.initial_risk_state(hwm, RiskPolicy()))
        risk.update(breaker_state="normal", breaker_hwm=hwm, reporting_hwm=hwm)


def test_crossing_d_halt_during_a_poll_posts_one_breaker_alert(client, monkeypatch):
    identifier, fixture = make_account(client, risk=True, name="Momentum bot")
    store = store_of(client)
    arm_halt(store, identifier)
    before = store.get("paper", identifier, OWNER)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert result["state"]["risk"]["breaker_state"] == "halt"
    alerts = watch_entries(store, "paper_breaker", identifier)
    assert len(alerts) == 1
    alert = alerts[0]
    assert "Momentum bot" in alert.content and "Halted" in alert.content
    assert "virtual" in alert.content
    assert alert.meta["to"] == "halt" and alert.meta["moved_to_cash"] is True
    expected = stable_key(OWNER, "paper_breaker", identifier, "halt", result["state"]["last_timestamp"])
    assert alert.key == expected
    # A crash re-evaluates the same bar: the stable key keeps it at one entry.
    with store.edit("paper", identifier, OWNER) as saved:
        saved.clear()
        saved.update({k: v for k, v in before.items() if k != "id"})
    again = poll(client, identifier)
    assert again["state"]["risk"]["breaker_state"] == "halt"
    assert again["state"]["last_timestamp"] == result["state"]["last_timestamp"]
    assert len(watch_entries(store, "paper_breaker", identifier)) == 1
    # Still halted on a later poll: no transition, no new alert.
    poll(client, identifier, at="2024-01-09T16:00:00+00:00")
    assert len(watch_entries(store, "paper_breaker", identifier)) == 1


def test_crossing_d_reduce_during_a_poll_posts_one_reduce_alert(client, monkeypatch):
    # A wide halt threshold, so a ~17% drawdown lands between d_reduce and d_halt.
    policy = {"d_reduce": 0.05, "d_halt": 0.5, "daily_loss_limit": 0.5}
    identifier, fixture = make_account(client, risk=policy, name="Reducing bot")
    store = store_of(client)
    arm_halt(store, identifier, hwm=120_000.0)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    risk = result["state"]["risk"]
    assert risk["breaker_state"] == "reduce"
    assert policy["d_reduce"] <= risk["drawdown"] < policy["d_halt"]
    alerts = watch_entries(store, "paper_breaker", identifier)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert.meta["to"] == "reduce" and alert.meta["from"] == "normal"
    assert alert.key == stable_key(
        OWNER, "paper_breaker", identifier, "reduce", result["state"]["last_timestamp"]
    )
    assert "Reducing bot" in alert.content and "Reduced" in alert.content
    assert "Halted" not in alert.content
    # A repeat poll with no new bar adds nothing.
    poll(client, identifier, at="2024-01-09T16:00:00+00:00")
    assert len(watch_entries(store, "paper_breaker", identifier)) == 1


def test_a_successful_poll_on_a_stale_feed_posts_one_stale_alert(client, monkeypatch):
    identifier, fixture = make_account(client, name="Lagging bot")
    store = store_of(client)
    monkeypatch.setattr(market, "feed_stale", lambda *_args, **_kwargs: True)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)  # no exception
    assert result["stale"] is True
    alerts = watch_entries(store, "paper_stale", identifier)
    assert len(alerts) == 1
    assert alerts[0].meta["outage"] is False
    assert alerts[0].key == stable_key(OWNER, "paper_stale", identifier, "2024-01-09")
    assert "Lagging bot" in alerts[0].content
    # Same day, still stale: no duplicate; even after a flip back, the daily key holds.
    poll(client, identifier, at="2024-01-09T16:00:00+00:00")
    with store.edit("paper", identifier, OWNER) as saved:
        saved["stale"] = False
    poll(client, identifier, at="2024-01-09T17:00:00+00:00")
    assert len(watch_entries(store, "paper_stale", identifier)) == 1


def test_a_feed_outage_posts_one_daily_stale_alert(client, monkeypatch):
    identifier, _fixture = make_account(client, risk=True, name="Outage bot")
    store = store_of(client)

    def down():
        raise ValueError("Test feed disconnected")

    provider(monkeypatch, down)
    with pytest.raises(ValueError, match="disconnected"):
        poll(client, identifier)
    key = stable_key(OWNER, "paper_stale", identifier, "2024-01-09")
    rows = entries(store, key)
    assert len(rows) == 1 and rows[0].role == "watch"
    assert "Outage bot" in rows[0].content and "stale" in rows[0].content
    assert "pending buys" in rows[0].content
    # Already stale: a second failure the same day posts nothing new.
    with pytest.raises(ValueError):
        poll(client, identifier, at="2024-01-09T15:30:00+00:00")
    # Even after a recovery flip, the same UTC day keeps one stale alert.
    with store.edit("paper", identifier, OWNER) as saved:
        saved["stale"] = False
    with pytest.raises(ValueError):
        poll(client, identifier, at="2024-01-09T16:00:00+00:00")
    assert len(entries(store, key)) == 1
    assert len(watch_entries(store, "paper_stale", identifier)) == 1


def test_an_alert_failure_never_masks_the_outage(client, monkeypatch):
    identifier, _fixture = make_account(client)
    services = client.app.state.services

    def broken(*_args, **_kwargs):
        raise RuntimeError("timeline unavailable")

    monkeypatch.setattr(services, "_post_alert", broken)
    provider(monkeypatch, lambda: (_ for _ in ()).throw(ValueError("Test feed disconnected")))
    with pytest.raises(ValueError, match="disconnected"):
        poll(client, identifier)
    assert store_of(client).get("paper", identifier, OWNER)["stale"] is True


# --- paper_poll: event-driven Qwen shadow supervision ----------------------------------------


def backdate(store, identifier, created_at="2023-12-01T00:00:00+00:00"):
    """Older than a week at POLL_AT, so a scheduled review is due on the next stepped bar."""
    with store.edit("paper", identifier, OWNER) as saved:
        saved["created_at"] = created_at


def test_a_triggering_poll_queues_one_shadow_review(client, monkeypatch):
    identifier, fixture = make_account(client, supervisor={"cooldown_minutes": 0})
    store = store_of(client)
    backdate(store, identifier)
    fake = FakeJobs()
    monkeypatch.setattr(client.app.state.services, "_jobs", fake)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert result["state"]["steps"] == 3
    assert len(fake.submitted) == 1
    operation, arguments, owner, job_id = fake.submitted[0]
    assert operation == "bot_review" and owner == OWNER
    assert arguments["paper_id"] == identifier
    assert arguments["trigger"] in service.REVIEW_TRIGGERS
    assert job_id == stable_key(OWNER, "bot_review", identifier, "3")
    # The poll only queued the review: nothing was logged on the account yet.
    assert not store.get("paper", identifier, OWNER).get("supervisor_verdicts")
    # A poll that steps no new bar queues nothing.
    poll(client, identifier, at="2024-01-09T16:00:00+00:00")
    assert len(fake.submitted) == 1


def test_the_review_is_queued_on_the_real_job_queue_without_blocking(client, monkeypatch):
    identifier, fixture = make_account(client, supervisor={"cooldown_minutes": 0})
    store = store_of(client)
    backdate(store, identifier)
    jobs = client.app.state.jobs
    dispatched = []
    # Record the dispatch instead of running a review against a local model.
    monkeypatch.setattr(jobs, "dispatch", lambda *args: dispatched.append(args))
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    poll(client, identifier)
    reviews = [j for j in store.list("job", OWNER) if j["operation"] == "bot_review"]
    assert len(reviews) == 1 and reviews[0]["status"] == "queued"
    assert reviews[0]["id"] == stable_key(OWNER, "bot_review", identifier, "3")
    assert len(dispatched) == 1


@pytest.mark.parametrize("supervisor", [None, {"enabled": False}])
def test_no_review_is_queued_without_an_enabled_supervisor(client, monkeypatch, supervisor):
    identifier, fixture = make_account(client, supervisor=supervisor)
    backdate(store_of(client), identifier)
    fake = FakeJobs()
    monkeypatch.setattr(client.app.state.services, "_jobs", fake)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert result["state"]["steps"] == 3
    assert fake.submitted == []


def test_review_gating_and_errors_never_fail_the_poll(client, monkeypatch):
    # Daily budget spent: a due trigger is detected but no review is queued.
    identifier, fixture = make_account(
        client, supervisor={"cooldown_minutes": 0, "daily_budget": 1}
    )
    store = store_of(client)
    backdate(store, identifier)
    with store.edit("paper", identifier, OWNER) as saved:
        saved["supervisor_state"] = {"daily_day": "2024-01-09", "daily_count": 1}
    detected = []
    real_detect = bot_agent.detect_triggers

    def spy(*args):
        detected.append(real_detect(*args))
        return detected[-1]

    monkeypatch.setattr(bot_agent, "detect_triggers", spy)
    fake = FakeJobs()
    monkeypatch.setattr(client.app.state.services, "_jobs", fake)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    poll(client, identifier)
    assert detected and detected[0]
    assert fake.submitted == []
    # A queue failure is logged, never raised into paper_poll.
    other, fixture2 = make_account(client, supervisor={"cooldown_minutes": 0})
    backdate(store, other)
    monkeypatch.setattr(client.app.state.services, "_jobs", FakeJobs(raises=RuntimeError("queue down")))
    incoming2 = fixture2.model_copy(update={"bars": fixture2.bars[:21]})
    provider(monkeypatch, lambda: incoming2)
    assert poll(client, other)["state"]["steps"] == 3


def supervised_poll(client, monkeypatch, supervisor=None, prepare=None):
    """A backdated supervised account polled over two new sessions; returns (id, fake jobs, result)."""
    identifier, fixture = make_account(client, supervisor=supervisor or {"cooldown_minutes": 0})
    store = store_of(client)
    backdate(store, identifier)
    if prepare:
        prepare(store, identifier)
    fake = FakeJobs()
    monkeypatch.setattr(client.app.state.services, "_jobs", fake)
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    return identifier, fake, poll(client, identifier)


def queued_review(status):
    def prepare(store, identifier):
        store.create_once(
            "job",
            OWNER,
            {
                "operation": "bot_review",
                "arguments": {"paper_id": identifier, "trigger": "manual"},
                "status": status,
                "progress": 0,
                "message": "Queued",
                "result": None,
                "error": None,
                "details": {},
            },
            "existing-review-" + identifier,
        )

    return prepare


def test_a_queued_review_for_the_account_blocks_a_duplicate(client, monkeypatch):
    _identifier, fake, result = supervised_poll(client, monkeypatch, prepare=queued_review("queued"))
    assert result["state"]["steps"] == 3
    assert fake.submitted == []


def test_a_finished_review_does_not_block_the_next_one(client, monkeypatch):
    _identifier, fake, _result = supervised_poll(client, monkeypatch, prepare=queued_review("complete"))
    assert len(fake.submitted) == 1


def test_cooldown_blocks_the_event_driven_review(client, monkeypatch):
    monkeypatch.setattr(bot_agent, "detect_triggers", lambda *_args: ["signal_flip"])
    reasons = []
    real_can_invoke = bot_agent.can_invoke

    def can_invoke(*args):
        reasons.append(real_can_invoke(*args))
        return reasons[-1]

    monkeypatch.setattr(bot_agent, "can_invoke", can_invoke)

    def recent(store, identifier):
        with store.edit("paper", identifier, OWNER) as saved:
            saved["supervisor_state"] = {"last_review_at": "2024-01-09T14:50:00+00:00"}

    _identifier, fake, _result = supervised_poll(
        client, monkeypatch, supervisor={"cooldown_minutes": 60}, prepare=recent
    )
    assert reasons == [(False, "cooldown")]
    assert fake.submitted == []


def test_a_busy_supervisor_blocks_the_event_driven_review(client, monkeypatch):
    monkeypatch.setattr(service, "review_busy", lambda *_args: True)
    _identifier, fake, result = supervised_poll(client, monkeypatch)
    assert result["state"]["steps"] == 3
    assert fake.submitted == []


def test_a_routine_bar_queues_no_review(client, monkeypatch):
    monkeypatch.setattr(bot_agent, "detect_triggers", lambda *_args: [])
    _identifier, fake, result = supervised_poll(client, monkeypatch)
    assert result["state"]["steps"] == 3
    assert fake.submitted == []


def test_triggers_compare_against_the_pre_step_snapshot(client, monkeypatch):
    identifier, fixture = make_account(client, supervisor={"cooldown_minutes": 0})
    store = store_of(client)
    backdate(store, identifier)
    services = client.app.state.services
    before = store.get("paper", identifier, OWNER)
    expected = bot_agent.snapshot(before, services.dataset(before["config"]["dataset_id"], OWNER))
    seen = []

    def spy(account, dataset, prev_state, at):
        seen.append((account, prev_state, at))
        return []

    monkeypatch.setattr(bot_agent, "detect_triggers", spy)
    monkeypatch.setattr(services, "_jobs", FakeJobs())
    incoming = fixture.model_copy(update={"bars": fixture.bars[:21]})
    provider(monkeypatch, lambda: incoming)
    result = poll(client, identifier)
    assert len(seen) == 1
    account, prev_state, at = seen[0]
    assert prev_state == expected
    assert prev_state["steps"] == before["state"]["steps"] < result["state"]["steps"] == 3
    assert set(prev_state) == {"steps", "signal_target", "target", "breaker_state", "regime"}
    assert prev_state["breaker_state"] == "normal"
    assert account["state"]["steps"] == 3  # the post-step account is compared with it
    assert at.isoformat() == POLL_AT


def test_services_get_the_job_queue_attached(client):
    assert client.app.state.services._jobs is client.app.state.jobs


# --- one-command launcher ------------------------------------------------------------------


def test_start_local_script_parses_and_stays_on_loopback():
    script = ROOT / "scripts" / "start_local.ps1"
    text = script.read_text(encoding="utf-8")
    assert "0.0.0.0" not in text
    assert "Get-Content" not in text  # never reads .env (or anything else) to print it
    for port in ("11434", "8000", "3100"):
        assert port in text
    assert "127.0.0.1" in text and "#bot" in text
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell is not installed")
    command = (
        "$tokens = $null; $errors = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors) | Out-Null; "
        "Write-Output $errors.Count; foreach ($e in $errors) { Write-Output $e.Message }"
    )
    done = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    lines = done.stdout.strip().splitlines()
    assert lines and lines[0].strip() == "0", done.stdout
