"""Audit P2/P3: parallel TTL-cached MCP calls, bi-temporal memory with atomic erasure, a
cache-stable system-prompt prefix and LLM/tool telemetry spans."""

from dataclasses import replace
import json
import os
import re
import threading
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from quantara import companion, llm, mcp_client, telemetry, timeline
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.llm import STATIC_SYSTEM_PREFIX, LocalAgent, build_system_prompt
from quantara.retrieval import Retrieval
from quantara.schemas import Chat

URL_A = "http://127.0.0.1:9/mcp"  # IP literals: no DNS lookups in timing-sensitive tests.
URL_B = "http://127.0.0.1:10/mcp"
DONE = {"done_reason": "stop", "eval_count": 5, "eval_duration": 1_000_000}


@pytest.fixture(autouse=True)
def fresh_state():
    mcp_client.clear_cache()
    telemetry.reset_metrics()
    yield
    mcp_client.clear_cache()
    telemetry.reset_metrics()


class SlowMcp:
    """An MCP server behind httpx.MockTransport. `tools/call` sleeps `delay` seconds and echoes
    its arguments; a tool named "broken" answers HTTP 500."""

    def __init__(self, monkeypatch, delay=0.0):
        self.delay, self.calls, self.lock = delay, [], threading.Lock()
        self.in_flight = 0
        self.peak_in_flight = 0
        self.result_flag_error = False
        monkeypatch.setattr(mcp_client, "TRANSPORT", httpx.MockTransport(self.handle))

    def handle(self, request):
        message = json.loads(request.content)
        method, ident = message.get("method"), message.get("id")
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": ident, "result": {"protocolVersion": mcp_client.PROTOCOL_VERSION}})
        if method == "tools/call":
            params = message["params"]
            with self.lock:
                self.calls.append((str(request.url), params["name"], params["arguments"]))
                self.in_flight += 1
                self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
            try:
                if self.delay:
                    time.sleep(self.delay)
                if params["name"] == "broken":
                    return httpx.Response(500, text="no")
                text = json.dumps({"echo": params["arguments"], "url": str(request.url), "n": len(self.calls)})
                result = {"content": [{"type": "text", "text": text}], "isError": self.result_flag_error}
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": ident, "result": result})
            finally:
                with self.lock:
                    self.in_flight -= 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": ident, "error": {"message": "nope"}})


def job(name, query, url=URL_A):
    return {"server": {"url": url, "auth_token": None}, "name": name, "arguments": {"query": query}}


# ---------------------------------------------------------------- parallel MCP calls


def test_parallel_calls_run_concurrently_and_keep_input_order(monkeypatch):
    server = SlowMcp(monkeypatch, delay=0.15)
    started = time.perf_counter()
    results = mcp_client.call_tools_parallel(
        [job("search", "first"), job("search", "second"), job("search", "third")], cache_ttl_s=0
    )
    elapsed = time.perf_counter() - started
    assert elapsed < 0.35, elapsed  # Three 0.15 s calls in sequence would take at least 0.45 s.
    assert len(server.calls) == 3
    assert [r["ok"] for r in results] == [True, True, True]
    assert [r["result"]["data"][0]["echo"]["query"] for r in results] == ["first", "second", "third"]
    spans = telemetry.snapshot_metrics()["spans"]
    assert spans["mcp:search"]["count"] == 3 and spans["mcp:search"]["errors"] == 0


def test_one_failing_sibling_is_reported_without_breaking_the_others(monkeypatch):
    SlowMcp(monkeypatch, delay=0.05)
    results = mcp_client.call_tools_parallel(
        [job("search", "a"), job("broken", "b"), job("search", "c"), {"server": {"url": "ftp://nope"}, "name": "search", "arguments": {}}]
    )
    assert [r["ok"] for r in results] == [True, False, True, False]
    assert "HTTP 500" in results[1]["error"] and set(results[1]) == {"ok", "error"}
    assert "http" in results[3]["error"].lower()
    assert results[0]["result"]["data"][0]["echo"] == {"query": "a"}
    assert results[2]["result"]["data"][0]["echo"] == {"query": "c"}
    assert telemetry.snapshot_metrics()["spans"]["mcp:broken"]["errors"] == 1
    assert mcp_client.call_tools_parallel([]) == []


