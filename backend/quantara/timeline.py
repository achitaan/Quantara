"""Durable owner-scoped chat entries, legacy import and bounded evidence recall."""

from datetime import datetime, timezone
from hashlib import sha256
from math import isfinite
import re

from sqlalchemy import text as sql_text
from sqlalchemy.orm import aliased
from sqlalchemy import (
    JSON,
    Column,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    or_,
    select,
    func,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import Base

# How the catch-up recap names the companion's own routine posts.
ROUTINE_LABELS = {
    "morning_brief": ("morning brief", "morning briefs"),
    "closing_brief": ("closing brief", "closing briefs"),
    "portfolio_check": ("portfolio check", "portfolio checks"),
    "cash_flow": ("cash-flow notice", "cash-flow notices"),
    "weekly_review": ("weekly review", "weekly reviews"),
    "follow_up": ("follow-up", "follow-ups"),
    "research_ideas": ("research idea", "research ideas"),
}


class Entry(Base):
    __tablename__ = "companion_entries"
    id = Column(Integer, primary_key=True)
    owner = Column(String(100), nullable=False)
    key = Column(String(120), nullable=False)
    role = Column(String(16), nullable=False)
    content = Column(Text, nullable=False)
    meta = Column(JSON, nullable=False)
    created_at = Column(String(40), nullable=False)
    __table_args__ = (
        UniqueConstraint("owner", "key"),
        Index("ix_companion_owner_id", "owner", "id"),
    )


def stable_key(*parts):
    return sha256("\x00".join(parts).encode()).hexdigest()


def insert_once(session, table, values, keys):
    factory = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
    stmt = factory(table).values(**values).on_conflict_do_nothing(index_elements=keys)
    primary_key = next(iter(table.__table__.primary_key.columns))
    return session.execute(stmt.returning(primary_key)).first() is not None


def append(session, owner, key, role, content, meta=None, at=None):
    # Cursor order must also be commit order for an owner across PostgreSQL workers.
    if session.bind.dialect.name == "postgresql":
        session.execute(
            sql_text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 8726))"),
            {"owner": owner},
        )
    return insert_once(
        session,
        Entry,
        dict(
            owner=owner,
            key=key,
            role=role,
            content=content,
            meta=meta or {},
            created_at=at or datetime.now(timezone.utc).isoformat(),
        ),
        ["owner", "key"],
    )


def legacy_entry(session, owner, conversation, index, message):
    meta = {k: v for k, v in message.items() if k not in ("role", "content")}
    meta.update(
        legacy_id=conversation["id"],
        legacy_title=conversation.get("title", "Earlier research"),
    )
    append(
        session,
        owner,
        f"legacy:{conversation['id']}:{index}",
        message["role"],
        message["content"],
        meta,
        message.get("created_at") or conversation.get("created_at"),
    )


def import_history(store, owner):
    from .db import Record, now

    marker = "import:" + stable_key(owner)
    with store.lock, store.sessions.begin() as session:
        if session.get(Record, marker):
            return
        if not insert_once(
            session,
            Record,
            dict(
                id=marker,
                kind="timeline_import",
                owner=owner,
                payload={},
                version=1,
                created_at=now(),
            ),
            ["id"],
        ):
            return
        records = session.scalars(
            select(Record)
            .where(Record.owner == owner, Record.kind == "conversation")
            .order_by(Record.created_at, Record.id)
        )
        for row in records:
            conversation = {**row.payload, "id": row.id, "created_at": row.created_at}
            for i, message in enumerate(row.payload.get("messages", [])):
                legacy_entry(session, owner, conversation, i, message)


def serialize(row):
    return {
        "id": row.id,
        "key": row.key,
        "role": row.role,
        "content": row.content,
        "created_at": row.created_at,
        "meta": row.meta,
    }


def page(store, owner, before=None, limit=40, after=None):
    with store.sessions() as session:
        query = select(Entry).where(Entry.owner == owner)
        if after is not None:
            more = session.scalars(
                query.where(Entry.id > after).order_by(Entry.id).limit(limit)
            )
            return {"entries": [serialize(r) for r in more], "before": None}
        if before is not None:
            query = query.where(Entry.id < before)
        entries = list(
            session.scalars(query.order_by(Entry.id.desc()).limit(limit + 1))
        )
        return {
            "entries": [serialize(r) for r in reversed(entries[:limit])],
            "before": entries[limit - 1].id if len(entries) > limit else None,
        }


def memory_command(role, content, meta):
    return meta.get("memory_command") or (
        role == "user" and re.match(r"^(remember|forget)\s+", content, re.I)
    )


