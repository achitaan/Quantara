"""One-tap action proposals: validated up front, executed once and only on approval."""

import pytest

from quantara import market, proposals
from quantara.db import Store
from quantara.schemas import Strategy

ALICE, BOB = "alice", "bob"


class FakeJobs:
    def __init__(self):
        self.calls = []

    def submit(self, operation, arguments, owner, identifier=None):
        self.calls.append((operation, arguments, owner))
        return {"id": f"job-{len(self.calls)}", "operation": operation, "status": "queued"}


@pytest.fixture
def store(tmp_path):
    return Store("sqlite:///" + str(tmp_path / "proposals.db"))


@pytest.fixture
def jobs():
    return FakeJobs()


def workspace(store, owner=ALICE):
    """A dataset and strategy that belong to ``owner``."""
    dataset = store.create("dataset", owner, market.fixture().model_dump(mode="json"))
    strategy = store.create(
        "strategy",
        owner,
        Strategy(name="Hold", type="buy_hold", symbols=["AAPL", "MSFT"]).model_dump(
            mode="json"
        ),
    )
    return dataset["id"], strategy["id"]


def watch_args(**changes):
    return {"symbol": "aapl", "direction": "below", "percent": 5, **changes}


def fetch_args(**changes):
    return {
        "symbols": ["AAPL", "MSFT"],
        "start": "2024-01-02T00:00:00+00:00",
        "end": "2024-03-01T00:00:00+00:00",
        **changes,
    }


def timeline_entries(store, owner):
    from quantara import timeline

    return timeline.page(store, owner, limit=100)["entries"]


# --- create / list ----------------------------------------------------------------------


def test_create_stores_a_pending_proposal_with_the_documented_shape(store):
    saved = proposals.create_proposal(
        store, ALICE, "create_watch", "Watch AAPL", "A 5% drop is notable.", watch_args(),
        source_entry_id=42,
    )
    assert saved["action_type"] == "create_watch"
    assert saved["title"] == "Watch AAPL"
    assert saved["summary"] == "A 5% drop is notable."
    assert saved["arguments"] == {"symbol": "AAPL", "direction": "below", "percent": 5.0}
    assert saved["source_entry_id"] == "42"
    assert saved["status"] == "pending"
    assert saved["created_at"]
    assert saved["resolved_at"] is None
    assert saved["job_id"] is None and saved["result_id"] is None
    assert saved["result_summary"] is None
    assert proposals.get_proposal(store, ALICE, saved["id"]) == saved
    # Proposing alone never changes the workspace.
    assert store.list("watch", ALICE) == []


def test_list_is_scoped_to_the_owner_and_filters_by_status(store, jobs):
    first = proposals.create_proposal(store, ALICE, "create_watch", "One", "s", watch_args())
    second = proposals.create_proposal(
        store, ALICE, "create_watch", "Two", "s", watch_args(symbol="MSFT")
    )
    proposals.create_proposal(store, BOB, "create_watch", "Bob's", "s", watch_args())
    proposals.dismiss_proposal(store, ALICE, second["id"])
    assert {p["id"] for p in proposals.list_proposals(store, ALICE)} == {
        first["id"],
        second["id"],
    }
    assert [p["id"] for p in proposals.list_proposals(store, ALICE, "pending")] == [first["id"]]
    assert [p["id"] for p in proposals.list_proposals(store, ALICE, "dismissed")] == [
        second["id"]
    ]
    assert proposals.list_proposals(store, ALICE, "approved") == []
    assert [p["title"] for p in proposals.list_proposals(store, BOB)] == ["Bob's"]
    with pytest.raises(ValueError):
        proposals.list_proposals(store, ALICE, "bogus")


# --- invalid input is rejected before anything is stored ---------------------------------


