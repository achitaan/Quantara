"""End-to-end tests for natural-language contextual quant routing, multi-turn follow-ups,
provenance/stale-data disclosure, offline grounded fallback, and negative controls
through the actual LocalAgent.chat conversational entry point."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import httpx
import numpy as np
import pandas as pd
import pytest

from quantara import timeline
from quantara.config import Settings
from quantara.db import Store
from quantara.schemas import Bar, Chat, Dataset
from quantara.service import Services

ALICE, BOB = "alice", "bob"
DONE = {"done_reason": "stop", "eval_count": 10, "eval_duration": 1_000_000}
APPROVED = {
    "message": {"role": "assistant", "content": '{"approved": true, "issue": ""}'},
    "done_reason": "stop",
}


class FakeOllama:
    def __init__(self, monkeypatch, reply="Grounded explanation [report:R1].", offline=False):
        self.requests = []
        self.reply = reply
        self.offline = offline
        monkeypatch.setattr(httpx, "stream", self.stream)
        monkeypatch.setattr(httpx, "post", self.post)

    def stream(self, method, url, **kwargs):
        if self.offline:
            raise httpx.ConnectError("Ollama offline")
        self.requests.append(kwargs["json"])
        reply = self.reply

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self):
                yield json.dumps(
                    {
                        "message": {"role": "assistant", "content": reply},
                        "done": True,
                        **DONE,
                    }
                )

        return Response()

    def post(self, url, **kwargs):
        if self.offline:
            raise httpx.ConnectError("Ollama offline")

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return APPROVED

        return Response()


def make_agent(tmp_path):
    store = Store("sqlite:///" + str(tmp_path / "conv.db"))
    settings = replace(Settings(), runtime=tmp_path, llm_think=False)
    services = Services(store, settings)
    return store, services.agent


def seed_dataset(store, owner, *, days_ago=1, fixture=False):
    rng = np.random.default_rng(42)
    n = 120
    end = datetime.now(timezone.utc) - timedelta(days=days_ago)
    dates = pd.bdate_range(end=end, periods=n, tz="UTC")
    mkt = rng.normal(0.0003, 0.01, n - 1)
    series = {
        "AAPL": 100.0 * np.r_[1.0, np.cumprod(1 + mkt + rng.normal(0, 0.003, n - 1))],
        "MSFT": 100.0 * np.r_[1.0, np.cumprod(1 + 0.9 * mkt + rng.normal(0, 0.003, n - 1))],
        "TLT": 100.0 * np.r_[1.0, np.cumprod(1 + rng.normal(0.0001, 0.007, n - 1))],
    }
    bars = [
        Bar(
            timestamp=ts.to_pydatetime(),
            symbol=sym,
            open=float(px),
            high=float(px),
            low=float(px),
            close=float(px),
            volume=5000.0,
        )
        for sym, arr in series.items()
        for ts, px in zip(dates, arr)
    ]
    ds = Dataset(
        name="Research Basket",
        source="fixture:test" if fixture else "yahoo:1d",
        coverage="synthetic",
        fixture=fixture,
        bars=bars,
    )
    return store.create("dataset", owner, ds.model_dump(mode="json"))["id"]


def append_turn(store, owner, turn_num, user_msg, assistant_msg):
    with store.lock, store.sessions.begin() as session:
        timeline.append(session, owner, f"u:{turn_num}", "user", user_msg, {})
        timeline.append(session, owner, f"a:{turn_num}", "assistant", assistant_msg, {})


# --- 1. Natural-language routing without naming a tool -----------------------------------


@pytest.mark.parametrize(
    "prompt,expected_tool",
    [
        ("Am I actually diversified, or do my holdings all move together?", "analyze_covariance"),
        ("How bad could a crash get for my portfolio?", "analyze_distribution"),
        ("Has my dataset been getting choppier lately?", "analyze_regime"),
        ("How could I spread my risk more evenly across my holdings?", "allocate_hrp"),
    ],
)
def test_ordinary_natural_language_routes_to_read_only_quant_tool(tmp_path, monkeypatch, prompt, expected_tool):
    store, agent = make_agent(tmp_path)
    ds_id = seed_dataset(store, ALICE, days_ago=1)
    ollama = FakeOllama(monkeypatch)

    result = agent.chat(ALICE, Chat(message=prompt, dataset_id=ds_id))

    assert result["routing"]["status"] == "ran"
    assert expected_tool in result["routing"]["tools"]
    assert any(c["name"] == expected_tool and c.get("proactive") for c in result["tools"])
    assert "[report:" in result["content"]
    # The prompt sent to the local model includes accessible explanation guidance and provenance.
    sys_prompt = ollama.requests[0]["messages"][0]["content"]
    assert "plain, accessible language" in sys_prompt
    assert "data_through=" in sys_prompt


# --- 2. Multi-turn follow-up resolution --------------------------------------------------


def test_multi_turn_follow_ups_route_from_conversation_context(tmp_path, monkeypatch):
    store, agent = make_agent(tmp_path)
    ds_id = seed_dataset(store, ALICE, days_ago=1)
    FakeOllama(monkeypatch)

    # Turn 1: natural diversification question
    r1 = agent.chat(
        ALICE,
        Chat(message="Am I actually diversified in my portfolio?", dataset_id=ds_id, turn_id="turn-0001"),
    )
    assert "analyze_covariance" in r1["routing"]["tools"]
    append_turn(store, ALICE, 1, "Am I actually diversified in my portfolio?", r1["content"])

    # Turn 2: short ambiguous follow-up without mentioning dataset/portfolio/jargon
    r2 = agent.chat(
        ALICE,
        Chat(message="What about crashes?", dataset_id=ds_id, turn_id="turn-0002"),
    )
    assert r2["routing"]["status"] == "ran"
    assert "analyze_distribution" in r2["routing"]["tools"]
    append_turn(store, ALICE, 2, "What about crashes?", r2["content"])

    # Turn 3: another short follow-up
    r3 = agent.chat(
        ALICE,
        Chat(message="And how bumpy has it been lately?", dataset_id=ds_id, turn_id="turn-0003"),
    )
    assert r3["routing"]["status"] == "ran"
    assert "analyze_regime" in r3["routing"]["tools"]


# --- 3. Negative controls: casual talk, missing data, confirmation needed, owner isolation


@pytest.mark.parametrize(
    "casual",
    [
        "What should I make for dinner tonight?",
        "How does compound interest work in general?",
        "Thanks, that makes sense!",
    ],
)
def test_casual_unrelated_talk_abstains_with_zero_tools(tmp_path, monkeypatch, casual):
    store, agent = make_agent(tmp_path)
    ds_id = seed_dataset(store, ALICE, days_ago=1)
    FakeOllama(monkeypatch, reply="Here is a brief plain answer.")

    result = agent.chat(ALICE, Chat(message=casual, dataset_id=ds_id))

    assert result["routing"]["status"] == "none"
    assert result["tools"] == []


@pytest.mark.parametrize(
    "mutating",
    [
        "Buy 50 shares of AAPL now",
        "Rebalance my real brokerage account now",
        "Delete my dataset",
    ],
)
def test_trade_or_mutation_request_abstains_and_flags_confirmation_boundary(tmp_path, monkeypatch, mutating):
    store, agent = make_agent(tmp_path)
    ds_id = seed_dataset(store, ALICE, days_ago=1)
    ollama = FakeOllama(monkeypatch, reply="Quantara is paper-only research and does not execute real trades.")

    result = agent.chat(ALICE, Chat(message=mutating, dataset_id=ds_id))

    assert result["routing"]["status"] == "abstained_confirmation_needed"
    assert result["tools"] == []
    assert "paper-only research" in ollama.requests[0]["messages"][0]["content"]


def test_missing_data_and_owner_isolation_abstain_without_fabricating(tmp_path, monkeypatch):
    store, agent = make_agent(tmp_path)
    # Only Alice has a dataset; Bob has none.
    seed_dataset(store, ALICE, days_ago=1)
    ollama = FakeOllama(monkeypatch, reply="Please add market history first so I can run the calculation.")

    result = agent.chat(BOB, Chat(message="Am I actually diversified in my portfolio?"))

    assert result["routing"]["status"] == "abstained_missing_data"
    assert result["tools"] == []
    assert "no saved market dataset is available" in ollama.requests[0]["messages"][0]["content"]


# --- 4. Stale/synthetic data provenance & grounded offline fallback ----------------------


def test_stale_dataset_provenance_and_offline_grounded_fallback(tmp_path, monkeypatch):
    store, agent = make_agent(tmp_path)
    ds_id = seed_dataset(store, ALICE, days_ago=25, fixture=True)
    FakeOllama(monkeypatch, offline=True)

    result = agent.chat(
        ALICE,
        Chat(message="Am I actually diversified, or do my holdings move together?", dataset_id=ds_id),
    )

    assert result["routing"]["status"] == "ran"
    prov = result["routing"]["provenance"]
    assert prov["stale_data"] is True
    assert prov["fixture"] is True
    assert prov["data_through"]
    # Even with Ollama offline, the reply is grounded in real Python takeaways, provenance & citations.
    assert "recorded Python calculation" in result["content"]
    assert "synthetic fixture data" in result["content"]
    assert "stale" in result["content"]
    assert f"[dataset:{ds_id}]" in result["content"]
    assert "[report:" in result["content"]
