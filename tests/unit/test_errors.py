"""Unit tests for the errors module."""

from __future__ import annotations

from pathlib import Path

import pytest

from onefinance.core.errors import (
    AllProvidersFailedError,
    ConfigError,
    FinanceError,
    InvalidArgumentError,
    NotSupportedError,
    ProviderError,
    RateLimitError,
)
from onefinance.core.models import Quote


class TestFinanceError:
    def test_basic(self) -> None:
        err = FinanceError("TEST_CODE", "something broke")
        assert err.code == "TEST_CODE"
        assert err.message == "something broke"
        assert str(err) == "something broke"
        assert err.retry_safe is False
        assert err.retry_after_seconds is None

    def test_to_dict(self) -> None:
        err = FinanceError(
            "X",
            "msg",
            suggested_action="do Y",
            retry_safe=True,
            retry_after_seconds=60,
        )
        d = err.to_dict()
        assert d["code"] == "X"
        assert d["retry_safe"] is True
        assert d["retry_after_seconds"] == 60
        assert d["suggested_action"] == "do Y"


class TestProviderError:
    def test_provider_field(self) -> None:
        err = ProviderError("X", "msg", provider="fmp")
        assert err.provider == "fmp"


class TestNotSupportedError:
    def test_auto_fields(self) -> None:
        err = NotSupportedError("yfinance", "ratios")
        assert err.code == "NOT_SUPPORTED"
        assert "yfinance" in err.message
        assert "ratios" in err.message
        assert err.retry_safe is False
        assert err.endpoint == "ratios"


class TestRateLimitError:
    def test_with_cooldown(self) -> None:
        err = RateLimitError("fmp", "daily limit hit", retry_after_seconds=3600)
        assert err.retry_safe is True
        assert err.retry_after_seconds == 3600
        assert "3600" in (err.suggested_action or "")


class TestAllProvidersFailedError:
    def test_aggregates_failures(self) -> None:
        f1 = RateLimitError("fmp", "quota", retry_after_seconds=3600)
        f2 = NotSupportedError("yfinance", "ratios")
        err = AllProvidersFailedError(
            endpoint="ratios",
            failures=[("fmp", f1), ("yfinance", f2)],
            fallback_providers_available=["finnhub"],
        )
        assert err.code == "ALL_PROVIDERS_FAILED"
        assert len(err.failures) == 2
        assert err.fallback_providers_available == ["finnhub"]
        assert err.retry_safe is True
        assert err.retry_after_seconds == 3600

    def test_includes_skipped_provider_reasons(self) -> None:
        err = AllProvidersFailedError(
            endpoint="economic_calendar",
            failures=[],
            unavailable_providers=[
                ("finnhub", "not supported (HTTP 403)"),
                ("fmp", "cooldown, 30s remaining"),
            ],
        )

        assert "finnhub: not supported (HTTP 403)" in err.message
        assert "fmp: cooldown, 30s remaining" in err.message


class TestInvalidArgumentError:
    def test_basic(self) -> None:
        err = InvalidArgumentError("start date after end date")
        assert err.code == "INVALID_ARGUMENT"
        assert err.retry_safe is False


class TestConfigError:
    def test_basic(self) -> None:
        err = ConfigError("FMP_API_KEY not set")
        assert err.code == "CONFIG_MISSING_KEY"
        assert err.retry_safe is False


@pytest.mark.parametrize(
    "reason", ["not supported (HTTP 402)", "globally cached not_supported (402/403)"]
)
def test_plan_gated_failure_has_subscription_recovery_advice(reason: str) -> None:
    error = AllProvidersFailedError(
        "economic_calendar", [], unavailable_providers=[("fmp", reason)]
    )
    assert "economic_calendar" in (error.suggested_action or "")
    assert "subscription access" in (error.suggested_action or "")
    assert "--no-cache does not bypass" in (error.suggested_action or "")
    assert error.retry_safe is False


