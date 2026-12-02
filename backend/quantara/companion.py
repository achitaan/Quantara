"""The single-chat workspace HTTP contract."""

from typing import Literal
from uuid import uuid4

from fastapi import Depends, Query
from pydantic import ConfigDict, Field

from . import timeline
from .db import now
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
