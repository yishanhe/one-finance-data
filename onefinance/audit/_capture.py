"""Request-local cache observations, independent of persistent audit logging."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CacheActivity:
    requests: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def metadata(self) -> dict[str, Any]:
        requests = list(self.requests.values())
        statuses = {request["status"] for request in requests}
        hits = {"exact", "range_reuse", "compatible_quote"}
        cache_hit = bool(statuses) and statuses <= hits
        if len(statuses) == 1:
            status = next(iter(statuses))
        elif cache_hit:
            status = "hit"
        elif statuses & hits:
            status = "partial"
        else:
            status = "mixed" if statuses else "unknown"
        return {"cache_hit": cache_hit, "cache_status": status, "cache_requests": requests}


_activity: ContextVar[CacheActivity | None] = ContextVar("cache_activity", default=None)


@contextmanager
def capture_cache_activity() -> Iterator[CacheActivity]:
    """Observe only calls made inside this scope, including derived endpoints."""
    activity = CacheActivity()
    token = _activity.set(activity)
    try:
        yield activity
    finally:
        _activity.reset(token)


def observe_cache_activity(request_id: str, endpoint: str, status: str, reason: str | None) -> None:
    activity = _activity.get()
    if activity is None:
        return
    if status == "cache_hit":
        outcome = reason or "exact"
    elif status == "cache_lookup":
        outcome = "miss" if reason == "absent_or_expired" else reason or "miss"
    elif status == "stale":
        outcome = "stale"
    elif status == "request_complete" and request_id not in activity.requests:
        outcome = "unknown"
    else:
        return
    activity.requests[request_id] = {"endpoint": endpoint, "status": outcome}
