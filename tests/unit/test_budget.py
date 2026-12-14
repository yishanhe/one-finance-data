"""Unit tests for provider call budgets."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from onefinance.audit.models import AuditEntry
from onefinance.core.budget import provider_budget
from onefinance.core.config import ProviderConfig, _default_config, _parse_config

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)


def _entry(
    provider: str, status: str, age: timedelta, http_status: int | None = None
) -> AuditEntry:
    return AuditEntry(
        timestamp=NOW - age,
        request_id="r",
        endpoint="quote",
        provider=provider,
        status=status,
        http_status=http_status,
    )


def test_counts_only_real_requests_in_window() -> None:
    config = _default_config()
    config.providers["fmp"] = ProviderConfig(name="fmp", daily_limit=4, minute_limit=2)
    entries = [
        _entry("fmp", "success", timedelta(seconds=10)),
        _entry("fmp", "rate_limited", timedelta(seconds=20)),
        _entry("fmp", "augment", timedelta(hours=2)),
        _entry("fmp", "not_supported", timedelta(hours=3), http_status=402),
        # Not provider requests:
        _entry("fmp", "not_supported", timedelta(hours=3)),  # negative-cache skip
        _entry("fmp", "cache_hit", timedelta(seconds=5)),
        _entry("fmp", "skipped", timedelta(seconds=5)),
        # Before today's UTC midnight:
        _entry("fmp", "success", timedelta(hours=16)),
    ]
    report = provider_budget(config, ["fmp", "yfinance"], entries, now=NOW)

    fmp = report["providers"]["fmp"]
    assert (fmp["calls_today"], fmp["daily_remaining"]) == (4, 0)
    assert (fmp["calls_last_minute"], fmp["minute_remaining"]) == (2, 0)
    assert fmp["status"] == "exhausted"
    assert report["providers"]["yfinance"]["status"] == "no_limit"
    assert report["day_start_utc"] == "2026-12-11T00:00:00+00:00"


def test_low_status_near_limit() -> None:
    config = _default_config()
    entries = [_entry("alpha_vantage", "success", timedelta(hours=1)) for _ in range(23)]
    report = provider_budget(config, ["alpha_vantage"], entries, now=NOW)
    row = report["providers"]["alpha_vantage"]
    assert (row["daily_limit"], row["daily_remaining"], row["status"]) == (25, 2, "low")


def test_config_file_keeps_or_removes_builtin_limits() -> None:
    config = _parse_config(
        {
            "providers": {
                "fmp": {"api_key_env": "FMP_API_KEY"},  # keeps the free-tier limit
                "finnhub": {"minute_limit": None},  # paid plan: no limit
                "twelve_data": {"daily_limit": 5000},
            }
        }
    )
    assert config.providers["fmp"].daily_limit == 250
    assert config.providers["finnhub"].minute_limit is None
    assert config.providers["twelve_data"].daily_limit == 5000
    assert config.providers["twelve_data"].minute_limit == 8