def catch_up(store, owner, turn_id):
    """Summarize saved activity through this request, using prior delivered recaps as the cursor."""
    from .db import Record

    roles = {
        "watch": ("price alert", "price alerts"),
        "brief": ("closing brief", "closing briefs"),
        "action": ("completed tool run", "completed tool runs"),
    }
    with store.sessions() as session:
        owned = Entry.owner == owner
        cutoff = session.scalar(
            select(Entry.id).where(owned, Entry.key == "ask:" + turn_id)
        )
        if cutoff is None:
            cutoff = session.scalar(select(func.max(Entry.id)).where(owned)) or 0
        watermark = Entry.meta["catch_up_through"].as_integer()
        previous = session.scalar(
            select(func.max(watermark)).where(
                owned, Entry.role == "assistant", watermark <= cutoff
            )
        )
        routine = Entry.meta["routine"].as_string()
        scope = (
            owned,
            Entry.id > (previous or 0),
            Entry.id <= cutoff,
            or_(Entry.role.in_(roles), routine.is_not(None)),
        )
        # Proactive routine posts are counted under their own names; plain price alerts,
        # briefs and tool runs under their roles.
        counted = {}
        for role, name, count in session.execute(
            select(Entry.role, routine, func.count(Entry.id))
            .where(*scope)
            .group_by(Entry.role, routine)
        ).all():
            category = name if name else ("closing_brief" if role == "brief" else role)
            counted[category] = counted.get(category, 0) + count
        names = {"watch": roles["watch"], **ROUTINE_LABELS, "action": roles["action"]}
        for category in counted:
            names.setdefault(category, (category.replace("_", " "),) * 2)
        order = [c for c in names if c in counted]
        totals = counted
        highlights = list(
            session.scalars(
                select(Entry).where(*scope).order_by(Entry.id.desc()).limit(4)
            )
        )
        questions = session.scalars(
            select(Entry)
            .where(owned, Entry.role == "user", Entry.id < cutoff)
            .order_by(Entry.id.desc())
            .limit(40)
        )
        question = next(
            (
                q
                for q in questions
                if not memory_command(q.role, q.content, q.meta)
                and re.match(
                    r"^(why|how|compare|explain|analy[sz]e|what (?:drove|changed in|was the|is the))\b",
                    q.content,
                    re.I,
                )
            ),
            None,
        )
        symbol = Record.payload["symbol"].as_string()
        symbols = list(
            session.scalars(
                select(symbol)
                .where(
                    Record.owner == owner,
                    Record.kind == "watch",
                    Record.payload["enabled"].as_boolean().is_(True),
                )
                .distinct()
                .order_by(symbol)
                .limit(6)
            )
        )

        def excerpt(entry):
            cleaned = " ".join(
                re.sub(
                    r"\[(?:report|entry|dataset|portfolio|backtest|doc):[^\]]+\]",
                    "",
                    entry.content,
                ).split()
            )
            snippet = (
                cleaned
                if len(cleaned) <= 220
                else cleaned[:217].rsplit(" ", 1)[0] + "â€¦"
            )
            return re.sub(r"([\\*_\[\]`<>])", r"\\\1", snippet)

        if totals:
            counts = [
                f"{totals[category]} {names[category][totals[category] != 1]}"
                for category in order
            ]
            period = (
                "Since your last catch-up"
                if previous is not None
                else "In your research history"
            )
            paragraphs = [period + ", you have " + ", ".join(counts) + "."]
            bullets = []
            for item in highlights:
                detail = excerpt(item)
                if item.role == "action" and item.meta.get("operation") == "backtest":
                    # Read the saved experiment rather than calculating a return from chat text.
                    saved = session.scalar(
                        select(Record.payload).where(
                            Record.owner == owner,
                            Record.kind == "backtest",
                            Record.id == item.meta.get("artifact_id"),
                        )
                    )
                    if saved and saved.get("engine_version") == 2:
                        total_return = (saved.get("metrics") or {}).get("total_return")
                        if isinstance(total_return, (float, int)) and isfinite(
                            total_return
                        ):
                            detail += f" Simulated return {total_return:+.2%}."
                at = str(item.meta.get("observed_at") or item.created_at)[:10]
                bullets.append(f"- {at} Â· {detail} [entry:{item.id}]")
            if sum(totals.values()) > len(highlights):
                paragraphs.append("Your four most recent updates")
            paragraphs.append("\n".join(bullets))
        elif previous is not None:
            paragraphs = [
                "There are no new price alerts, briefs, routine notes, or completed tool runs since your last catch-up."
            ]
        else:
            paragraphs = [
                "Your research history has no price alerts, briefs, routine notes, or completed tool runs yet."
            ]
        if question:
            paragraphs.append(
                f"Earlier you asked â€œ{excerpt(question)}â€ [entry:{question.id}]"
            )
        if symbols:
            paragraphs.append(
                "Watches enabled for "
                + ", ".join(symbols[:5])
                + (" and others." if len(symbols) > 5 else ".")
            )
        return {"content": "\n\n".join(paragraphs), "catch_up_through": cutoff}


