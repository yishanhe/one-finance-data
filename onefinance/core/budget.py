"""Provider call budgets — calls used today and in the last minute against limits.

Counts come from the local audit log and include only real provider requests:
cache hits and skips that sent no HTTP request do not count. Days are UTC days,
and a provider can reset its quota at another time. Calls made with the same
key outside onefinance are not counted. Limits are reported, not enforced.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from onefinance.audit.models import AuditEntry
from onefinance.core.config import OneFinanceConfig

# Audit statuses that mean the provider received a request.
_REQUEST_STATUSES = frozenset({"success", "error", "rate_limited", "augment", "augment_error"})
# Below this share of the limit left, a provider is reported as "low".
_LOW_SHARE = 0.1


def is_provider_request(entry: AuditEntry) -> bool:
    """True when *entry* records a request that reached the provider."""
    if entry.status in _REQUEST_STATUSES:
        return True
    # A not_supported row with an HTTP status came from a real 402/403/404 answer.
    return entry.status == "not_supported" and entry.http_status is not None


def provider_budget(
    config: OneFinanceConfig,
    providers: Iterable[str],
    entries: Iterable[AuditEntry],
    *,
    now: datetime,
    audit_enabled: bool = True,
) -> dict[str, Any]:
    """Summarize call counts for *providers* from audit *entries* (any order)."""
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    minute_start = now - timedelta(minutes=1)
    today: Counter[str] = Counter()
    last_minute: Counter[str] = Counter()
    for entry in entries:
        if entry.timestamp < day_start or not is_provider_request(entry):
            continue
        today[entry.provider] += 1
        if entry.timestamp >= minute_start:
            last_minute[entry.provider] += 1

    report: dict[str, Any] = {}
    for name in sorted(providers):
        settings = config.providers.get(name)
        daily = settings.daily_limit if settings else None
        minute = settings.minute_limit if settings else None
        report[name] = {
            "calls_today": today[name],
            "daily_limit": daily,
            "daily_remaining": _remaining(daily, today[name]),
            "calls_last_minute": last_minute[name],
            "minute_limit": minute,
            "minute_remaining": _remaining(minute, last_minute[name]),
            "status": _status((daily, today[name]), (minute, last_minute[name])),
        }
    return {
        "day_start_utc": day_start.isoformat(),
        "audit_enabled": audit_enabled,
        "providers": report,
    }


def _remaining(limit: int | None, used: int) -> int | None:
    return None if limit is None else max(limit - used, 0)


def _status(*windows: tuple[int | None, int]) -> str:
    limited = [(limit, used) for limit, used in windows if limit is not None]
    if not limited:
        return "no_limit"
    if any(used >= limit for limit, used in limited):
        return "exhausted"
    if any(limit - used <= limit * _LOW_SHARE for limit, used in limited):
        return "low"
    return "ok"
