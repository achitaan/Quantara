"""Optional job snapshots; ordinary two-argument progress callbacks still work.

Also a small in-process metrics recorder: named timing spans kept in bounded ring buffers
and an asyncio event-loop lag watchdog. Nothing here leaves the process, holds request
data or needs a dependency; `snapshot_metrics()` is what `GET /api/v1/telemetry` returns.
"""

import asyncio
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import math
from threading import Lock
from time import perf_counter


def publish(progress, details):
    callback = getattr(progress, "snapshot", None)
    if callback is not None:
        callback(details)


MAX_SPANS_PER_NAME = 200
MAX_RECENT_STALLS = 50
STALL_THRESHOLD_MS = 100.0

_lock = Lock()
# "category:name" -> {"durations": deque of recent ms, "count": total, "errors": total}
_spans = {}
_loop = {"samples": 0, "stalls": 0, "max_lag_ms": 0.0, "recent": deque(maxlen=MAX_RECENT_STALLS)}


def _finite(value):
    """`value` as a finite float, or None for NaN, infinities and non-numbers."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def record_span(category: str, name: str, duration_ms: float, *, ok: bool = True) -> None:
    """Record one timed operation. Counts are cumulative; timings keep the newest
    `MAX_SPANS_PER_NAME` samples per name, so memory stays bounded. A non-finite or
    non-numeric duration is ignored, so one bad sample cannot poison the percentiles."""
    duration_ms = _finite(duration_ms)
    if duration_ms is None:
        return
    key = f"{category}:{name}"
    with _lock:
        span = _spans.get(key)
        if span is None:
            span = _spans[key] = {"durations": deque(maxlen=MAX_SPANS_PER_NAME), "count": 0, "errors": 0}
        span["durations"].append(duration_ms)
        span["count"] += 1
        if not ok:
            span["errors"] += 1


@contextmanager
def span_timer(category: str, name: str):
    """Time the wrapped block; a block that raises is recorded as an error and re-raised."""
    start = perf_counter()
    exc = None
    try:
        yield
    except BaseException as error:
        exc = error
        raise
    finally:
        record_span(category, name, (perf_counter() - start) * 1000.0, ok=exc is None)


def record_loop_lag(lag_ms: float, *, stall_threshold_ms: float = STALL_THRESHOLD_MS) -> None:
    """Record how late one event-loop wake-up was; a non-finite lag is ignored."""
    lag_ms = _finite(lag_ms)
    if lag_ms is None:
        return
    lag_ms = max(0.0, lag_ms)
    with _lock:
        _loop["samples"] += 1
        _loop["max_lag_ms"] = max(_loop["max_lag_ms"], lag_ms)
        if lag_ms > stall_threshold_ms:
            _loop["stalls"] += 1
            _loop["recent"].append(
                {"at": datetime.now(timezone.utc).isoformat(), "lag_ms": round(lag_ms, 3)}
            )


def _percentile(ordered, fraction):
    """Linear interpolation between closest ranks (NumPy's default method)."""
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def snapshot_metrics() -> dict:
    """JSON-safe summary. Percentiles and `max_ms` cover the retained window of each span;
    `count` and `errors` are totals since start (or the last reset)."""
    with _lock:
        spans = {key: (sorted(span["durations"]), span["count"], span["errors"]) for key, span in _spans.items()}
        loop = {
            "samples": _loop["samples"],
            "stalls_over_100ms": _loop["stalls"],
            "max_lag_ms": round(_loop["max_lag_ms"], 3),
            "recent_stalls": list(_loop["recent"]),
        }
    return {
        "spans": {
            key: {
                "count": count,
                "errors": errors,
                "p50_ms": round(_percentile(ordered, 0.50), 3),
                "p95_ms": round(_percentile(ordered, 0.95), 3),
                "p99_ms": round(_percentile(ordered, 0.99), 3),
                "max_ms": round(ordered[-1], 3) if ordered else 0.0,
            }
            for key, (ordered, count, errors) in sorted(spans.items())
        },
        "event_loop": loop,
    }


def reset_metrics() -> None:
    with _lock:
        _spans.clear()
        _loop.update(samples=0, stalls=0, max_lag_ms=0.0)
        _loop["recent"].clear()


async def loop_lag_watchdog(
    stop_event: asyncio.Event,
    *,
    interval_s: float = 0.05,
    stall_threshold_ms: float = STALL_THRESHOLD_MS,
):
    """Sleep `interval_s` repeatedly and record how late each wake-up was. A late wake-up
    means something blocked the event loop (sync I/O or CPU work in an async handler).
    Uses `perf_counter`, since the loop clock can tick as coarsely as 15.6 ms on Windows."""
    while not stop_event.is_set():
        expected = perf_counter() + interval_s
        await asyncio.sleep(interval_s)
        record_loop_lag((perf_counter() - expected) * 1000.0, stall_threshold_ms=stall_threshold_ms)
