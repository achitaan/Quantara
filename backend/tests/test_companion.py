from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
import time

from fastapi.testclient import TestClient
import pytest

from quantara import timeline, watches
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.schemas import Bar, Dataset, CorporateAction, Chat
from quantara.service import Services
from quantara.specialists import RESEARCH, REVIEW, REPAIR


@pytest.fixture
def workspace(tmp_path):
    config = replace(
        Settings(),
        runtime=tmp_path,
        database_url="sqlite:///" + str(tmp_path / "chat.db"),
    )
    with TestClient(create_app(config)) as client:
        client.post(
            "/api/v1/auth/login",
            json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]},
        ).raise_for_status()
        yield client, client.app.state.store


def completed(client, job):
    for _ in range(200):
        value = client.get("/api/v1/jobs/" + job["id"]).json()
        if value["status"] in ("complete", "failed", "cancelled"):
            assert value["status"] == "complete", value
            return value
        time.sleep(0.02)
    pytest.fail("Job did not complete")


def test_single_timeline_duplicate_send_legacy_import_and_portable_memory(workspace):
    c, store = workspace
    old = store.create(
        "conversation",
        "demo",
        {
            "title": "Earlier notebook",
            "messages": [
                {"role": "user", "content": "First"},
                {
                    "role": "assistant",
                    "content": "Earlier answer",
                    "sources": [{"page": 2}],
                },
            ],
        },
    )
    store.create(
        "conversation",
        "other",
        {"title": "Private", "messages": [{"role": "user", "content": "Private"}]},
    )
    base = "/api/v1/companion/"
    first = c.get(base + "timeline").json()["entries"]
    assert [m["content"] for m in first] == ["First", "Earlier answer"]
    assert first[-1]["meta"]["legacy_id"] == old["id"]
    body = {"message": "Remember my currency is USD", "turn_id": "one_request"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = list(
            pool.map(lambda _: c.post(base + "messages", json=body).json(), range(3))
        )
    assert len({j["id"] for j in jobs}) == 1
    completed(c, jobs[0])
    assert (
        c.post(
            base + "messages", json={**body, "message": "Different payload"}
        ).status_code
        == 422
    )
    assert c.put(base + "memory", json={"name": "currency", "value": "CAD"}).is_success
    old_page = c.get(base + "timeline?limit=2").json()
    assert [e["role"] for e in old_page["entries"]] == ["user", "assistant"]
    assert (
        c.get(base + "timeline?before=" + str(old_page["before"])).json()["entries"]
        == first
    )
    assert (
        c.get(base + "timeline?after=" + str(first[-1]["id"])).json()["entries"]
        == old_page["entries"]
    )
    pref = c.get(base + "memory").json()[0]
    assert pref["value"] == "CAD"
    assert c.delete(base + "memory/" + pref["id"]).is_success
    assert c.get(base + "memory").json() == []
    assert not any(
        "currency" in e["content"].lower()
        for batch in timeline.recall(store, "demo", "currency", "later")
        for e in batch
    )


def test_source_linked_recall_after_restart_and_single_review_repair(
    tmp_path, monkeypatch
):
    url = "sqlite:///" + str(tmp_path / "memory.db")
    store = Store(url)
    original = store.create(
        "report", "user", {"name": "North trial", "result": {"count": 47}}
    )
    store.create("report", "user", {"name": "Recent control", "result": {"count": 19}})
    store.create("preference", "user", {"name": "Currency", "value": "CAD"})
    store.create("preference", "other", {"name": "Secret", "value": "private-canary"})
    with store.sessions.begin() as tx:
        timeline.append(
            tx,
            "user",
            "ask:x",
            "user",
            "Label this research alpine larch.",
            {"job_id": "x"},
        )
        timeline.append(
            tx,
            "user",
            "reply:x",
            "assistant",
            "I saved that study.",
            {"tools": [{"report_id": original["id"]}]},
        )
        for i in range(100):
            timeline.append(
                tx, "user", "old" + str(i), "user", f"Unrelated discussion {i}"
            )
    store.engine.dispose()
    services = Services(Store(url), replace(Settings(), runtime=tmp_path))
    seen = []

    def respond(messages):
        system = messages[0]["content"]
        seen.append(str(messages))
        if system == RESEARCH:
            return {"content": "alpine larch research study"}
        if system == REVIEW:
            return {
                "content": '{"approved":false,"issue":"Check units"}'
                if sum(REVIEW in p for p in seen) == 1
                else '{"approved":true,"issue":""}'
            }
        if system == REPAIR:
            return {"content": "Larch recorded 47 observations [report:R2]."}
        assert "47" in system and "19" in system and "CAD" in system
        return {"content": "Larch recorded 47 [report:R2]."}

    monkeypatch.setattr(services.agent, "request", respond)
    result = services.agent.chat(
        "user", Chat(message="Review the alpine larch report.", turn_id="a_new_turn")
    )
    assert (
        "47 observations [report:" + original["id"] + "]" in result["content"]
        and not result["warning"]
    )
    assert [s["role"] for s in result["steps"]] == [
        "Lead",
        "Researcher",
        "Analyst",
        "Reviewer",
        "Lead",
    ]
    assert "private-canary" not in str(seen)
    assert sum(REPAIR in p for p in seen) == 1


def test_market_replay_split_crossings_early_close_stale_and_pause(
    workspace, monkeypatch
):
    c, store = workspace
    base = "/api/v1/companion/"
    request = {
        "turn_id": "amd_market_watch",
        "message": "Watch AMD. If it falls 3% from the previous close, check the news.",
    }
    completed(c, c.post(base + "messages", json=request).json())
    watch = c.get(base + "watches").json()[0]
    at = datetime(
        2024, 11, 29, 17, 44, tzinfo=timezone.utc
    )  # Friday after Thanksgiving, 18:00 UTC close.
    with store.edit("watch", watch["id"], "demo") as w:
        w["started_at"] = at.isoformat()

    def bar(stamp, price):
        return Bar(
            symbol="AMD",
            timestamp=stamp,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=12,
        )

    prev = datetime(2024, 11, 27, 20, 55, tzinfo=timezone.utc)
    start = at.replace(minute=40)
    values = [100, 96, 99, 95]
    data = Dataset(
        name="Replay",
        fixture=True,
        coverage="Synthetic test",
        source="test",
        interval="5m",
        bars=[bar(prev, 200)]
        + [bar(start + timedelta(minutes=5 * i), v) for i, v in enumerate(values)],
        actions=[
            CorporateAction(
                symbol="AMD",
                timestamp=at.replace(hour=14, minute=30),
                type="split",
                amount=2,
            )
        ],
    )
    monkeypatch.setattr(watches.market, "fetch_market", lambda req: data)
    monkeypatch.setattr(
        watches,
        "sources_for",
        lambda *a: (
            [
                {
                    "available_at": at.replace(minute=58).isoformat(),
                    "text": "Late headline",
                }
            ],
            "",
        ),
    )
    close = at.replace(hour=18, minute=0)
    watches.tick(store, close)
    watches.tick(store, close + timedelta(minutes=1))
    rows = c.get(base + "timeline").json()["entries"]
    hits = [r for r in rows if r["role"] == "watch"]
    assert len(hits) == 2 and hits[0]["meta"]["news"] == [] and hits[1]["meta"]["news"]
    assert hits[0]["meta"]["previous_close"] == 100 and hits[0]["meta"]["close"] == 96
    assert len([r for r in rows if r["role"] == "brief"]) == 1
    assert len(store.list("report", "demo")) == 2
    assert (
        not store.list("model", "demo")
        and not store.list("paper", "demo")
        and not store.list("portfolio", "demo")
    )
    # The next session has no fresh bars. No alert may reuse Friday's observation.
    watches.tick(store, close + timedelta(days=3))
    assert "stale" in c.get(base + "watches").json()[0]["status"].lower()
    c.put(
        base + "watches/" + watch["id"],
        json={"symbol": "AMD", "percent": 3, "direction": "below", "enabled": False},
    ).raise_for_status()
    monkeypatch.setattr(
        watches.market,
        "fetch_market",
        lambda _: pytest.fail("Paused watch fetched data"),
    )
    watches.tick(store, close + timedelta(days=4))


def test_context_is_saved_per_account_and_retry_resumes_original_entry(
    workspace, monkeypatch
):
    c, store = workspace
    base = "/api/v1/companion/"
    owned = store.create(
        "portfolio", "demo", {"name": "Core", "currency": "CAD", "transactions": []}
    )
    foreign = store.create("portfolio", "elsewhere", {"name": "Other"})
    assert (
        c.put(base + "context", json={"portfolio_id": foreign["id"]}).status_code == 404
    )
    assert c.put(
        base + "context", json={"portfolio_id": owned["id"], "use_rag": False}
    ).is_success
    assert c.get(base + "context").json()["portfolio_id"] == owned["id"]
    # Simulate a native restart after the request was acknowledged but before execution.
    jobs = c.app.state.jobs
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "dispatch", lambda *_: None)
        body = {"message": "Open my portfolio", "turn_id": "persistent_request"}
        job = c.post(base + "messages", json=body).json()
    assert (
        job["arguments"]["portfolio_id"] == owned["id"]
        and not job["arguments"]["use_rag"]
    )
    jobs.recover("demo")
    assert c.get("/api/v1/jobs/" + job["id"]).json()["status"] == "failed"
    value = completed(c, c.post("/api/v1/jobs/" + job["id"] + "/retry").json())
    assert value["result"]["open_action"] == "Portfolio"
    assert value["result"]["tool_id"] == "holdings"
    c.put(base + "context", json={"portfolio_id": None})
    assert c.post(base + "messages", json=body).json()["id"] == job["id"]
    assert [e["role"] for e in c.get(base + "timeline").json()["entries"]] == [
        "user",
        "assistant",
    ]


