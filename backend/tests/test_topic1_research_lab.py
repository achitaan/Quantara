"""Topic 1: reproducible experiment journal, frozen holdout, PIT audit, trials and leakage tests."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import numpy as np
import pytest
from pydantic import ValidationError

from quantara import bot_eval, market, research_lab, simulation
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.schemas import (
    Backtest,
    BotEvalRequest,
    CorporateAction,
    Dataset,
    ExperimentCompareRequest,
    ExperimentRequest,
    HoldoutCreate,
    PitAuditRequest,
    Strategy,
)

from test_m1_risk_and_strategies import build, random_walks

OWNER = "demo"
SYMBOLS = ["AAA", "BBB", "CCC"]
N = 300
HOLDOUT_INDEX = 220
GRID = [{"rebalance_every": n} for n in (5, 10, 20, 40)]
BACKEND = Path(__file__).resolve().parents[1]


def dataset(n=N, seed=11):
    paths = random_walks(SYMBOLS + ["SPY"], n, seed=seed, drifts=[0.0006, 0.0003, 0.0, 0.0004])
    return build(paths)


def target(**extra):
    return Strategy(name="target", type="rebalance", method="equal_weight", symbols=SYMBOLS, **extra)


def stamps(data):
    return sorted({b.timestamp for b in data.bars})


@pytest.fixture
def store():
    return Store("sqlite://")


def seed(store, data=None, strategy=None, owner=OWNER):
    data = data or dataset()
    dataset_id = store.create("dataset", owner, data.model_dump(mode="json"))["id"]
    strategy_id = store.create("strategy", owner, (strategy or target()).model_dump(mode="json"))["id"]
    return dataset_id, strategy_id


def seal(store, dataset_id, data, index=HOLDOUT_INDEX, owner=OWNER, **extra):
    req = HoldoutCreate(name="Frozen tail", dataset_id=dataset_id, holdout_start=stamps(data)[index], **extra)
    return research_lab.create_holdout(store, owner, req)


def experiment(dataset_id, strategy_id, **extra):
    base = {
        "name": "EW rebalance",
        "hypothesis": "Equal-weight rebalancing earns a costed edge over buy and hold",
        "dataset_id": dataset_id,
        "strategy_id": strategy_id,
    }
    return ExperimentRequest(**{**base, **extra})


def scale_after(data, cutoff, factor=5.0):
    """A clone whose every bar after ``cutoff`` (the holdout and its buffer) is multiplied."""
    bars, changed = [], 0
    for b in data.bars:
        if b.timestamp > cutoff:
            b = b.model_copy(update={k: getattr(b, k) * factor for k in ("open", "high", "low", "close")})
            changed += 1
        bars.append(b.model_dump(mode="json"))
    clone = Dataset.model_validate({**data.model_dump(mode="json"), "bars": bars})
    return clone, changed


# --------------------------------------------------------------------------- frozen holdout seal


def test_holdout_seal_splits_whole_sessions_with_purge_and_embargo(store):
    data = dataset()
    dataset_id, _ = seed(store, data)
    holdout = seal(store, dataset_id, data, purge_bars=3, embargo_bars=4)
    times = stamps(data)
    assert holdout["status"] == "sealed" and holdout["snooped"] is False
    assert holdout["unseal_count"] == 0 and holdout["evaluations"] == []
    assert holdout["dataset_version"] == market.version(data)
    # dev_cutoff sits purge + embargo sessions before the first holdout bar.
    assert holdout["dev_cutoff"] == times[HOLDOUT_INDEX - 7 - 1].isoformat()
    assert holdout["holdout_first_bar"] == times[HOLDOUT_INDEX].isoformat()
    assert (holdout["dev_sessions"], holdout["buffer_sessions"], holdout["holdout_sessions"]) == (
        HOLDOUT_INDEX - 7,
        7,
        N - HOLDOUT_INDEX,
    )
    assert holdout["dev_slice_version"] == market.version(
        research_lab.slice_through(data, times[HOLDOUT_INDEX - 8])
    )
    with pytest.raises(ValueError, match="at least 10 sessions"):
        seal(store, dataset_id, data, index=N - 5)
    with pytest.raises(ValueError, match="at least 20 sessions"):
        seal(store, dataset_id, data, index=25)  # 25 - 10 buffer < 20 development sessions
    with pytest.raises(ValidationError):
        HoldoutCreate(name="x" * 3, dataset_id=dataset_id, holdout_start="2022-06-01T13:30:00")
    with pytest.raises(KeyError):
        seal(store, dataset_id, data, owner="mallory")


# --------------------------------------------------------------------------- zero leakage


def test_dev_experiment_is_blind_to_any_perturbation_of_the_frozen_holdout(store, monkeypatch):
    data = dataset()
    dataset_id, strategy_id = seed(store, data)
    holdout = seal(store, dataset_id, data)
    cutoff = research_lab._at(holdout["dev_cutoff"])
    perturbed, changed = scale_after(data, cutoff, 5.0)
    holdout_start = stamps(data)[HOLDOUT_INDEX]
    assert changed == (N - HOLDOUT_INDEX + 10) * 4
    assert sum(1 for b in perturbed.bars if b.timestamp >= holdout_start) == (N - HOLDOUT_INDEX) * 4
    # The future also carries a corporate action the development window must never see.
    future_action = CorporateAction(
        timestamp=stamps(data)[HOLDOUT_INDEX + 5], symbol="AAA", type="dividend", amount=2.5
    )
    assert future_action.timestamp > cutoff
    perturbed = Dataset.model_validate(
        {**perturbed.model_dump(mode="json"), "actions": [future_action.model_dump(mode="json")]}
    )
    assert future_action in perturbed.actions
    assert research_lab.slice_through(perturbed, cutoff).actions == []
    assert future_action not in research_lab.slice_through(perturbed, cutoff).actions
    perturbed_id = store.create("dataset", OWNER, perturbed.model_dump(mode="json"))["id"]
    twin = seal(store, perturbed_id, perturbed)
    assert twin["dev_cutoff"] == holdout["dev_cutoff"]
    assert twin["dev_slice_version"] == holdout["dev_slice_version"]
    assert twin["dataset_version"] != holdout["dataset_version"]

    # Shared historical news, plus one item that only becomes available after the cutoff.
    t = stamps(data)
    past_news = {
        "external_id": "past", "symbols": ["AAA"], "timestamp": t[50].isoformat(),
        "available_at": t[51].isoformat(), "score": 0.4, "text": "known", "source": "test",
    }
    future_news = {
        **past_news, "external_id": "future", "timestamp": t[HOLDOUT_INDEX + 1].isoformat(),
        "available_at": t[HOLDOUT_INDEX + 2].isoformat(), "score": -0.9,
    }
    assert research_lab._at(future_news["available_at"]) > cutoff

    # Positive control: the perturbation really changes anything that is allowed to see it.
    plain = BotEvalRequest(dataset_id="d", strategy_id="s", include_baselines=False)
    full_a = bot_eval.evaluate(data, target(), plain)["target"]["total_return"]
    full_b = bot_eval.evaluate(perturbed, target(), plain)["target"]["total_return"]
    assert full_a != pytest.approx(full_b)

    seen, original = [], simulation.run

    def spy(ds, *args, **kwargs):
        seen.append(
            (
                max(b.timestamp for b in ds.bars),
                [a.timestamp for a in ds.actions],
                [n["external_id"] for n in kwargs.get("news", ())],
            )
        )
        return original(ds, *args, **kwargs)

    monkeypatch.setattr(simulation, "run", spy)
    a = research_lab.run_experiment(
        store, OWNER, experiment(dataset_id, strategy_id, holdout_id=holdout["id"], parameter_grid=GRID),
        news=[past_news],
    )
    b = research_lab.run_experiment(
        store, OWNER, experiment(perturbed_id, strategy_id, holdout_id=twin["id"], parameter_grid=GRID),
        news=[past_news, future_news],
    )
    # Holdout bars, the future action and the future news never reached the engine.
    assert seen and all(last <= cutoff for last, _, _ in seen)
    assert all(actions == [] for _, actions, _ in seen)
    assert all(news == ["past"] for _, _, news in seen)
    assert a["pit_audit"]["news_checked"] == b["pit_audit"]["news_checked"] == 1
    assert a["pit_audit"]["actions_count"] == b["pit_audit"]["actions_count"] == 0
    ea, eb = a["evaluation"], b["evaluation"]
    assert ea["dataset_version"] == eb["dataset_version"] == holdout["dev_slice_version"]
    assert ea["period"] == eb["period"] and ea["period"]["end"] <= holdout["dev_cutoff"]
    assert ea["target"] == eb["target"]
    assert ea["baselines"] == eb["baselines"]
    assert ea["paired_comparisons"] == eb["paired_comparisons"]
    walk_a, walk_b = ea["walk_forward_selection"], eb["walk_forward_selection"]
    assert walk_a["status"] == "ok" and walk_a == walk_b
    assert [f["selected_config"] for f in walk_a["folds"]] == [
        f["selected_config"] for f in walk_b["folds"]
    ]
    assert ea["overfitting"]["pbo"] == eb["overfitting"]["pbo"]
    assert a["cost_sensitivity"] == b["cost_sensitivity"]
    assert a["pit_audit"] == b["pit_audit"]
    assert a["config_hash"] != b["config_hash"]  # different dataset ids, identical numbers
    # The second run counts the first one's trials, never forgetting them.
    assert b["prior_trials"] == a["prior_trials"] + a["current_eval_trials"] == 5
    assert a["split_mode"] == "dev" and a["snooped"] is False
    for key in ("strategy_snapshot", "engine_version", "risk_gate_version", "seed", "summary", "verdict"):
        assert a[key] is not None
    assert a["verdict"] in ("promising", "inconclusive", "rejected")
    # Development runs leave the seal untouched.
    assert store.get("holdout", holdout["id"], OWNER)["status"] == "sealed"
    json.dumps(a, allow_nan=False)


def test_dev_mode_requires_a_holdout_and_news_is_cut_at_the_dev_cutoff(store):
    data = dataset(n=60)
    dataset_id, strategy_id = seed(store, data)
    with pytest.raises(ValueError, match="requires a holdout_id"):
        research_lab.run_experiment(store, OWNER, experiment(dataset_id, strategy_id))
    cutoff = stamps(data)[30]
    news = [
        {"external_id": "early", "available_at": stamps(data)[10].isoformat()},
        {"external_id": "late", "available_at": stamps(data)[40].isoformat()},
        {"external_id": "missing"},
    ]
    assert [n["external_id"] for n in research_lab.news_through(news, cutoff)] == ["early"]
    sliced = research_lab.slice_through(data, cutoff)
    assert max(b.timestamp for b in sliced.bars) == cutoff and len(sliced.bars) == 31 * 4


def test_a_policy_trained_past_the_dev_cutoff_is_refused(store):
    data = dataset(n=60)
    dataset_id, _ = seed(store, data)
    holdout = seal(store, dataset_id, data, index=40)
    model_id = store.create("model", OWNER, {"symbols": SYMBOLS, "validation_end": "2099-01-01"})["id"]
    rl_id = store.create(
        "strategy", OWNER, Strategy(name="rl", type="rl", symbols=SYMBOLS, model_id=model_id).model_dump(mode="json")
    )["id"]
    with pytest.raises(ValueError, match="trained policy"):
        research_lab.run_experiment(store, OWNER, experiment(dataset_id, rl_id, holdout_id=holdout["id"]))


# --------------------------------------------------------------------------- anti-snooping


def test_frozen_holdout_seal_and_anti_snooping(store):
    data = dataset()
    dataset_id, strategy_id = seed(store, data)
    holdout = seal(store, dataset_id, data)
    one_shot = dict(holdout_id=holdout["id"], split_mode="holdout", cost_sweep_bps=[0])

    with pytest.raises(ValueError, match="confirm_unseal=True"):
        research_lab.run_experiment(store, OWNER, experiment(dataset_id, strategy_id, **one_shot))
    with pytest.raises(ValueError, match="grids are forbidden"):
        research_lab.run_experiment(
            store, OWNER,
            experiment(dataset_id, strategy_id, confirm_unseal=True, parameter_grid=GRID, **one_shot),
        )
    with pytest.raises(ValueError, match="requires a holdout_id"):
        research_lab.run_experiment(
            store, OWNER, experiment(dataset_id, strategy_id, split_mode="holdout", confirm_unseal=True)
        )
    with pytest.raises(ValueError, match="would read the frozen holdout"):
        research_lab.run_experiment(
            store, OWNER, experiment(dataset_id, strategy_id, holdout_id=holdout["id"], split_mode="full")
        )
    assert store.get("holdout", holdout["id"], OWNER)["unseal_count"] == 0

    # A dataset mutated after sealing is refused.
    other_id = store.create("dataset", OWNER, data.model_dump(mode="json"))["id"]
    other = seal(store, other_id, data)
    with store.edit("dataset", other_id, OWNER) as saved:
        bars = [dict(b) for b in saved["bars"]]
        bars[-1]["volume"] = bars[-1]["volume"] + 1
        saved["bars"] = bars
    with pytest.raises(ValueError, match="dataset_version mismatch"):
        research_lab.run_experiment(
            store, OWNER,
            experiment(other_id, strategy_id, holdout_id=other["id"], split_mode="holdout", confirm_unseal=True),
        )
    assert store.get("holdout", other["id"], OWNER)["status"] == "sealed"

    # First confirmed unseal succeeds and scores only holdout bars.
    first = research_lab.run_experiment(
        store, OWNER, experiment(dataset_id, strategy_id, confirm_unseal=True, **one_shot)
    )
    saved = store.get("holdout", holdout["id"], OWNER)
    assert (saved["status"], saved["unseal_count"], saved["snooped"]) == ("unsealed", 1, False)
    assert first["snooped"] is False and first["split_mode"] == "holdout"
    assert first["evaluation"]["period"]["start"] == holdout["holdout_first_bar"]
    assert first["evaluation_start"] == holdout["holdout_start"]
    assert first["evaluation"]["dataset_version"] == holdout["dataset_version"]
    [entry] = saved["evaluations"]
    assert entry["experiment_id"] == first["id"] and entry["status"] == "complete"
    assert entry["strategy_id"] == strategy_id and entry["evaluated_at"]
    assert entry["net_sharpe"] == first["evaluation"]["target"]["sharpe"]
    assert entry["total_return"] == first["evaluation"]["target"]["total_return"]

    # A second look needs an explicit acknowledgement, which marks the holdout snooped for good.
    with pytest.raises(ValueError, match="already unsealed"):
        research_lab.run_experiment(store, OWNER, experiment(dataset_id, strategy_id, confirm_unseal=True, **one_shot))
    assert store.get("holdout", holdout["id"], OWNER)["unseal_count"] == 1
    second = research_lab.run_experiment(
        store, OWNER, experiment(dataset_id, strategy_id, confirm_unseal=True, allow_repeek=True, **one_shot)
    )
    saved = store.get("holdout", holdout["id"], OWNER)
    assert (saved["unseal_count"], saved["snooped"], len(saved["evaluations"])) == (2, True, 2)
    assert second["snooped"] is True and second["verdict"] != "promising"
    assert second["verdict_criteria"]["snooped"] is True


def test_full_sample_run_on_a_sealed_dataset_marks_the_holdout_snooped(store):
    data = dataset()
    dataset_id, strategy_id = seed(store, data)
    holdout = seal(store, dataset_id, data)
    full = research_lab.run_experiment(
        store, OWNER, experiment(dataset_id, strategy_id, split_mode="full", cost_sweep_bps=[0])
    )
    assert full["snooped"] is True and full["verdict"] != "promising" and full["warnings"]
    saved = store.get("holdout", holdout["id"], OWNER)
    assert saved["snooped"] is True and saved["contaminations"][0]["experiment_id"] == full["id"]


# --------------------------------------------------------------------------- cumulative trials


def test_cumulative_trials_never_forget_and_deflate_the_same_sharpe(store):
    assert research_lab.count_prior_trials(store, OWNER) == 0
    store.create("backtest", OWNER, {"name": "x"})
    assert research_lab.count_prior_trials(store, OWNER) == 1
    store.create("report", OWNER, {"name": "bot_eval", "result": {"overfitting": {"current_eval_trials": 5}}})
    store.create("report", OWNER, {"name": "risk", "result": {}})
    assert research_lab.count_prior_trials(store, OWNER) == 6
    store.create("report", OWNER, {"name": "bot_eval", "result": {}})
    assert research_lab.count_prior_trials(store, OWNER) == 7
    data = dataset()
    dataset_id, strategy_id = seed(store, data)
    holdout = seal(store, dataset_id, data)
    req = experiment(dataset_id, strategy_id, holdout_id=holdout["id"], parameter_grid=GRID, cost_sweep_bps=[0])
    first = research_lab.run_experiment(store, OWNER, req)
    assert (first["prior_trials"], first["current_eval_trials"], first["cumulative_trials_used"]) == (7, 5, 12)
    assert research_lab.count_prior_trials(store, OWNER) == 12
    second = research_lab.run_experiment(store, OWNER, req)
    assert (second["prior_trials"], second["cumulative_trials_used"]) == (12, 17)
    assert research_lab.count_prior_trials(store, OWNER) == 17
    assert second["evaluation"]["target"]["sharpe"] == first["evaluation"]["target"]["sharpe"]
    assert second["config_hash"] == first["config_hash"]  # same configuration, more trials behind it
    dsr = [e["evaluation"]["overfitting"]["deflated_sharpe"]["dsr"] for e in (first, second)]
    assert dsr[1] <= dsr[0]
    assert research_lab.count_prior_trials(store, "someone-else") == 0
    # Same observed returns: every extra trial lowers the deflated Sharpe ratio.
    returns = np.random.default_rng(4).normal(0.0008, 0.01, 400)
    values = [bot_eval.deflated_sharpe_from_returns(returns, n)["dsr"] for n in (1, 6, 7, 12, 17)]
    assert all(a > b for a, b in zip(values, values[1:]))


# --------------------------------------------------------------------------- PIT audit


def test_pit_audit_passes_a_clean_raw_dataset_with_a_survivorship_disclosure():
    data = dataset(n=40)
    audit = research_lab.pit_audit(data)
    assert audit["status"] == "ok" and audit["warnings"] == [] and audit["issues"] == []
    assert audit["dataset_version"] == market.version(data) and audit["fixture"] is False
    assert (audit["sessions"], audit["bars_count"], audit["symbols"]) == (40, 160, sorted(SYMBOLS + ["SPY"]))
    assert "delisted" in audit["survivorship_disclosure"]
    assert audit["assumptions"] and audit["limitations"]


def test_pit_audit_flags_fixture_adjusted_and_reconstructed_sources():
    fixture = research_lab.pit_audit(market.fixture())
    assert fixture["status"] == "warnings" and fixture["fixture"] is True
    assert research_lab.FIXTURE_WARNING in fixture["warnings"]
    data = dataset(n=40)
    adjusted = research_lab.pit_audit(data.model_copy(update={"source": "yahoo:adjusted"}))
    assert adjusted["status"] == "leakage_detected"
    assert [i["code"] for i in adjusted["issues"]] == ["adjusted_prices"]
    assert research_lab.pit_audit(data.model_copy(update={"source": "vendor:unadjusted"}))["status"] == "ok"
    reconstructed = research_lab.pit_audit(data.model_copy(update={"source": "yahoo:reconstructed-raw"}))
    assert reconstructed["status"] == "warnings"
    assert any("survivorship" in w for w in reconstructed["warnings"])


def test_pit_audit_validates_news_available_at():
    data = dataset(n=40)
    t = stamps(data)
    good = {"external_id": "good", "symbols": ["AAA"], "timestamp": t[3].isoformat(), "available_at": t[4].isoformat()}
    news = [
        good,
        {**good, "external_id": "early", "available_at": t[2].isoformat()},
        {k: v for k, v in good.items() if k != "available_at"} | {"external_id": "missing"},
        {**good, "external_id": "naive", "available_at": "2022-01-06T15:00:00"},
        {**good, "external_id": "other", "symbols": ["ZZZ"], "available_at": None},
    ]
    audit = research_lab.pit_audit(data, news)
    assert audit["status"] == "leakage_detected" and audit["news_checked"] == 4
    assert {i["code"] for i in audit["issues"]} == {
        "news_available_before_publication",
        "news_missing_available_at",
        "news_unaligned_available_at",
    }
    assert research_lab.pit_audit(data, [good])["status"] == "ok"


def test_pit_audit_flags_gaps_jumps_and_actions_beyond_the_last_bar():
    data = dataset(n=40)
    t = stamps(data)
    raw = data.model_dump(mode="json")
    gap = [b for b in raw["bars"] if not (b["symbol"] == "BBB" and b["timestamp"] == raw["bars"][40]["timestamp"])]
    gapped = research_lab.pit_audit(Dataset.model_validate({**raw, "bars": gap}))
    assert gapped["status"] == "warnings"
    assert [i["code"] for i in gapped["issues"]] == ["missing_symbol_bars"]
    future = CorporateAction(timestamp=t[-1].replace(year=t[-1].year + 1), symbol="AAA", type="dividend", amount=0.5)
    late = research_lab.pit_audit(data.model_copy(update={"actions": [future]}))
    assert late["status"] == "leakage_detected"
    assert [i["code"] for i in late["issues"]] == ["actions_after_last_bar"]
    assert "after the last bar" in late["issues"][0]["detail"]
    inside = CorporateAction(timestamp=t[10], symbol="AAA", type="dividend", amount=0.5)
    assert research_lab.pit_audit(data.model_copy(update={"actions": [inside]}))["status"] == "ok"
    jumped, _ = scale_after(data, t[20], 3.0)
    assert any("no recorded split" in w for w in research_lab.pit_audit(jumped)["warnings"])


# --------------------------------------------------------------------------- costs and schemas


def test_cost_sensitivity_decays_monotonically_with_cost():
    data = dataset()
    req = experiment("d", "s", participation=1)
    sweep = research_lab.cost_sensitivity(data, target(rebalance_every=5), req, [30, 0, 10])
    assert sweep["levels_bps"] == [0.0, 10.0, 30.0]
    returns = [row["total_return"] for row in sweep["rows"]]
    assert returns[0] > returns[1] > returns[2] and sweep["monotonic_decay"] is True
    assert all(row["trade_count"] > 0 for row in sweep["rows"])
    assert sweep["configured_one_way_cost_bps"] == 5 + 2 / 2


def test_request_schemas_validate_limits():
    req = experiment("d", "s")
    assert (req.split_mode, req.spread_bps, req.cost_sweep_bps, req.seed) == ("dev", 2, None, 42)
    for bad in (
        {"cost_sweep_bps": [501]},
        {"cost_sweep_bps": [-1]},
        {"cost_sweep_bps": [0, 1, 2, 3, 4, 5, 6]},
        {"parameter_grid": [{}] * 17},
        {"split_mode": "test"},
        {"purge_bars": 61},
        {"unknown": 1},
        {"hypothesis": "abc"},
    ):
        with pytest.raises(ValidationError):
            experiment("d", "s", **bad)
    with pytest.raises(ValidationError):
        ExperimentCompareRequest(experiment_ids=["one"])
    with pytest.raises(ValidationError):
        PitAuditRequest(dataset_id="d", extra=1)


def test_backtest_train_and_validation_partitions_are_disjoint_and_complete():
    data = dataset()
    groups = {}
    for mode in ("full", "train", "validation", "test", "walk_forward"):
        grouped, parts = simulation.execution_groups(
            data, Backtest(dataset_id="d", strategy_id="s", evaluation=mode)
        )
        groups[mode] = [ts for ts, _ in grouped]
    train, valid, test = groups["train"], groups["validation"], groups["test"]
    assert (len(train), len(valid), len(test)) == (180, 60, 60)
    assert train + valid + test == groups["full"] and groups["walk_forward"] == test
    assert str(train[-1].date()) == parts["train_end"] and str(valid[-1].date()) == parts["validation_end"]
    assert train[-1] < valid[0] and valid[-1] < test[0]
    run = simulation.run(data, target(), Backtest(dataset_id="d", strategy_id="s", evaluation="validation"))
    assert run["evaluation"] == "validation" and run["period"]["start"] == valid[0].isoformat()
    assert run["period"]["end"] == valid[-1].isoformat()
    with pytest.raises(ValidationError):
        Backtest(dataset_id="d", strategy_id="s", evaluation="holdout")


def test_compare_requires_two_distinct_owned_experiments(store):
    with pytest.raises(ValueError, match="two different"):
        research_lab.compare_experiments(store, OWNER, ["a", "a"])
    with pytest.raises(KeyError):
        research_lab.compare_experiments(store, OWNER, ["a", "b"])


# --------------------------------------------------------------------------- HTTP and isolation


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def ws(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic1.db"))
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


def finish(client, job):
    for _ in range(3000):
        state = client.get("/api/v1/jobs/" + job["id"]).json()
        if state["status"] in ("complete", "failed", "cancelled"):
            return state
        time.sleep(0.03)
    pytest.fail("Job timeout")


def test_research_routes_journal_compare_and_stay_owner_scoped(ws):
    client, store = ws
    data = dataset()
    dataset_id, strategy_id = seed(store, data)
    hold_id = store.create(
        "strategy", OWNER, Strategy(name="hold", type="buy_hold", symbols=SYMBOLS).model_dump(mode="json")
    )["id"]

    audit = client.post("/api/v1/research/pit-audit", json={"dataset_id": dataset_id})
    assert audit.status_code == 200 and audit.json()["status"] == "ok"
    sealed = client.post(
        "/api/v1/research/holdouts",
        json={"name": "Tail", "dataset_id": dataset_id, "holdout_start": stamps(data)[HOLDOUT_INDEX].isoformat()},
    )
    assert sealed.status_code == 200, sealed.text
    holdout = sealed.json()
    assert holdout["status"] == "sealed"
    assert [h["id"] for h in client.get("/api/v1/research/holdouts").json()] == [holdout["id"]]
    naive = {"name": "Tail", "dataset_id": dataset_id, "holdout_start": "2022-06-01T13:30:00"}
    assert client.post("/api/v1/research/holdouts", json=naive).status_code == 422

    ids = []
    for strategy, grid in ((strategy_id, GRID), (hold_id, None)):
        body = {
            "name": "Journal run",
            "hypothesis": "Rebalancing beats holding after costs",
            "dataset_id": dataset_id,
            "strategy_id": strategy,
            "holdout_id": holdout["id"],
            "parameter_grid": grid,
            "cost_sweep_bps": [0, 10],
        }
        response = client.post("/api/v1/research/experiments", json=body)
        assert response.status_code == 200, response.text
        state = finish(client, response.json())
        assert state["status"] == "complete", state
        assert state["result"]["verdict"] in ("promising", "inconclusive", "rejected")
        ids.append(state["result"]["id"])
    detail = client.get("/api/v1/research/experiments/" + ids[0]).json()
    assert detail["split_mode"] == "dev" and detail["summary"] and detail["current_eval_trials"] == 5
    assert {e["id"] for e in client.get("/api/v1/research/experiments").json()} == set(ids)
    assert store.list("report", OWNER) == []  # the journal record is the only artifact

    compared = client.post("/api/v1/research/experiments/compare", json={"experiment_ids": ids})
    assert compared.status_code == 200, compared.text
    result = compared.json()
    assert sorted(result["ranking"]) == sorted(ids) and result["comparable"] is True
    assert [r["rank"] for r in result["experiments"]] == [1, 2] and result["summary"]
    sharpes = [r["net_sharpe"] for r in result["experiments"]]
    assert sharpes[0] >= sharpes[1]

    # bot_eval now counts journaled experiments as prior trials.
    prior = research_lab.count_prior_trials(store, OWNER)
    assert prior == 6
    evaluated = finish(
        client,
        client.post(
            "/api/v1/bot/evaluate",
            json={"dataset_id": dataset_id, "strategy_id": strategy_id, "include_baselines": False},
        ).json(),
    )
    assert evaluated["status"] == "complete" and evaluated["result"]["trial_count_used"] == prior + 1

    unconfirmed = {**body, "split_mode": "holdout", "parameter_grid": None}
    failed = finish(client, client.post("/api/v1/research/experiments", json=unconfirmed).json())
    assert failed["status"] == "failed" and "confirm_unseal=True" in failed["error"]
    assert client.post("/api/v1/research/experiments", json={**body, "unknown": 1}).status_code == 422

    store.team_user("bob", "bob-password")
    other = TestClient(client.app)
    login(other, "bob", "bob-password")
    assert other.get("/api/v1/research/experiments/" + ids[0]).status_code == 404
    assert other.post("/api/v1/research/experiments/compare", json={"experiment_ids": ids}).status_code == 404
    assert other.post("/api/v1/research/pit-audit", json={"dataset_id": dataset_id}).status_code == 404
    assert other.post("/api/v1/research/holdouts", json={**naive, "holdout_start": holdout["holdout_start"]}).status_code == 404
    assert other.get("/api/v1/research/experiments").json() == []
    assert other.get("/api/v1/research/holdouts").json() == []
    stolen = finish(other, other.post("/api/v1/research/experiments", json=body).json())
    assert stolen["status"] == "failed"
    anonymous = TestClient(client.app)
    assert anonymous.get("/api/v1/research/experiments").status_code == 401
    assert anonymous.get("/api/v1/research/holdouts").status_code == 401
    assert anonymous.post("/api/v1/research/pit-audit", json={"dataset_id": dataset_id}).status_code == 401
    assert anonymous.post("/api/v1/research/experiments/compare", json={"experiment_ids": ids}).status_code == 401
    assert anonymous.post("/api/v1/research/experiments", json=body).status_code == 401


def test_research_lab_never_imports_a_broker_sdk():
    code = (
        "import sys, quantara.research_lab, quantara.service\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "research_lab.py").read_text(encoding="utf-8")
    assert "plaid" not in source.lower() and "alpaca" not in source.lower()
