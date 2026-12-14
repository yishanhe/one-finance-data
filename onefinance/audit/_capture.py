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

    attempts: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    fallback_used: bool = False
    stale_age_s: float | None = None

    @property
    def metadata(self) -> dict[str, Any]:
        requests = list(self.requests.values())
        attempts = self.attempts.copy()  # Timed-out fillers may finish later.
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
        return {
            "cache_hit": cache_hit,
            "cache_status": status,
            "cache_requests": requests,
            "fallback_used": self.fallback_used,
            "providers_skipped": self.skipped.copy(),
            "provider_attempts": attempts,
            "provider_calls": len(attempts),
            **({"stale_age_s": self.stale_age_s} if "stale" in statuses else {}),
        }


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


def merge_activity(symbol: str, child: CacheActivity) -> None:
    """Combine completed per-symbol observations on the caller's thread."""
    parent = _activity.get()
    if parent is None:
        return
    parent.requests.update({key: {**req, "symbol": symbol} for key, req in child.requests.items()})
    parent.attempts.extend({**item, "symbol": symbol} for item in child.attempts.copy())
    parent.skipped.extend({**item, "symbol": symbol} for item in child.skipped.copy())
    parent.fallback_used |= child.fallback_used


def current_metadata() -> dict[str, Any]:
    activity = _activity.get()
    return activity.metadata if activity and (activity.requests or activity.attempts) else {}


def observe_skip(endpoint: str, provider: str, reason: str) -> None:
    activity = _activity.get()
    if activity is not None:
        skip = {"endpoint": endpoint, "name": provider, "reason": reason}
        if skip not in activity.skipped:
            activity.skipped.append(skip)


def observe_routing(
    request_id: str,
    endpoint: str,
    provider: str,
    status: str,
    error_code: str | None,
    reason: str | None,
    tier_position: int,
    stale_age_s: float | None,
    http_status: int | None,
) -> None:
    activity = _activity.get()
    if activity is None:
        return
    if status == "not_supported" and http_status is None:
        observe_skip(endpoint, provider, "not_supported")
    elif status == "skipped":
        message = reason or ""
        kind = (
            "cooldown"
            if "cooldown" in message
            else "plan_gated"
            if "402/403" in message
            else "not_supported"
            if "not_supported" in message
            else "skipped"
        )
        observe_skip(endpoint, provider, kind)
    elif status == "stale":
        activity.stale_age_s = stale_age_s
        activity.fallback_used = True
    elif status in {
        "success",
        "error",
        "rate_limited",
        "not_supported",
        "augment",
        "augment_error",
    }:
        activity.attempts.append(
            {
                "request_id": request_id,
                "endpoint": endpoint,
                "name": provider,
                "status": status,
                **({"code": error_code} if error_code else {}),
                **({"http_status": http_status} if http_status else {}),
            }
        )
        if status == "success" and tier_position > 0:
            activity.fallback_used = True