def test_ttl_cache_hits_per_owner_and_never_across_owners(monkeypatch):
    server = SlowMcp(monkeypatch)
    first = mcp_client.call_tool(URL_A, None, "search", {"query": "x", "limit": 3}, cache_ttl_s=60, cache_scope="alice")
    # Same owner, server, tool and arguments (key order does not matter): served from the cache.
    again = mcp_client.call_tool(URL_A, None, "search", {"limit": 3, "query": "x"}, cache_ttl_s=60, cache_scope="alice")
    assert again == first and len(server.calls) == 1
    # A cached copy cannot be changed through a returned result.
    again["data"].clear()
    assert mcp_client.call_tool(URL_A, None, "search", {"query": "x", "limit": 3}, cache_ttl_s=60, cache_scope="alice") == first
    # Another owner never sees alice's entry.
    mcp_client.call_tool(URL_A, None, "search", {"query": "x", "limit": 3}, cache_ttl_s=60, cache_scope="bob")
    assert len(server.calls) == 2
    # Another server, tool or argument set is a different entry.
    mcp_client.call_tool(URL_B, None, "search", {"query": "x", "limit": 3}, cache_ttl_s=60, cache_scope="alice")
    mcp_client.call_tool(URL_A, None, "lookup", {"query": "x", "limit": 3}, cache_ttl_s=60, cache_scope="alice")
    mcp_client.call_tool(URL_A, None, "search", {"query": "y", "limit": 3}, cache_ttl_s=60, cache_scope="alice")
    assert len(server.calls) == 5
    # Uncached by default, and never cached without an owner scope.
    mcp_client.call_tool(URL_A, None, "search", {"query": "x", "limit": 3})
    mcp_client.call_tool(URL_A, None, "search", {"query": "x", "limit": 3}, cache_ttl_s=60)
    assert len(server.calls) == 7
    # Parallel batches share the same owner-scoped cache.
    batch = mcp_client.call_tools_parallel([{**job("search", "x"), "arguments": {"query": "x", "limit": 3}}], cache_scope="alice")
    assert batch[0]["result"] == first and len(server.calls) == 7
    mcp_client.call_tools_parallel([{**job("search", "x"), "arguments": {"query": "x", "limit": 3}}], cache_scope="carol")
    assert len(server.calls) == 8


def test_expired_entries_refetch_and_errors_are_never_cached(monkeypatch):
    server = SlowMcp(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(mcp_client, "monotonic", lambda: clock[0])
    mcp_client.call_tool(URL_A, None, "search", {"q": 1}, cache_ttl_s=5, cache_scope="alice")
    clock[0] += 4.9
    mcp_client.call_tool(URL_A, None, "search", {"q": 1}, cache_ttl_s=5, cache_scope="alice")
    assert len(server.calls) == 1
    clock[0] += 0.2  # Past the TTL.
    mcp_client.call_tool(URL_A, None, "search", {"q": 1}, cache_ttl_s=5, cache_scope="alice")
    assert len(server.calls) == 2

    # A transport error is never cached: each attempt reaches the server again.
    for _ in range(2):
        with pytest.raises(mcp_client.McpError):
            mcp_client.call_tool(URL_A, None, "broken", {"q": 1}, cache_ttl_s=60, cache_scope="alice")
    assert [c[1] for c in server.calls].count("broken") == 2
    failed = mcp_client.call_tools_parallel([job("broken", "z"), job("broken", "z")], cache_scope="alice")
    assert [r["ok"] for r in failed] == [False, False]
    assert [c[1] for c in server.calls].count("broken") == 4

    # A result the server flags as an error is not cached either.
    server.result_flag_error = True
    for _ in range(2):
        assert mcp_client.call_tool(URL_A, None, "search", {"q": 2}, cache_ttl_s=60, cache_scope="alice")["is_error"]
    assert [c[2] for c in server.calls].count({"q": 2}) == 2


def test_cache_stays_bounded(monkeypatch):
    server = SlowMcp(monkeypatch)
    monkeypatch.setattr(mcp_client, "MCP_CACHE_MAX", 5)
    for index in range(12):
        mcp_client.call_tool(URL_A, None, "search", {"i": index}, cache_ttl_s=60, cache_scope="alice")
        assert mcp_client.cache_size() <= 5
    assert mcp_client.cache_size() == 5
    # The oldest entries were evicted; the newest are still cached.
    mcp_client.call_tool(URL_A, None, "search", {"i": 11}, cache_ttl_s=60, cache_scope="alice")
    assert len(server.calls) == 12
    mcp_client.call_tool(URL_A, None, "search", {"i": 0}, cache_ttl_s=60, cache_scope="alice")
    assert len(server.calls) == 13
    assert mcp_client.MCP_CACHE_MAX == 5 and mcp_client.DEFAULT_CACHE_TTL_S == 60.0


def test_cached_calls_keep_the_ssrf_checks(monkeypatch):
    SlowMcp(monkeypatch)
    for url in ("http://169.254.169.254/mcp", "http://[::ffff:169.254.169.254]/mcp", "http://metadata.google.internal/mcp"):
        with pytest.raises(ValueError):
            mcp_client.call_tool(url, None, "search", {}, cache_ttl_s=60, cache_scope="alice")
        outcome = mcp_client.call_tools_parallel([{"server": {"url": url}, "name": "search", "arguments": {}}], cache_scope="alice")
        assert outcome[0]["ok"] is False
    assert mcp_client.cache_size() == 0


# ---------------------------------------------------------------- bi-temporal memory and erasure


@pytest.fixture
def workspace(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "memory.db"))
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}).raise_for_status()
        yield client, client.app.state.store