def test_celery_chat_worker_returns_a_durable_reply(tmp_path, monkeypatch):
    from celery import Celery
    from celery.contrib.testing.worker import start_worker
    from quantara import worker
    from quantara.jobs import Jobs

    url = "sqlite:///" + str(tmp_path / "celery.db")
    config = replace(Settings(), database_url=url, runtime=tmp_path)
    app = Celery("companion-check", broker="memory://", backend="cache+memory://")
    app.task(name="quantara.execute")(worker.execute.run)
    monkeypatch.setattr(worker, "settings", config)
    monkeypatch.setattr(worker, "celery_app", app)
    store = Store(url)
    dispatch = Jobs(store, None, "celery")
    try:
        with start_worker(app, perform_ping_check=False, pool="solo", queues=["chat"]):
            job = dispatch.submit(
                "chat",
                {"turn_id": "celery_turn", "message": "Open my portfolio"},
                "team",
            )
            for _ in range(100):
                saved = store.get("job", job["id"], "team")
                if saved["status"] == "complete":
                    break
                time.sleep(0.05)
            assert saved["status"] == "complete", saved["error"]
            assert (
                timeline.page(store, "team")["entries"][-1]["meta"]["open_action"]
                == "Portfolio"
            )
    finally:
        dispatch.close()
        app.close()


