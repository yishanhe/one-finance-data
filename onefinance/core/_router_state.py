"""State and persistence boundary for provider routing."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from onefinance._clock import get_clock
from onefinance.core.errors import NotSupportedError

logger = logging.getLogger(__name__)


class RouterCache(Protocol):
    """Narrow cache capabilities required by provider routing."""

    def get_negative_global(self, provider: str, endpoint: str) -> bool: ...

    def get_negative(self, provider: str, endpoint: str, symbol: str | None) -> bool: ...

    def set_negative_global(self, provider: str, endpoint: str, ttl: int = ...) -> None: ...

    def set_negative(
        self, provider: str, endpoint: str, symbol: str | None, ttl: int = ...
    ) -> None: ...

    def get_endpoint_ok(self, provider: str, endpoint: str) -> bool: ...

    def mark_endpoint_ok(self, provider: str, endpoint: str, ttl: int = ...) -> None: ...

    def get_augment(self, endpoint: str, symbol: str) -> Any | None: ...

    def set_augment(self, endpoint: str, symbol: str, value: Any, ttl: int = ...) -> None: ...

    def router_transaction(self) -> AbstractContextManager[None]: ...

    def get_router_state(self, provider: str, endpoint: str) -> Mapping[str, object] | None: ...

    def set_router_state(
        self,
        provider: str,
        endpoint: str,
        state: Mapping[str, object],
        ttl: int = ...,
    ) -> None: ...


def cache_not_supported(
    cache: RouterCache | None,
    provider: str,
    endpoint: str,
    symbol: str | None,
    error: NotSupportedError,
) -> None:
    """Share unsupported-call evidence between primary and enrichment routing."""
    if cache is None:
        return
    # Recent success proves that a 402/403 may apply only to this symbol.
    if error.http_status in {402, 403} and not cache.get_endpoint_ok(provider, endpoint):
        cache.set_negative_global(provider, endpoint)
    cache.set_negative(provider, endpoint, symbol)


@dataclass
class ProviderState:
    """Cooldown and failure state for one provider.

    Active state lives in memory; ``to_persisted_dict`` exposes the minimal
    cross-process representation without leaking diagnostic-only fields.
    """

    name: str
    cooldown_until: float = 0.0
    last_error: str | None = None
    consecutive_failures: int = 0
    last_failure_at: float | None = None
    last_success_at: float | None = None
    degraded_success: bool = False
    revision: int = 0

    @property
    def health(self) -> str:
        recent = max(self.last_success_at or 0, self.last_failure_at or 0)
        if not recent or get_clock().time() - recent > 4 * 3600:
            return "unknown"
        if self.consecutive_failures >= 2:
            return "down"
        return "degraded" if self.consecutive_failures or self.degraded_success else "ok"

    @property
    def is_available(self) -> bool:
        """True when the provider is not currently in cooldown."""
        return get_clock().time() >= self.cooldown_until

    @property
    def cooldown_remaining(self) -> float:
        """Seconds remaining in cooldown, or zero when available."""
        return max(0.0, self.cooldown_until - get_clock().time())

    def mark_success(self, *, degraded: bool = False) -> None:
        """Reset cooldown even if an alternate route served the request."""
        self.revision += 1
        self.last_success_at = get_clock().time()
        self.degraded_success = degraded
        if degraded:
            self.last_failure_at = self.last_success_at
        self.cooldown_until = 0.0
        self.last_error = None
        self.consecutive_failures = 0

    def mark_failure(
        self,
        error: str,
        cooldown_seconds: float,
        *,
        max_backoff: float = 3600.0,
    ) -> None:
        """Enter cooldown using bounded exponential backoff."""
        if self.health == "unknown" and self.last_failure_at is not None:
            self.consecutive_failures = 0
        self.revision += 1
        self.last_failure_at = get_clock().time()
        self.consecutive_failures += 1
        self.last_error = error
        backoff = min(
            cooldown_seconds * (2 ** (self.consecutive_failures - 1)),
            max_backoff,
        )
        self.cooldown_until = max(self.cooldown_until, get_clock().time() + backoff)
        logger.info(
            "Provider %s in cooldown for %.0fs (failure #%d: %s)",
            self.name,
            backoff,
            self.consecutive_failures,
            error,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a diagnostic snapshot."""
        return {
            "name": self.name,
            "available": self.is_available,
            "cooldown_remaining_s": round(self.cooldown_remaining, 1),
            "last_error": self.last_error,
            "consecutive_failures": self.consecutive_failures,
        }

    def to_persisted_dict(self) -> dict[str, object]:
        """Return the minimal state required to restore cooldown later."""
        return {
            "revision": self.revision,
            "cooldown_until": self.cooldown_until,
            "last_success_at": self.last_success_at,
            "degraded_success": self.degraded_success,
            "last_failure_at": self.last_failure_at,
            "last_error": self.last_error,
            "consecutive_failures": self.consecutive_failures,
        }

    def restore_persisted(self, data: Mapping[str, object]) -> None:
        """Restore cooldown state from a persisted snapshot."""
        version = data.get("revision")
        self.revision = version if isinstance(version, int) else 0
        cooldown_until = data.get("cooldown_until", 0.0)
        consecutive_failures = data.get("consecutive_failures", 0)
        self.degraded_success = data.get("degraded_success") is True
        last_error = data.get("last_error")
        for field in ("last_success_at", "last_failure_at"):
            value = data.get(field)
            if isinstance(value, int | float):
                setattr(self, field, float(value))

        self.cooldown_until = (
            float(cooldown_until) if isinstance(cooldown_until, int | float) else 0.0
        )
        self.consecutive_failures = (
            int(consecutive_failures) if isinstance(consecutive_failures, int | float) else 0
        )
        self.last_error = last_error if isinstance(last_error, str) else None
