"""Audit P0 runtime hardening: SQLite WAL, telemetry spans, event-loop watchdog,
the telemetry route, SSE stream headers and heartbeats, and memory-mapped FAISS reads."""

import asyncio
from dataclasses import replace
import json
import os
from threading import Timer
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import numpy as np
import pytest

from quantara import api, retrieval, telemetry
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store


@pytest.fixture(autouse=True)
def clean_metrics():
    telemetry.reset_metrics()
    yield
    telemetry.reset_metrics()


@pytest.fixture
def app(tmp_path):
    return create_app(
        replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "p0.db"))
    )


def sign_in(client):
    response = client.post(
        "/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}
    )
    assert response.status_code == 200, response.text


# SQLite -------------------------------------------------------------------------------------


def pragmas(store):
    with store.engine.connect() as conn:
        return {
            name: conn.exec_driver_sql("PRAGMA " + name).scalar()
            for name in ("journal_mode", "synchronous", "busy_timeout", "foreign_keys")
        }


def test_file_sqlite_uses_wal_normal_sync_busy_timeout_and_foreign_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_LIVE_ENABLED", "false")
    store = Store("sqlite:///" + str(tmp_path / "wal.db"))
    assert pragmas(store) == {"journal_mode": "wal", "synchronous": 1, "busy_timeout": 5000, "foreign_keys": 1}
    # Every pooled connection gets them, not just the first.
    store.create("portfolio", "alice", {"name": "a"})
    assert store.get("portfolio", store.list("portfolio", "alice")[0]["id"], "alice")["name"] == "a"
    assert pragmas(store)["journal_mode"] == "wal"
    store.engine.dispose()


@pytest.mark.parametrize("value", ["true", "TRUE", " True "])
def test_file_sqlite_syncs_fully_when_live_ibkr_trading_is_enabled(tmp_path, monkeypatch, value):
    monkeypatch.setenv("IBKR_LIVE_ENABLED", value)
    store = Store("sqlite:///" + str(tmp_path / "live.db"))
    # synchronous=FULL (2): an acknowledged broker-order write survives a power loss.
    assert pragmas(store) == {"journal_mode": "wal", "synchronous": 2, "busy_timeout": 5000, "foreign_keys": 1}
    store.engine.dispose()
    monkeypatch.setenv("IBKR_LIVE_ENABLED", "yes")  # only the exact word true turns it on
    relaxed = Store("sqlite:///" + str(tmp_path / "relaxed.db"))
    assert pragmas(relaxed)["synchronous"] == 1
    relaxed.engine.dispose()


def test_in_memory_sqlite_is_left_untouched():
    store = Store("sqlite://")
    values = pragmas(store)
    # SQLite defaults (pysqlite itself sets a 5 s busy timeout, so that is not checked).
    assert values["journal_mode"] == "memory"
    assert values["synchronous"] == 2 and values["foreign_keys"] == 0


# Spans --------------------------------------------------------------------------------------


def test_span_percentiles_match_numpy_and_errors_are_counted():
    durations = [float(v) for v in np.random.default_rng(7).uniform(1, 500, 137)]
    for i, value in enumerate(durations):
        telemetry.record_span("unit", "op", value, ok=i % 10 != 0)
    span = telemetry.snapshot_metrics()["spans"]["unit:op"]
    assert span["count"] == 137
    assert span["errors"] == 14  # i = 0, 10, ..., 130
    for key, q in (("p50_ms", 50), ("p95_ms", 95), ("p99_ms", 99)):
        assert span[key] == pytest.approx(np.percentile(durations, q), abs=1e-3)
    assert span["max_ms"] == pytest.approx(max(durations), abs=1e-3)


def test_span_ring_buffer_is_bounded_to_the_newest_samples():
    limit = telemetry.MAX_SPANS_PER_NAME
    for _ in range(50):
        telemetry.record_span("unit", "ring", 10_000.0)  # evicted by the newer samples below
    newest = [float(v) for v in range(1, limit + 1)]
    for value in newest:
        telemetry.record_span("unit", "ring", value)
    span = telemetry.snapshot_metrics()["spans"]["unit:ring"]
    assert span["count"] == limit + 50  # totals stay cumulative
    assert span["max_ms"] == float(limit)
    assert span["p50_ms"] == pytest.approx(np.percentile(newest, 50))
    assert len(telemetry._spans["unit:ring"]["durations"]) == limit


def test_span_timer_times_the_block_and_marks_exceptions_as_errors():
    with telemetry.span_timer("unit", "timed"):
        time.sleep(0.02)
    with pytest.raises(RuntimeError):
        with telemetry.span_timer("unit", "timed"):
            raise RuntimeError("boom")
    span = telemetry.snapshot_metrics()["spans"]["unit:timed"]
    assert span["count"] == 2 and span["errors"] == 1
    assert span["max_ms"] >= 15.0


