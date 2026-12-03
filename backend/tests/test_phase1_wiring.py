"""Phase 1 wiring: statistical and public-data endpoints and agent tools, proactive studies, deep
research, research ideas, proposals, monitors and the scheduler."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
import time
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from quantara import data_sources, market, monitors, quant_stats, rl, routine_settings as cfg
from quantara import routines, watches
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.llm import (
    FOLLOW_UPS,
    QUANT_TOOLS,
    SOURCE_TOOLS,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    TOOL_TO_OPERATION,
    proactive_quant_triggers,
)
from quantara.schemas import Chat
from quantara.service import Services

import test_monitors
from test_monitors import correlated, returns_dataset, volatility

OWNER = "demo"
BASE = "/api/v1/companion/"
DONE = {"done_reason": "stop", "eval_count": 5, "eval_duration": 1_000_000}
APPROVED = {"message": {"role": "assistant", "content": '{"approved": true, "issue": ""}'}, "done_reason": "stop"}


# ---------------------------------------------------------------- fixtures and fakes


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def ws(tmp_path):
    config = replace(
        Settings(),
        runtime=tmp_path,
        database_url="sqlite:///" + str(tmp_path / "phase1.db"),
    )
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


@pytest.fixture
def bob(ws):
    """A second signed-in account on the same server."""
    client, store = ws
    store.team_user("bob", "bob-password")
    other = TestClient(client.app)
    login(other, "bob", "bob-password")
    return other


def save(store, data, owner=OWNER):
    return test_monitors.save(store, data, owner)


def fixture_dataset(store, owner=OWNER):
    return store.create("dataset", owner, market.fixture().model_dump(mode="json"))["id"]


def wait(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(400):
        job = client.get("/api/v1/jobs/" + identifier).json()
        if job["status"] in ("complete", "failed", "cancelled"):
            assert job["status"] == "complete", job
            return job["result"]
        time.sleep(0.03)
    pytest.fail("Job timeout")


def say(text):
    return [{"message": {"role": "assistant", "content": text}, "done": True, **DONE}]


def think(text):
    return {"message": {"role": "assistant", "thinking": text}, "done": False}


def call(*calls):
    return [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls],
            },
            "done": True,
            **DONE,
        }
    ]


class Ollama:
    """A fake Ollama: `streams` answer the main model, `posts` the specialists, in order."""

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


def services(tmp_path, store=None, **changes):
    store = store or Store("sqlite://")
    values = dict(runtime=tmp_path, llm_think=False)
    return Services(store, replace(Settings(), **{**values, **changes})), store


# ---------------------------------------------------------------- quantitative endpoints


QUANT_ROUTES = [
    ("covariance", {}),
    ("distribution", {"symbols": ["AAPL", "MSFT"]}),
    ("cointegration", {"symbol_a": "AAPL", "symbol_b": "MSFT"}),
    ("regime", {"window": 15}),
    ("monte-carlo", {"paths": 200, "horizon_days": 20}),
    ("hrp", {"symbols": ["AAPL", "MSFT", "SPY"]}),
]


@pytest.mark.parametrize("route,extra", QUANT_ROUTES)
def test_quant_endpoints_run_the_statistic_and_save_an_inspectable_report(ws, route, extra):
    client, store = ws
    dataset = fixture_dataset(store)
    result = wait(client, client.post("/api/v1/quant/" + route, json={"dataset_id": dataset, **extra}))
    assert result["statistical_takeaways"] and result["dataset_id"] == dataset
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == route.replace("-", "_")
    assert report["result"]["statistical_takeaways"] == result["statistical_takeaways"]
    assert any(r["id"] == result["report_id"] for r in client.get("/api/v1/reports").json())


def test_quant_endpoint_results_match_the_library_and_validate_input(ws):
    client, store = ws
    dataset = fixture_dataset(store)
    result = wait(client, client.post("/api/v1/quant/covariance", json={"dataset_id": dataset, "shrinkage": 0.2}))
    direct = quant_stats.covariance_analysis(market.fixture(), None, 0.2)
    assert result["pca"] == direct["pca"] and result["shrinkage_intensity"] == 0.2
    for body in (
        {"dataset_id": dataset, "shrinkage": 2},
        {"dataset_id": dataset, "symbols": []},
        {"dataset_id": dataset, "unknown": 1},
    ):
        assert client.post("/api/v1/quant/covariance", json=body).status_code == 422
    assert client.post("/api/v1/quant/monte-carlo", json={"dataset_id": dataset, "paths": 5}).status_code == 422
    assert client.post("/api/v1/quant/regime", json={"dataset_id": dataset, "window": 1}).status_code == 422
    assert client.post("/api/v1/quant/hrp", json={}).status_code == 422
    assert client.post("/api/v1/quant/hrp", json={"dataset_id": dataset}).status_code == 200


def test_quant_jobs_only_read_the_callers_own_datasets(ws, bob):
    client, store = ws
    dataset = fixture_dataset(store)
    job = bob.post("/api/v1/quant/hrp", json={"dataset_id": dataset}).json()
    for _ in range(200):
        state = bob.get("/api/v1/jobs/" + job["id"]).json()
        if state["status"] in ("complete", "failed"):
            break
        time.sleep(0.03)
    assert state["status"] == "failed" and "report_id" not in (state["result"] or {})


def test_quant_and_source_endpoints_need_a_signed_in_user(ws):
    client, _ = ws
    anonymous = TestClient(client.app)
    for path in ("quant/hrp", "sources/sec", "sources/fred", "sources/arxiv", "sources/fundamentals"):
        assert anonymous.post("/api/v1/" + path, json={}).status_code == 401
    assert anonymous.get("/api/v1/sources/presets").status_code == 401


# ---------------------------------------------------------------- public-data endpoints


def source(provider, name="Item"):
    return {"title": name, "url": f"https://example.test/{provider}/{name}", "snippet": "A snippet.", "provider": provider}


def test_source_endpoints_return_the_connector_result_with_sources(ws, monkeypatch):
    client, _ = ws
    seen = {}

    def fake(name, provider):
        def run(*args):
            seen[name] = args
            return {"as_of": "2026-01-01T00:00:00+00:00", "sources": [source(provider, name)]}

        return run

    monkeypatch.setattr(data_sources, "sec_filings", fake("sec", "sec-edgar"))
    monkeypatch.setattr(data_sources, "fred_series", fake("fred", "fred"))
    monkeypatch.setattr(data_sources, "arxiv_papers", fake("arxiv", "arxiv"))
    monkeypatch.setattr(data_sources, "yahoo_fundamentals", fake("fundamentals", "yahoo-finance"))
    cases = [
        ("sec", {"symbol": "AAPL", "forms": ["10-K"], "limit": 3}, "sec", ("AAPL", ["10-K"], 3)),
        ("fred", {"series_id": "DGS10"}, "fred", ("DGS10", 12)),
        ("arxiv", {"query": "risk parity"}, "arxiv", ("risk parity", "q-fin", 5)),
        ("fundamentals", {"symbol": "MSFT"}, "fundamentals", ("MSFT",)),
    ]
    for route, body, key, args in cases:
        result = wait(client, client.post("/api/v1/sources/" + route, json=body))
        assert result["sources"][0]["url"].startswith("https://example.test/") and "report_id" not in result
        assert seen[key] == args
    assert client.post("/api/v1/sources/fred", json={"series_id": "X", "observations": 0}).status_code == 422
    assert client.post("/api/v1/sources/sec", json={"symbol": "AAPL", "limit": 99}).status_code == 422


def test_a_failing_source_fails_the_job_not_the_server(ws, monkeypatch):
    client, _ = ws

    def refuse(*_):
        raise ValueError("FRED series NOPE returned no numeric observations")

    monkeypatch.setattr(data_sources, "fred_series", refuse)
    job = client.post("/api/v1/sources/fred", json={"series_id": "NOPE"}).json()
    for _ in range(200):
        state = client.get("/api/v1/jobs/" + job["id"]).json()
        if state["status"] in ("complete", "failed"):
            break
        time.sleep(0.03)
    assert state["status"] == "failed" and "NOPE" in state["error"]


def test_source_presets_list_fred_series_and_built_in_sources(ws):
    client, _ = ws
    body = client.get("/api/v1/sources/presets").json()
    assert body["fred"] == data_sources.FRED_PRESETS
    assert [s["id"] for s in body["built_in"]] == ["sec", "fred", "arxiv", "fundamentals"]
    for item in body["built_in"]:
        assert item["requires_key"] is False and item["endpoint"] == "/api/v1/sources/" + item["id"]


# ---------------------------------------------------------------- agent tools


def test_every_new_tool_is_registered_and_runs_a_job_operation():
    new = QUANT_TOOLS + SOURCE_TOOLS
    assert len(new) == 10 and set(new) == set(TOOL_TO_OPERATION)
    for name in new:
        assert name in TOOL_SCHEMAS and TOOL_DESCRIPTIONS[name]


def test_the_model_can_cite_public_sources_from_a_data_connector(tmp_path, monkeypatch):
    agent, store = services(tmp_path)
    filing = source("sec-edgar", "AAPL-10K")
    monkeypatch.setattr(
        data_sources,
        "sec_filings",
        lambda symbol, forms, limit: {"symbol": symbol, "filings": [{"form": "10-K"}], "as_of": "now", "sources": [filing]},
    )
    ollama = Ollama(
        monkeypatch,
        streams=[
            call(("fetch_sec_filings", {"symbol": "AAPL"})),
            say("Apple's latest annual report is on EDGAR [web:W1]."),
        ],
    )
    result = agent.agent.chat("team", Chat(message="Show me Apple's recent filings"))
    [record] = result["tools"]
    assert record["name"] == "fetch_sec_filings" and record["source_count"] == 1
    [web] = result["web_sources"]
    assert web["url"] == filing["url"] and web["server"] == "SEC EDGAR" and len(web["id"]) == 12
    assert f"[web:{web['id']}]" in result["content"] and not result["citation_validation"]["invalid"]
    tool_message = next(m for m in ollama.requests[1]["messages"] if m["role"] == "tool")
    assert filing["url"] in tool_message["content"]


def test_an_unreachable_source_becomes_a_tool_error_the_model_can_report(tmp_path, monkeypatch):
    agent, _ = services(tmp_path)

    def down(*_):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(data_sources, "fred_series", down)
    Ollama(monkeypatch, streams=[call(("fetch_fred_series", {"series_id": "DGS10"})), say("FRED could not be reached.")])
    result = agent.agent.chat("team", Chat(message="What is the 10-year yield?"))
    assert result["tools"][0]["name"] == "fetch_fred_series" and "unreachable" in result["tools"][0]["error"]
    assert result["content"] == "FRED could not be reached." and not result["warning"]


# ---------------------------------------------------------------- proactive statistical studies


DATASET = {"id": "ds1", "symbols": ["AAPL", "MSFT", "SPY"]}


@pytest.mark.parametrize(
    "message,tool",
    [
        ("Explain the covariance and effective bets of my portfolio", "analyze_covariance"),
        ("What does PCA say about these holdings?", "analyze_covariance"),
        ("Is there tail risk? Check kurtosis and the Sortino ratio", "analyze_distribution"),
        ("Are AAPL and MSFT cointegrated? What is the half-life?", "test_cointegration"),
        ("Is the volatility regime changing? Show the EWMA", "analyze_regime"),
        ("Run a Monte Carlo bootstrap for me", "simulate_monte_carlo"),
        ("Compare hierarchical risk parity weights", "allocate_hrp"),
    ],
)
def test_a_statistical_question_selects_the_matching_study(message, tool):
    assert [name for name, _ in proactive_quant_triggers(message, DATASET)] == [tool]


def test_trigger_arguments_follow_named_tickers_then_holdings_then_the_dataset():
    [(_, args)] = proactive_quant_triggers("Are AAPL and SPY cointegrated?", DATASET)
    assert args == {"dataset_id": "ds1", "symbol_a": "AAPL", "symbol_b": "SPY"}
    held = {"holdings": {"MSFT": 5, "SPY": 2, "ZZZZ": 1}}
    [(_, args)] = proactive_quant_triggers("Show the covariance structure", DATASET, held)
    assert args == {"dataset_id": "ds1", "symbols": ["MSFT", "SPY"]}
    [(_, args)] = proactive_quant_triggers("Show the covariance structure", DATASET)
    assert args == {"dataset_id": "ds1"}
    [(_, args)] = proactive_quant_triggers("Run a Monte Carlo simulation", DATASET, held)
    assert args["weights"] == {"MSFT": 0.5, "SPY": 0.5}
    [(_, args)] = proactive_quant_triggers("Do they co-integrate? cointegration please", DATASET)
    assert (args["symbol_a"], args["symbol_b"]) == ("AAPL", "MSFT")


def test_no_trigger_without_a_dataset_an_intent_or_enough_symbols():
    assert proactive_quant_triggers("covariance please", None) == []
    assert proactive_quant_triggers("covariance please", {"id": "", "symbols": []}) == []
    assert proactive_quant_triggers("What is the capital of France?", DATASET) == []
    assert proactive_quant_triggers("covariance", {"id": "d", "symbols": ["AAPL"]}) == []
    assert len(proactive_quant_triggers("covariance, kurtosis, hrp and monte carlo", DATASET)) == 2


def test_deep_research_adds_the_core_checks_once():
    names = [n for n, _ in proactive_quant_triggers("covariance deep dive", DATASET, deep=True)]
    assert names == ["analyze_covariance", "analyze_regime", "analyze_distribution"]
    assert [n for n, _ in proactive_quant_triggers("hello", DATASET, deep=True)] == [
        "analyze_covariance",
        "analyze_regime",
        "analyze_distribution",
    ]


def test_follow_ups_cover_every_study_and_skip_what_was_just_run():
    assert set(FOLLOW_UPS) == set(QUANT_TOOLS)
    from quantara.llm import follow_up_actions

    chips = follow_up_actions(["analyze_covariance"])
    assert [c["tool"] for c in chips] == ["hrp", "regime", "monte_carlo"]
    assert all(set(c) == {"label", "tool", "prompt"} and c["label"] and c["prompt"] for c in chips)
    assert "regime" not in [c["tool"] for c in follow_up_actions(["analyze_covariance", "analyze_regime"])]


def test_chat_runs_the_matching_study_first_and_explains_its_takeaways(tmp_path, monkeypatch):
    agent, store = services(tmp_path)
    dataset = fixture_dataset(store, "team")
    ollama = Ollama(monkeypatch, streams=[say("The assets share about two independent bets [report:R1].")])
    result = agent.agent.chat("team", Chat(message="Explain the covariance structure of my dataset", dataset_id=dataset))
    # The model was asked once: the study had already run in Python.
    assert len(ollama.requests) == 1
    [record] = result["tools"]
    assert record["name"] == "analyze_covariance" and record["proactive"] is True
    report = store.get("report", record["report_id"], "team")
    takeaways = report["result"]["statistical_takeaways"]
    messages = ollama.requests[0]["messages"]
    tool_message = messages[-1]
    assert tool_message["role"] == "tool" and messages[-2]["tool_calls"][0]["function"]["name"] == "analyze_covariance"
    shown = json.loads(tool_message["content"])
    assert shown["statistical_takeaways"] == [t[:500] for t in takeaways] and shown["citation"] == "report:R1"
    assert f"[report:{record['report_id']}]" in result["content"]
    assert not result["citation_validation"]["invalid"] and not result["warning"]
    actions = result["suggested_actions"]
    assert 1 <= len(actions) <= 3 and all(set(a) == {"label", "tool", "prompt"} for a in actions)
    assert "covariance" not in [a["tool"] for a in actions]
    assert result["conversation_id"]


def test_chat_without_a_statistical_question_runs_no_study_and_suggests_nothing(tmp_path, monkeypatch):
    agent, store = services(tmp_path)
    fixture_dataset(store, "team")
    ollama = Ollama(monkeypatch, streams=[say("Paris.")])
    result = agent.agent.chat("team", Chat(message="What is the capital of France?"))
    assert result["tools"] == [] and "suggested_actions" not in result and "deep_research" not in result
    assert not any(m["role"] == "tool" for m in ollama.requests[0]["messages"])


def test_a_study_that_cannot_run_is_skipped_quietly(tmp_path, monkeypatch):
    agent, store = services(tmp_path)
    short = returns_dataset({"AAA": np.full(3, 0.01), "BBB": np.full(3, 0.02)})
    dataset = store.create("dataset", "team", short.model_dump(mode="json"))["id"]
    Ollama(monkeypatch, streams=[say("Not enough history for that.")])
    result = agent.agent.chat("team", Chat(message="Show me the covariance", dataset_id=dataset))
    assert result["tools"] == [] and not result["warning"]
    assert any(s["activity"].startswith("Skipped analyze covariance") for s in result["steps"])


def test_a_model_called_study_is_also_followed_by_suggestions(tmp_path, monkeypatch):
    agent, store = services(tmp_path)
    dataset = fixture_dataset(store, "team")
    Ollama(
        monkeypatch,
        streams=[call(("allocate_hrp", {"dataset_id": dataset})), say("HRP weights are in the report.")],
    )
    result = agent.agent.chat("team", Chat(message="Please weigh these assets sensibly", dataset_id=dataset))
    assert result["tools"][0]["name"] == "allocate_hrp" and "proactive" not in result["tools"][0]
    assert [a["tool"] for a in result["suggested_actions"]] == ["covariance", "monte_carlo", "distribution"]


# ---------------------------------------------------------------- deep research


def run_turn(agent, message, **extra):
    return agent.agent.chat("team", Chat(message=message, turn_id="turn-deep-01", **extra))


def test_deep_research_uses_a_bigger_think_budget_answer_room_and_runs_core_checks(tmp_path, monkeypatch):
    agent, store = services(tmp_path, llm_think=True, llm_think_tokens=400, llm_max_tokens=600, llm_deep_think_tokens=1200)
    dataset = fixture_dataset(store, "team")
    ollama = Ollama(
        monkeypatch,
        streams=[[think("Weighing the three studies."), {**say("Findings [report:R1].")[0]}]],
        posts=[APPROVED],
    )
    result = run_turn(agent, "Please do a study", dataset_id=dataset, deep_research=True)
    body = ollama.requests[0]
    assert body["think"] is True and body["options"]["num_predict"] == 1200 + 1200
    assert result["deep_research"] is True
    assert [t["name"] for t in result["tools"]] == ["analyze_covariance", "analyze_regime", "analyze_distribution"]
    assert all(t["proactive"] and t["report_id"] for t in result["tools"])
    assert [m["role"] for m in body["messages"]].count("tool") == 3
    assert any(s["activity"].startswith("Deep research:") for s in result["steps"])
    assert "structured answer" in body["messages"][0]["content"]
    assert result["reasoning"] == "Weighing the three studies."
    assert 1 <= len(result["suggested_actions"]) <= 3


def test_a_trigger_phrase_turns_deep_research_on_and_a_plain_turn_keeps_the_small_budgets(tmp_path, monkeypatch):
    agent, store = services(tmp_path, llm_think=True, llm_think_tokens=400, llm_max_tokens=600, llm_deep_think_tokens=1200)
    ollama = Ollama(monkeypatch, streams=[[say("Plain answer.")[0]], [say("Deeper answer.")[0]]], posts=[])
    plain = run_turn(agent, "What is the capital of France?")
    assert "deep_research" not in plain
    assert ollama.requests[0]["options"]["num_predict"] == 600 + 400
    for phrase in ("deep research", "Deep dive", "thoroughly analyze", "Comprehensive research"):
        from quantara.llm import DEEP_RESEARCH

        assert DEEP_RESEARCH.search(f"Please {phrase} on rates")
    deep = agent.agent.chat("team", Chat(message="Give me a deep dive on the euro", turn_id="turn-deep-02"))
    assert deep["deep_research"] is True
    assert ollama.requests[1]["options"]["num_predict"] == 1200 + 1200


def test_deep_research_allows_ten_tool_turns_but_a_normal_turn_only_four(tmp_path, monkeypatch):
    def loop(count, **extra):
        agent, store = services(tmp_path)
        dataset = fixture_dataset(store, "team")
        calls = [call(("allocate_hrp", {"dataset_id": dataset})) for _ in range(count)]
        ollama = Ollama(monkeypatch, streams=calls + [say("Done.")], posts=[APPROVED])
        return agent.agent.chat("team", Chat(message="Weigh the assets sensibly", dataset_id=dataset, **extra)), ollama

    result, ollama = loop(6)
    assert result["warning"].startswith("Tool loop limit") and len(ollama.requests) == 4
    result, ollama = loop(6, deep_research=True)
    assert not result["warning"] and result["content"].startswith("Done.") and len(ollama.requests) == 8


def test_the_deep_research_flag_is_accepted_by_the_message_contract(ws):
    client, _ = ws
    body = {"turn_id": "deep-contract-1", "message": "Give me a deep dive on my portfolio", "deep_research": True}
    job = client.post(BASE + "messages", json=body).json()
    assert job["arguments"]["deep_research"] is True
    assert client.post(BASE + "messages", json={**body, "deep_research": "maybe"}).status_code == 422


# ---------------------------------------------------------------- research ideas


def ideas_workspace(store, owner=OWNER):
    """HELDA/HELDB move together and LOWCORR does not: a diversifier idea for LOWCORR."""
    dataset = save(store, correlated(), owner)
    store.create(
        "portfolio",
        owner,
        {
            "name": "Core",
            "currency": "USD",
            "transactions": [
                {"external_id": "d", "timestamp": "2025-01-02T14:30:00Z", "type": "deposit", "amount": 50000},
                {"external_id": "a", "timestamp": "2025-01-03T14:30:00Z", "type": "buy", "symbol": "HELDA", "quantity": 10, "price": 100},
                {"external_id": "b", "timestamp": "2025-01-03T14:30:00Z", "type": "buy", "symbol": "HELDB", "quantity": 10, "price": 100},
            ],
        },
    )
    return dataset


def local(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo("America/Toronto")).astimezone(timezone.utc)


def test_the_ideas_endpoint_screens_the_callers_data_holdings_and_watchlist(ws, bob):
    client, store = ws
    empty = client.get(BASE + "ideas").json()
    assert empty["ideas"] == [] and empty["screened_datasets"] == 0 and empty["disclaimer"]
    ideas_workspace(store)
    found = client.get(BASE + "ideas").json()
    assert found["screened_datasets"] == 1 and found["uses_fixture"] is False
    assert any(i["kind"] == "diversifier" and i["symbols"] == ["LOWCORR"] for i in found["ideas"])
    for idea in found["ideas"]:
        assert set(idea) == {"id", "kind", "title", "summary", "metric_label", "symbols", "dataset_id", "score", "action"}
        assert set(idea["action"]) == {"tool", "prompt"}
    assert bob.get(BASE + "ideas").json()["ideas"] == []


def test_research_ideas_is_the_seventh_routine_and_on_for_balanced_and_engaged_only(ws):
    client, _ = ws
    assert cfg.ROUTINE_IDS[-1] == "research_ideas" and len(cfg.ROUTINE_IDS) == 7
    saved = client.get(BASE + "settings").json()
    assert saved["routines"]["research_ideas"] == {"enabled": True, "time": "12:30"}
    assert cfg.PRESETS["balanced"] > cfg.PRESETS["quiet"] and "research_ideas" in cfg.PRESETS["engaged"]
    quiet = client.put(BASE + "settings", json={"proactivity": "quiet"}).json()
    assert quiet["routines"]["research_ideas"]["enabled"] is False
    custom = client.put(BASE + "settings", json={"routines": {"research_ideas": {"enabled": True, "time": "13:15"}}}).json()
    assert custom["proactivity"] == "custom" and custom["routines"]["research_ideas"]["time"] == "13:15"
    listing = {r["id"]: r for r in client.get(BASE + "routines").json()}
    assert list(listing) == list(cfg.ROUTINE_IDS)
    assert listing["research_ideas"]["schedule"] == "Market days at 13:15" and listing["research_ideas"]["enabled"]
    assert client.put(BASE + "settings", json={"routines": {"research_ideas": {"time": "25:00"}}}).status_code == 422


@pytest.mark.parametrize(
    "level,enabled", [("quiet", False), ("balanced", True), ("engaged", True), ("custom", True)]
)
def test_settings_saved_before_research_ideas_existed_load_with_a_consistent_default(ws, level, enabled):
    client, store = ws
    old = cfg.CompanionSettings().model_dump(mode="json")
    old["proactivity"] = level
    del old["routines"]["research_ideas"]
    if level == "quiet":
        for name in ("morning_brief", "closing_brief", "weekly_review"):
            old["routines"][name]["enabled"] = False
    store.create("companion_settings", OWNER, old, cfg.settings_key(OWNER))
    loaded = client.get(BASE + "settings").json()
    assert loaded["routines"]["research_ideas"]["enabled"] is enabled and loaded["proactivity"] == level


def test_the_routine_posts_ideas_once_a_day_with_suggested_actions(ws):
    client, store = ws
    ideas_workspace(store)
    routines.tick(store, local(2025, 3, 4, 11, 0))  # arms the routine
    assert not [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("routine") == "research_ideas"]
    routines.tick(store, local(2025, 3, 4, 12, 35))
    routines.tick(store, local(2025, 3, 4, 12, 50))
    posted = [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("routine") == "research_ideas"]
    assert len(posted) == 1 and posted[0]["key"] == "routine:research_ideas:2025-03-04"
    entry = posted[0]
    assert entry["role"] == "brief" and entry["content"].startswith("**Worth a closer look**")
    assert entry["meta"]["ideas"] and entry["meta"]["sources"] and entry["meta"]["as_of"]
    actions = entry["meta"]["suggested_actions"]
    assert 1 <= len(actions) <= 3 and all(set(a) == {"label", "tool", "prompt"} for a in actions)
    assert len({a["tool"] for a in actions}) == len(actions)
    # The same ideas are not repeated the next day.
    routines.tick(store, local(2025, 3, 5, 12, 35))
    again = [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("routine") == "research_ideas"]
    assert len(again) == 1
    state = client.get(BASE + "routines").json()
    assert next(r for r in state if r["id"] == "research_ideas")["last_result"]["status"] == "nothing_to_report"


def test_the_routine_stays_silent_when_off_without_data_and_on_weekends(ws):
    client, store = ws
    put = lambda **body: client.put(BASE + "settings", json=body).raise_for_status()  # noqa: E731
    ideas_workspace(store)
    put(proactivity="quiet")
    routines.tick(store, local(2025, 3, 4, 11, 0))
    routines.tick(store, local(2025, 3, 4, 12, 35))
    assert not [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("routine") == "research_ideas"]
    put(proactivity="balanced")
    routines.tick(store, local(2025, 3, 8, 11, 0))
    routines.tick(store, local(2025, 3, 8, 12, 35))  # a Saturday
    assert not [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("routine") == "research_ideas"]
    result = client.post(BASE + "routines/research_ideas/run").json()
    assert result["status"] == "posted" and result["entry"]["meta"]["routine"] == "research_ideas"


def test_run_now_reports_the_reason_when_there_is_nothing_to_screen(ws):
    client, _ = ws
    result = client.post(BASE + "routines/research_ideas/run").json()
    assert result["status"] == "nothing_to_report" and result["entry"] is None
    assert "market data" in result["message"]


# ---------------------------------------------------------------- proposals


WATCH = {"symbol": "aapl", "direction": "below", "percent": 5}


def propose(client, **changes):
    body = {"action_type": "create_watch", "title": "Watch AAPL", "summary": "A 5% drop is notable.", "arguments": WATCH, **changes}
    return client.post(BASE + "proposals", json=body)


def test_proposals_are_created_pending_listed_and_filtered(ws):
    client, _ = ws
    first = propose(client, source_entry_id=7)
    assert first.status_code == 200, first.text
    view = first.json()
    assert view["status"] == "pending" and view["arguments"]["symbol"] == "AAPL" and view["source_entry_id"] == "7"
    assert view["job_id"] is None and view["result_id"] is None and view["resolved_at"] is None
    second = propose(client, title="Another").json()
    assert [p["id"] for p in client.get(BASE + "proposals").json()] == [view["id"], second["id"]]
    assert len(client.get(BASE + "proposals?status=pending").json()) == 2
    assert client.get(BASE + "proposals?status=approved").json() == []
    assert client.get(BASE + "proposals?status=bogus").status_code == 422


def test_creating_a_proposal_validates_the_action_and_its_arguments(ws):
    client, _ = ws
    assert propose(client, action_type="wire_money").status_code == 422
    assert propose(client, arguments={"symbol": "AAPL", "direction": "sideways", "percent": 5}).status_code == 422
    assert propose(client, arguments={"symbol": "AAPL", "direction": "below", "percent": 500}).status_code == 422
    assert propose(client, title="").status_code == 422
    missing = propose(client, action_type="run_backtest", arguments={"dataset_id": "nope", "strategy_id": "nope"})
    assert missing.status_code == 422 and "not found" in missing.json()["detail"]
    assert client.get(BASE + "proposals").json() == []


def test_approving_runs_the_action_once_and_a_second_tap_is_refused(ws):
    client, _ = ws
    proposal = propose(client).json()
    approved = client.post(BASE + f"proposals/{proposal['id']}/approve")
    assert approved.status_code == 200, approved.text
    view = approved.json()
    assert view["status"] == "approved" and view["resolved_at"] and view["result_id"] and "AAPL" in view["result_summary"]
    watches_now = client.get(BASE + "watches").json()
    assert [w["id"] for w in watches_now] == [view["result_id"]] and watches_now[0]["symbol"] == "AAPL"
    again = client.post(BASE + f"proposals/{proposal['id']}/approve")
    assert again.status_code == 422 and "already approved" in again.json()["detail"]
    assert client.post(BASE + f"proposals/{proposal['id']}/dismiss").status_code == 422
    assert len(client.get(BASE + "watches").json()) == 1
    entries = client.get(BASE + "timeline").json()["entries"]
    assert [e["key"] for e in entries if e["key"].startswith("proposal:")] == [f"proposal:{proposal['id']}"]


def test_dismissing_resolves_without_acting_and_cannot_be_approved_later(ws):
    client, _ = ws
    proposal = propose(client).json()
    dismissed = client.post(BASE + f"proposals/{proposal['id']}/dismiss")
    assert dismissed.status_code == 200 and dismissed.json()["status"] == "dismissed"
    assert client.post(BASE + f"proposals/{proposal['id']}/approve").status_code == 422
    assert client.post(BASE + f"proposals/{proposal['id']}/dismiss").status_code == 422
    assert client.get(BASE + "watches").json() == []
    assert [p["id"] for p in client.get(BASE + "proposals?status=dismissed").json()] == [proposal["id"]]


def test_an_approved_fetch_starts_a_job_the_caller_can_see(ws, monkeypatch):
    client, _ = ws
    monkeypatch.setattr(market, "fetch_market", lambda request: market.fixture())
    args = {"symbols": ["AAPL", "MSFT"], "start": "2024-01-02T00:00:00+00:00", "end": "2024-03-01T00:00:00+00:00"}
    proposal = propose(client, action_type="fetch_market", title="Fetch", summary="Get data", arguments=args).json()
    view = client.post(BASE + f"proposals/{proposal['id']}/approve").json()
    assert view["job_id"] and client.get("/api/v1/jobs/" + view["job_id"]).json()["operation"] == "market"


def test_proposals_are_private_to_their_owner(ws, bob):
    client, _ = ws
    proposal = propose(client).json()
    assert bob.get(BASE + "proposals").json() == []
    for verb in ("approve", "dismiss"):
        assert bob.post(BASE + f"proposals/{proposal['id']}/{verb}").status_code == 404
    assert bob.get(BASE + "watches").json() == []
    assert client.get(BASE + "proposals?status=pending").json()[0]["id"] == proposal["id"]
    assert propose(bob).status_code == 200 and len(client.get(BASE + "proposals").json()) == 1


# ---------------------------------------------------------------- monitors


def monitor_body(dataset, **changes):
    return {"name": "Correlation watch", "kind": "correlation_threshold", "dataset_id": dataset, "threshold": 0.3, **changes}


def test_monitor_crud_check_and_shapes(ws):
    client, store = ws
    dataset = save(store, correlated())
    made = client.post(BASE + "monitors", json=monitor_body(dataset))
    assert made.status_code == 200, made.text
    monitor = made.json()
    assert monitor["status"] == "Watching" and monitor["enabled"] and monitor["threshold"] == 0.3
    assert monitor["symbols"] is None and monitor["last_checked_at"] is None
    assert [m["id"] for m in client.get(BASE + "monitors").json()] == [monitor["id"]]

    updated = client.put(BASE + f"monitors/{monitor['id']}", json={"threshold": 0.25, "name": "Renamed"}).json()
    assert updated["threshold"] == 0.25 and updated["name"] == "Renamed" and updated["kind"] == "correlation_threshold"
    assert client.put(BASE + f"monitors/{monitor['id']}", json={"kind": "volatility_regime"}).status_code == 422

    checked = client.post(BASE + f"monitors/{monitor['id']}/check")
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["monitor"]["status"] == "Triggered" and body["monitor"]["last_checked_at"]
    assert body["monitor"]["last_value"] >= 0.25
    entry = body["entry"]
    assert entry["role"] == "watch" and entry["meta"]["monitor_id"] == monitor["id"] and "correlation" in entry["content"]
    # One alert per day: checking again reports the state but posts nothing new.
    again = client.post(BASE + f"monitors/{monitor['id']}/check").json()
    assert again["entry"] is None and again["monitor"]["status"] == "Triggered"
    posted = [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("monitor_id")]
    assert len(posted) == 1

    paused = client.put(BASE + f"monitors/{monitor['id']}", json={"enabled": False}).json()
    assert paused["enabled"] is False and paused["status"] == "Paused"
    assert client.delete(BASE + f"monitors/{monitor['id']}").json() == {"removed": True}
    assert client.get(BASE + "monitors").json() == []
    for call_ in (
        lambda: client.put(BASE + f"monitors/{monitor['id']}", json={"enabled": True}),
        lambda: client.post(BASE + f"monitors/{monitor['id']}/check"),
        lambda: client.delete(BASE + f"monitors/{monitor['id']}"),
    ):
        assert call_().status_code == 404


def test_monitor_input_is_validated(ws):
    client, store = ws
    dataset = save(store, correlated())
    for changes in (
        {"threshold": 5},
        {"kind": "volume_spike"},
        {"dataset_id": "nope"},
        {"symbols": ["HELDA"]},
        {"symbols": ["HELDA", "MISSING"]},
        {"name": ""},
    ):
        assert client.post(BASE + "monitors", json=monitor_body(dataset, **changes)).status_code == 422, changes
    pair = client.post(
        BASE + "monitors",
        json=monitor_body(dataset, kind="cointegration_zscore", threshold=None, symbols=["HELDA", "HELDB"]),
    )
    assert pair.status_code == 200 and pair.json()["threshold"] == 2.0
    assert client.get(BASE + "monitors").json()[0]["symbols"] == ["HELDA", "HELDB"]


def test_a_check_that_cannot_run_marks_the_monitor_unavailable(ws):
    client, store = ws
    short = returns_dataset({"AAA": np.array([0.01, 0.02, 0.01]), "BBB": np.array([0.02, 0.01, 0.03])})
    dataset = save(store, short)
    monitor = client.post(BASE + "monitors", json=monitor_body(dataset, threshold=0.5)).json()
    failed = client.post(BASE + f"monitors/{monitor['id']}/check")
    assert failed.status_code == 422
    state = client.get(BASE + "monitors").json()[0]
    assert state["status"] == "Unavailable" and state["last_error"]


def test_monitors_are_private_to_their_owner(ws, bob):
    client, store = ws
    dataset = save(store, correlated())
    monitor = client.post(BASE + "monitors", json=monitor_body(dataset)).json()
    assert bob.get(BASE + "monitors").json() == []
    assert bob.put(BASE + f"monitors/{monitor['id']}", json={"threshold": 0.9}).status_code == 404
    assert bob.post(BASE + f"monitors/{monitor['id']}/check").status_code == 404
    assert bob.delete(BASE + f"monitors/{monitor['id']}").status_code == 404
    assert bob.post(BASE + "monitors", json=monitor_body(dataset)).status_code == 422  # not bob's dataset
    assert client.get(BASE + "monitors").json()[0]["threshold"] == 0.3


# ---------------------------------------------------------------- scheduler and watch diagnosis


def test_the_scheduler_tick_runs_watches_then_monitors_then_routines(ws, monkeypatch):
    _, store = ws
    order = []
    at = local(2025, 3, 4, 12, 0)
    monkeypatch.setattr(watches, "watch_user", lambda s, owner, when: order.append("watches"))
    monkeypatch.setattr(monitors, "tick", lambda s, when: order.append(("monitors", when)))
    monkeypatch.setattr(routines, "tick", lambda s, when: order.append(("routines", when)))
    watches.tick(store, at)
    assert order == ["watches", ("monitors", at), ("routines", at)]


def test_a_failing_monitor_pass_never_blocks_watches_or_routines(ws, monkeypatch):
    _, store = ws
    seen = []
    at = local(2025, 3, 4, 12, 0)

    def explode(*_):
        raise RuntimeError("monitor store unavailable")

    monkeypatch.setattr(monitors, "tick", explode)
    monkeypatch.setattr(routines, "tick", lambda s, when: seen.append("routines"))
    watches.tick(store, at)
    assert seen == ["routines"]


def test_the_real_tick_posts_a_triggered_monitor_alert_once_per_day(ws):
    client, store = ws
    dataset = save(store, correlated())
    client.post(BASE + "monitors", json=monitor_body(dataset)).raise_for_status()
    at = datetime(2025, 3, 5, 12, 0, tzinfo=timezone.utc)
    watches.tick(store, at)
    watches.tick(store, at + timedelta(minutes=10))
    alerts = [e for e in client.get(BASE + "timeline").json()["entries"] if e["meta"].get("monitor_id")]
    assert len(alerts) == 1 and alerts[0]["role"] == "watch"


def test_regime_snapshot_reads_the_callers_recorded_history_only(ws):
    _, store = ws
    assert watches.regime_snapshot(store, OWNER, "UP") is None
    store.create("user", "system", {"username": "other"}, "user:other")
    save(store, volatility(), "other")
    assert watches.regime_snapshot(store, OWNER, "UP") is None
    save(store, volatility())
    snap = watches.regime_snapshot(store, OWNER, "UP")
    assert snap["regime"] == "elevated" and snap["vol_percentile"] > 67 and snap["symbol"] == "UP"
    assert snap["data_through"] and snap["window"] == 20 and snap["fixture"] is False
    assert "elevated regime" in watches.regime_sentence(snap) and "UP" in watches.regime_sentence(snap)
    assert watches.regime_snapshot(store, OWNER, "NOPE") is None
    save(store, returns_dataset({"THIN": np.full(12, 0.001) + np.arange(12) * 1e-4}))
    assert watches.regime_snapshot(store, OWNER, "THIN") is None


def test_a_triggered_price_watch_carries_a_regime_note_when_history_is_recorded(ws, monkeypatch):
    from quantara.schemas import Bar, Dataset

    client, store = ws
    rng = np.random.default_rng(5)
    save(store, returns_dataset({"AMD": rng.normal(0, 0.01, 120)}))
    client.post(BASE + "watches", json={"symbol": "AMD", "direction": "below", "percent": 3}).raise_for_status()
    watch = client.get(BASE + "watches").json()[0]
    at = datetime(2024, 11, 29, 17, 44, tzinfo=timezone.utc)
    with store.edit("watch", watch["id"], OWNER) as saved:
        saved["started_at"] = at.isoformat()

    def bar(stamp, price):
        return Bar(symbol="AMD", timestamp=stamp, open=price, high=price, low=price, close=price, volume=12)

    previous = datetime(2024, 11, 27, 20, 55, tzinfo=timezone.utc)
    start = at.replace(minute=40)
    data = Dataset(
        name="Replay",
        fixture=True,
        coverage="Synthetic",
        source="test",
        interval="5m",
        bars=[bar(previous, 100)] + [bar(start + timedelta(minutes=5 * i), p) for i, p in enumerate([100, 96, 95, 95])],
    )
    monkeypatch.setattr(watches.market, "fetch_market", lambda request: data)
    monkeypatch.setattr(watches, "sources_for", lambda *a: ([], ""))
    watches.tick(store, at.replace(hour=18, minute=0))
    [hit] = [e for e in client.get(BASE + "timeline").json()["entries"] if e["role"] == "watch"]
    assert "Context: AMD's 20-day annualized volatility" in hit["content"] and hit["content"].count("[report:") == 1
    assert hit["meta"]["regime"]["symbol"] == "AMD" and hit["meta"]["regime"]["regime"] in ("low", "normal", "elevated")
    study = next(r for r in store.list("report", OWNER) if r["name"] == "AMD market watch")
    assert study["result"]["regime_note"] in hit["content"] and study["result"]["regime"] == hit["meta"]["regime"]


def test_a_triggered_price_watch_without_history_is_unchanged(ws, monkeypatch):
    from quantara.schemas import Bar, Dataset

    client, store = ws
    client.post(BASE + "watches", json={"symbol": "AMD", "direction": "below", "percent": 3}).raise_for_status()
    watch = client.get(BASE + "watches").json()[0]
    at = datetime(2024, 11, 29, 17, 44, tzinfo=timezone.utc)
    with store.edit("watch", watch["id"], OWNER) as saved:
        saved["started_at"] = at.isoformat()

    def bar(stamp, price):
        return Bar(symbol="AMD", timestamp=stamp, open=price, high=price, low=price, close=price, volume=12)

    data = Dataset(
        name="Replay",
        fixture=True,
        coverage="Synthetic",
        source="test",
        interval="5m",
        bars=[bar(datetime(2024, 11, 27, 20, 55, tzinfo=timezone.utc), 100)]
        + [bar(at.replace(minute=40) + timedelta(minutes=5 * i), p) for i, p in enumerate([100, 96, 95, 95])],
    )
    monkeypatch.setattr(watches.market, "fetch_market", lambda request: data)
    monkeypatch.setattr(watches, "sources_for", lambda *a: ([], ""))
    watches.tick(store, at.replace(hour=18, minute=0))
    [hit] = [e for e in client.get(BASE + "timeline").json()["entries"] if e["role"] == "watch"]
    assert "Context:" not in hit["content"] and "regime" not in hit["meta"]


# ---------------------------------------------------------------- RL device


def test_rl_device_resolution():
    assert rl.resolve_device("cpu") == "cpu" and rl.resolve_device("CPU ", cuda_available=True) == "cpu"
    assert rl.resolve_device("auto", cuda_available=False) == "cpu"
    assert rl.resolve_device("auto", cuda_available=True) == "cuda"
    assert rl.resolve_device(None, cuda_available=True) == "cuda"
    assert rl.resolve_device("cuda", cuda_available=True) == "cuda"
    with pytest.raises(ValueError, match="cannot see a CUDA device"):
        rl.resolve_device("cuda", cuda_available=False)
    with pytest.raises(ValueError, match="auto, cpu or cuda"):
        rl.resolve_device("tpu")


def test_rl_device_without_an_override_asks_torch():
    import torch

    assert rl.resolve_device("auto") == ("cuda" if torch.cuda.is_available() else "cpu")


def test_settings_carry_the_deep_think_budget_and_the_device():
    assert isinstance(Settings().llm_deep_think_tokens, int) and Settings().llm_deep_think_tokens > 0
    assert Settings().rl_device in ("auto", "cpu", "cuda")
    assert replace(Settings(), rl_device="cpu").rl_device == "cpu"
