"""The model's own reasoning: captured while it streams, bounded, and kept as plain text."""

from dataclasses import replace
from copy import deepcopy
import json
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

from fastapi.testclient import TestClient
import httpx
import pytest

from quantara import routine_settings, timeline
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.jobs import Cancelled, Jobs
from quantara.llm import LocalAgent, clean_reasoning, CUT_NOTE, REASONING_CHARS
from quantara.retrieval import Retrieval
from quantara.schemas import Chat

OWNER = "team"


class Progress:
    def __init__(self):
        self.snapshots = []

    def __call__(self, fraction, message):
        pass

    def snapshot(self, details):
        self.snapshots.append(deepcopy(details))


def think(text):
    return {"message": {"role": "assistant", "thinking": text}, "done": False}


def say(text, **final):
    return {"message": {"role": "assistant", "content": text}, "done": bool(final), **final}


DONE = {"done_reason": "stop", "eval_count": 9, "eval_duration": 1_000_000}


class Ollama:
    """A fake Ollama. `streams` and `posts` are consumed one request at a time, in order."""

    def __init__(self, monkeypatch, streams=(), posts=()):
        self.requests, self.streams, self.posts = [], list(streams), list(posts)
        monkeypatch.setattr(httpx, "stream", self.stream)
        monkeypatch.setattr(httpx, "post", self.post)

    def stream(self, method, url, **kwargs):
        self.requests.append(kwargs["json"])
        chunks = self.streams.pop(0)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            def iter_lines(self):
                for chunk in chunks() if callable(chunks) else chunks:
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


def settings(tmp_path, **changes):
    values = dict(runtime=tmp_path, llm_think=True, llm_think_tokens=400, llm_max_tokens=600)
    return replace(Settings(), **{**values, **changes})


def agent(tmp_path, store=None, **changes):
    store = store or Store("sqlite://")
    return LocalAgent(settings(tmp_path, **changes), store, Retrieval(tmp_path, "test"), lambda *_: {})


def ask(message="What is the rent?", turn="turn-0001"):
    return Chat(message=message, turn_id=turn)


def reply(text, **extra):
    return {"message": {"role": "assistant", "content": text}, **extra}


def test_streaming_publishes_growing_reasoning_without_dropping_steps_or_draft(tmp_path, monkeypatch):
    store = Store("sqlite:///" + str(tmp_path / "jobs.db"))
    instance = agent(tmp_path, store)
    seen = []
    job_id = {}

    def stream():
        def snap():
            job = store.get("job", job_id["id"], OWNER)
            seen.append(deepcopy(job["details"]))

        yield think("The user wants the rent. ")
        sleep(0.55)  # Snapshots are published at most twice a second.
        yield think("Look at the saved note [report:R9]. ")
        snap()  # Runs once the second chunk has been processed.
        sleep(0.55)
        yield say("Rent is ")
        snap()
        sleep(0.55)
        yield say("CAD 100.", **DONE)
    Ollama(monkeypatch, [stream])
    jobs = Jobs(store, lambda op, args, owner, progress: instance.chat(owner, Chat.model_validate(args), progress))
    try:
        job = jobs.submit("chat", {"turn_id": "turn-0001", "message": "What is the rent?"}, OWNER)
        job_id["id"] = job["id"]
        deadline = monotonic() + 20
        while monotonic() < deadline and store.get("job", job["id"], OWNER)["status"] not in ("complete", "failed"):
            sleep(0.05)
        saved = store.get("job", job["id"], OWNER)
    finally:
        jobs.close()
    assert saved["status"] == "complete", saved["error"]
    # Mid-stream: reasoning has grown, the lead's step is still there, and the draft follows it.
    first, second = seen
    assert first["reasoning"] == "The user wants the rent. Look at the saved note report:R9."
    assert first["steps"] == [{"role": "Lead", "activity": "Selecting the research steps"}]
    assert second["draft"] == "Rent is " and second["steps"] == first["steps"]
    assert second["reasoning"] == first["reasoning"]
    # The finished entry carries it too.
    entry = [e for e in timeline.page(store, OWNER)["entries"] if e["role"] == "assistant"][-1]
    assert entry["content"].startswith("Rent is CAD 100.")
    assert entry["meta"]["reasoning"] == "The user wants the rent. Look at the saved note report:R9."
    assert saved["result"]["reasoning"] == entry["meta"]["reasoning"]