def test_record_inspection_respects_source_owner_and_returns_exact_holdings(workspace):
    from quantara.schemas import InspectRecord

    c, store = workspace
    hidden = store.create("model", "elsewhere", {"name": "Private policy"})
    svc = c.app.state.services
    with pytest.raises(KeyError):
        svc.tool(
            "inspect_saved_record",
            InspectRecord(kind="model", identifier=hidden["id"]),
            "demo",
        )
    record = store.create(
        "portfolio",
        "demo",
        {"name": "Core book", "currency": "CAD", "transactions": []},
    )
    result = svc.tool(
        "inspect_saved_record", InspectRecord(kind="portfolio", query="Core"), "demo"
    )
    assert result["matches"][0]["record_id"] == record["id"]
    assert result["matches"][0]["record"]["balance"]["cash"] == 0


def test_chat_commands_target_the_requested_inline_form():
    from types import SimpleNamespace
    from quantara.commands import command

    for message, expected in [
        ("Create a portfolio", "portfolio-create"),
        ("Open my transactions", "ledger"),
        ("Fetch price history", "market-fetch"),
        ("Import market bars", "market-import"),
        ("Open cash flow forecast", "forecast"),
        ("Review saved backtests", "experiments"),
        ("Fetch market news", "news"),
    ]:
        response = command(None, "demo", SimpleNamespace(message=message))
        assert response["tool_id"] == expected


def test_catch_up_returns_fresh_cited_activity_and_remembers_the_last_delivered_recap(
    workspace,
):
    client, store = workspace
    base = "/api/v1/companion/"
    with store.sessions.begin() as session:
        timeline.append(session, "demo", "q", "user", "How did the hedge perform?")
        timeline.append(
            session, "demo", "w", "watch", "AMD crossed 3% below its previous close."
        )
        timeline.append(session, "other", "private", "brief", "Private owner update.")
    store.create("watch", "demo", {"symbol": "AMD", "enabled": True})
    store.create("watch", "other", {"symbol": "PRIVATE", "enabled": True})

    def ask(turn):
        return completed(
            client,
            client.post(
                base + "messages", json={"message": "Catch me up", "turn_id": turn}
            ).json(),
        )["result"]

    first = ask("first-recap")
    assert (
        "1 price alert" in first["content"]
        and "How did the hedge perform?" in first["content"]
    )
    assert (
        "AMD" in first["content"]
        and "Private" not in first["content"]
        and "PRIVATE" not in first["content"]
    )
    watch = next(
        item
        for item in client.get(base + "timeline").json()["entries"]
        if item["key"] == "w"
    )
    assert f"[entry:{watch['id']}]" in first["content"]
    assert (
        client.get(base + "evidence/entry/" + str(watch["id"])).json()["content"]
        == watch["content"]
    )
    with store.sessions.begin() as session:
        timeline.append(session, "demo", "a", "action", "Backtest completed.")
    second = ask("second-recap")
    assert (
        "Since your last catch-up" in second["content"]
        and "1 completed tool run" in second["content"]
    )
    assert (
        "AMD crossed" not in second["content"]
        and second["catch_up_through"] > first["catch_up_through"]
    )
    assert "no new price alerts" in ask("third-recap")["content"]


def test_watch_request_preserves_the_trigger_for_review_before_enabling(workspace):
    client, _ = workspace
    route = "/api/v1/companion/"

    def ask(message, key):
        return completed(
            client,
            client.post(
                route + "messages", json={"message": message, "turn_id": key}
            ).json(),
        )["result"]

    draft = ask("Let me know if AMD rises 4.5%.", "draft-watch")
    assert draft["watch_draft"] == {
        "symbol": "AMD",
        "direction": "above",
        "percent": 4.5,
    }
    assert client.get(route + "watches").json() == []
    ask(
        "Keep an eye on AMD. Let me know if it rises 4.5% from the previous close.",
        "save-watch",
    )
    saved = client.get(route + "watches").json()
    assert (
        len(saved) == 1 and saved[0]["symbol"] == "AMD" and saved[0]["percent"] == 4.5
    )