def second_client(client, store):
    password = "other-" + os.environ["TEAM_PASSWORD"]
    store.team_user("other", password)
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": password}).raise_for_status()
    return other


MEMORY = "/api/v1/companion/memory"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def test_memory_items_are_stamped_and_superseded_with_history(workspace):
    client, store = workspace
    created = client.put(MEMORY, json={"name": "Currency", "value": "USD"}).json()
    assert ISO.match(created["valid_from"]) and created["invalid_at"] is None and created["superseded_by"] is None
    same = client.put(MEMORY, json={"name": "currency", "value": "USD"}).json()
    assert same["id"] == created["id"] and same["valid_from"] == created["valid_from"]
    assert client.get(MEMORY + "?include_history=true").json() == [same]  # Same value: no new version.

    time.sleep(0.01)
    updated = client.put(MEMORY, json={"name": "Currency", "value": "CAD"}).json()
    assert updated["id"] == created["id"] and updated["value"] == "CAD" and updated["invalid_at"] is None
    assert updated["valid_from"] > created["valid_from"]
    client.put(MEMORY, json={"name": "Tone", "value": "brief"})

    current = client.get(MEMORY).json()
    assert [(m["name"], m["value"]) for m in current] == [("Currency", "CAD"), ("Tone", "brief")]
    assert all(m["invalid_at"] is None for m in current)

    history = client.get(MEMORY, params={"include_history": True}).json()
    assert len(history) == 3
    old = next(m for m in history if m["value"] == "USD")
    assert old["id"] != created["id"]
    assert old["invalid_at"] == updated["valid_from"] and old["superseded_by"] == updated["id"]
    assert old["valid_from"] == created["valid_from"]
    # The agent's prompt reads only current values.
    assert [p["value"] for p in store.list("preference", "demo")] == ["CAD", "brief"]


def test_a_legacy_item_without_stamps_is_still_listed_and_superseded(workspace):
    client, store = workspace
    ident = timeline.stable_key("demo", "preference", "currency")
    store.create("preference", "demo", {"name": "Currency", "value": "USD"}, ident)
    assert client.get(MEMORY).json() == [
        {"id": ident, "name": "Currency", "value": "USD", "valid_from": None, "invalid_at": None, "superseded_by": None}
    ]
    client.put(MEMORY, json={"name": "Currency", "value": "CAD"})
    old = [m for m in client.get(MEMORY + "?include_history=true").json() if m["value"] == "USD"]
    assert len(old) == 1 and old[0]["superseded_by"] == ident and ISO.match(old[0]["valid_from"])


def test_soft_delete_keeps_the_existing_behaviour(workspace):
    client, _ = workspace
    item = client.put(MEMORY, json={"name": "Currency", "value": "USD"}).json()
    client.put(MEMORY, json={"name": "Currency", "value": "CAD"})
    assert client.delete(MEMORY + "/" + item["id"]).json() == {"removed": True}
    assert client.get(MEMORY).json() == []
    assert client.delete(MEMORY + "/" + item["id"]).status_code == 404


