"""Structured error hierarchy for OneFinance.

Every exception carries a stable error code, a human-readable message,
and guidance on what to do next — designed for both Python callers and
CLI/agent consumers (see design doc §12).
"""

from __future__ import annotations

from typing import Any


class FinanceError(Exception):
    """Base exception for all OneFinance errors.

    Attributes:
        code: Stable identifier an agent can branch on (e.g. ``"PROVIDER_QUOTA_EXHAUSTED"``).
        message: Human-readable explanation.
        suggested_action: What the caller should do next.
        retry_safe: Whether retrying the same call is worth it.
        retry_after_seconds: Cooldown hint, if known.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        suggested_action: str | None = None,
        retry_safe: bool = False,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.suggested_action = suggested_action
        self.retry_safe = retry_safe
        self.retry_after_seconds = retry_after_seconds

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form for CLI JSON output."""
        return {
            "code": self.code,
            # The most specific stable classification. Branch on this; ``code``
            # keeps the established aggregate value for existing readers.
            "effective_code": self.effective_code,
            "message": self.message,
            "suggested_action": self.suggested_action,
            "retry_safe": self.retry_safe,
            "retry_after_seconds": self.retry_after_seconds,
        }

    @property
    def effective_code(self) -> str:
        return self.code

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


class ProviderError(FinanceError):
    """An error originating from a specific data provider."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        provider: str,
        suggested_action: str | None = None,
        retry_safe: bool = False,
        retry_after_seconds: int | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(
            code,
            message,
            suggested_action=suggested_action,
            retry_safe=retry_safe,
            retry_after_seconds=retry_after_seconds,
        )
        self.provider = provider
        self.http_status: int | None = http_status


class NotSupportedError(ProviderError):
    """The requested endpoint is not implemented by this provider."""

    def __init__(self, provider: str, endpoint: str, *, http_status: int | None = None) -> None:
        super().__init__(
            code="NOT_SUPPORTED",
            message=f"Provider '{provider}' does not support endpoint '{endpoint}'",
            provider=provider,
            suggested_action=f"Try a different provider that supports '{endpoint}'",
            retry_safe=False,
            http_status=http_status,
        )
        self.endpoint = endpoint


class RateLimitError(ProviderError):
    """Provider rate limit or quota exhausted."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        retry_after_seconds: int | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(
            code="PROVIDER_QUOTA_EXHAUSTED",
            message=message,
            provider=provider,
            suggested_action=(
                f"Wait {retry_after_seconds}s and retry"
                if retry_after_seconds
                else "Wait and retry later"
            ),
            retry_safe=True,
            retry_after_seconds=retry_after_seconds,
            http_status=http_status,
        )


MIXED_FAILURES = "MIXED_FAILURES"


