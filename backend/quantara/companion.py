"""The single-chat workspace HTTP contract."""

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import Depends, Query
from pydantic import ConfigDict, Field

from . import mcp_client, monitors, proposals, routine_settings, routines, screener, timeline
from .db import now
from .routine_settings import CompanionSettings, CompanionSettingsUpdate
from .schemas import Chat, JobView, Schema, Symbol


class Turn(Chat):
    turn_id: str = Field(min_length=8, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")


class Message(Schema):
    id: int
    key: str
    role: str
    content: str
    created_at: str
    meta: dict


class History(Schema):
    entries: list[Message]
    before: int | None


class Selection(Schema):
    portfolio_id: str | None = None
    dataset_id: str | None = None
    use_rag: bool = True


class Preference(Schema):
    name: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=500)


class SavedPreference(Preference):
    id: str


class Watch(Schema):
    symbol: Symbol
    direction: Literal["above", "below"] = "below"
    percent: float = Field(gt=0, le=100, allow_inf_nan=False)
    enabled: bool = True


class SavedWatch(Watch):
    model_config = ConfigDict(extra="ignore")
    id: str
    status: str
    observed_at: str | None = None


RoutineId = Literal[
    "morning_brief",
    "closing_brief",
    "portfolio_check",
    "cash_flow",
    "weekly_review",
    "follow_up",
    "research_ideas",
]
RunStatus = Literal["posted", "nothing_to_report", "could_not_run"]


class RoutineResult(Schema):
    status: RunStatus
    message: str
    at: str
    entry_id: int | None = None


class RoutineInfo(Schema):
    id: RoutineId
    title: str
    description: str
    enabled: bool
    schedule: str
    last_run_at: str | None = None
    next_due_at: str | None = Field(
        default=None,
        description="Null for routines that only post when a condition holds, and when disabled.",
    )
    last_result: RoutineResult | None = None


class RoutineRun(Schema):
    routine: RoutineId
    status: RunStatus
    message: str
    entry: Message | None = Field(
        default=None,
        description="The timeline entry this run posted; null when there was nothing to report.",
    )


class Inbox(Schema):
    """Proactive entries (routine posts, price alerts and briefs) after the last seen one."""

    unseen_count: int
    last_seen_id: int | None = None
    entries: list[Message] = Field(
        description="The most recent unseen proactive entries, newest first (at most five)."
    )


class Seen(Schema):
    # Entry ids are 64-bit integers in the database; anything larger cannot exist.
    entry_id: int = Field(ge=1, le=2**63 - 1)


class McpTool(Schema):
    name: str
    description: str


class McpServerView(Schema):
    """A connected-server entry. The auth token is write-only: only `has_auth` says it is set."""

    id: str
    name: str
    url: str
    enabled: bool
    has_auth: bool
    status: Literal["untested", "connected", "error"]
    tools: list[McpTool]
    last_checked_at: str | None = None
    last_error: str | None = None


class McpServerCreate(Schema):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2000)
    enabled: bool = True
    auth_token: str | None = Field(default=None, max_length=4000)


class McpServerUpdate(Schema):
    """Omitted fields keep their value. `auth_token` omitted keeps the token; "" clears it."""

    name: str | None = Field(default=None, min_length=1, max_length=80)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    enabled: bool | None = None
    auth_token: str | None = Field(default=None, max_length=4000)


class IdeaAction(Schema):
    tool: str = Field(description="Quantitative tool id: covariance, distribution, cointegration, regime, monte_carlo or hrp.")
    prompt: str


class ResearchIdea(Schema):
    id: str
    kind: Literal["diversifier", "cointegrated_pair", "regime_alert", "hrp_opportunity", "fat_tails"]
    title: str
    summary: str
    metric_label: str
    symbols: list[str]
    dataset_id: str | None = None
    score: float
    action: IdeaAction


class ResearchIdeas(Schema):
    """Statistical observations screened from recorded data; research, never investment advice."""

    ideas: list[ResearchIdea]
    uses_fixture: bool
    screened_datasets: int
    disclaimer: str