def test_atomic_erasure_purges_the_chain_and_its_chat_entries_for_one_owner_only(workspace):
    client, store = workspace
    other = second_client(client, store)
    first = client.put(MEMORY, json={"name": "Salary", "value": "90000"}).json()
    client.put(MEMORY, json={"name": "Salary", "value": "95000"})
    client.put(MEMORY, json={"name": "Salary", "value": "99000"})
    keep = client.put(MEMORY, json={"name": "Tone", "value": "brief"}).json()
    theirs = other.put(MEMORY, json={"name": "Salary", "value": "50000"}).json()
    other.put(MEMORY, json={"name": "Salary", "value": "51000"})

    # The chat command that saved a value, its reply and its job hold the value too.
    job_id = timeline.stable_key("demo", "chat", "turn-salary")
    store.create("job", "demo", {"operation": "chat", "status": "complete", "arguments": {"message": "Remember my salary is 90000", "turn_id": "turn-salary"}}, job_id)
    with store.sessions.begin() as session:
        timeline.append(session, "demo", "ask:turn-salary", "user", "Remember my salary is 90000", {"job_id": job_id})
        timeline.append(session, "demo", "reply:" + job_id, "assistant", "Saved your preference for salary.", {"job_id": job_id, "memory_command": True})
        timeline.append(session, "demo", "ask:other", "user", "What is my tone?", {})
        timeline.append(session, "other", "ask:theirs", "user", "Remember my salary is 50000", {})

    history = client.get(MEMORY + "?include_history=true").json()
    version = next(m for m in history if m["value"] == "95000")
    assert len([m for m in history if m["name"] == "Salary"]) == 3

    # Another account can neither erase nor hard-delete this owner's item or its versions.
    assert other.post(MEMORY + "/" + first["id"] + "/erase").status_code == 404
    assert other.post(MEMORY + "/" + version["id"] + "/erase").status_code == 404
    assert other.delete(MEMORY + "/" + first["id"] + "?hard=true").status_code == 404
    assert len(client.get(MEMORY + "?include_history=true").json()) == 4

    # Erasing through any version removes the whole chain.
    erased = client.post(MEMORY + "/" + version["id"] + "/erase")
    assert erased.status_code == 200
    assert erased.json() == {"deleted": True, "id": version["id"], "purged_versions": 3, "purged_entries": 2}
    assert client.get(MEMORY + "?include_history=true").json() == [keep]
    contents = [e["content"] for e in timeline.page(store, "demo", limit=100)["entries"]]
    assert contents == ["What is my tone?"]
    assert store.get("job", job_id, "demo")["arguments"]["message"] == "[erased]"
    assert "90000" not in json.dumps(store.list("job", "demo"))
    assert client.post(MEMORY + "/" + first["id"] + "/erase").status_code == 404

    # The other account is untouched.
    theirs_now = other.get(MEMORY + "?include_history=true").json()
    assert sorted(m["value"] for m in theirs_now) == ["50000", "51000"]
    assert [e["content"] for e in timeline.page(store, "other", limit=100)["entries"]] == ["Remember my salary is 50000"]

    # DELETE ?hard=true is the same erasure.
    hard = other.delete(MEMORY + "/" + theirs["id"] + "?hard=true").json()
    assert hard["removed"] is True and hard["deleted"] is True and hard["purged_versions"] == 2 and hard["purged_entries"] == 1
    assert other.get(MEMORY + "?include_history=true").json() == []
    assert client.get(MEMORY).json() == [keep]


def test_forget_in_chat_erases_the_whole_memory_chain_and_its_remember_entries(workspace):
    from quantara.commands import command

    client, store = workspace
    other = second_client(client, store)
    client.put(MEMORY, json={"name": "Salary", "value": "90000"})
    client.put(MEMORY, json={"name": "Salary", "value": "95000"})
    keep = client.put(MEMORY, json={"name": "Tone", "value": "brief"}).json()
    other.put(MEMORY, json={"name": "Salary", "value": "50000"})
    with store.sessions.begin() as session:
        timeline.append(session, "demo", "ask:turn-salary", "user", "Remember my salary is 95000", {})
    assert len(client.get(MEMORY + "?include_history=true").json()) == 3

    reply = command(store, "demo", Chat(message="Forget my salary.", turn_id="turn-forget-1"))
    assert reply["content"] == "Removed the saved preference for salary." and reply["memory_command"] is True
    # No stale version is left behind, and neither is the chat entry that held the value.
    assert client.get(MEMORY + "?include_history=true").json() == [keep]
    assert store.list(companion.MEMORY_HISTORY_KIND, "demo") == []
    assert "95000" not in json.dumps(timeline.page(store, "demo", limit=100)["entries"])
    # Forgetting again finds nothing; the other account keeps its own item.
    again = command(store, "demo", Chat(message="forget salary", turn_id="turn-forget-2"))
    assert again["content"].startswith("I couldn") and "salary" in again["content"]
    assert [m["value"] for m in other.get(MEMORY).json()] == ["50000"]


