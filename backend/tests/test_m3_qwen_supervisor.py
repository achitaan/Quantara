"""M3 Qwen supervisor: enum-only verdicts, static prompt prefix, causal prospective-only commits,
shadow by default, enforce that never touches sells, budgets, isolation and the counterfactual
comparison against a 0 ms deterministic deadband."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest
from sqlalchemy import select

from quantara import bot_agent, market, service
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.jobs import Jobs
from quantara.llm import LocalAgent
from quantara.retrieval import Retrieval
from quantara.schemas import PaperCreate, SupervisorPolicy
from quantara.timeline import Entry

OWNER = "demo"
AT = datetime(2024, 1, 9, 15, 0, tzinfo=timezone.utc)


def verdict_json(verdict="approve", rationale="Nothing argues against the pending buys.", **extra):
    return json.dumps({"verdict": verdict, "rationale": rationale, "evidence_refs": ["equity"], **extra})


class FakeOllama:
    """A transport double: returns Ollama-shaped JSON, or raises, and records every call."""

    def __init__(self, content=None, prompt_eval_duration=5_000_000, raises=None, hook=None):
        self.content = verdict_json() if content is None else content
        self.prompt_eval_duration, self.raises, self.hook, self.calls = prompt_eval_duration, raises, hook, []

    def __call__(self, body, timeout):
        self.calls.append((deepcopy(body), timeout))
        if self.hook:
            self.hook()
        if self.raises:
            raise self.raises
        return {
            "message": {"role": "assistant", "content": self.content},
            "done": True,
            "prompt_eval_duration": self.prompt_eval_duration,
            "prompt_eval_count": 300,
            "eval_duration": 2_000_000,
            "eval_count": 30,
        }


@pytest.fixture
def store(tmp_path):
    return Store("sqlite:///" + str(tmp_path / "m3.db"))


@pytest.fixture
def settings(tmp_path):
    return replace(Settings(), runtime=tmp_path)


def paper_state(**changes):
    state = {
        "cash": 1000.0,
        "holdings": {"MSFT": 5.0},
        "orders": [
            {"id": "b1", "symbol": "AAPL", "side": "buy", "quantity": 10.0, "remaining": 10.0,
             "limit": None, "submitted_at": "2024-01-08T14:30:00+00:00", "status": "pending"},
            {"id": "b2", "symbol": "GOOG", "side": "buy", "quantity": 8.0, "remaining": 4.0,
             "limit": None, "submitted_at": "2024-01-08T14:30:00+00:00", "status": "partial"},
            {"id": "s1", "symbol": "MSFT", "side": "sell", "quantity": 5.0, "remaining": 5.0,
             "limit": None, "submitted_at": "2024-01-08T14:30:00+00:00", "status": "pending"},
            {"id": "f1", "symbol": "NVDA", "side": "buy", "quantity": 2.0, "remaining": 0.0,
             "limit": None, "submitted_at": "2024-01-05T14:30:00+00:00", "status": "filled"},
        ],
        "fills": [],
        "events": [],
        "equity": [
            {"timestamp": f"2024-01-0{i}T14:30:00+00:00", "equity": 100000.0 + 100 * i, "cash": 1000.0}
            for i in range(1, 6)
        ],
        "last_timestamp": "2024-01-08T14:30:00+00:00",
        "steps": 5,
        "actions": [],
        "target": {"AAPL": 0.5},
        "signal_target": {"AAPL": 0.5},
        "marks": {},
        "risk": {"breaker_state": "normal", "breaker_hwm": 100500.0},
        "decisions": [],
    }
    state.update(changes)
    return state


def make_paper(store, owner=OWNER, state=None, **record):
    base = {
        "name": "Supervised",
        "mode": "forward",
        "status": "running",
        "state": state or paper_state(),
        "config": {"dataset_id": "x", "strategy_id": "y"},
        "created_at": "2024-01-01T00:00:00+00:00",
    }
    return store.create("paper", owner, {**base, **record})["id"]


def review(store, settings, identifier, client, **kwargs):
    kwargs.setdefault("at", AT)
    return bot_agent.run_review(store, OWNER, identifier, settings, client=client, **kwargs)


def orders_by_id(store, identifier):
    return {o["id"]: o for o in store.get("paper", identifier, OWNER)["state"]["orders"]}


# --- schema ---------------------------------------------------------------------------------


def test_verdict_schema_accepts_enums_and_rejects_any_numeric_field():
    ok = bot_agent.SupervisorVerdict.model_validate(
        {"verdict": "reduce", "rationale": "Volatility rose.", "evidence_refs": []}
    )
    assert ok.verdict == "reduce"
    for field, value in (("scale_factor", 0.3), ("target_weight", 0.1)):
        with pytest.raises(ValidationError):
            bot_agent.SupervisorVerdict.model_validate(
                {"verdict": "reduce", "rationale": "x", "evidence_refs": [], field: value}
            )
    for bad in ({"verdict": "sell", "rationale": "x"}, {"verdict": "hold", "rationale": ""},
                {"verdict": "hold", "rationale": "x" * 401}, {"verdict": "hold", "rationale": "x", "evidence_refs": ["a"] * 11}):
        with pytest.raises(ValidationError):
            bot_agent.SupervisorVerdict.model_validate(bad)


def test_supervisor_policy_is_shadow_by_default_and_bounded():
    policy = SupervisorPolicy()
    assert (policy.mode, policy.fallback, policy.enabled) == ("shadow", "pass", True)
    assert (policy.timeout_seconds, policy.cooldown_minutes, policy.daily_budget) == (10.0, 60, 12)
    assert (policy.verdict_ttl_minutes, policy.disagreement_threshold) == (1440, 0.25)
    for bad in ({"timeout_seconds": 61}, {"daily_budget": 0}, {"cooldown_minutes": 1441},
                {"verdict_ttl_minutes": 4}, {"disagreement_threshold": 2.5}, {"mode": "auto"}):
        with pytest.raises(ValidationError):
            SupervisorPolicy.model_validate(bad)
    assert PaperCreate.model_fields["supervisor_policy"].default is None


# --- static prefix --------------------------------------------------------------------------


def test_static_prefix_is_identical_across_events_and_carries_no_volatile_fields():
    first = bot_agent.build_messages({"trigger": "signal_flip", "equity": 100.0, "decision_version": 3})
    second = bot_agent.build_messages({"trigger": "regime_change", "equity": 250.5, "decision_version": 9})
    assert first[0] == second[0] == {"role": "system", "content": bot_agent.STATIC_SUPERVISOR_PREFIX}
    assert first[0]["content"].encode() == second[0]["content"].encode()
    assert bot_agent.prompt_hash(first) != bot_agent.prompt_hash(second)
    assert bot_agent.PREFIX_HASH == bot_agent.sha256(bot_agent.STATIC_SUPERVISOR_PREFIX.encode()).hexdigest()[:16]
    assert not re.search(r"\d{4}-\d{2}|[0-9a-f]{12,}", bot_agent.STATIC_SUPERVISOR_PREFIX)
    assert [m["role"] for m in first] == ["system", "user"]  # volatile data only in the last message


def test_review_requests_are_deterministic_non_streaming_and_share_one_prefix(store, settings):
    identifier = make_paper(store, supervisor_policy={"cooldown_minutes": 0})
    fake = FakeOllama()
    review(store, settings, identifier, fake)
    review(store, settings, identifier, fake, at=AT + timedelta(minutes=5), trigger="signal_flip")
    (first, timeout), (second, _) = fake.calls
    assert first["stream"] is False and first["think"] is False
    assert first["options"]["temperature"] == 0.0
    assert first["options"]["num_ctx"] == settings.llm_context
    assert timeout == 10.0
    assert first["messages"][0] == second["messages"][0]
    assert first["messages"][1] != second["messages"][1]
    records = store.get("paper", identifier, OWNER)["supervisor_verdicts"]
    assert {r["prefix_hash"] for r in records} == {bot_agent.PREFIX_HASH}
    assert records[0]["prompt_hash"] != records[1]["prompt_hash"]


# --- llm.py telemetry -----------------------------------------------------------------------


def test_non_streaming_request_captures_prompt_eval_duration(tmp_path, monkeypatch):
    body = {
        "message": {"role": "assistant", "content": "ok"},
        "done": True,
        "done_reason": "stop",
        "load_duration": 3_000_000_000,
        "prompt_eval_duration": 42_000_000,
        "prompt_eval_count": 120,
        "eval_duration": 7_000_000,
        "eval_count": 11,
    }

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return deepcopy(body)

    monkeypatch.setattr(httpx, "post", lambda *a, **k: Response())
    agent = LocalAgent(
        replace(Settings(), runtime=tmp_path), Store("sqlite://"), Retrieval(tmp_path, "test"), lambda *_: {}
    )
    message = agent.request([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
    timing = message.pop("_timing")
    assert message == {"role": "assistant", "content": "ok"}
    assert timing["prompt_eval_duration"] == 42_000_000
    assert timing["eval_duration"] == 7_000_000
    assert (timing["prompt_eval_count"], timing["eval_count"]) == (120, 11)
    assert timing["prompt_seconds"] == pytest.approx(0.042)


# --- warm vs cold telemetry -----------------------------------------------------------------


def test_cold_then_warm_prefix_latencies_are_recorded_separately(store, settings):
    identifier = make_paper(store, supervisor_policy={"cooldown_minutes": 0})
    review(store, settings, identifier, FakeOllama(prompt_eval_duration=900_000_000))
    review(store, settings, identifier, FakeOllama(prompt_eval_duration=40_000_000), at=AT + timedelta(minutes=1))
    saved = store.get("paper", identifier, OWNER)
    cold, warm = saved["supervisor_verdicts"]
    assert (cold["prefix_warm"], warm["prefix_warm"]) == (False, True)
    assert (cold["prompt_eval_duration_ms"], warm["prompt_eval_duration_ms"]) == (900.0, 40.0)
    assert saved["supervisor_state"]["cold_latencies_ms"] == [900.0]
    assert saved["supervisor_state"]["warm_latencies_ms"] == [40.0]
    assert warm["elapsed_ms"] >= 0


# --- offline and invalid replies ------------------------------------------------------------


@pytest.mark.parametrize(
    "client, reason",
    [
        (FakeOllama(raises=httpx.ConnectError("no ollama")), "offline"),
        (FakeOllama(raises=httpx.ReadTimeout("slow")), "timeout"),
        (FakeOllama(content="not json"), "invalid_verdict"),
        (FakeOllama(content=json.dumps({"verdict": "reduce", "rationale": "x", "scale_factor": 0.3})), "invalid_verdict"),
        (FakeOllama(content=json.dumps({"verdict": "buy_more", "rationale": "x"})), "invalid_verdict"),
    ],
)
def test_failures_degrade_to_the_fallback_without_raising(store, settings, client, reason):
    for fallback, expected in (("pass", "approve"), ("hold", "hold")):
        identifier = make_paper(store, supervisor_policy={"fallback": fallback, "mode": "shadow"})
        record = review(store, settings, identifier, client)
        assert record["degraded"] is True and record["fallback_reason"] == reason
        assert record["verdict"] == expected
        assert orders_by_id(store, identifier)["b1"]["status"] == "pending"  # shadow never edits orders


def test_http_error_degrades(store, settings):
    request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
    error = httpx.HTTPStatusError("boom", request=request, response=httpx.Response(500, request=request))
    identifier = make_paper(store)
    record = review(store, settings, identifier, FakeOllama(raises=error))
    assert (record["degraded"], record["fallback_reason"]) == (True, "http_error")


def test_default_transport_offline_degrades(store, settings, monkeypatch):
    def offline(*_a, **_k):
        raise httpx.ConnectError("No Ollama in test")

    monkeypatch.setattr(httpx, "post", offline)
    identifier = make_paper(store)
    record = bot_agent.run_review(store, OWNER, identifier, settings, at=AT)
    assert (record["degraded"], record["fallback_reason"], record["verdict"]) == (True, "offline", "approve")


# --- causal, prospective-only behaviour ------------------------------------------------------


def test_review_never_holds_the_store_lock_during_the_model_call(store, settings):
    outcome = {}

    def probe():
        def attempt():
            outcome["got"] = store.lock.acquire(timeout=1)
            if outcome["got"]:
                store.lock.release()

        worker = threading.Thread(target=attempt)
        worker.start()
        worker.join()

    identifier = make_paper(store)
    review(store, settings, identifier, FakeOllama(hook=probe))
    assert outcome["got"] is True


def advance_bar(store, identifier):
    """The account moves on while Qwen is thinking: the buy fills and the step counter advances."""
    with store.edit("paper", identifier, OWNER) as saved:
        state = deepcopy(saved["state"])
        for order in state["orders"]:
            if order["id"] == "b1":
                order["status"], order["remaining"] = "filled", 0.0
        state["steps"] += 1
        saved["state"] = state


def test_late_verdict_is_stale_and_never_alters_filled_orders(store, settings):
    identifier = make_paper(store, supervisor_policy={"mode": "enforce"})
    record = review(
        store, settings, identifier, FakeOllama(content=verdict_json("hold"), hook=lambda: advance_bar(store, identifier))
    )
    assert record["stale_verdict"] is True and record["decision_version"] == 5
    orders = orders_by_id(store, identifier)
    assert orders["b1"]["status"] == "filled" and orders["b1"]["remaining"] == 0.0
    assert orders["b2"]["status"] == "partial"  # stale verdicts are not enforced even in enforce mode
    assert orders["s1"]["status"] == "pending"
    assert store.get("paper", identifier, OWNER)["state"]["steps"] == 6


def test_shadow_mode_is_the_default_and_logs_without_touching_orders(store, settings):
    identifier = make_paper(store)  # no supervisor_policy at all
    before = store.get("paper", identifier, OWNER)["state"]
    record = review(store, settings, identifier, FakeOllama(content=verdict_json("hold")))
    saved = store.get("paper", identifier, OWNER)
    assert record["mode"] == "shadow" and record["verdict"] == "hold" and record["enforced"] is None
    assert saved["state"] == before
    assert len(saved["supervisor_verdicts"]) == 1


def test_enforce_hold_cancels_pending_buys_but_never_sells(store, settings):
    identifier = make_paper(store, supervisor_policy={"mode": "enforce"})
    record = review(store, settings, identifier, FakeOllama(content=verdict_json("hold")))
    orders = orders_by_id(store, identifier)
    assert record["enforced"] == {"cancelled": 2, "scaled": 0}
    assert orders["b1"]["status"] == orders["b2"]["status"] == "cancelled"
    assert orders["b1"]["cancel_reason"] == "supervisor_hold"
    assert orders["s1"]["status"] == "pending"  # mandatory risk-reducing sell survives
    assert orders["f1"]["status"] == "filled"
    decisions = store.get("paper", identifier, OWNER)["state"]["decisions"]
    assert decisions[-1]["action"] == "supervisor_hold"


def test_enforce_reduce_scales_buys_by_the_risk_policy_and_never_touches_sells(store, settings):
    identifier = make_paper(
        store,
        supervisor_policy={"mode": "enforce"},
        risk_policy={"reduce_scale": 0.3},
    )
    record = review(store, settings, identifier, FakeOllama(content=verdict_json("reduce")))
    orders = orders_by_id(store, identifier)
    assert record["enforced"] == {"cancelled": 0, "scaled": 2}
    assert orders["b1"]["remaining"] == pytest.approx(3.0) and orders["b1"]["quantity"] == pytest.approx(3.0)
    assert orders["b2"]["remaining"] == pytest.approx(1.2)
    assert orders["b2"]["quantity"] == pytest.approx(4.0 + 1.2)  # the filled part is preserved
    assert orders["s1"]["remaining"] == 5.0 and orders["s1"]["quantity"] == 5.0
    assert orders["b1"]["remaining"] <= 10.0  # never an increase


def test_enforce_reduce_defaults_to_half_and_is_not_applied_twice_to_one_order(store, settings):
    identifier = make_paper(store, supervisor_policy={"mode": "enforce", "cooldown_minutes": 0})
    review(store, settings, identifier, FakeOllama(content=verdict_json("reduce")))
    review(store, settings, identifier, FakeOllama(content=verdict_json("reduce")), at=AT + timedelta(minutes=1))
    assert orders_by_id(store, identifier)["b1"]["remaining"] == pytest.approx(5.0)


def test_enforce_approve_and_halted_breaker_leave_orders_untouched(store, settings):
    identifier = make_paper(store, supervisor_policy={"mode": "enforce"})
    before = store.get("paper", identifier, OWNER)["state"]["orders"]
    record = review(store, settings, identifier, FakeOllama(content=verdict_json("approve")))
    assert record["enforced"] is None
    assert store.get("paper", identifier, OWNER)["state"]["orders"] == before
    halted = paper_state(risk={"breaker_state": "halt", "breaker_hwm": 100500.0})
    other = make_paper(store, state=halted, supervisor_policy={"mode": "enforce"})
    review(store, settings, other, FakeOllama(content=verdict_json("hold")))
    assert orders_by_id(store, other)["b1"]["status"] == "pending"


def test_enforce_fallback_hold_cancels_buys_only_when_configured(store, settings):
    identifier = make_paper(store, supervisor_policy={"mode": "enforce", "fallback": "hold"})
    review(store, settings, identifier, FakeOllama(raises=httpx.ConnectError("down")))
    orders = orders_by_id(store, identifier)
    assert orders["b1"]["status"] == "cancelled" and orders["s1"]["status"] == "pending"


def test_verdict_log_is_capped_and_records_the_causal_fields(store, settings):
    identifier = make_paper(store, supervisor_policy={"cooldown_minutes": 0, "daily_budget": 200})
    for i in range(55):
        review(store, settings, identifier, FakeOllama(), at=AT + timedelta(minutes=i))
    saved = store.get("paper", identifier, OWNER)
    assert len(saved["supervisor_verdicts"]) == bot_agent.MAX_VERDICTS
    last = saved["supervisor_verdicts"][-1]
    for key in ("verdict", "rationale", "evidence_refs", "decision_version", "available_at", "expires_at",
                "prompt_hash", "prefix_hash", "trigger", "mode", "degraded", "fallback_reason",
                "elapsed_ms", "prompt_eval_duration_ms"):
        assert key in last
    assert datetime.fromisoformat(last["expires_at"]) - datetime.fromisoformat(last["available_at"]) == timedelta(minutes=1440)


# --- triggers, cooldown and budget ----------------------------------------------------------


def test_routine_unchanged_bars_have_no_triggers_and_events_have_named_ones():
    account = {"state": paper_state(), "supervisor_policy": {}, "created_at": "2024-01-08T00:00:00+00:00"}
    prev = bot_agent.snapshot(account)
    assert bot_agent.detect_triggers(account, None, prev, AT) == []
    flipped = deepcopy(account)
    flipped["state"]["signal_target"] = {"AAPL": 0.0}
    flipped["state"]["target"] = {"AAPL": 0.0}
    assert bot_agent.detect_triggers(flipped, None, prev, AT) == ["signal_flip"]
    apart = deepcopy(account)
    apart["state"]["target"] = {"AAPL": 0.1}  # the gated target differs from the signal by 0.4 > 0.25
    assert bot_agent.detect_triggers(apart, None, prev, AT) == ["disagreement"]
    breaker = deepcopy(account)
    breaker["state"]["risk"]["breaker_state"] = "reduce"
    assert bot_agent.detect_triggers(breaker, None, prev, AT) == ["breaker_transition"]
    assert bot_agent.detect_triggers(account, None, prev, AT + timedelta(days=8)) == ["scheduled_review"]
    off = {**account, "supervisor_policy": {"enabled": False}}
    assert bot_agent.detect_triggers(off, None, prev, AT + timedelta(days=30)) == []


def test_regime_change_is_detected_from_recorded_returns():
    calm = [{"timestamp": f"t{i}", "equity": 100000.0 * (1 + 0.001 * (i % 2)), "cash": 0} for i in range(40)]
    wild = calm + [{"timestamp": f"w{i}", "equity": 100000.0 * (1 + 0.05 * (i % 2)), "cash": 0} for i in range(8)]
    account = {"state": paper_state(equity=calm), "created_at": "2024-01-08T00:00:00+00:00"}
    prev = {"regime": bot_agent.snapshot(account)["regime"]}
    account["state"]["equity"] = wild
    assert prev["regime"] != "high"
    assert "regime_change" in bot_agent.detect_triggers(account, None, prev, AT)


def test_can_invoke_checks_enabled_cooldown_and_utc_daily_budget():
    policy = SupervisorPolicy(cooldown_minutes=60, daily_budget=2)
    fresh = {}
    assert bot_agent.can_invoke(fresh, policy, AT) == (True, "ok")
    assert bot_agent.can_invoke(fresh, SupervisorPolicy(enabled=False), AT) == (False, "disabled")
    recent = {"supervisor_state": {"last_review_at": (AT - timedelta(minutes=30)).isoformat(), "daily_day": "2024-01-09", "daily_count": 1}}
    assert bot_agent.can_invoke(recent, policy, AT) == (False, "cooldown")
    spent = {"supervisor_state": {"last_review_at": (AT - timedelta(minutes=90)).isoformat(), "daily_day": "2024-01-09", "daily_count": 2}}
    assert bot_agent.can_invoke(spent, policy, AT) == (False, "daily_budget")
    assert bot_agent.can_invoke(spent, policy, AT + timedelta(days=1)) == (True, "ok")  # new UTC day
    assert bot_agent.can_invoke(recent, policy, AT + timedelta(minutes=31)) == (True, "ok")


def test_run_review_skips_without_calling_the_model_when_gated(store, settings):
    identifier = make_paper(store, supervisor_policy={"cooldown_minutes": 60, "daily_budget": 1})
    fake = FakeOllama()
    assert review(store, settings, identifier, fake)["verdict"] == "approve"
    skipped = review(store, settings, identifier, fake, at=AT + timedelta(minutes=10))
    assert skipped == {"skipped": True, "reason": "cooldown", "paper_id": identifier}
    later = review(store, settings, identifier, fake, at=AT + timedelta(hours=2))
    assert later["reason"] == "daily_budget"
    assert len(fake.calls) == 1
    assert len(store.get("paper", identifier, OWNER)["supervisor_verdicts"]) == 1
    disabled = make_paper(store, supervisor_policy={"enabled": False})
    assert review(store, settings, disabled, fake)["reason"] == "disabled"
    assert len(fake.calls) == 1


# --- counterfactual shadow evaluation -------------------------------------------------------


def series(n):
    return [{"timestamp": (AT + timedelta(days=i)).isoformat(), "equity": 100000.0} for i in range(n)]


def test_counterfactual_compares_shadow_verdicts_with_the_deadband_baseline():
    returns = [0.01, -0.03, 0.02, 0.02, -0.01, 0.01]
    stamps = series(len(returns) + 1)
    # Qwen holds from bar 1 (before the -3% bar) for one bar, then approves again.
    verdicts = [
        {"verdict": "hold", "available_at": stamps[1]["timestamp"], "expires_at": stamps[2]["timestamp"], "degraded": False},
        {"verdict": "reduce", "available_at": stamps[4]["timestamp"], "degraded": False, "reduce_scale": 0.5},
        {"verdict": "hold", "available_at": stamps[0]["timestamp"], "degraded": True},  # ignored
    ]
    result = bot_agent.compare_shadow_vs_deadband(verdicts, stamps, returns, deadband=0.02, cooldown_bars=2, cost_bps=0)
    assert result["bars"] == 6 and result["verdicts_used"] == 2 and result["degraded_ignored"] == 1
    base, qwen, dead = result["baseline"], result["qwen_shadow"], result["deadband"]
    assert base["net_return"] == pytest.approx(1.01 * 0.97 * 1.02 * 1.02 * 0.99 * 1.01 - 1, abs=1e-5)
    # Qwen sat out the -3% bar and halved the last two bars.
    expected = 1.01 * 1.0 * 1.02 * 1.02 * (1 - 0.005) * (1 + 0.005) - 1
    assert qwen["net_return"] == pytest.approx(expected, abs=1e-5)
    # The deadband rule only reacts after the loss: it takes the -3% bar, then sits out two bars.
    assert dead["net_return"] == pytest.approx(1.01 * 0.97 * 1.0 * 1.0 * 0.99 * 1.01 - 1, abs=1e-5)
    assert qwen["net_return"] > dead["net_return"]
    assert result["qwen_beats_deadband"] is True
    assert qwen["turnover"] > 0 and dead["turnover"] > 0


def test_counterfactual_charges_costs_and_is_causal():
    returns = [0.01, 0.01, 0.01]
    stamps = series(4)
    flat = bot_agent.compare_shadow_vs_deadband([], stamps, returns, cost_bps=10)
    assert flat["qwen_shadow"] == flat["baseline"] and flat["qwen_beats_deadband"] is False
    # A verdict available only at the final bar cannot change the earlier returns.
    late = [{"verdict": "hold", "available_at": stamps[3]["timestamp"], "degraded": False}]
    assert bot_agent.compare_shadow_vs_deadband(late, stamps, returns)["qwen_shadow"]["net_return"] == flat["baseline"]["net_return"]
    held = [{"verdict": "hold", "available_at": stamps[0]["timestamp"], "degraded": False}]
    costly = bot_agent.compare_shadow_vs_deadband(held, stamps, returns, cost_bps=10)["qwen_shadow"]
    assert costly["net_return"] == pytest.approx(-0.001)  # one full unwind, no returns earned
    with pytest.raises(ValueError):
        bot_agent.compare_shadow_vs_deadband([], stamps, returns[:-1])


# --- service guard, job isolation and the HTTP route ----------------------------------------


@pytest.fixture
def client(tmp_path):
    settings = replace(
        Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "m3-api.db")
    )
    with TestClient(create_app(settings)) as c:
        response = c.post(
            "/api/v1/auth/login", json={"username": OWNER, "password": os.environ["TEAM_PASSWORD"]}
        )
        assert response.status_code == 200
        yield c


def wait_for(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(300):
        value = client.get("/api/v1/jobs/" + identifier).json()
        if value["status"] in ("complete", "failed", "cancelled"):
            return value
        time.sleep(0.03)
    pytest.fail("Job timeout")


def test_review_route_runs_a_job_on_the_research_pool_without_timeline_spam(client, monkeypatch):
    store = client.app.state.store
    identifier = make_paper(store)
    fake = FakeOllama(content=verdict_json("reduce"))
    monkeypatch.setattr(bot_agent, "ollama_client", lambda _settings: fake)
    job = wait_for(client, client.post(f"/api/v1/paper-accounts/{identifier}/review"))
    assert job["status"] == "complete", job
    assert job["result"]["verdict"] == "reduce" and job["result"]["mode"] == "shadow"
    assert store.get("paper", identifier, OWNER)["supervisor_verdicts"][0]["trigger"] == "manual"
    with store.sessions() as session:
        keys = session.scalars(select(Entry.key).where(Entry.owner == OWNER)).all()
    assert not [k for k in keys if k.startswith("result:")]


def test_review_route_is_owner_scoped(client):
    store = client.app.state.store
    foreign = make_paper(store, owner="someone-else")
    assert client.post(f"/api/v1/paper-accounts/{foreign}/review").status_code == 404
    client.cookies.clear()
    assert client.post(f"/api/v1/paper-accounts/{foreign}/review").status_code == 401


def test_service_allows_one_review_in_flight_and_route_reports_busy(client, monkeypatch):
    store = client.app.state.store
    identifier, other = make_paper(store), make_paper(store)
    services = client.app.state.services
    entered, release = threading.Event(), threading.Event()

    def slow(_body, _timeout):
        entered.set()
        assert release.wait(5)
        return FakeOllama()(_body, _timeout)

    monkeypatch.setattr(bot_agent, "ollama_client", lambda _settings: slow)
    results = {}
    worker = threading.Thread(
        target=lambda: results.update(first=services.execute("bot_review", {"paper_id": identifier, "at": AT.isoformat()}, OWNER))
    )
    worker.start()
    assert entered.wait(5)
    try:
        assert service.review_busy(OWNER, identifier)
        same = services.execute("bot_review", {"paper_id": identifier, "at": AT.isoformat()}, OWNER)
        diff = services.execute("bot_review", {"paper_id": other, "at": AT.isoformat()}, OWNER)
        assert same["reason"] == "account_busy" and diff["reason"] == "review_in_flight"
        assert client.post(f"/api/v1/paper-accounts/{other}/review").status_code == 409
    finally:
        release.set()
        worker.join(5)
    assert results["first"]["verdict"] == "approve"
    assert not service.review_busy(OWNER, identifier)


def test_bot_reviews_never_queue_on_the_chat_worker(tmp_path):
    store = Store("sqlite:///" + str(tmp_path / "jobs.db"))
    jobs = Jobs(store, lambda *a: {})
    seen = {"research": [], "chat": []}
    jobs.executor.submit = lambda fn, *a: seen["research"].append(a)
    jobs.chat_executor.submit = lambda fn, *a: seen["chat"].append(a)
    jobs.dispatch("job-1", OWNER, "bot_review")
    jobs.dispatch("job-2", OWNER, "chat")
    assert seen == {"research": [("job-1", OWNER)], "chat": [("job-2", OWNER)]}


def test_supervisor_policy_is_persisted_only_when_supplied(client):
    fixture = market.fixture().model_copy(update={"fixture": False, "source": "test:raw"})
    dataset = client.post("/api/v1/market/import", json=fixture.model_dump(mode="json")).json()
    strategy = client.post("/api/v1/strategies", json={"name": "S", "symbols": ["AAPL", "MSFT"]}).json()
    body = {"name": "Plain", "config": {"dataset_id": dataset["id"], "strategy_id": strategy["id"]}}
    plain = client.post("/api/v1/paper-accounts", json=body)
    assert plain.status_code == 200, plain.text
    assert "supervisor_policy" not in plain.json()
    opted = client.post("/api/v1/paper-accounts", json={**body, "supervisor_policy": {"mode": "enforce", "daily_budget": 3}})
    assert opted.status_code == 200, opted.text
    assert opted.json()["supervisor_policy"]["mode"] == "enforce"
    assert opted.json()["supervisor_policy"]["daily_budget"] == 3
    bad = client.post("/api/v1/paper-accounts", json={**body, "supervisor_policy": {"scale_factor": 0.3}})
    assert bad.status_code == 422


# --- import isolation -----------------------------------------------------------------------


def test_bot_agent_imports_without_plaid_or_brokers():
    backend = str(Path(__file__).resolve().parents[1])
    code = (
        "import quantara.bot_agent; import sys; "
        "assert 'quantara.plaid' not in sys.modules, 'plaid imported'; "
        "assert not [m for m in sys.modules if m.split('.')[0] in ('plaid', 'alpaca', 'ib_insync')], 'broker sdk imported'"
    )
    env = {**os.environ, "PYTHONPATH": backend + os.pathsep + os.environ.get("PYTHONPATH", "")}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