class AllProvidersFailedError(FinanceError):
    """All tiers exhausted for this endpoint."""

    def __init__(
        self,
        endpoint: str,
        failures: list[tuple[str, FinanceError]],
        *,
        fallback_providers_available: list[str] | None = None,
        unavailable_providers: list[tuple[str, str]] | None = None,
        provider_cooldowns: dict[str, int] | None = None,
    ) -> None:
        self.endpoint = endpoint
        # Seconds until each cooling provider is eligible again, rounded up.
        self.provider_cooldowns = provider_cooldowns or {}
        self.failures = failures
        self.fallback_providers_available = fallback_providers_available or []
        self.unavailable_providers = unavailable_providers or []

        # Build a useful message from individual failures
        details = "; ".join(
            [f"{name}: {err.message}" for name, err in failures]
            + [f"{name}: {reason}" for name, reason in self.unavailable_providers]
        )
        if not details:
            details = "no configured provider supports this endpoint"
        message = f"All providers failed for '{endpoint}': {details}"

        retryable = bool(self.fallback_providers_available) or any(
            e.retry_safe for _, e in failures
        )
        delays = [
            e.retry_after_seconds
            for _, e in failures
            if e.retry_safe and e.retry_after_seconds is not None
        ]
        delays.extend(self.provider_cooldowns.values())
        # A provider that does not serve the endpoint says nothing about the
        # request, so it only decides the cause when every provider declined.
        informative = [e for _, e in failures if not isinstance(e, NotSupportedError)]
        causes = {failure_cause(e) for e in informative or [e for _, e in failures]}
        if self.fallback_providers_available:
            causes.add("COOLDOWN")
        self.cause = next(iter(causes)) if len(causes) == 1 else "ALL_PROVIDERS_FAILED"
        plan_restricted = any(
            isinstance(error, NotSupportedError) and error.http_status in {402, 403}
            for _, error in failures
        ) or any("402" in reason or "403" in reason for _, reason in self.unavailable_providers)
        if self.fallback_providers_available:
            suggestion = (
                f"Wait for cooldown to expire; "
                f"providers that may recover: {', '.join(self.fallback_providers_available)}"
            )
        elif plan_restricted and not retryable and self.cause != "SYMBOL_NOT_FOUND":
            self.cause = "PLAN_RESTRICTED"
            suggestion = (
                f"Verify subscription access to '{endpoint}' with the listed providers; "
                "an API key alone does not grant endpoint access. Configure an entitled "
                "provider, then retry. Cached unsupported results expire after 24 hours; "
                "--no-cache does not bypass them. Inspect `ofclient providers check` "
                "for endpoint availability."
            )
        elif not failures and not self.unavailable_providers:
            self.cause = "ENDPOINT_NOT_CONFIGURED"
            suggestion = f"Configure a provider supporting {endpoint}. Run ofclient doctor."
        elif not failures:
            self.cause = "NOT_SUPPORTED"
            suggestion = "Check symbol and endpoint coverage with ofclient providers check."
        elif self.cause == "SYMBOL_NOT_FOUND":
            suggestion = "Verify the symbol and exchange before trying again."
        elif self.cause == "RATE_LIMITED":
            suggestion = "Wait for the provider rate limit to reset before retrying."
        elif retryable:
            suggestion = "Retry with backoff or use another available provider."
        else:
            suggestion = "Inspect the provider failures and endpoint coverage before retrying."

        super().__init__(
            code="ALL_PROVIDERS_FAILED",
            message=message,
            suggested_action=suggestion,
            retry_safe=retryable,
            retry_after_seconds=min(delays, default=None),
        )

    @property
    def effective_code(self) -> str:
        # Mixed causes stay distinct from the aggregate code itself.
        return MIXED_FAILURES if self.cause == "ALL_PROVIDERS_FAILED" else self.cause

    def to_dict(self) -> dict[str, Any]:
        return {
            **super().to_dict(),
            "cause": self.cause,
            "failures": [
                {
                    "provider": name,
                    "code": error.code,
                    "cause": failure_cause(error),
                    "retry_safe": error.retry_safe,
                    "retry_after_seconds": error.retry_after_seconds,
                    "http_status": getattr(error, "http_status", None),
                }
                for name, error in self.failures
            ],
            "providers_skipped": [
                {
                    "name": name,
                    "reason": reason,
                    "retry_after_seconds": self.provider_cooldowns.get(name),
                }
                for name, reason in self.unavailable_providers
            ],
        }


def failure_cause(error: FinanceError) -> str:
    status = getattr(error, "http_status", None)
    if isinstance(error, RateLimitError) or status == 429:
        return "RATE_LIMITED"
    if status in {401, 403}:
        return "ACCESS_DENIED"
    if status is not None and 500 <= status < 600:
        return "PROVIDER_DOWN"
    return error.code


class InvalidArgumentError(FinanceError):
    """Bad date range, unknown period, etc."""

    def __init__(self, message: str) -> None:
        super().__init__(
            code="INVALID_ARGUMENT",
            message=message,
            retry_safe=False,
        )


class InsufficientDataError(FinanceError, ValueError):
    """Provider data was returned but lacks what a derived metric needs.

    Example: an option chain with no open interest (max pain) or no gamma and
    no IV (GEX). Also a ``ValueError`` so existing ``except ValueError`` callers
    keep working.
    """

    def __init__(self, message: str) -> None:
        super().__init__(
            code="INSUFFICIENT_DATA",
            message=message,
            suggested_action=(
                "Try another expiration or symbol, or configure a provider that supplies "
                "this data (e.g. options greeks or open interest)."
            ),
            retry_safe=False,
        )


class ConfigError(FinanceError):
    """Required API key not set, config file missing, etc."""

    def __init__(self, message: str) -> None:
        super().__init__(
            code="CONFIG_MISSING_KEY",
            message=message,
            suggested_action="Check your config.yaml and environment variables",
            retry_safe=False,
        )