def test_reset_clears_everything():
    telemetry.record_span("unit", "x", 1.0)
    telemetry.record_loop_lag(250.0)
    telemetry.reset_metrics()
    assert telemetry.snapshot_metrics() == {
        "spans": {},
        "event_loop": {"samples": 0, "stalls_over_100ms": 0, "max_lag_ms": 0.0, "recent_stalls": []},
    }


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "fast", None])
def test_non_finite_span_durations_and_loop_lags_are_ignored(bad):
    telemetry.record_span("unit", "guarded", 12.5)
    telemetry.record_span("unit", "guarded", bad)
    telemetry.record_span("unit", "only_bad", bad)
    telemetry.record_loop_lag(150.0)
    telemetry.record_loop_lag(bad)
    metrics = telemetry.snapshot_metrics()
    span = metrics["spans"]["unit:guarded"]
    # The bad sample neither counts nor poisons the percentiles.
    assert span["count"] == 1 and span["max_ms"] == 12.5 and span["p99_ms"] == 12.5
    assert "unit:only_bad" not in metrics["spans"]
    loop = metrics["event_loop"]
    assert loop["samples"] == 1 and loop["max_lag_ms"] == 150.0 and loop["stalls_over_100ms"] == 1
    json.dumps(metrics, allow_nan=False)  # still strict-JSON safe


# Event loop ---------------------------------------------------------------------------------


def test_loop_lag_watchdog_detects_a_blocking_call():
    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(telemetry.loop_lag_watchdog(stop, interval_s=0.01))
        await asyncio.sleep(0.05)
        time.sleep(0.12)  # blocks the loop, as sync I/O in an async handler would
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, 1.0)  # stops on its own once the event is set
        return task

    task = asyncio.run(scenario())
    assert task.done() and task.exception() is None
    loop = telemetry.snapshot_metrics()["event_loop"]
    assert loop["samples"] >= 2
    assert loop["stalls_over_100ms"] >= 1
    assert loop["max_lag_ms"] >= 100
    assert loop["recent_stalls"] and loop["recent_stalls"][-1]["lag_ms"] >= 100


def test_recent_stalls_are_capped():
    for _ in range(telemetry.MAX_RECENT_STALLS + 30):
        telemetry.record_loop_lag(150.0)
    telemetry.record_loop_lag(5.0)
    loop = telemetry.snapshot_metrics()["event_loop"]
    assert loop["samples"] == telemetry.MAX_RECENT_STALLS + 31
    assert loop["stalls_over_100ms"] == telemetry.MAX_RECENT_STALLS + 30
    assert len(loop["recent_stalls"]) == telemetry.MAX_RECENT_STALLS


# HTTP ---------------------------------------------------------------------------------------


def test_telemetry_route_requires_sign_in_and_reports_route_spans_and_loop(app):
    with TestClient(app) as client:
        assert client.get("/api/v1/telemetry").status_code == 401
        sign_in(client)
        assert client.get("/api/v1/portfolios").status_code == 200
        assert client.get("/api/v1/jobs/no-such-job").status_code == 404
        time.sleep(0.2)  # let the lifespan watchdog take samples
        response = client.get("/api/v1/telemetry")
        assert response.status_code == 200
        body = response.json()
    spans = body["spans"]
    assert spans["http:GET /api/v1/portfolios"]["count"] >= 1
    assert spans["http:POST /api/v1/auth/login"]["errors"] == 0
    # Named by route template, so ids never appear in the metrics.
    assert spans["http:GET /api/v1/jobs/{identifier}"]["count"] == 1
    assert not any("no-such-job" in key for key in spans)
    assert spans["http:GET /api/v1/telemetry"]["count"] >= 1  # the anonymous 401
    assert set(body["event_loop"]) == {"samples", "stalls_over_100ms", "max_lag_ms", "recent_stalls"}
    assert body["event_loop"]["samples"] >= 1


def test_watchdog_task_stops_with_the_app(app):
    with TestClient(app) as client:
        names = client.portal.call(lambda: [t.get_coro().__name__ for t in asyncio.all_tasks()])
        assert "loop_lag_watchdog" in names
    # Leaving the context ran the lifespan shutdown without hanging or raising.


def job(store, status):
    return store.create("job", "demo", {"status": status, "message": status, "progress": 0, "result": None, "details": {}})


def test_job_event_stream_disables_buffering_and_is_not_counted_as_a_request(app):
    with TestClient(app) as client:
        sign_in(client)
        identifier = job(app.state.store, "complete")["id"]
        response = client.get("/api/v1/jobs/" + identifier + "/events")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        assert "no-transform" in response.headers["cache-control"]
        assert "no-cache" in response.headers["cache-control"]
        assert response.text.startswith("data: ")
        spans = client.get("/api/v1/telemetry").json()["spans"]
    assert not any(key.endswith("/events") for key in spans)