@pytest.mark.parametrize(
    "action, arguments",
    [
        ("transfer_funds", {}),
        ("create_watch", watch_args(percent=0)),
        ("create_watch", watch_args(percent=100.5)),
        ("create_watch", watch_args(direction="sideways")),
        ("create_watch", watch_args(symbol="not a symbol")),
        ("create_watch", {"symbol": "AAPL", "direction": "above"}),
        ("create_watch", watch_args(extra=1)),
        ("create_watch", "AAPL"),
        ("fetch_market", fetch_args(symbols=[])),
        ("fetch_market", fetch_args(start="2024-05-01T00:00:00+00:00")),
        ("fetch_market", fetch_args(provider="nowhere")),
        ("run_backtest", {"dataset_id": "missing", "strategy_id": "missing"}),
        ("run_backtest", {"dataset_id": "d"}),
        ("create_paper_account", {"name": "x"}),
    ],
)
def test_invalid_arguments_are_rejected_upfront(store, action, arguments):
    with pytest.raises(ValueError):
        proposals.create_proposal(store, ALICE, action, "Title", "Summary", arguments)
    assert store.list("proposal", ALICE) == []


def test_title_and_summary_are_required(store):
    with pytest.raises(ValueError):
        proposals.create_proposal(store, ALICE, "create_watch", " ", "s", watch_args())
    with pytest.raises(ValueError):
        proposals.create_proposal(store, ALICE, "create_watch", "t", "", watch_args())


def test_datasets_and_strategies_of_other_accounts_are_refused(store):
    dataset, strategy = workspace(store, BOB)
    config = {"dataset_id": dataset, "strategy_id": strategy}
    with pytest.raises(ValueError, match="not found"):
        proposals.create_proposal(store, ALICE, "run_backtest", "t", "s", config)
    with pytest.raises(ValueError, match="not found"):
        proposals.create_proposal(
            store, ALICE, "create_paper_account", "t", "s", {"name": "P", "config": config}
        )
    # One owned and one foreign record is refused too.
    mine, _ = workspace(store, ALICE)
    with pytest.raises(ValueError):
        proposals.create_proposal(
            store, ALICE, "run_backtest", "t", "s", {"dataset_id": mine, "strategy_id": strategy}
        )


# --- create_watch -------------------------------------------------------------------------


def test_approving_a_watch_creates_the_watch_and_a_timeline_entry(store, jobs):
    saved = proposals.create_proposal(
        store, ALICE, "create_watch", "Watch AAPL", "Alert on a 5% drop.", watch_args(),
        source_entry_id="entry-7",
    )
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert approved["status"] == "approved"
    assert approved["resolved_at"]
    assert approved["job_id"] is None
    assert jobs.calls == []
    [watch] = store.list("watch", ALICE)
    assert approved["result_id"] == watch["id"]
    assert watch["symbol"] == "AAPL" and watch["direction"] == "below"
    assert watch["percent"] == 5.0 and watch["enabled"] is True
    assert watch["status"] == "Waiting for market data"
    assert watch["revision"] and watch["started_at"]
    assert "AAPL" in approved["result_summary"]
    assert proposals.get_proposal(store, ALICE, saved["id"]) == approved
    [entry] = [e for e in timeline_entries(store, ALICE) if e["key"] == f"proposal:{saved['id']}"]
    assert entry["role"] == "action"
    assert "Watch AAPL" in entry["content"]
    assert entry["meta"]["proposal_id"] == saved["id"]
    assert entry["meta"]["result_id"] == watch["id"]
    assert entry["meta"]["source_entry_id"] == "entry-7"


def test_watch_matches_the_shape_the_companion_watch_route_stores(store, jobs):
    from quantara.companion import Watch

    saved = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    [watch] = store.list("watch", ALICE)
    Watch.model_validate({k: watch[k] for k in ("symbol", "direction", "percent", "enabled")})
    assert set(watch) == {
        "id", "symbol", "direction", "percent", "enabled", "status", "revision", "started_at",
    }


# --- fetch_market / run_backtest ----------------------------------------------------------


def test_approving_a_market_fetch_submits_a_market_job(store, jobs):
    saved = proposals.create_proposal(
        store, ALICE, "fetch_market", "Fetch prices", "Two months of daily bars.", fetch_args()
    )
    assert jobs.calls == []
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    [(operation, arguments, owner)] = jobs.calls
    assert (operation, owner) == ("market", ALICE)
    assert arguments["symbols"] == ["AAPL", "MSFT"]
    assert arguments["interval"] == "1d" and arguments["provider"] == "yahoo"
    assert approved["job_id"] == "job-1"
    assert approved["result_id"] is None
    assert "AAPL" in approved["result_summary"]
    assert store.list("dataset", ALICE) == []  # the job does the work, not approval