ProposalAction = Literal["create_watch", "fetch_market", "run_backtest", "create_paper_account"]
ProposalStatus = Literal["pending", "approved", "dismissed"]


class ProposalCreate(Schema):
    action_type: ProposalAction
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=600)
    arguments: dict = Field(description="Arguments of the action: a watch, a market fetch, a backtest or a paper account.")
    source_entry_id: int | str | None = None


class ProposalView(Schema):
    model_config = ConfigDict(extra="ignore")
    id: str
    action_type: ProposalAction
    title: str
    summary: str
    arguments: dict
    source_entry_id: str | None = None
    status: ProposalStatus
    created_at: str
    resolved_at: str | None = None
    job_id: str | None = Field(default=None, description="Job started by an approved fetch or backtest.")
    result_id: str | None = Field(default=None, description="Record created by an approved watch or paper account.")
    result_summary: str | None = None
    error: str | None = Field(default=None, description="Why the last approval failed; the proposal stays pending.")


MonitorKind = Literal[
    "correlation_threshold",
    "volatility_regime",
    "cointegration_zscore",
    "dataset_freshness",
    "portfolio_concentration",
    "job_watcher",
    "anomaly_summary",
]
MonitorNotifyMode = Literal["timeline", "silent"]


class MonitorTraceItem(Schema):
    at: str
    outcome: str
    summary: str
    stale_data: bool = False
    value: float | None = None


class MonitorCreate(Schema):
    name: str = Field(min_length=1, max_length=80)
    kind: MonitorKind
    dataset_id: str | None = None
    portfolio_id: str | None = None
    threshold: float | None = Field(
        default=None,
        allow_inf_nan=False,
        description="Threshold for the selected monitor kind (defaults apply per kind).",
    )
    symbols: list[Symbol] | None = Field(default=None, max_length=30)
    enabled: bool = True
    schedule_minutes: int | None = Field(default=None, ge=5, le=10080)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    notify_mode: MonitorNotifyMode | None = None
    respect_quiet_hours: bool | None = None


class MonitorUpdate(Schema):
    """Omitted fields keep their value. The kind cannot change."""

    name: str | None = Field(default=None, min_length=1, max_length=80)
    dataset_id: str | None = None
    portfolio_id: str | None = None
    threshold: float | None = Field(default=None, allow_inf_nan=False)
    symbols: list[Symbol] | None = Field(default=None, max_length=30)
    enabled: bool | None = None
    schedule_minutes: int | None = Field(default=None, ge=5, le=10080)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    notify_mode: MonitorNotifyMode | None = None
    respect_quiet_hours: bool | None = None


class MonitorView(Schema):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str
    kind: MonitorKind
    dataset_id: str | None = None
    portfolio_id: str | None = None
    threshold: float
    symbols: list[str] | None = None
    enabled: bool
    schedule_minutes: int = 60
    cooldown_minutes: int = 1440
    notify_mode: MonitorNotifyMode = "timeline"
    respect_quiet_hours: bool = True
    status: Literal["Watching", "Triggered", "Paused", "Unavailable"]
    last_checked_at: str | None = None
    next_check_at: str | None = None
    last_triggered_at: str | None = None
    last_period: str | None = None
    last_event_hash: str | None = None
    last_value: float | None = None
    last_error: str | None = None
    retry_count: int = 0
    next_retry_at: str | None = None
    stale_data: bool = False
    trace: list[MonitorTraceItem] = Field(default_factory=list)
    created_at: str


class MonitorCheck(Schema):
    monitor: MonitorView
    entry: Message | None = Field(
        default=None,
        description="The alert this check posted; null when the condition does not hold or it already alerted today.",
    )


MAX_MCP_SERVERS = 10


def mcp_view(record):
    return {
        "id": record["id"],
        "name": record["name"],
        "url": record["url"],
        "enabled": record.get("enabled", True),
        "has_auth": bool(record.get("auth_token")),
        "status": record.get("status", "untested"),
        "tools": [
            {"name": t["name"], "description": t.get("description", "")}
            for t in record.get("tools", [])
        ],
        "last_checked_at": record.get("last_checked_at"),
        "last_error": record.get("last_error"),
    }