def test_unknown_http_methods_collapse_into_other_span_key(app):
    telemetry.reset_metrics()
    with TestClient(app) as client:
        sign_in(client)
        for i in range(6):
            client.request(f"X{i}", "/nope")
        spans = client.get("/api/v1/telemetry").json()["spans"]
    http_keys = [k for k in spans if k.startswith("http:")]
    assert "http:OTHER unmatched" in http_keys
    assert spans["http:OTHER unmatched"]["count"] == 6
    assert not any(f"X{i}" in k for i in range(6) for k in http_keys)


def test_idle_job_stream_sends_comment_heartbeats(app, monkeypatch):
    monkeypatch.setattr(api, "SSE_HEARTBEAT_S", 0.2)
    with TestClient(app) as client:
        sign_in(client)
        store = app.state.store
        identifier = job(store, "running")["id"]

        def finish():
            with store.edit("job", identifier, "demo") as saved:
                saved["status"] = "complete"

        timer = Timer(1.6, finish)
        timer.start()
        try:
            text = client.get("/api/v1/jobs/" + identifier + "/events").text
        finally:
            timer.cancel()
    frames = [frame for frame in text.split("\n\n") if frame]
    assert frames[0].startswith("data: ") and '"running"' in frames[0]
    assert ": ping" in frames
    assert frames[-1].startswith("data: ") and '"complete"' in frames[-1]


# FAISS --------------------------------------------------------------------------------------


def test_read_index_asks_for_a_read_only_memory_map(tmp_path, monkeypatch):
    faiss = pytest.importorskip("faiss")
    index = faiss.IndexFlatIP(3)
    index.add(np.eye(3, dtype=np.float32))
    path = tmp_path / "index.faiss"
    faiss.write_index(index, str(path))
    calls = []
    real = faiss.read_index

    def spy(*args):
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(faiss, "read_index", spy)
    loaded = retrieval.read_index(faiss, path)
    assert calls == [(str(path), faiss.IO_FLAG_MMAP | faiss.IO_FLAG_READ_ONLY)]
    assert loaded.ntotal == 3
    _, found = loaded.search(np.eye(3, dtype=np.float32)[1:2], 1)
    assert found[0][0] == 1
    del loaded


def test_read_index_falls_back_when_mmap_fails_or_is_missing(tmp_path):
    calls = []

    def refusing(*args):
        calls.append(args)
        if len(args) > 1:
            raise RuntimeError("mmap unsupported for this index type")
        return "plain"

    mmap_capable = SimpleNamespace(IO_FLAG_MMAP=8, IO_FLAG_READ_ONLY=2, read_index=refusing)
    assert retrieval.read_index(mmap_capable, tmp_path / "i.faiss") == "plain"
    assert calls == [(str(tmp_path / "i.faiss"), 10), (str(tmp_path / "i.faiss"),)]

    calls.clear()
    old = SimpleNamespace(read_index=refusing)  # a build without IO_FLAG_MMAP
    assert retrieval.read_index(old, tmp_path / "i.faiss") == "plain"
    assert calls == [(str(tmp_path / "i.faiss"),)]


class FakeEncoder(list):
    """Deterministic stand-in for SentenceTransformer: no weights, no network."""

    def __init__(self):
        super().__init__([SimpleNamespace(auto_model=SimpleNamespace(config=SimpleNamespace(_commit_hash="r1")))])

    def encode(self, texts, normalize_embeddings=True):
        vectors = np.array([[t.count("alpha") + 0.01, t.count("beta") + 0.01, 0.01] for t in texts], dtype=np.float32)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def test_search_reads_the_saved_index_memory_mapped(tmp_path, monkeypatch):
    faiss = pytest.importorskip("faiss")
    monkeypatch.setattr(retrieval, "make_encoder", lambda _model: FakeEncoder())
    documents = [
        {"id": "d1", "name": "one", "text": "alpha alpha alpha"},
        {"id": "d2", "name": "two", "text": "beta beta beta"},
    ]
    store = retrieval.Retrieval(tmp_path, "fake-model")
    store.rebuild("alice", documents)
    flags = []
    real = faiss.read_index

    def spy(*args):
        flags.append(args[1:] if len(args) > 1 else None)
        return real(*args)

    monkeypatch.setattr(faiss, "read_index", spy)
    result = store.search("alice", documents, "alpha", limit=1)
    assert result["mode"] == "local_embeddings"
    assert [s["document_id"] for s in result["sources"]] == ["d1"]
    assert flags == [(faiss.IO_FLAG_MMAP | faiss.IO_FLAG_READ_ONLY,)]
