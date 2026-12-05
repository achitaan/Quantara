from celery import Celery

from .config import settings
from .db import Store
from .jobs import Jobs
from .service import Services

celery_app = Celery("quantara", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={"companion-watches": {"task": "quantara.watch_market", "schedule": 60.0}, "forward-paper": {"task": "quantara.poll_paper", "schedule": 60.0}},
)


@celery_app.task(name="quantara.execute")
def execute(identifier, owner):
    store = Store(settings.database_url)
    services = Services(store, settings)
    jobs = Jobs(store, services.execute, "celery", settings.redis_url)
    services.attach_jobs(jobs)
    try:
        jobs.execute(identifier, owner)
    finally:
        jobs.close()
        store.engine.dispose()


@celery_app.task(name="quantara.poll_paper")
def poll_paper():
    from . import paper_bots

    store = Store(settings.database_url)
    services = Services(store, settings)
    jobs = Jobs(store, services.execute, "celery", settings.redis_url)
    services.attach_jobs(jobs)
    try:
        for user in store.list("user", "system"):
            jobs.recover_stale(user["username"])
        # The same calendar-gated, stable-key scheduling path as the native loop.
        paper_bots.tick(store, jobs)
    finally:
        jobs.close()
        store.engine.dispose()


@celery_app.task(name="quantara.watch_market")
def watch_market():
    from .watches import tick
    store = Store(settings.database_url)
    try:
        tick(store)
    finally:
        store.engine.dispose()