def test_erasure_refuses_other_record_kinds_and_anonymous_callers(workspace):
    client, store = workspace
    report = store.create("report", "demo", {"name": "risk", "result": {}})
    assert client.post(MEMORY + "/" + report["id"] + "/erase").status_code == 404
    assert store.get("report", report["id"], "demo")
    item = client.put(MEMORY, json={"name": "Currency", "value": "CAD"}).json()
    anonymous = TestClient(client.app)
    assert anonymous.post(MEMORY + "/" + item["id"] + "/erase").status_code == 401
    assert client.get(MEMORY).json()[0]["id"] == item["id"]


def test_atomic_erasure_rolls_back_completely_on_mid_transaction_failure(workspace, monkeypatch):
    from sqlalchemy.orm import Session

    client, store = workspace
    first = client.put(MEMORY, json={"name": "Salary", "value": "90000"}).json()
    client.put(MEMORY, json={"name": "Salary", "value": "95000"}).json()
    job_id = store.create("job", "demo", {"operation": "chat", "arguments": {"message": "Remember my salary is 90000"}})["id"]
    with store.sessions.begin() as session:
        timeline.append(session, "demo", "ask:rollback-salary", "user", "Remember my salary is 90000", {"job_id": job_id})
        timeline.append(session, "demo", "reply:" + job_id, "assistant", "Saved your preference for salary.", {"job_id": job_id, "memory_command": True})

    real_delete = Session.delete
    delete_calls = {"n": 0}

    def failing_delete(self, instance):
        delete_calls["n"] += 1
        if delete_calls["n"] == 3:
            raise RuntimeError("simulated mid-transaction failure")
        return real_delete(self, instance)

    monkeypatch.setattr(Session, "delete", failing_delete)
    with pytest.raises(RuntimeError, match="simulated mid-transaction failure"):
        companion.erase_memory(store, "demo", first["id"])

    monkeypatch.undo()
    # Nothing was partially deleted or scrubbed: records, versions, timeline entries and job all remain intact.
    history = client.get(MEMORY + "?include_history=true").json()
    assert sorted(m["value"] for m in history) == ["90000", "95000"]
    contents = [e["content"] for e in timeline.page(store, "demo", limit=100)["entries"]]
    assert "Remember my salary is 90000" in contents
    assert "Saved your preference for salary." in contents
    assert store.get("job", job_id, "demo")["arguments"]["message"] == "Remember my salary is 90000"


# ---------------------------------------------------------------- prompt prefix and LLM telemetry


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}:\d{2}")


def common_prefix(a, b):
    size = 0
    for x, y in zip(a, b):
        if x != y:
            break
        size += 1
    return a[:size]


def test_system_prompts_share_a_static_prefix_without_timestamps_or_ids():
    one = build_system_prompt("Now 2026-12-07T09:00:00Z. Records: {\"id\": \"0f8fad5b-d9cb-469f-a165-70867728950e\"}")
    two = build_system_prompt("Now 2027-01-01T23:59:59Z. Records: {}")
    shared = common_prefix(one, two)
    assert shared.startswith(STATIC_SYSTEM_PREFIX) and len(STATIC_SYSTEM_PREFIX) >= 200
    assert not UUID.search(STATIC_SYSTEM_PREFIX) and not TIMESTAMP.search(STATIC_SYSTEM_PREFIX)
    assert build_system_prompt("x", static_prefix="P:") == "P:x"


def say(text):
    return [{"message": {"role": "assistant", "content": text}, "done": True, **DONE}]