def install(app, store, jobs, owner):
    def get_selection(user):
        try:
            return Selection.model_validate(
                {
                    k: v
                    for k, v in store.get(
                        "selection", timeline.stable_key(user, "selection"), user
                    ).items()
                    if k != "id"
                }
            )
        except KeyError:
            return Selection()

    @app.get("/api/v1/companion/context", response_model=Selection)
    def selection(user=Depends(owner)):
        return get_selection(user)

    @app.put("/api/v1/companion/context", response_model=Selection)
    def select_context(body: Selection, user=Depends(owner)):
        updates = body.model_dump(exclude_unset=True)
        for field, kind in (("portfolio_id", "portfolio"), ("dataset_id", "dataset")):
            if updates.get(field):
                store.get(kind, updates[field], user)
        ident = timeline.stable_key(user, "selection")
        store.create_once("selection", user, Selection().model_dump(), ident)
        with store.edit("selection", ident, user) as saved:
            saved.update(updates)
            return Selection(**saved)

    @app.get("/api/v1/companion/timeline", response_model=History)
    def history(
        before: int | None = Query(None, gt=0),
        limit: int = Query(40, ge=1, le=100),
        after: int | None = Query(None, ge=0),
        user=Depends(owner),
    ):
        timeline.import_history(store, user)
        return timeline.page(store, user, before, limit, after)

    @app.post("/api/v1/companion/messages", response_model=JobView)
    def send(body: Turn, user=Depends(owner)):
        timeline.import_history(store, user)
        job_id = timeline.stable_key(user, "chat", body.turn_id)
        arguments = body.model_dump(mode="json")
        try:
            existing = store.get("job", job_id, user)
        except KeyError:
            existing = None
        if existing is not None:
            if any(
                existing["arguments"].get(k) != arguments[k]
                for k in body.model_fields_set
            ):
                raise ValueError(
                    "This request ID is already associated with another action"
                )
            return existing
        defaults = get_selection(user)
        for field in ("portfolio_id", "dataset_id", "use_rag"):
            if field not in body.model_fields_set:
                arguments[field] = getattr(defaults, field)
        for field, kind in (("portfolio_id", "portfolio"), ("dataset_id", "dataset")):
            if arguments[field]:
                store.get(kind, arguments[field], user)
        return jobs.submit("chat", arguments, user, identifier=job_id)

    @app.get("/api/v1/companion/memory", response_model=list[SavedPreference])
    def memory(user=Depends(owner)):
        return store.list("preference", user)

    @app.put("/api/v1/companion/memory", response_model=SavedPreference)
    def remember(body: Preference, user=Depends(owner)):
        value = {"name": body.name.strip(), "value": body.value.strip()}
        if not all(value.values()):
            raise ValueError("Enter a preference name and value")
        ident = timeline.stable_key(user, "preference", value["name"].casefold())
        saved, created = store.create_once("preference", user, value, ident)
        if not created:
            with store.edit("preference", ident, user) as old:
                old.update(value)
        return {"id": saved["id"], **value}

    @app.delete("/api/v1/companion/memory/{identifier}")
    def forget(identifier: str, user=Depends(owner)):
        store.delete("preference", identifier, user)
        return {"removed": True}

    @app.get("/api/v1/companion/watches", response_model=list[SavedWatch])
    def watches(user=Depends(owner)):
        return store.list("watch", user)

    @app.post("/api/v1/companion/watches", response_model=SavedWatch)
    def watch(body: Watch, user=Depends(owner)):
        return store.create(
            "watch",
            user,
            {
                **body.model_dump(),
                "status": "Waiting for market data",
                "revision": uuid4().hex,
                "started_at": now(),
            },
        )

    @app.put("/api/v1/companion/watches/{identifier}", response_model=SavedWatch)
    def update_watch(identifier: str, body: Watch, user=Depends(owner)):
        with store.edit("watch", identifier, user) as value:
            value.clear()
            value.update(
                **body.model_dump(),
                status="Waiting for market data" if body.enabled else "Paused",
                revision=uuid4().hex,
                started_at=now(),
            )
        return store.get("watch", identifier, user)

    @app.get("/api/v1/companion/settings", response_model=CompanionSettings)
    def companion_settings(user=Depends(owner)):
        return routine_settings.load(store, user)

    @app.put("/api/v1/companion/settings", response_model=CompanionSettings)
    def update_companion_settings(body: CompanionSettingsUpdate, user=Depends(owner)):
        return routine_settings.update(
            store, user, body.model_dump(exclude_unset=True)
        )

    @app.get("/api/v1/companion/routines", response_model=list[RoutineInfo])
    def routine_list(user=Depends(owner)):
        return routines.listing(store, user)

    @app.post("/api/v1/companion/routines/{routine_id}/run", response_model=RoutineRun)
    def run_routine(routine_id: RoutineId, user=Depends(owner)):
        return routines.run_now(store, user, routine_id)

    @app.get("/api/v1/companion/inbox", response_model=Inbox)
    def inbox(user=Depends(owner)):
        return routines.inbox(store, user)

    @app.post("/api/v1/companion/inbox/seen", response_model=Inbox)
    def inbox_seen(body: Seen, user=Depends(owner)):
        return routines.mark_seen(store, user, body.entry_id)

    @app.get("/api/v1/companion/ideas", response_model=ResearchIdeas)
    def research_ideas(user=Depends(owner)):
        datasets, held, watch = routines.ideas_inputs(store, user)
        return screener.screen_research_ideas(datasets, held, watch)

    @app.get("/api/v1/companion/proposals", response_model=list[ProposalView])
    def proposal_list(status: ProposalStatus | None = None, user=Depends(owner)):
        return proposals.list_proposals(store, user, status)

    @app.post("/api/v1/companion/proposals", response_model=ProposalView)
    def proposal_create(body: ProposalCreate, user=Depends(owner)):
        return proposals.create_proposal(
            store,
            user,
            body.action_type,
            body.title,
            body.summary,
            body.arguments,
            body.source_entry_id,
        )

    @app.post("/api/v1/companion/proposals/{identifier}/approve", response_model=ProposalView)
    def proposal_approve(identifier: str, user=Depends(owner)):
        return proposals.approve_proposal(store, jobs, user, identifier)

    @app.post("/api/v1/companion/proposals/{identifier}/dismiss", response_model=ProposalView)
    def proposal_dismiss(identifier: str, user=Depends(owner)):
        return proposals.dismiss_proposal(store, user, identifier)

    @app.get("/api/v1/companion/monitors", response_model=list[MonitorView])
    def monitor_list(user=Depends(owner)):
        return monitors.list_monitors(store, user)

    @app.post("/api/v1/companion/monitors", response_model=MonitorView)
    def monitor_create(body: MonitorCreate, user=Depends(owner)):
        return monitors.create_monitor(
            store,
            user,
            body.name,
            body.kind,
            body.dataset_id,
            body.threshold,
            body.symbols,
            body.enabled,
            portfolio_id=body.portfolio_id,
            schedule_minutes=body.schedule_minutes,
            cooldown_minutes=body.cooldown_minutes,
            notify_mode=body.notify_mode,
            respect_quiet_hours=body.respect_quiet_hours,
        )

    @app.put("/api/v1/companion/monitors/{identifier}", response_model=MonitorView)
    def monitor_update(identifier: str, body: MonitorUpdate, user=Depends(owner)):
        updates = body.model_dump(exclude_unset=True)
        # An explicit null for a required setting means "leave it", except symbols/dataset_id on job_watcher.
        updates = {k: v for k, v in updates.items() if v is not None or k in ("symbols", "dataset_id")}
        return monitors.update_monitor(store, user, identifier, updates)

    @app.delete("/api/v1/companion/monitors/{identifier}")
    def monitor_delete(identifier: str, user=Depends(owner)):
        monitors.delete_monitor(store, user, identifier)
        return {"removed": True}

    @app.post("/api/v1/companion/monitors/{identifier}/check", response_model=MonitorCheck)
    def monitor_check(identifier: str, user=Depends(owner)):
        monitor = store.get("monitor", identifier, user)
        at = datetime.now(timezone.utc)
        try:
            entry = monitors.evaluate_monitor(store, user, monitor, at, manual=True)
        except ValueError as exc:
            with store.edit("monitor", identifier, user) as saved:
                saved.update(status="Unavailable", last_checked_at=at.isoformat(), last_error=str(exc)[:300])
            raise
        return {"monitor": monitors._normalize(store.get("monitor", identifier, user)), "entry": entry}

    @app.get("/api/v1/companion/mcp", response_model=list[McpServerView])
    def mcp_servers(user=Depends(owner)):
        return [mcp_view(r) for r in store.list("mcp_server", user)]

    @app.post("/api/v1/companion/mcp", response_model=McpServerView)
    def add_mcp_server(body: McpServerCreate, user=Depends(owner)):
        if len(store.list("mcp_server", user)) >= MAX_MCP_SERVERS:
            raise ValueError(f"Connect at most {MAX_MCP_SERVERS} MCP servers")
        record = {
            "name": body.name.strip(),
            "url": mcp_client.validate_url(body.url),
            "enabled": body.enabled,
            "auth_token": body.auth_token or None,
            "status": "untested",
            "tools": [],
            "last_checked_at": None,
            "last_error": None,
        }
        if not record["name"]:
            raise ValueError("Enter a name for the MCP server")
        return mcp_view(store.create("mcp_server", user, record))

    @app.put("/api/v1/companion/mcp/{identifier}", response_model=McpServerView)
    def update_mcp_server(identifier: str, body: McpServerUpdate, user=Depends(owner)):
        changes = body.model_dump(exclude_unset=True)
        with store.edit("mcp_server", identifier, user) as value:
            if changes.get("name") is not None:
                value["name"] = changes["name"].strip()
                if not value["name"]:
                    raise ValueError("Enter a name for the MCP server")
            if changes.get("url") is not None:
                url = mcp_client.validate_url(changes["url"])
                if url != value["url"]:  # A new address needs a new test.
                    value.update(url=url, status="untested", tools=[], last_checked_at=None, last_error=None)
            if changes.get("enabled") is not None:
                value["enabled"] = changes["enabled"]
            if "auth_token" in changes and changes["auth_token"] is not None:
                value["auth_token"] = changes["auth_token"] or None
            saved = dict(value, id=identifier)
        return mcp_view(saved)

    @app.delete("/api/v1/companion/mcp/{identifier}")
    def delete_mcp_server(identifier: str, user=Depends(owner)):
        store.delete("mcp_server", identifier, user)
        return {"removed": True}

    @app.post("/api/v1/companion/mcp/{identifier}/test", response_model=McpServerView)
    def test_mcp_server(identifier: str, user=Depends(owner)):
        record = store.get("mcp_server", identifier, user)
        try:
            tools, error = mcp_client.discover(record["url"], record.get("auth_token")), None
        except mcp_client.McpError as exc:
            tools, error = [], str(exc)[:300]
        # A URL stored before validation tightened is refused here, not fetched (ValueError -> 422).
        with store.edit("mcp_server", identifier, user) as value:
            value.update(
                status="error" if error else "connected",
                tools=tools,
                last_checked_at=now(),
                last_error=error,
            )
            saved = dict(value, id=identifier)
        return mcp_view(saved)

    @app.get("/api/v1/companion/evidence/{kind}/{identifier}")
    def evidence(
        kind: Literal[
            "report", "backtest", "dataset", "document", "portfolio", "entry"
        ],
        identifier: str,
        user=Depends(owner),
    ):
        if kind == "entry":
            if not identifier.isdecimal():
                raise ValueError("Invalid message number")
            with store.sessions() as session:
                row = session.get(timeline.Entry, int(identifier))
                if row is None or row.owner != user:
                    raise KeyError("Message not found")
                return timeline.serialize(row)
        return store.get(kind, identifier, user)