def test_approving_a_backtest_submits_a_backtest_job(store, jobs):
    dataset, strategy = workspace(store)
    saved = proposals.create_proposal(
        store, ALICE, "run_backtest", "Backtest", "Test the strategy.",
        {"dataset_id": dataset, "strategy_id": strategy, "capital": 50000},
    )
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    [(operation, arguments, owner)] = jobs.calls
    assert (operation, owner) == ("backtest", ALICE)
    assert arguments["dataset_id"] == dataset and arguments["strategy_id"] == strategy
    assert arguments["capital"] == 50000
    assert approved["job_id"] == "job-1" and approved["status"] == "approved"
    assert "Hold" in approved["result_summary"]


def test_a_backtest_whose_dataset_was_deleted_fails_and_stays_pending(store, jobs):
    dataset, strategy = workspace(store)
    saved = proposals.create_proposal(
        store, ALICE, "run_backtest", "Backtest", "s",
        {"dataset_id": dataset, "strategy_id": strategy},
    )
    store.delete("dataset", dataset, ALICE)
    with pytest.raises(ValueError, match="dataset"):
        proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert jobs.calls == []
    again = proposals.get_proposal(store, ALICE, saved["id"])
    assert again["status"] == "pending" and again["resolved_at"] is None
    assert "dataset" in again["error"]
    assert not [e for e in timeline_entries(store, ALICE) if e["key"].startswith("proposal:")]


# --- create_paper_account -----------------------------------------------------------------


def test_approving_a_paper_account_creates_the_same_record_the_api_does(store, jobs):
    dataset, strategy = workspace(store)
    saved = proposals.create_proposal(
        store, ALICE, "create_paper_account", "Paper trade", "Replay the strategy.",
        {"name": "Replay account", "config": {"dataset_id": dataset, "strategy_id": strategy}},
    )
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    [account] = store.list("paper", ALICE)
    assert approved["result_id"] == account["id"]
    assert jobs.calls == []
    assert account["name"] == "Replay account"
    assert account["mode"] == "replay" and account["feed"] == "alpaca"
    assert account["status"] == "created" and account["stale"] is False
    assert account["config"]["dataset_id"] == dataset
    assert account["config"]["strategy_id"] == strategy
    assert account["config"]["capital"] == 100000
    assert account["state"]["cash"] == 100000 and account["state"]["steps"] == 0
    assert account["last_feed_timestamp"] is None
    assert account["created_at"]
    assert set(account) == {
        "id", "name", "config", "mode", "feed", "state", "status", "stale", "created_at",
        "last_feed_timestamp",
    }


def test_a_forward_paper_account_on_fixture_data_is_refused_and_stays_pending(store, jobs):
    dataset, strategy = workspace(store)
    saved = proposals.create_proposal(
        store, ALICE, "create_paper_account", "Forward", "s",
        {"name": "Fwd", "mode": "forward", "config": {"dataset_id": dataset, "strategy_id": strategy}},
    )
    with pytest.raises(ValueError, match="real provider dataset"):
        proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert store.list("paper", ALICE) == []
    assert proposals.get_proposal(store, ALICE, saved["id"])["status"] == "pending"


# --- approval happens at most once --------------------------------------------------------


def test_double_approve_is_rejected_and_never_executes_twice(store, jobs):
    saved = proposals.create_proposal(store, ALICE, "fetch_market", "t", "s", fetch_args())
    proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    with pytest.raises(ValueError, match="already approved"):
        proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert len(jobs.calls) == 1
    watch = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    proposals.approve_proposal(store, jobs, ALICE, watch["id"])
    with pytest.raises(ValueError, match="already approved"):
        proposals.approve_proposal(store, jobs, ALICE, watch["id"])
    assert len(store.list("watch", ALICE)) == 1
    keys = [e["key"] for e in timeline_entries(store, ALICE) if e["key"].startswith("proposal:")]
    assert sorted(keys) == sorted([f"proposal:{saved['id']}", f"proposal:{watch['id']}"])