def call(*calls):
    return [{"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]}, "done": True, **DONE}]


class Ollama:
    """A fake Ollama: `streams` answer the main model, `posts` answer the specialists."""

    def __init__(self, monkeypatch, streams=(), posts=()):
        self.requests, self.streams, self.posts = [], list(streams), list(posts)
        monkeypatch.setattr(httpx, "stream", self.stream)
        monkeypatch.setattr(httpx, "post", self.post)

    def stream(self, method, url, **kwargs):
        self.requests.append(kwargs["json"])
        lines = self.streams.pop(0)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            def iter_lines(self):
                for chunk in lines:
                    yield json.dumps(chunk)

        return Response()

    def post(self, url, **kwargs):
        self.requests.append(kwargs["json"])
        body = self.posts.pop(0)

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return body

        return Response()


def agent(tmp_path, store=None, run_tool=None):
    store = store or Store("sqlite://")
    settings = replace(Settings(), runtime=tmp_path, llm_think=False)
    return LocalAgent(settings, store, Retrieval(tmp_path, "test"), run_tool or (lambda *_: {}))


def connect(store, owner, url, name="Articles"):
    tools = [{"name": "search_articles", "description": "Search articles.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}}]
    return store.create("mcp_server", owner, {"name": name, "url": url, "enabled": True, "auth_token": None, "status": "connected", "tools": tools, "last_checked_at": None, "last_error": None})


def test_main_answers_open_with_the_static_prefix_whatever_the_request(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    fake = Ollama(monkeypatch, [say("Plain answer one."), say("Plain answer two.")])
    instance.chat("team", Chat(message="What is a bond?"))
    instance.store.create("report", "team", {"name": "risk", "result": {"value_at_risk": 0.1}})
    instance.chat("team", Chat(message="Give me a deep dive on duration.", deep_research=True))
    first, second = (r["messages"][0]["content"] for r in fake.requests)
    assert first != second
    assert first.startswith(STATIC_SYSTEM_PREFIX) and second.startswith(STATIC_SYSTEM_PREFIX)
    assert "structured answer" in second[len(STATIC_SYSTEM_PREFIX):]
    assert "Keep the explanation under 200 words" in first[len(STATIC_SYSTEM_PREFIX):]


def test_tool_dispatch_and_ollama_chat_record_spans(tmp_path, monkeypatch):
    server = SlowMcp(monkeypatch, delay=0.15)
    instance = agent(tmp_path)
    mine = connect(instance.store, "team", URL_A)
    connect(instance.store, "other", URL_B, name="Theirs")
    name = "mcp__" + mine["id"].replace("-", "")[:8] + "__search_articles"
    fake = Ollama(
        monkeypatch,
        [
            call((name, {"query": "rates"}), (name, {"query": "yields"}), ("not_a_tool", {})),
            say("Done."),
        ],
    )
    started = time.perf_counter()
    result = instance.chat("team", Chat(message="Find recent articles about rates and yields"))
    elapsed = time.perf_counter() - started
    # Both MCP calls of the turn ran at once, and the results kept the model's order.
    assert sorted(c[2]["query"] for c in server.calls) == ["rates", "yields"]
    assert server.peak_in_flight >= 2, server.peak_in_flight
    assert elapsed < 0.6, elapsed
    tool_messages = [m for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    assert [json.loads(json.loads(m["content"])["result"])["echo"]["query"] for m in tool_messages[:2]] == ["rates", "yields"]
    assert "error" in json.loads(tool_messages[2]["content"])
    assert [c["name"] for c in result["tools"]] == ["search_articles", "search_articles", "not_a_tool"]
    assert [c.get("arguments", {}).get("query") for c in result["tools"][:2]] == ["rates", "yields"]

    spans = telemetry.snapshot_metrics()["spans"]
    assert spans["llm_tool:" + name]["count"] == 2 and spans["llm_tool:" + name]["errors"] == 0
    assert spans["llm_tool:unknown"]["count"] == 1 and spans["llm_tool:unknown"]["errors"] == 1
    assert spans["mcp:search_articles"]["count"] == 2
    assert spans["llm:ollama_chat"]["count"] == 2 and spans["llm:ollama_chat"]["p95_ms"] >= 0
    # The batch was cached for this owner only.
    assert mcp_client.cache_size() == 2


def test_a_failed_ollama_chat_is_recorded_as_an_error(tmp_path, monkeypatch):
    instance = agent(tmp_path)

    def refuse(*_args, **_kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "stream", refuse)
    monkeypatch.setattr(httpx, "post", refuse)
    result = instance.chat("team", Chat(message="What is a bond?"))
    assert result["warning"]
    span = telemetry.snapshot_metrics()["spans"]["llm:ollama_chat"]
    assert span["count"] == 1 and span["errors"] == 1


def test_telemetry_route_exposes_llm_spans(workspace):
    client, _ = workspace
    telemetry.record_span("llm", "ollama_chat", 12.0)
    telemetry.record_span("llm_tool", "analyze_risk", 3.0, ok=False)
    spans = client.get("/api/v1/telemetry").json()["spans"]
    assert spans["llm:ollama_chat"]["count"] == 1
    assert spans["llm_tool:analyze_risk"]["errors"] == 1
    assert llm.STATIC_SYSTEM_PREFIX is STATIC_SYSTEM_PREFIX
