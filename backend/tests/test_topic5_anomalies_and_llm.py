"""Topic 5: read-only anomaly summaries with Benjamini-Hochberg FDR control, the background
``anomaly_summary`` monitor (quiet hours, weekdays only, cooldowns, provenance) and the
conversational research lab tools of the LocalAgent."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest
from pydantic import ValidationError

from quantara import anomalies, market, monitors, routine_settings, timeline
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.llm import (
    LAB_TOOL_OPERATIONS,
    LAB_TOOLS,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    LocalAgent,
)
from quantara.schemas import AnomalyScanRequest, Bar, Chat, Dataset, ForecastCompareTool, Strategy
from quantara.service import Services

ALICE, BOB = "alice", "bob"
OWNER = "demo"
BACKEND = Path(__file__).resolve().parents[1]
CAL = market.calendar()
# The last session of every synthetic dataset below: Friday 2025-03-07 (open 14:30 UTC).
LAST_SESSION = "2025-03-07"
Z_P03 = 2.170090377584560  # two-sided normal p = 0.03


# --- synthetic data ---------------------------------------------------------------------------


def sessions(n, end=LAST_SESSION):
    days = CAL.sessions_in_range("2024-01-02", end)[-n:]
    return [CAL.session_open(d).to_pydatetime() for d in days]


def noise_arrays(symbols, n, seed, shocks=None):
    """Opens, closes and volumes of independent noise series; ``shocks`` plant exact moves.

    ``shocks[(symbol, index)] = (gap, total_return, volume_multiple)`` sets the bar's open
    relative to the prior close, its close relative to the prior close and scales its volume.
    """
    rng = np.random.default_rng(seed)
    shocks = shocks or {}
    out = {}
    for symbol in symbols:
        gaps = rng.normal(0.0, 0.003, n)
        intraday = rng.normal(0.0, 0.01, n)
        volume = np.exp(rng.normal(math.log(1e6), 0.2, n))
        opens, closes = np.zeros(n), np.zeros(n)
        previous = 100.0
        for t in range(n):
            opens[t] = previous * (1 + gaps[t]) if t else previous
            closes[t] = opens[t] * (1 + intraday[t])
            if (symbol, t) in shocks:
                gap, ret, multiple = shocks[(symbol, t)]
                opens[t] = previous * (1 + gap)
                closes[t] = previous * (1 + ret)
                volume[t] *= multiple
            previous = closes[t]
        out[symbol] = {"open": opens, "close": closes, "volume": volume}
    return out


def to_dataset(arrays, stamps, name="topic5", fixture=False):
    bars = []
    for symbol, a in arrays.items():
        for t, ts in enumerate(stamps):
            o, c = float(a["open"][t]), float(a["close"][t])
            bars.append(
                Bar(
                    timestamp=ts,
                    symbol=symbol,
                    open=o,
                    high=max(o, c) * 1.001,
                    low=min(o, c) * 0.999,
                    close=c,
                    volume=float(a["volume"][t]),
                )
            )
    return Dataset(name=name, source="synthetic:topic5", coverage="synthetic test bars", fixture=fixture, bars=bars)


def robust(values):
    values = np.asarray(values, dtype=float)
    median = float(np.median(values))
    return median, 1.4826 * float(np.median(np.abs(values - median)))


def find_test(result, symbol, detector):
    return next(t for t in result["all_tests"] if t["symbol"] == symbol and t["detector"] == detector)


def assert_json_safe(value):
    text = json.dumps(value, allow_nan=False)
    assert json.loads(text) == value


# --- 1. Benjamini-Hochberg oracle --------------------------------------------------------------


def test_benjamini_hochberg_matches_the_textbook_step_up_procedure():
    p = [0.001, 0.008, 0.039, 0.041, 0.042, 0.060, 0.074, 0.205, 0.500, 0.800]
    q = 0.10
    m = len(p)
    out = anomalies.benjamini_hochberg(p, q=q)
    # Independent oracle: k* = max{k : p_(k) <= k q / m}; adjusted q_(i) = min_{j>=i} m p_(j) / j.
    k_star = max(k for k in range(1, m + 1) if p[k - 1] <= k * q / m + 1e-15)
    oracle_q = [min(1.0, min(m * p[j] / (j + 1) for j in range(i, m))) for i in range(m)]
    assert k_star == 6
    assert [r["index"] for r in out] == list(range(m))
    assert [r["rank"] for r in out] == list(range(1, m + 1))
    assert [r["q_value"] for r in out] == pytest.approx(oracle_q, abs=1e-12)
    assert [r["q_value"] for r in out] == pytest.approx(
        [0.01, 0.04, 0.084, 0.084, 0.084, 0.10, 0.074 * 10 / 7, 0.25625, 0.5 / 0.9, 0.8], abs=1e-9
    )
    # p_(3) and p_(4) exceed their own thresholds but are rejected by the step-up rule.
    assert {r["index"] for r in out if r["significant"]} == {0, 1, 2, 3, 4, 5}
    assert all(r["significant"] == (r["q_value"] <= q + 1e-12) for r in out)
    assert [r["threshold"] for r in out] == pytest.approx([k * q / m for k in range(1, m + 1)])


def test_benjamini_hochberg_preserves_order_and_handles_edge_cases():
    shuffled = [0.5, 0.001, 0.2, 0.04]
    out = anomalies.benjamini_hochberg(shuffled, q=0.05)
    assert [r["p_value"] for r in out] == shuffled
    assert [r["rank"] for r in out] == [4, 1, 3, 2]
    assert [r["significant"] for r in out] == [False, True, False, False]
    assert anomalies.benjamini_hochberg([], q=0.1) == []
    assert anomalies.benjamini_hochberg([1.0], q=0.1)[0]["q_value"] == 1.0
    for bad in ([float("nan")], [-0.1], [1.2]):
        with pytest.raises(ValueError):
            anomalies.benjamini_hochberg(bad)
    with pytest.raises(ValueError):
        anomalies.benjamini_hochberg([0.1], q=0)


# --- 2. False discoveries are suppressed; real shocks survive ------------------------------------


NOISE = [f"N{i:02d}" for i in range(40)]


def test_a_borderline_blip_among_forty_noise_series_is_suppressed_by_fdr():
    n = 120
    arrays = noise_arrays(NOISE, n, seed=5)
    blip = arrays["N07"]
    returns = blip["close"][1:] / blip["close"][:-1] - 1
    median, sigma = robust(returns[-61:-1])
    blip["close"][-1] = blip["close"][-2] * (1 + median + Z_P03 * sigma)
    blip["open"][-1] = min(blip["open"][-1], blip["close"][-1])
    result = anomalies.scan_anomalies(to_dataset(arrays, sessions(n)), fdr_q=0.10)
    assert_json_safe(result)
    test = find_test(result, "N07", "return_outlier")
    assert test["p_value"] == pytest.approx(0.03, abs=2e-4)
    assert test["fdr_significant"] is False and test["q_value"] > 0.10
    assert result["suppressed_by_fdr_count"] >= 1
    assert result["tests_run"] == len(result["all_tests"]) >= 4 * 40
    assert result["tests_by_detector"]["correlation_break"] == 1
    assert all(f["q_value"] <= 0.10 and f["fdr_significant"] for f in result["findings"])
    assert all(t["fdr_significant"] is False for t in result["near_misses"]) and len(result["near_misses"]) == 3
    raw = sum(t["p_value"] <= 0.05 for t in result["all_tests"])
    assert result["suppressed_by_fdr_count"] == raw - len([f for f in result["findings"] if f["p_value"] <= 0.05])
    assert f"{result['tests_run']} simultaneous anomaly tests" in result["summary"]
    assert "No strategy, risk limit, paper account or order was modified" in result["summary"]


def test_planted_return_gap_and_volume_shocks_survive_fdr():
    n = 120
    arrays = noise_arrays(NOISE, n, seed=5)
    shock = arrays["N11"]
    returns = shock["close"][1:] / shock["close"][:-1] - 1
    r_med, r_sig = robust(returns[-61:-1])
    gaps = shock["open"][1:] / shock["close"][:-1] - 1
    g_med, g_sig = robust(gaps[-61:-1])
    previous = shock["close"][-2]
    shock["open"][-1] = previous * (1 + g_med + 5 * g_sig)
    shock["close"][-1] = previous * (1 + r_med + 8 * r_sig)
    shock["volume"][-1] = 6 * float(np.median(shock["volume"][-61:-1]))
    result = anomalies.scan_anomalies(to_dataset(arrays, sessions(n)), fdr_q=0.10, dataset_id="ds-x")
    assert_json_safe(result)
    for detector, z in (("return_outlier", 8), ("overnight_gap", 5)):
        test = find_test(result, "N11", detector)
        assert test["z_score"] == pytest.approx(z, rel=1e-6)
        assert test["fdr_significant"] is True and test["q_value"] <= 0.10
    assert find_test(result, "N11", "volume_surge")["fdr_significant"] is True
    found = {(f["symbol"], f["detector"]) for f in result["findings"]}
    assert {("N11", "return_outlier"), ("N11", "overnight_gap"), ("N11", "volume_surge")} <= found
    assert [f["q_value"] for f in result["findings"]] == sorted(f["q_value"] for f in result["findings"])
    first = result["findings"][0]
    for key in ("symbol", "detector", "bar_timestamp", "observed", "baseline", "robust_scale", "z_score",
                "p_value", "q_value", "fdr_significant", "plain_explanation"):
        assert key in first
    assert first["bar_timestamp"] == result["data_through"]
    # Provenance.
    assert result["dataset_id"] == "ds-x" and result["dataset_version"] and result["source"] == "synthetic:topic5"
    assert result["fixture"] is False and result["read_only"] is True and result["advisory_only"] is True
    assert result["fdr_q"] == 0.10 and result["lookback"] == 60
    assert result["assumptions"] and result["limitations"]
    assert "survived the correction" in result["summary"] and "N11" in result["summary"]


def test_degenerate_inputs_are_skipped_cleanly():
    # The seeded fixture has opens equal to prior closes and constant volume: no gap or volume tests.
    result = anomalies.scan_anomalies(market.fixture())
    assert result["tests_by_detector"]["overnight_gap"] == 0
    assert result["tests_by_detector"]["volume_surge"] == 0
    assert result["tests_by_detector"]["return_outlier"] == 3 and result["fixture"] is True
    assert "synthetic fixture" in result["summary"]
    # Too little history: nothing is tested, and the scan says so.
    short = to_dataset(noise_arrays(["AAA", "BBB"], 30, seed=1), sessions(30))
    empty = anomalies.scan_anomalies(short)
    assert empty["tests_run"] == 0 and empty["findings"] == [] and empty["near_misses"] == []
    assert "enough history" in empty["summary"]
    with pytest.raises(ValueError):
        anomalies.scan_anomalies(short, symbols=["ZZZ"])
    with pytest.raises(ValueError):
        anomalies.scan_anomalies(short, lookback=10)
    with pytest.raises(ValueError):
        anomalies.scan_anomalies(short, fdr_q=0.9)
    assert anomalies.robust_scale([1.0, 1.0, 1.0, 1.0, 5.0])[1] == pytest.approx(np.std([1, 1, 1, 1, 5], ddof=1))


# --- 3. Strict causality ----------------------------------------------------------------------


def test_a_scan_at_t_star_ignores_any_later_bars():
    n = 140
    stamps = sessions(n)
    arrays = noise_arrays(["AAA", "BBB", "CCC"], n, seed=9, shocks={("AAA", 110): (0.02, 0.09, 5.0)})
    original = to_dataset(arrays, stamps)
    cut = stamps[110]
    mutated = original.model_copy(
        update={
            "bars": [
                b if b.timestamp <= cut else b.model_copy(
                    update={"open": b.open * 7, "close": b.close * 0.2, "high": b.open * 7.1,
                            "low": b.close * 0.19, "volume": b.volume * 100}
                )
                for b in original.bars
            ]
        }
    )
    first = anomalies.scan_anomalies(original, as_of=cut)
    second = anomalies.scan_anomalies(mutated, as_of=cut)
    assert first == second
    assert first["data_through"] == cut.isoformat()
    assert ("AAA", "return_outlier") in {(f["symbol"], f["detector"]) for f in first["findings"]}
    # The later bars do matter when they are known.
    assert anomalies.scan_anomalies(mutated) != anomalies.scan_anomalies(original)


# --- 4. Background anomaly_summary monitor --------------------------------------------------


THU, FRI = 138, 139  # indices of 2025-03-06 and 2025-03-07 in a 140-session dataset
AFTER_THU = datetime(2025, 3, 6, 18, 0, tzinfo=timezone.utc)  # 13:00 Toronto, Thursday
QUIET_THU = datetime(2025, 3, 7, 4, 0, tzinfo=timezone.utc)  # 23:00 Toronto, inside quiet hours
MORNING_FRI = datetime(2025, 3, 7, 13, 0, tzinfo=timezone.utc)  # 08:00 Toronto, before Friday's open
SATURDAY = datetime(2025, 3, 8, 17, 0, tzinfo=timezone.utc)
MONDAY = datetime(2025, 3, 10, 17, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    db = Store("sqlite:///" + str(tmp_path / "topic5.db"))
    for name in (ALICE, BOB):
        db.create("user", "system", {"username": name}, "user:" + name)
    return db


def shocked_dataset():
    shocks = {("AAA", THU): (0.03, 0.12, 8.0), ("AAA", FRI): (-0.03, -0.12, 8.0)}
    data = to_dataset(noise_arrays(["AAA", "BBB", "CCC"], 140, seed=3, shocks=shocks), sessions(140), name="Shock basket")
    assert data.bars[-1].timestamp.date().isoformat() == LAST_SESSION
    return data


def save_dataset(store, data, owner=ALICE):
    return store.create("dataset", owner, data.model_dump(mode="json"))["id"]


def anomaly_monitor(store, owner=ALICE, dataset_id=None, **kwargs):
    return monitors.create_monitor(store, owner, "Anomaly desk", "anomaly_summary", dataset_id, **kwargs)


def alerts(store, owner=ALICE):
    return [e for e in timeline.page(store, owner, limit=100)["entries"] if e["key"].startswith("monitor:")]


def last_trace(store, monitor, owner=ALICE):
    return store.get("monitor", monitor["id"], owner)["trace"][-1]["outcome"]


def test_anomaly_monitor_validates_and_defaults(store):
    ds = save_dataset(store, shocked_dataset())
    made = anomaly_monitor(store, dataset_id=ds, symbols=["aaa", "BBB"])
    assert made["threshold"] == 0.10 and made["symbols"] == ["AAA", "BBB"]
    assert made["respect_quiet_hours"] is True and made["schedule_minutes"] == 60
    assert "anomaly_summary" in monitors.RESEARCH_KINDS
    for bad in ({"threshold": 0.6}, {"threshold": 0}, {"symbols": ["ZZZ"]}):
        with pytest.raises(ValueError):
            anomaly_monitor(store, dataset_id=ds, **bad)
    with pytest.raises(ValueError, match="Dataset not found"):
        anomaly_monitor(store, owner=BOB, dataset_id=ds)
    assert timeline.ROUTINE_LABELS["research_ideas"] == ("research idea", "research ideas")
    assert len(routine_settings.ROUTINE_IDS) == 7


def test_anomaly_monitor_posts_provenance_and_dedupes_on_the_same_bar(store):
    ds = save_dataset(store, shocked_dataset())
    fixture_id = save_dataset(store, market.fixture())  # newer, but a fixture: not chosen by default
    assert fixture_id
    monitor = anomaly_monitor(store, cooldown_minutes=0)
    assert monitors.tick(store, AFTER_THU) == 1
    [entry] = alerts(store)
    meta = entry["meta"]
    assert entry["role"] == "watch" and meta["monitor_kind"] == "anomaly_summary"
    assert meta["dataset_id"] == ds and meta["dataset_version"]
    assert meta["as_of"] == AFTER_THU.isoformat()
    assert meta["data_through"].startswith("2025-03-06")
    assert meta["tests_run"] >= 4 and meta["fdr_q"] == 0.10 and "suppressed_by_fdr_count" in meta
    assert meta["advisory_only"] is True and meta["read_only"] is True and "stale_data" in meta
    assert ("AAA", "return_outlier") in {(f["symbol"], f["detector"]) for f in meta["findings"]}
    assert all(f["fdr_significant"] for f in meta["findings"])
    assert meta["suggested_actions"] and all(a["prompt"] for a in meta["suggested_actions"])
    assert f"[dataset:{ds}]" in entry["content"] and "Benjamini-Hochberg" in entry["content"]
    assert "No strategy, risk limit, paper account or order was modified" in entry["content"]
    # Same bar, later check: the event hash is unchanged, so nothing new is posted.
    assert monitors.tick(store, AFTER_THU + timedelta(hours=1, minutes=30)) == 0
    assert last_trace(store, monitor) == "unchanged" and len(alerts(store)) == 1


def test_quiet_hours_defer_the_anomaly_summary_until_they_end(store):
    save_dataset(store, shocked_dataset())
    monitor = anomaly_monitor(store)
    assert monitors.tick(store, QUIET_THU) == 0
    assert alerts(store) == [] and last_trace(store, monitor) == "quiet_hours"
    assert store.get("monitor", monitor["id"], ALICE)["last_triggered_at"] is None
    assert monitors.tick(store, MORNING_FRI) == 1
    [entry] = alerts(store)
    assert entry["meta"]["data_through"].startswith("2025-03-06")  # Friday's bar is not complete yet


def test_weekdays_only_defers_the_anomaly_summary_to_monday(store):
    routine_settings.update(store, ALICE, {"weekdays_only": True})
    save_dataset(store, shocked_dataset())
    monitor = anomaly_monitor(store)
    assert monitors.tick(store, SATURDAY) == 0
    assert last_trace(store, monitor) == "weekend_deferred" and alerts(store) == []
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["last_period"] is None and saved["last_event_hash"] is None
    assert monitors.tick(store, SATURDAY + timedelta(days=1)) == 0
    assert monitors.tick(store, MONDAY) == 1
    assert alerts(store)[0]["meta"]["data_through"].startswith(LAST_SESSION)
    # A manual "Run now" is never deferred, even on a weekend.
    other = anomaly_monitor(store, symbols=["AAA"])
    assert monitors.evaluate_monitor(store, ALICE, other, SATURDAY, manual=True) is not None


def test_cooldown_blocks_a_new_anomaly_until_it_expires_and_silent_mode_never_posts(store):
    save_dataset(store, shocked_dataset())
    monitor = anomaly_monitor(store, cooldown_minutes=1440)
    silent = anomaly_monitor(store, notify_mode="silent")
    assert monitors.tick(store, AFTER_THU) == 1
    assert last_trace(store, silent) == "silent"
    # Friday's bar is a new anomaly (new event hash) but arrives inside the 24 h cooldown.
    assert monitors.tick(store, AFTER_THU + timedelta(hours=22)) == 0
    assert last_trace(store, monitor) == "cooldown" and len(alerts(store)) == 1
    assert monitors.tick(store, AFTER_THU + timedelta(hours=24, minutes=30)) == 1
    keys = [e["key"] for e in alerts(store)]
    assert len(keys) == 2 and len(set(keys)) == 2
    assert all(e["meta"]["monitor_id"] == monitor["id"] for e in alerts(store))
    assert store.get("monitor", silent["id"], ALICE)["status"] == "Triggered"


def test_stat_monitors_now_honour_their_cooldown(store):
    from test_monitors import volatility

    ds = save_dataset(store, volatility())
    monitor = monitors.create_monitor(store, ALICE, "Vol", "volatility_regime", ds, 75, cooldown_minutes=1440)
    noon = datetime(2025, 3, 5, 12, 0, tzinfo=timezone.utc)
    assert monitors.tick(store, noon, min_interval=timedelta(0)) == 1
    # The next UTC day, but only 20 h later: deferred by the cooldown, not consumed.
    assert monitors.tick(store, noon + timedelta(hours=20), min_interval=timedelta(0)) == 0
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["trace"][-1]["outcome"] == "cooldown" and saved["last_period"] == "2025-03-05"
    assert monitors.tick(store, noon + timedelta(hours=25), min_interval=timedelta(0)) == 1


def test_the_anomaly_monitor_never_changes_strategies_risk_or_paper_accounts(store, monkeypatch):
    ds = save_dataset(store, shocked_dataset())
    strategy = store.create(
        "strategy", ALICE, Strategy(name="ew", type="rebalance", method="equal_weight", symbols=["AAA", "BBB"]).model_dump(mode="json")
    )
    paper = store.create(
        "paper", ALICE,
        {"name": "virtual", "status": "running", "mode": "forward",
         "config": {"dataset_id": ds, "strategy_id": strategy["id"]},
         "risk_policy": {"max_position_weight": 0.5}, "state": {"cash": 1000.0, "holdings": {}}},
    )
    protected = ("strategy", "paper", "dataset", "portfolio", "backtest", "report", "watch", "proposal")
    before = {kind: store.list(kind, ALICE) for kind in protected}
    touched = []
    for method in ("create", "create_once", "edit", "delete"):
        real = getattr(store, method)

        def spy(kind, *args, _real=real, _method=method, **kwargs):
            touched.append((_method, kind))
            return _real(kind, *args, **kwargs)

        monkeypatch.setattr(store, method, spy)
    monitor = anomaly_monitor(store, dataset_id=ds, cooldown_minutes=0)
    assert monitors.tick(store, AFTER_THU) == 1
    assert monitors.evaluate_monitor(store, ALICE, store.get("monitor", monitor["id"], ALICE), MONDAY, manual=True)
    assert {kind for _, kind in touched} <= {"monitor"}
    assert {kind: store.list(kind, ALICE) for kind in protected} == before
    assert store.get("paper", paper["id"], ALICE)["risk_policy"] == {"max_position_weight": 0.5}


def test_a_failing_anomaly_monitor_backs_off_and_other_accounts_are_untouched(store):
    monitor = anomaly_monitor(store)  # alice has no dataset at all
    assert monitors.tick(store, AFTER_THU) == 0
    saved = store.get("monitor", monitor["id"], ALICE)
    assert saved["status"] == "Unavailable" and "No saved dataset" in saved["last_error"]
    save_dataset(store, shocked_dataset(), owner=BOB)
    assert monitors.tick(store, AFTER_THU + timedelta(hours=2)) == 0  # bob's data is never read for alice
    assert alerts(store, BOB) == []


# --- 5. HTTP route ----------------------------------------------------------------------------


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


def finish(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(1500):
        job = client.get("/api/v1/jobs/" + identifier).json()
        if job["status"] in ("complete", "failed", "cancelled"):
            return job
        time.sleep(0.03)
    pytest.fail("Job timeout")


def test_anomaly_endpoint_is_a_report_job_and_owner_scoped(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic5-api.db"))
    with TestClient(create_app(config)) as client:
        login(client)
        store = client.app.state.store
        ds = save_dataset(store, shocked_dataset(), owner=OWNER)
        route = "/api/v1/research/anomalies"
        done = finish(client, client.post(route, json={"dataset_id": ds, "fdr_q": 0.05}))
        assert done["status"] == "complete", done
        result = done["result"]
        assert_json_safe(result)
        assert result["dataset_id"] == ds and result["fdr_q"] == 0.05 and result["read_only"] is True
        assert result["findings"] and result["tests_run"] >= 4
        report = store.get("report", result["report_id"], OWNER)
        assert report["name"] == "anomaly_scan" and report["result"]["summary"] == result["summary"]
        for bad in ({"dataset_id": ds, "fdr_q": 0.6}, {"dataset_id": ds, "lookback": 10}, {}, {"dataset_id": ds, "symbols": ["bad ticker"]}):
            assert client.post(route, json=bad).status_code == 422, bad

        store.team_user("bob", "bob-password")
        bob = TestClient(client.app)
        login(bob, "bob", "bob-password")
        stolen = finish(bob, bob.post(route, json={"dataset_id": ds}))
        assert stolen["status"] == "failed" and "report_id" not in (stolen["result"] or {})
        assert store.list("report", "bob") == []
        assert bob.get("/api/v1/jobs/" + done["id"]).status_code == 404
        assert TestClient(client.app).post(route, json={"dataset_id": ds}).status_code == 401


def test_anomaly_scan_request_schema_bounds():
    assert AnomalyScanRequest(dataset_id="d").model_dump() == {"dataset_id": "d", "symbols": None, "fdr_q": 0.10, "lookback": 60}
    for bad in ({"fdr_q": 0}, {"fdr_q": 0.51}, {"lookback": 19}, {"lookback": 253}, {"symbols": []}, {"extra": 1}):
        with pytest.raises(ValidationError):
            AnomalyScanRequest(dataset_id="d", **bad)


# --- 6. LocalAgent research lab tools --------------------------------------------------------


DONE = {"done_reason": "stop", "eval_count": 5, "eval_duration": 1_000_000}


def say(text):
    return [{"message": {"role": "assistant", "content": text}, "done": True, **DONE}]


def call(name, arguments):
    return [
        {
            "message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]},
            "done": True,
            **DONE,
        }
    ]


class Ollama:
    def __init__(self, monkeypatch, streams):
        self.requests, self.streams = [], list(streams)
        monkeypatch.setattr(httpx, "stream", self.stream)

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


def test_the_five_lab_tools_are_registered_read_only_and_validated():
    assert LAB_TOOLS == ("audit_dataset_pit", "diagnose_regimes", "compare_forecasts", "attribute_portfolio", "scan_anomalies")
    assert LAB_TOOL_OPERATIONS == {
        "audit_dataset_pit": "pit_audit",
        "diagnose_regimes": "regime_diagnostics",
        "compare_forecasts": "forecast_compare",
        "attribute_portfolio": "portfolio_attribution",
        "scan_anomalies": "anomaly_scan",
    }
    offered = {t["function"]["name"]: t["function"] for t in LocalAgent.tool_definitions()}
    for name in LAB_TOOLS:
        assert name in TOOL_SCHEMAS and "Read-only" in TOOL_DESCRIPTIONS[name]
        assert offered[name]["parameters"]["type"] == "object"
    # The assistant's forecast comparison cannot start nested model calls (Kronos or Qwen).
    with pytest.raises(ValidationError):
        ForecastCompareTool(dataset_id="d", symbol="AAPL", include_qwen=True)
    with pytest.raises(ValidationError):
        TOOL_SCHEMAS["attribute_portfolio"].model_validate({"backtest_id": "a", "paper_id": "b"})
    with pytest.raises(ValidationError):
        TOOL_SCHEMAS["scan_anomalies"].model_validate({"dataset_id": "d", "fdr_q": 2})


@pytest.fixture
def lab(tmp_path):
    store = Store("sqlite://")
    svc = Services(store, replace(Settings(), runtime=tmp_path, llm_think=False))
    fixture_id = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    shocked_id = save_dataset(store, shocked_dataset(), owner=OWNER)
    strategy = store.create(
        "strategy", OWNER, Strategy(name="ew", type="rebalance", method="equal_weight", symbols=["AAPL", "MSFT"]).model_dump(mode="json")
    )
    backtest = svc.run("backtest", {"dataset_id": fixture_id, "strategy_id": strategy["id"]}, OWNER)
    return svc, store, {"fixture": fixture_id, "shocked": shocked_id, "backtest": backtest["id"]}


LAB_CALLS = {
    "audit_dataset_pit": lambda ids: {"dataset_id": ids["fixture"]},
    "diagnose_regimes": lambda ids: {"dataset_id": ids["fixture"], "symbols": ["AAPL", "MSFT"]},
    "compare_forecasts": lambda ids: {"dataset_id": ids["fixture"], "symbol": "AAPL", "step": 5},
    "attribute_portfolio": lambda ids: {"backtest_id": ids["backtest"]},
    "scan_anomalies": lambda ids: {"dataset_id": ids["shocked"]},
}


@pytest.mark.parametrize("tool", list(LAB_CALLS))
def test_each_lab_tool_runs_through_the_agent_and_is_cited(lab, monkeypatch, tool):
    svc, store, ids = lab
    protected = ("strategy", "backtest", "paper", "dataset", "portfolio")
    before = {kind: store.list(kind, OWNER) for kind in protected}
    ollama = Ollama(monkeypatch, [call(tool, LAB_CALLS[tool](ids)), say("Here is the recorded study [report:R1].")])
    result = svc.agent.chat(OWNER, Chat(message="What does the lab say?"))
    [record] = result["tools"]
    assert record["name"] == tool and "error" not in record and record["report_id"]
    report = store.get("report", record["report_id"], OWNER)
    assert report["name"] == tool
    assert f"[report:{record['report_id']}]" in result["content"]
    assert not result["citation_validation"]["invalid"] and not result["warning"]
    tool_message = json.loads(next(m for m in ollama.requests[1]["messages"] if m["role"] == "tool")["content"])
    assert tool_message["citation"] == "report:R1" and tool_message["read_only"] is True
    assert tool_message["statistical_takeaways"] and "read-only" in tool_message["note"]
    if tool == "scan_anomalies":
        assert report["result"]["tests_run"] >= 4 and report["result"]["findings"]
        assert "Benjamini-Hochberg" in tool_message["summary"]
        assert report["result"]["dataset_id"] == ids["shocked"]
    if tool == "audit_dataset_pit":
        assert tool_message["statistical_takeaways"][0].startswith("Point-in-time audit status")
    assert {kind: store.list(kind, OWNER) for kind in protected} == before


def test_a_lab_tool_cannot_read_another_owners_records(lab, monkeypatch):
    svc, store, ids = lab
    Ollama(monkeypatch, [call("scan_anomalies", {"dataset_id": ids["shocked"]}), say("I could not read that dataset.")])
    result = svc.agent.chat("intruder", Chat(message="Any unusual moves?"))
    [record] = result["tools"]
    assert record["name"] == "scan_anomalies" and "error" in record
    assert store.list("report", "intruder") == []


def test_anomaly_summary_monitor_can_be_created_checked_and_removed_over_http(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic5-mon-http.db"))
    with TestClient(create_app(config)) as client:
        login(client)
        imported = client.post(
            "/api/v1/market/import", json=shocked_dataset().model_dump(mode="json")
        )
        assert imported.status_code == 200, imported.text
        dataset = imported.json()
        created = client.post(
            "/api/v1/companion/monitors",
            json={
                "name": "Daily anomaly research summary",
                "kind": "anomaly_summary",
                "dataset_id": dataset["id"],
                "threshold": 0.10,
                "symbols": ["AAA", "BBB"],
                "notify_mode": "timeline",
                "respect_quiet_hours": True,
            },
        )
        assert created.status_code == 200, created.text
        monitor = created.json()
        assert monitor["kind"] == "anomaly_summary"
        checked = client.post(f"/api/v1/companion/monitors/{monitor['id']}/check")
        assert checked.status_code == 200, checked.text
        body = checked.json()
        assert body["monitor"]["kind"] == "anomaly_summary"
        assert body["entry"] is not None and body["entry"]["role"] == "watch"
        assert body["entry"]["meta"]["read_only"] is True
        assert body["entry"]["meta"]["advisory_only"] is True
        assert body["entry"]["meta"]["tests_run"] >= 4
        removed = client.delete(f"/api/v1/companion/monitors/{monitor['id']}")
        assert removed.status_code == 200 and removed.json() == {"removed": True}


# --- 7. No Plaid or broker SDK ------------------------------------------------------------


def test_the_anomaly_module_imports_no_plaid_or_broker_sdk():
    code = (
        "import sys, quantara.anomalies\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "anomalies.py").read_text(encoding="utf-8").lower()
    for name in ("plaid", "alpaca", "ib_insync", "store.edit", "store.create"):
        assert name not in source