def test_approve_after_dismiss_is_rejected(store, jobs):
    saved = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    dismissed = proposals.dismiss_proposal(store, ALICE, saved["id"])
    assert dismissed["status"] == "dismissed" and dismissed["resolved_at"]
    with pytest.raises(ValueError, match="already dismissed"):
        proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert store.list("watch", ALICE) == []
    assert proposals.get_proposal(store, ALICE, saved["id"])["status"] == "dismissed"


def test_dismiss_after_approve_or_dismiss_is_rejected(store, jobs):
    first = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    proposals.approve_proposal(store, jobs, ALICE, first["id"])
    with pytest.raises(ValueError, match="already approved"):
        proposals.dismiss_proposal(store, ALICE, first["id"])
    second = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    proposals.dismiss_proposal(store, ALICE, second["id"])
    with pytest.raises(ValueError, match="already dismissed"):
        proposals.dismiss_proposal(store, ALICE, second["id"])
    assert proposals.get_proposal(store, ALICE, first["id"])["status"] == "approved"


def test_concurrent_approvals_run_the_action_once(store, jobs):
    from concurrent.futures import ThreadPoolExecutor

    saved = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())

    def tap(_):
        try:
            return proposals.approve_proposal(store, jobs, ALICE, saved["id"])["status"]
        except ValueError:
            return "refused"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(tap, range(6)))
    assert outcomes.count("approved") == 1 and outcomes.count("refused") == 5
    assert len(store.list("watch", ALICE)) == 1


def test_a_failed_job_submission_returns_the_proposal_to_pending_for_a_retry(store):
    class Down:
        def submit(self, *args, **kwargs):
            raise RuntimeError("queue unavailable")

    saved = proposals.create_proposal(store, ALICE, "fetch_market", "t", "s", fetch_args())
    with pytest.raises(RuntimeError):
        proposals.approve_proposal(store, Down(), ALICE, saved["id"])
    pending = proposals.get_proposal(store, ALICE, saved["id"])
    assert pending["status"] == "pending" and pending["error"] == "queue unavailable"
    assert pending["job_id"] is None
    jobs = FakeJobs()
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert approved["status"] == "approved" and approved["error"] is None
    assert len(jobs.calls) == 1


def test_job_backed_proposal_persists_deterministic_job_id_before_submit(store):
    seen = {}

    class InspectingJobs:
        def submit(self, operation, arguments, owner, identifier=None):
            # The proposal already records the deterministic job_id before submit runs,
            # so a crash right after submit never leaves an approved proposal orphaned.
            saved_midflight = proposals.get_proposal(store, owner, proposal["id"])
            seen["midflight_job_id"] = saved_midflight["job_id"]
            seen["submitted_id"] = identifier
            return {"id": identifier, "operation": operation, "status": "queued"}

    proposal = proposals.create_proposal(store, ALICE, "fetch_market", "t", "s", fetch_args())
    approved = proposals.approve_proposal(store, InspectingJobs(), ALICE, proposal["id"])
    assert seen["submitted_id"] is not None
    assert seen["midflight_job_id"] == seen["submitted_id"]
    assert approved["job_id"] == seen["submitted_id"]


# --- ownership ----------------------------------------------------------------------------


def test_one_account_cannot_approve_or_dismiss_anothers_proposal(store, jobs):
    saved = proposals.create_proposal(store, ALICE, "create_watch", "t", "s", watch_args())
    with pytest.raises(KeyError):
        proposals.approve_proposal(store, jobs, BOB, saved["id"])
    with pytest.raises(KeyError):
        proposals.dismiss_proposal(store, BOB, saved["id"])
    with pytest.raises(KeyError):
        proposals.get_proposal(store, BOB, saved["id"])
    assert store.list("watch", BOB) == [] and store.list("watch", ALICE) == []
    assert proposals.get_proposal(store, ALICE, saved["id"])["status"] == "pending"
    approved = proposals.approve_proposal(store, jobs, ALICE, saved["id"])
    assert approved["status"] == "approved"
    assert store.list("watch", BOB) == []
    assert not [e for e in timeline_entries(store, BOB)]


def test_unknown_proposal_ids_raise_key_error(store, jobs):
    with pytest.raises(KeyError):
        proposals.approve_proposal(store, jobs, ALICE, "nope")
    with pytest.raises(KeyError):
        proposals.dismiss_proposal(store, ALICE, "nope")