def summarize_history(store, owner, before, words):
    """Save incremental extractive summaries with original entry IDs. Raw rows stay intact."""
    from .db import Record, now

    with store.lock, store.sessions.begin() as session:
        summaries = select(Record).where(
            Record.owner == owner, Record.kind == "chat_summary"
        )
        last = session.scalar(
            summaries.order_by(Record.payload["through"].as_integer().desc()).limit(1)
        )
        through = last.payload["through"] if last else 0
        batch = list(
            session.scalars(
                select(Entry)
                .where(Entry.owner == owner, Entry.id > through, Entry.id < before)
                .order_by(Entry.id)
                .limit(256)
            )
        )
        for start in range(0, len(batch) - 15, 16):
            group = batch[start : start + 16]
            extracts = []
            for row in group:
                if memory_command(row.role, row.content, row.meta):
                    continue
                first_line = " ".join(row.content.split())[:150]
                if first_line:
                    extracts.append(f"[entry:{row.id}] {first_line}")
            content = "\n".join(extracts)
            ident = stable_key(owner, "chat_summary", str(group[-1].id))
            insert_once(
                session,
                Record,
                dict(
                    id=ident,
                    owner=owner,
                    kind="chat_summary",
                    version=1,
                    created_at=now(),
                    payload={"through": group[-1].id, "content": content},
                ),
                ["id"],
            )
        from sqlalchemy import case

        score = sum(
            case(
                (
                    func.lower(Record.payload["content"].as_string()).contains(
                        w, autoescape=True
                    ),
                    1,
                ),
                else_=0,
            )
            for w in words
        )
        ranking = [score.desc()] if words else []
        rows = session.scalars(
            summaries.where(Record.payload["through"].as_integer() < before)
            .order_by(*ranking, Record.payload["through"].as_integer().desc())
            .limit(2)
        )
        return [
            {
                "id": r.payload["through"],
                "role": "assistant",
                "content": r.payload["content"],
                "meta": {"summary": True},
            }
            for r in rows
            if r.payload["content"]
        ]


def recall(store, owner, query, turn_key):
    """Retrieve exact older passages independently of recent-turn coverage."""
    words = list(dict.fromkeys(re.findall(r"[a-zA-Z0-9.-]{3,}", query.lower())))
    stop = {
        "the",
        "and",
        "that",
        "what",
        "with",
        "did",
        "for",
        "was",
        "our",
        "from",
        "this",
        "which",
    }
    words = [word for word in words if word not in stop][:12]
    with store.sessions() as session:
        cutoff = session.scalar(
            select(Entry.id).where(Entry.owner == owner, Entry.key == turn_key)
        )
        stmt = select(Entry).where(Entry.owner == owner)
        if cutoff is not None:
            prior = aliased(Entry)
            prior_turns = select(prior.key).where(
                prior.owner == owner, prior.role == "user", prior.id < cutoff
            )
            stmt = stmt.where(
                (Entry.id < cutoff)
                | (
                    (Entry.role == "assistant")
                    & Entry.meta["reply_to"].as_string().in_(prior_turns)
                )
            )
        recent = list(
            reversed(session.scalars(stmt.order_by(Entry.id.desc()).limit(40)).all())
        )
        older = []
        if words and recent:
            matches = [
                func.lower(Entry.content).contains(w, autoescape=True) for w in words
            ]
            from sqlalchemy import case

            score = sum(case((m, 1), else_=0) for m in matches)
            older = session.scalars(
                stmt.where(Entry.id < recent[0].id, score > 0)
                .order_by(score.desc(), Entry.id.desc())
                .limit(8)
            ).all()
        linked = []
        for row in older:
            if row.role == "user" and row.meta.get("job_id"):
                reply = session.scalar(
                    select(Entry).where(
                        Entry.owner == owner, Entry.key == "reply:" + row.meta["job_id"]
                    )
                )
                if reply is not None and reply not in older:
                    linked.append(reply)
        prior = [
            serialize(r)
            for r in [*older, *linked]
            if not memory_command(r.role, r.content, r.meta)
        ]
        tail = [
            serialize(r)
            for r in recent
            if not memory_command(r.role, r.content, r.meta)
        ]
        boundary = recent[0].id if len(recent) == 40 else None
    if boundary is not None:
        prior.extend(summarize_history(store, owner, boundary, words))
    return prior, tail


def token_estimate(value):
    # UTF-8 bytes give an upper bound for byte-backed tokens, including non-Latin text.
    return len(value.encode("utf-8")) + 8


def history_messages(older, recent, budget, measure=token_estimate):
    """Retain whole recent messages and source-linked extracts from earlier turns."""
    selected = []
    old_limit = budget // 3
    for entry in older:
        excerpt = entry["content"][:650]
        message = f"Earlier entry {entry.get('id', '')}: {excerpt}"
        cost = measure(message)
        if cost <= old_limit:
            selected.append({"role": "assistant", "content": message})
            old_limit -= cost
            budget -= cost
    tail = []
    for entry in reversed(recent):
        content = entry["content"]
        cost = measure(content)
        if cost > budget:
            continue
        role = "user" if entry["role"] == "user" else "assistant"
        tail.append({"role": role, "content": content})
        budget -= cost
    return selected + list(reversed(tail))
