from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4

import pytest

from quantara.db import Store


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="PostgreSQL integration URL not configured",
)
def test_postgres_migrations_ownership_and_locked_updates():
    store = Store(os.environ["TEST_POSTGRES_URL"])
    owner = "test-" + str(uuid4())
    record = store.create("counter", owner, {"value": 0})

    def increment():
        independent = Store(os.environ["TEST_POSTGRES_URL"])
        with independent.edit("counter", record["id"], owner) as saved:
            saved["value"] += 1
        independent.engine.dispose()

    try:
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(lambda _: increment(), range(12)))
        assert store.get("counter", record["id"], owner)["value"] == 12
        with pytest.raises(KeyError):
            store.get("counter", record["id"], "different-owner")
    finally:
        store.delete("counter", record["id"], owner)
        store.engine.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="PostgreSQL integration URL not configured",
)
def test_duplicate_companion_turns_across_workers(monkeypatch):
    from quantara.jobs import Jobs
    from quantara import timeline

    url = os.environ["TEST_POSTGRES_URL"]
    owner = "test-" + uuid4().hex
    store = Store(url)
    queued = []

    def submit(_):
        independent = Store(url)
        jobs = Jobs(
            independent, lambda *_: {"content": "Saved once", "role": "assistant"}
        )
        monkeypatch.setattr(jobs, "dispatch", lambda ident, *_: queued.append(ident))
        try:
            return jobs.submit(
                "chat", {"message": "A study", "turn_id": "shared_turn"}, owner
            )["id"]
        finally:
            jobs.close()
            independent.engine.dispose()

    with ThreadPoolExecutor(max_workers=3) as workers:
        ids = list(workers.map(submit, range(3)))
    assert ids == [queued[0]] * 3 and len(queued) == 1
    runner = Jobs(store, lambda *_: {"content": "Saved once", "role": "assistant"})
    try:
        runner.execute(ids[0], owner)
        assert len(timeline.page(store, owner)["entries"]) == 2
        assert not timeline.page(store, owner + "other")["entries"]
        assert timeline.recall(store, owner, "study", "ask:shared_turn") == ([], [])
        with store.sessions.begin() as session:
            timeline.append(session, owner, "alert", "watch", "A price alert")
            timeline.append(session, owner, "ask:recap-a", "user", "Catch me up")
        recap = timeline.catch_up(store, owner, "recap-a")
        assert "1 price alert" in recap["content"]
        with store.sessions.begin() as session:
            timeline.append(
                session,
                owner,
                "reply-a",
                "assistant",
                recap["content"],
                {"catch_up_through": recap["catch_up_through"]},
            )
            timeline.append(session, owner, "ask:recap-b", "user", "Catch me up")
        assert (
            "no new price alerts"
            in timeline.catch_up(store, owner, "recap-b")["content"]
        )
    finally:
        runner.close()
        with store.sessions.begin() as session:
            from sqlalchemy import delete

            session.execute(delete(timeline.Entry).where(timeline.Entry.owner == owner))
        store.delete("job", ids[0], owner)
        store.engine.dispose()