def test_thinking_is_requested_with_its_own_budget_on_top_of_the_answer_budget(tmp_path, monkeypatch):
    fake = Ollama(monkeypatch, [[think("Plan."), say("Done.", **DONE)]])
    result = agent(tmp_path, llm_think_tokens=250, llm_max_tokens=600).chat(OWNER, ask(), Progress())
    body = fake.requests[0]
    assert body["think"] is True and body["stream"] is True
    assert body["options"]["num_predict"] == 850
    assert result["reasoning"] == "Plan."
    assert result["timing"]["requests"][0]["reasoning_chars"] == 5


def test_greeting_does_not_think(tmp_path, monkeypatch):
    fake = Ollama(monkeypatch, [[say("Hello!", **DONE)]])
    result = agent(tmp_path).chat(OWNER, ask("Hi"), Progress())
    assert fake.requests[0]["think"] is False and fake.requests[0]["options"]["num_predict"] == 600
    assert "reasoning" not in result


def test_account_setting_off_requests_no_thinking_and_stores_none(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    routine_settings.update(instance.store, OWNER, {"show_reasoning": False})
    fake = Ollama(monkeypatch, [[think("This must be ignored."), say("Rent is CAD 100.", **DONE)]])
    progress = Progress()
    result = instance.chat(OWNER, ask(), progress)
    assert fake.requests[0]["think"] is False and fake.requests[0]["options"]["num_predict"] == 600
    assert "reasoning" not in result
    assert not any("reasoning" in s for s in progress.snapshots)
    assert "No hidden reasoning" in fake.requests[0]["messages"][0]["content"]


def test_environment_switch_overrides_the_account_setting(tmp_path, monkeypatch):
    instance = agent(tmp_path, llm_think=False)
    assert routine_settings.load(instance.store, OWNER).show_reasoning is True
    fake = Ollama(monkeypatch, [[say("Rent is CAD 100.", **DONE)]])
    result = instance.chat(OWNER, ask(), Progress())
    assert fake.requests[0]["think"] is False and "reasoning" not in result

    def default(value):
        env = {**os.environ, "LLM_THINK": value, "PYTHONPATH": str(Path(__file__).parents[1])}
        out = subprocess.run(
            [sys.executable, "-c", "from quantara.config import Settings; print(Settings().llm_think)"],
            env=env, capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()

    assert default("false") == "False" and default("true") == "True"
    assert Settings().llm_think is (os.getenv("LLM_THINK", "true").lower() == "true")


def test_prompt_allows_reasoning_but_keeps_the_evidence_rules(tmp_path, monkeypatch):
    fake = Ollama(monkeypatch, [[say("Ok.", **DONE)]])
    agent(tmp_path).chat(OWNER, ask(), Progress())
    system = fake.requests[0]["messages"][0]["content"]
    assert "No hidden reasoning" not in system
    assert "numbers come only from tools and saved records" in system
    assert "Never invent calculations, trades, documents or performance" in system
    assert "Every financial numerical claim needs a source citation" in system


def test_thinking_past_its_budget_stops_and_the_answer_is_written_without_thinking(tmp_path, monkeypatch):
    fake = Ollama(
        monkeypatch,
        [
            [think("step ") for _ in range(90)],  # More than 60 tokens, and no answer yet.
            [say("Rent is CAD 100.", **DONE)],
        ],
    )
    result = agent(tmp_path, llm_think_tokens=60).chat(OWNER, ask(), Progress())
    first, second = fake.requests
    assert first["think"] is True and first["options"]["num_predict"] == 660
    # The retry keeps the whole answer budget and asks for no thinking.
    assert second["think"] is False and second["options"]["num_predict"] == 600
    assert result["content"].startswith("Rent is CAD 100.") and result["mode"] == "explanation"
    assert result["reasoning"].startswith("step step") and result["reasoning"].endswith(CUT_NOTE)
    assert result["timing"]["requests"][0]["think_cut"] is True


def test_cut_reasoning_stays_visible_while_the_retry_streams(tmp_path, monkeypatch):
    Ollama(monkeypatch, [[think("word ") for _ in range(90)], [say("Answer.", **DONE)]])
    progress = Progress()
    agent(tmp_path, llm_think_tokens=60).chat(OWNER, ask(), progress)
    answers = [s for s in progress.snapshots if s.get("draft") == "Answer."]
    assert answers and answers[-1]["reasoning"].endswith(CUT_NOTE)


def test_thinking_that_uses_the_whole_budget_falls_back_instead_of_failing(tmp_path, monkeypatch):
    fake = Ollama(
        monkeypatch,
        [
            [think("long thought"), {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "length"}],
            [say("Rent is CAD 100.", **DONE)],
        ],
    )
    result = agent(tmp_path).chat(OWNER, ask(), Progress())
    assert len(fake.requests) == 2 and result["mode"] == "explanation"
    assert "long thought" in result["reasoning"]


def test_an_answer_that_exceeds_its_own_budget_is_still_an_error(tmp_path, monkeypatch):
    Ollama(monkeypatch, [[think("ok"), say("Rent is", done=True, done_reason="length")]])
    result = agent(tmp_path).chat(OWNER, ask(), Progress())
    assert result["mode"] == "limited" and "token limit" in result["warning"]
    assert "reasoning" not in result


def test_a_failed_run_never_keeps_partial_reasoning(tmp_path, monkeypatch):
    Ollama(monkeypatch, [[think("Half a thought"), say("Partial")]])  # The stream ends without `done`.
    result = agent(tmp_path).chat(OWNER, ask(), Progress())
    assert result["mode"] == "limited" and "stream ended" in result["warning"]
    assert "reasoning" not in result and "Partial" not in result["content"]


def test_a_cancelled_run_leaves_no_entry_and_no_reasoning(tmp_path, monkeypatch):
    store = Store("sqlite:///" + str(tmp_path / "cancel.db"))
    instance = agent(tmp_path, store)
    job_id = {}

    def stream():
        yield think("Thinking before the cancel. ")
        with store.edit("job", job_id["id"], OWNER) as job:
            job["status"] = "cancelled"
        sleep(0.55)
        yield think("More thinking.")
        yield say("Never saved.", **DONE)

    Ollama(monkeypatch, [stream])
    jobs = Jobs(store, lambda op, args, owner, progress: instance.chat(owner, Chat.model_validate(args), progress))
    try:
        job = jobs.submit("chat", {"turn_id": "turn-0002", "message": "What is the rent?"}, OWNER)
        job_id["id"] = job["id"]
        sleep(1.5)
        saved = store.get("job", job["id"], OWNER)
    finally:
        jobs.close()
    assert saved["status"] == "cancelled" and not saved.get("result")
    assert not [e for e in timeline.page(store, OWNER)["entries"] if e["role"] == "assistant"]
    # Cancellation inside the stream observer propagates instead of becoming a reply.
    Ollama(monkeypatch, [[think("A thought"), say("x", **DONE)]])

    class Stop(Progress):
        def snapshot(self, details):
            if details.get("reasoning"):
                raise Cancelled()

    with pytest.raises(Cancelled):
        agent(tmp_path).chat(OWNER, ask(turn="turn-0003"), Stop())


def test_citation_tokens_in_reasoning_are_unwrapped_everywhere(tmp_path, monkeypatch):
    Ollama(monkeypatch, [[think("Compare [report:R1], [doc:abc:p4] and [entry:12]. Also [x] and [a:b"), say("Ok.", **DONE)]])
    progress = Progress()
    result = agent(tmp_path).chat(OWNER, ask(), progress)
    assert result["reasoning"] == "Compare report:R1, doc:abc:p4 and entry:12. Also [x] and [a:b"
    published = [s["reasoning"] for s in progress.snapshots if "reasoning" in s]
    assert published and all("[report" not in p and "[doc" not in p and "[entry" not in p for p in published)


def test_reasoning_is_plain_text_and_capped():
    text = "a\x00b\x1b</think> <think>[backtest:B1]" + "x" * (REASONING_CHARS + 500)
    cleaned = clean_reasoning(text)
    assert cleaned.startswith("ab <think>") is False and "\x00" not in cleaned and "<think>" not in cleaned
    assert "backtest:B1" in cleaned and "[backtest" not in cleaned
    assert len(cleaned) <= REASONING_CHARS + 1 and cleaned.endswith("…")
    assert clean_reasoning(None) == "" and clean_reasoning("  keep\nlines\ttoo  ") == "keep\nlines\ttoo"


def test_reasoning_accumulates_across_tool_turns_in_order(tmp_path, monkeypatch):
    calls = []
    store = Store("sqlite://")
    instance = LocalAgent(settings(tmp_path), store, Retrieval(tmp_path, "test"), lambda *a: calls.append(a) or {"var": 1})
    call = {"function": {"name": "inspect_saved_record", "arguments": {"kind": "report", "query": ""}}}
    Ollama(
        monkeypatch,
        [
            [think("Need the saved reports."), {"message": {"role": "assistant", "content": "", "tool_calls": [call]}, "done": True, **DONE}],
            [think("Now explain."), say("Done.", **DONE)],
        ],
    )
    progress = Progress()
    result = instance.chat(OWNER, ask("Please run inspect_saved_record for me"), progress)
    assert result["reasoning"] == "Need the saved reports.\n\nNow explain."
    # Between turns the details published for the tool phase still show the first turn's reasoning.
    later = [s for s in progress.snapshots if s.get("reasoning")]
    assert later[-1]["reasoning"] == "Need the saved reports.\n\nNow explain."


def test_specialists_never_think_and_hosted_requests_never_carry_think(tmp_path, monkeypatch):
    store = Store("sqlite://")
    store.create("document", OWNER, {"name": "Rent note", "text": "Monthly rent is CAD 100.", "page": 4})
    instance = agent(tmp_path, store)
    fake = Ollama(
        monkeypatch,
        [
            [think("Plan the answer."), {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "search_documents", "arguments": {"query": "rent"}}}]}, "done": True, **DONE}],
            [say("Rent is CAD 100 [doc:D1:p4].", **DONE)],
        ],
        [reply("rent note"), reply('{"approved": true, "issue": ""}')],
    )
    result = instance.chat(OWNER, ask("Explain the rent document"), Progress())
    assert result["warning"] is None and result["reasoning"] == "Plan the answer."
    assert [r["think"] for r in fake.requests] == [False, True, True, False]
    assert [r["messages"][0]["content"][:22] for r in fake.requests][0] == "You are Quantara's evi"

    monkeypatch.setenv("HOSTED_LLM_URL", "https://example.invalid/v1")
    monkeypatch.setenv("HOSTED_LLM_KEY", "k")
    sent = []

    def post(url, **kwargs):
        sent.append(kwargs["json"])

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"role": "assistant", "content": "Hosted answer."}}]}

        return Response()

    monkeypatch.setattr(httpx, "post", post)
    hosted = agent(tmp_path, llm_provider="hosted").chat(OWNER, ask(turn="turn-0004"), Progress())
    assert sent and all("think" not in body for body in sent)
    assert hosted["content"].startswith("Hosted answer.") and "reasoning" not in hosted


