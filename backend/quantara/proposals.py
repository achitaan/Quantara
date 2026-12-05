"""One-tap action proposals.

A chat reply or a research dossier can *propose* a concrete workspace change, such
as a price watch, a market-data fetch, a backtest or a paper account. A proposal is
only a stored suggestion: nothing changes until the user approves it, and an
approval can run at most once. Proposals are owner-scoped records of kind
``proposal``; the work an approval starts is ordinary workspace work (a watch
record, an ordinary job or a paper account) and every number still comes from
Python, never from the model.

Proposal record (the dict the functions return also carries ``id``)::

    action_type     "create_watch" | "fetch_market" | "run_backtest" | "create_paper_account"
    title, summary  short text shown on the approval card
    arguments       the validated, normalised action arguments (JSON)
    source_entry_id timeline entry that made the suggestion, or None
    status          "pending" -> "approved" | "dismissed"
    created_at, resolved_at
    job_id          job started by an approved fetch/backtest, else None
    result_id       record created by an approved watch/paper account, else None
    result_summary  one sentence on what approval did, else None
    error           why the last approval attempt failed (status stays "pending"), else None
"""

from datetime import datetime, timezone
import logging
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError

from . import market, simulation, timeline
from .db import now
from .schemas import (
    Backtest,
    Dataset,
    MarketFetch,
    PaperCreate,
    Schema,
    Strategy,
    Symbol,
)

log = logging.getLogger(__name__)

ACTION_TYPES = (
    "create_watch",
    "fetch_market",
    "run_backtest",
    "create_paper_account",
)
STATUSES = ("pending", "approved", "dismissed")


class WatchArguments(Schema):
    symbol: Symbol
    direction: Literal["above", "below"]
    percent: float = Field(gt=0, le=100, allow_inf_nan=False)


def _text(value, label, limit):
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"A proposal {label} is required")
    return text[:limit]


def _payload(record):
    return {k: v for k, v in record.items() if k != "id"}


def _error(exc):
    """A readable single-line message for a failed validation."""
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    prefix = f"Invalid proposal arguments ({where})" if where else "Invalid proposal arguments"
    return f"{prefix}: {first['msg']}"


def _owned(store, kind, identifier, owner, label):
    try:
        return store.get(kind, identifier, owner)
    except KeyError:
        raise ValueError(f"The {label} for this proposal was not found") from None


def validate_arguments(store, owner, action_type, arguments):
    """The normalised JSON arguments for an action, or ``ValueError``."""
    if action_type not in ACTION_TYPES:
        raise ValueError(
            f"Unsupported proposal action {action_type!r}; use one of "
            + ", ".join(ACTION_TYPES)
        )
    if not isinstance(arguments, dict):
        raise ValueError("Proposal arguments must be an object")
    try:
        if action_type == "create_watch":
            arguments = {**arguments}
            if isinstance(arguments.get("symbol"), str):
                arguments["symbol"] = arguments["symbol"].strip().upper()
            return WatchArguments.model_validate(arguments).model_dump(mode="json")
        if action_type == "fetch_market":
            return MarketFetch.model_validate(arguments).model_dump(mode="json")
        if action_type == "run_backtest":
            body = Backtest.model_validate(arguments)
            config = body
        else:
            body = PaperCreate.model_validate(arguments)
            config = body.config
        _owned(store, "dataset", config.dataset_id, owner, "dataset")
        _owned(store, "strategy", config.strategy_id, owner, "strategy")
        return body.model_dump(mode="json")
    except ValidationError as exc:
        raise ValueError(_error(exc)) from None


def create_proposal(
    store, owner, action_type, title, summary, arguments, source_entry_id=None
):
    """Store a pending proposal after validating the action and its arguments."""
    arguments = validate_arguments(store, owner, action_type, arguments)
    payload = {
        "action_type": action_type,
        "title": _text(title, "title", 120),
        "summary": _text(summary, "summary", 600),
        "arguments": arguments,
        "source_entry_id": None if source_entry_id is None else str(source_entry_id),
        "status": "pending",
        "created_at": now(),
        "resolved_at": None,
        "job_id": None,
        "result_id": None,
        "result_summary": None,
        "error": None,
    }
    return store.create("proposal", owner, payload)


def list_proposals(store, owner, status=None):
    """The owner's proposals, oldest first, optionally limited to one status."""
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    rows = store.list("proposal", owner)
    return [r for r in rows if status is None or r["status"] == status]


def get_proposal(store, owner, identifier):
    return store.get("proposal", identifier, owner)


def _require_pending(saved, verb):
    if saved["status"] != "pending":
        raise ValueError(f"Proposal is already {saved['status']}; it cannot be {verb}")


def dismiss_proposal(store, owner, identifier):
    with store.edit("proposal", identifier, owner) as saved:
        _require_pending(saved, "dismissed")
        saved["status"] = "dismissed"
        saved["resolved_at"] = now()
    return store.get("proposal", identifier, owner)


# --- executing an approved action -----------------------------------------------------


def _create_watch(store, owner, arguments):
    watch = store.create(
        "watch",
        owner,
        {
            **arguments,
            "enabled": True,
            "status": "Waiting for market data",
            "revision": uuid4().hex,
            "started_at": now(),
        },
    )
    word = "rises" if arguments["direction"] == "above" else "falls"
    return {
        "result_id": watch["id"],
        "result_summary": (
            f"Watching {arguments['symbol']}: you will be told if it {word} "
            f"{arguments['percent']:g}% from the previous close."
        ),
    }