def test_recoverable_provider_keeps_cooldown_advice() -> None:
    error = AllProvidersFailedError(
        "economic_calendar",
        [("finnhub", RateLimitError("finnhub", "rate limited", retry_after_seconds=10))],
        unavailable_providers=[("fmp", "not supported (HTTP 402)")],
        fallback_providers_available=["finnhub"],
    )
    assert error.retry_safe is True
    assert "Wait for cooldown" in (error.suggested_action or "")


class TestEffectiveCode:
    def test_plain_error_effective_code_is_its_code(self) -> None:
        assert FinanceError("X", "msg").to_dict()["effective_code"] == "X"

    def test_single_cause_is_promoted(self) -> None:
        missing = ProviderError("SYMBOL_NOT_FOUND", "no such symbol", provider="yfinance")
        err = AllProvidersFailedError("quote", [("yfinance", missing)])
        payload = err.to_dict()
        assert payload["code"] == "ALL_PROVIDERS_FAILED"
        assert payload["effective_code"] == "SYMBOL_NOT_FOUND"

    def test_mixed_causes_stay_distinct_from_the_aggregate_code(self) -> None:
        err = AllProvidersFailedError(
            "quote",
            [
                ("yfinance", ProviderError("SYMBOL_NOT_FOUND", "gone", provider="yfinance")),
                ("fmp", ProviderError("PROVIDER_DOWN", "500", provider="fmp", retry_safe=True)),
            ],
        )
        assert err.to_dict()["effective_code"] == "MIXED_FAILURES"

    def test_not_supported_failures_do_not_dilute_the_cause(self) -> None:
        err = AllProvidersFailedError(
            "quotes",
            [
                ("finnhub", NotSupportedError("finnhub", "quote")),
                ("yfinance", ProviderError("SYMBOL_NOT_FOUND", "gone", provider="yfinance")),
            ],
        )
        assert err.effective_code == "SYMBOL_NOT_FOUND"


class TestCooldownHints:
    def test_earliest_route_sets_the_retry_delay_and_each_route_keeps_its_own(self) -> None:
        err = AllProvidersFailedError(
            "quote",
            [],
            fallback_providers_available=["yfinance", "fmp"],
            unavailable_providers=[
                ("yfinance", "cooldown, 58s remaining"),
                ("fmp", "cooldown, 120s remaining"),
                ("finnhub", "not supported"),
            ],
            provider_cooldowns={"yfinance": 58, "fmp": 120},
        )
        payload = err.to_dict()
        assert payload["retry_safe"] is True
        assert payload["retry_after_seconds"] == 58
        assert {s["name"]: s["retry_after_seconds"] for s in payload["providers_skipped"]} == {
            "yfinance": 58,
            "fmp": 120,
            "finnhub": None,
        }

    def test_all_cooling_batch_reports_the_remaining_cooldown(self, tmp_path: Path) -> None:
        from onefinance.core.client import OneFinanceClient
        from onefinance.providers.base import BaseProvider

        class Down(BaseProvider):
            name = "yfinance"

            def is_rate_limited(self, response: object) -> bool:
                return False

            def cooldown_for(self, response: object) -> float:
                return 0

            def get_quote(self, symbol: str) -> Quote:
                raise ProviderError("PROVIDER_DOWN", "down", provider=self.name, retry_safe=True)

        with OneFinanceClient(Down(), cache_dir=tmp_path, audit=False) as client:
            client.get_quotes(["AAPL", "MSFT"])  # fails and starts the cooldown
            results = client.get_quotes(["AAPL", "MSFT"])
        for result in results:
            assert isinstance(result, AllProvidersFailedError)
            payload = result.to_dict()
            assert payload["effective_code"] == "COOLDOWN"
            assert payload["retry_after_seconds"] is not None
            assert 0 < payload["retry_after_seconds"] <= 60
            assert (
                payload["providers_skipped"][0]["retry_after_seconds"]
                == (payload["retry_after_seconds"])
            )