def test_model_outage_is_unchanged_when_thinking_is_on(tmp_path, monkeypatch):
    def down(*_, **__):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "stream", down)
    result = agent(tmp_path).chat(OWNER, ask(), Progress())
    assert result["mode"] == "limited" and "ConnectError" in result["warning"]
    assert "reasoning" not in result


def test_reasoning_survives_later_phases_in_the_job_details(tmp_path):
    store = Store("sqlite:///" + str(tmp_path / "details.db"))

    def runner(operation, arguments, owner, progress):
        progress.snapshot({"phase": "generating", "draft": "", "reasoning": "Because."})
        progress.snapshot({"phase": "tool", "draft": ""})
        progress.snapshot({"phase": "reviewer", "steps": [{"role": "Reviewer", "activity": "Checking"}], "draft": ""})
        saved = store.get("job", progress_job["id"], owner)
        assert saved["details"]["reasoning"] == "Because."
        assert saved["details"]["steps"][0]["role"] == "Reviewer"
        return {"ok": True}

    progress_job = {}
    jobs = Jobs(store, runner)
    try:
        progress_job.update(jobs.submit("chat", {}, OWNER))
        deadline = monotonic() + 10
        while monotonic() < deadline and store.get("job", progress_job["id"], OWNER)["status"] == "queued":
            sleep(0.02)
        while monotonic() < deadline and store.get("job", progress_job["id"], OWNER)["status"] == "running":
            sleep(0.02)
        assert store.get("job", progress_job["id"], OWNER)["status"] == "complete"
    finally:
        jobs.close()