def _fetch_market(jobs, owner, arguments, job_id=None):
    job = jobs.submit("market", arguments, owner, identifier=job_id)
    return {
        "job_id": job["id"],
        "result_summary": (
            "Started fetching "
            + ", ".join(arguments["symbols"])
            + f" ({arguments['interval']}) from {arguments['provider']}."
        ),
    }


def _run_backtest(store, jobs, owner, arguments, job_id=None):
    _owned(store, "dataset", arguments["dataset_id"], owner, "dataset")
    strategy = _owned(store, "strategy", arguments["strategy_id"], owner, "strategy")
    job = jobs.submit("backtest", arguments, owner, identifier=job_id)
    return {
        "job_id": job["id"],
        "result_summary": f"Started a backtest of {strategy['name']}.",
    }


def paper_account(store, owner, body):
    """A ready-to-store paper account payload, validated like ``POST /paper-accounts``."""
    config = body.config
    dataset = Dataset.model_validate(
        _payload(_owned(store, "dataset", config.dataset_id, owner, "dataset"))
    )
    strategy = Strategy.model_validate(
        _payload(_owned(store, "strategy", config.strategy_id, owner, "strategy"))
    )
    market.aligned_prices(dataset, strategy.symbols)
    market.validate_sessions(dataset)
    if body.mode == "replay":
        simulation.execution_groups(dataset, config)
    elif config.start or config.end or config.evaluation != "full":
        raise ValueError(
            "Forward accounts use arriving bars; date ranges and test partitions apply to replay only"
        )
    if body.mode == "forward":
        if dataset.fixture:
            raise ValueError("Forward paper accounts require a real provider dataset")
        if "adjusted" in dataset.source:
            raise ValueError(
                "Forward execution requires raw bars and explicit corporate actions"
            )
        if strategy.type == "rl":
            raise ValueError(
                "Forward accounts with a trained-policy strategy must be created in the simulator"
            )
    state = simulation.initial_state(config.capital)
    if body.mode == "forward":
        at = datetime.now(timezone.utc)
        if len(market.completed_bars(dataset.bars, dataset.interval, at)) != len(
            dataset.bars
        ):
            raise ValueError("Forward warmup must contain only completed market bars")
        timestamp, bars = simulation.groups(dataset)[-1]
        simulation.advance(
            state,
            timestamp,
            bars,
            market.aligned_prices(dataset, strategy.symbols),
            strategy,
            config,
            dataset.actions,
            store.list("news", owner),
            None,
            risk=body.risk_policy or config.risk_policy,
            mode="forward",
        )
    record = {
        "name": body.name,
        "config": config.model_dump(mode="json"),
        "mode": body.mode,
        "feed": body.feed,
        "state": state,
        "status": "created",
        "stale": False,
        "created_at": now(),
        "last_feed_timestamp": state["last_timestamp"],
    }
    if body.risk_policy:  # plain paper accounts keep their original record shape
        record["risk_policy"] = body.risk_policy.model_dump(mode="json")
    if body.supervisor_policy:
        record["supervisor_policy"] = body.supervisor_policy.model_dump(mode="json")
    return record


def _create_paper(store, owner, arguments):
    body = PaperCreate.model_validate(arguments)
    account = store.create("paper", owner, paper_account(store, owner, body))
    return {
        "result_id": account["id"],
        "result_summary": f"Created the {body.mode} paper account {body.name}.",
    }


def _execute(store, jobs, owner, action_type, arguments, job_id=None):
    try:
        if action_type == "create_watch":
            return _create_watch(store, owner, arguments)
        if action_type == "fetch_market":
            return _fetch_market(jobs, owner, arguments, job_id=job_id)
        if action_type == "run_backtest":
            return _run_backtest(store, jobs, owner, arguments, job_id=job_id)
        return _create_paper(store, owner, arguments)
    except ValidationError as exc:
        raise ValueError(_error(exc)) from None


def _post(store, owner, proposal):
    timeline.import_history(store, owner)
    content = f"Approved: {proposal['title']}. {proposal['result_summary']}"
    meta = {
        "proposal_id": proposal["id"],
        "action_type": proposal["action_type"],
        "job_id": proposal["job_id"],
        "result_id": proposal["result_id"],
        "source_entry_id": proposal["source_entry_id"],
    }
    with store.lock, store.sessions.begin() as session:
        timeline.append(
            session,
            owner,
            f"proposal:{proposal['id']}",
            "action",
            content,
            meta,
            proposal["resolved_at"],
        )


def approve_proposal(store, jobs, owner, identifier):
    """Run a pending proposal's action exactly once and record what it did.

    The status flips to ``approved`` inside one serialized edit, so a second tap, a
    retry or a concurrent request is refused before it can run anything. If the
    action itself fails, the proposal returns to ``pending`` with the reason in
    ``error`` and the failure is raised, so the user can fix the cause and retry.
    """
    with store.edit("proposal", identifier, owner) as saved:
        _require_pending(saved, "approved")
        action_type, arguments = saved["action_type"], saved["arguments"]
        job_id = (
            timeline.stable_key(owner, "proposal", identifier)
            if action_type in ("fetch_market", "run_backtest")
            else None
        )
        saved.update(status="approved", resolved_at=now(), job_id=job_id, error=None)
    try:
        outcome = _execute(store, jobs, owner, action_type, arguments, job_id=job_id)
    except Exception as exc:
        log.warning(
            "Approved proposal %s could not run (%s)", identifier, type(exc).__name__
        )
        with store.edit("proposal", identifier, owner) as saved:
            saved.update(
                status="pending", resolved_at=None, job_id=None, error=str(exc)[:300]
            )
        raise
    with store.edit("proposal", identifier, owner) as saved:
        saved.update(outcome)
    proposal = store.get("proposal", identifier, owner)
    _post(store, owner, proposal)
    return proposal
