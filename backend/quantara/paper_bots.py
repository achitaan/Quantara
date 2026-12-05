"""Calendar-gated, idempotent scheduling for forward paper accounts.

One scheduling path serves both the native 60-second loop and the Celery beat task, so an
account is polled only when a new completed bar can exist, and two overlapping ticks (or two
schedulers) submit the same stable job. This module never imports a broker SDK or Plaid.
"""

from datetime import datetime, timedelta, timezone
import logging

import pandas as pd

from . import market
from .timeline import stable_key

log = logging.getLogger(__name__)

# The latest ``applied_jobs`` ids kept on an account for idempotent replays.
MAX_APPLIED_JOBS = 200
# Providers publish a completed bar a little after its interval ends.
PUBLICATION_GRACE = timedelta(minutes=2)
# While a lagging provider has not yet published the expected bar, retry at most this often.
RETRY_INTERVAL = "5m"

_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60}


def _utc(at):
    if at.tzinfo is None:
        return at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc)


def _parse(value):
    if not value:
        return None
    try:
        return _utc(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def poll_bucket(interval: str, at: datetime) -> str:
    """The canonical poll bucket of ``at`` (UTC) for a dataset interval.

    Daily datasets use the UTC date; intraday intervals use the start of the interval-sized
    bucket. Equal buckets give equal ``jobs.submit`` arguments across overlapping ticks.
    """
    at = _utc(at)
    if interval == "1d":
        return at.date().isoformat()
    minutes = _MINUTES.get(interval)
    if minutes is None:
        raise ValueError(f"Unsupported dataset interval: {interval}")
    if minutes >= 60:
        floored = at.replace(minute=0, second=0, microsecond=0)
    else:
        floored = at.replace(
            minute=at.minute - at.minute % minutes, second=0, microsecond=0
        )
    return floored.strftime("%Y-%m-%dT%H:%M")


def _pace(interval):
    return RETRY_INTERVAL if interval == "1d" else interval


def latest_expected_bar(interval: str, at: datetime):
    """Start of the newest regular-session bar that is complete and published by ``at``."""
    cal = market.calendar()
    reference = pd.Timestamp(_utc(at)) - pd.Timedelta(PUBLICATION_GRACE)
    if interval == "1d":
        close = cal.previous_close(reference + pd.Timedelta(minutes=1))
        return pd.Timestamp(close.date(), tz="UTC")
    minutes = _MINUTES[interval]
    span = pd.Timedelta(minutes=minutes)
    candidate = (reference - span).floor(f"{minutes}min")
    if cal.is_open_on_minute(candidate):
        return candidate
    close = cal.previous_close(candidate + pd.Timedelta(minutes=1))
    return (close - span).floor(f"{minutes}min")


def is_poll_due(account: dict, dataset_interval: str, at: datetime) -> bool:
    """True when a running forward account could have a completed bar it has not yet seen."""
    if account.get("status") != "running" or account.get("mode") != "forward":
        return False
    at = _utc(at)
    expected = latest_expected_bar(dataset_interval, at)
    last = _parse(
        account.get("last_feed_timestamp")
        or (account.get("state") or {}).get("last_timestamp")
    )
    if last is not None:
        seen = pd.Timestamp(last)
        if dataset_interval == "1d":
            if seen.date() >= expected.date():
                return False
        elif seen >= expected:
            return False
    polled = _parse(account.get("polled_at"))
    if polled is not None:
        pace = _pace(dataset_interval)
        # A poll already ran in this window: wait for the next one (also throttles a lagging
        # or failing feed, whether or not the account is flagged stale).
        if poll_bucket(pace, polled) == poll_bucket(pace, at):
            return False
    return True


def _as_of(account, interval, at):
    """The submit bucket: canonical, or a short retry bucket once this one already polled."""
    bucket = poll_bucket(interval, at)
    polled = _parse(account.get("polled_at"))
    if polled is not None and poll_bucket(interval, polled) == bucket:
        return poll_bucket(_pace(interval), at)
    return bucket


def tick(store, jobs, at=None) -> int:
    """Submit one stable ``paper_poll`` job for every forward account that is due.

    Idempotent: the job id is derived from owner, account and bucket, so calling this twice in
    the same bucket (or from two schedulers) creates a single job. Returns the number of due
    accounts submitted. A failing account is logged and skipped.
    """
    at = _utc(at or datetime.now(timezone.utc))
    submitted = 0
    for user in store.list("user", "system"):
        owner = user["username"]
        try:
            accounts = store.list("paper", owner)
        except Exception:
            log.exception("Could not list paper accounts for one owner")
            continue
        for account in accounts:
            if account.get("status") != "running" or account.get("mode") != "forward":
                continue
            try:
                interval = store.get("dataset", account["config"]["dataset_id"], owner)[
                    "interval"
                ]
                if not is_poll_due(account, interval, at):
                    continue
                bucket = _as_of(account, interval, at)
                job_id = stable_key(owner, "paper_poll", account["id"], bucket)
                try:
                    existing = store.get("job", job_id, owner)
                except KeyError:
                    existing = None
                if existing and existing.get("status") == "failed":
                    retry_bucket = poll_bucket(_pace(interval), at)
                    if retry_bucket != bucket:
                        bucket = retry_bucket
                        job_id = stable_key(owner, "paper_poll", account["id"], bucket)
                jobs.submit(
                    "paper_poll",
                    {"paper_id": account["id"], "as_of": bucket},
                    owner,
                    identifier=job_id,
                )
                submitted += 1
            except ValueError:
                log.exception("Stable paper poll id collided with another action")
            except Exception:
                log.exception("Could not schedule a paper poll")
    return submitted