def test_saved_settings_without_the_field_load_with_the_default(tmp_path):
    store = Store("sqlite://")
    old = routine_settings.CompanionSettings().model_dump(mode="json")
    del old["show_reasoning"]
    store.create_once("companion_settings", OWNER, old, routine_settings.settings_key(OWNER))
    assert routine_settings.load(store, OWNER).show_reasoning is True
    assert routine_settings.update(store, OWNER, {"tone": "detailed"}).show_reasoning is True
    assert routine_settings.update(store, OWNER, {"show_reasoning": False}).show_reasoning is False
    assert routine_settings.load(store, OWNER).show_reasoning is False


def test_settings_endpoint_serves_and_updates_show_reasoning(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "api.db"))
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}).raise_for_status()
        url = "/api/v1/companion/settings"
        assert client.get(url).json()["show_reasoning"] is True
        assert client.put(url, json={"show_reasoning": False}).json()["show_reasoning"] is False
        assert client.get(url).json()["show_reasoning"] is False
        assert client.put(url, json={"tone": "detailed"}).json()["show_reasoning"] is False
        assert client.put(url, json={"show_reasoning": "maybe"}).status_code == 422


def tool_turns(monkeypatch, tmp_path, first_thought, **changes):
    call = {"function": {"name": "inspect_saved_record", "arguments": {"kind": "report", "query": ""}}}
    fake = Ollama(
        monkeypatch,
        [
            [think(first_thought), {"message": {"role": "assistant", "content": "", "tool_calls": [call]}, "done": True, **DONE}],
            [think("Second turn."), say("Done.", **DONE)],
        ],
    )
    instance = agent(tmp_path, **changes)
    instance.run_tool = lambda *_: {"var": 1}
    return fake, instance.chat(OWNER, ask("Please run inspect_saved_record for me"), Progress())


def test_the_thinking_budget_is_shared_by_every_turn_of_a_tool_loop(tmp_path, monkeypatch):
    # The first turn spends about 100 of 100 tokens (300 characters), so the second turn gets none.
    fake, result = tool_turns(monkeypatch, tmp_path, "x" * 300, llm_think_tokens=100)
    assert [r["think"] for r in fake.requests] == [True, False]
    assert fake.requests[1]["options"]["num_predict"] == 600
    assert result["reasoning"] == "x" * 300

    # A first turn of about 50 tokens leaves 50 for the next one, on top of the answer budget.
    fake, result = tool_turns(monkeypatch, tmp_path, "x" * 150, llm_think_tokens=100)
    assert [r["think"] for r in fake.requests] == [True, True]
    assert fake.requests[1]["options"]["num_predict"] == 650
    assert result["reasoning"] == "x" * 150 + "\n\nSecond turn."