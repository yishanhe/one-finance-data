"""Unit tests for the ticker snapshot composite."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import MagicMock

from onefinance.audit._capture import capture_cache_activity, observe_cache_activity
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError, RateLimitError
from onefinance.core.models import CompanyInfo, EarningsCalendarEntry, Quote, ShortInterest
from onefinance.core.snapshot import build_snapshot
from onefinance.options.core import GEXSnapshot

NOW = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
EXPIRY = date(2026, 1, 9)


def _client() -> MagicMock:
    client = MagicMock(spec=OneFinanceClient)

    def quote(symbol: str) -> Quote:
        observe_cache_activity("req-quote", "quote", "cache_hit", None)
        return Quote(
            symbol=symbol, timestamp=NOW, price=100.0, volume=1, source="yfinance", fetched_at=NOW
        )

    client.get_quote.side_effect = quote
    client.get_info.return_value = CompanyInfo(
        symbol="AAPL", name="Apple", description="long text", source="fmp", fetched_at=NOW
    )
    client.get_indicators.side_effect = RateLimitError(provider="yfinance", message="slow down")
    client.get_ratios.return_value = []
    client.get_analyst_data.side_effect = InsufficientDataError("no analysts")
    client.get_short_interest.return_value = ShortInterest(
        symbol="AAPL", source="yfinance", fetched_at=NOW
    )
    client.get_next_earnings.return_value = EarningsCalendarEntry(
        symbol="AAPL", report_date=date(2026, 1, 29), source="yfinance", fetched_at=NOW
    )
    client.get_gex.return_value = GEXSnapshot(
        symbol="AAPL",
        spot_price=100.0,
        total_gamma_exposure=-5.0,
        gamma_flip=101.0,
        strikes=[],
        expirations_used=3,
        gamma_source="black_scholes",
        source="yfinance",
        fetched_at=NOW,
    )
    client.get_options_expirations.return_value = [date(2026, 2, 20), EXPIRY]
    client.get_max_pain.side_effect = InsufficientDataError("no open interest")
    return client


def test_parts_errors_and_trimmed_company() -> None:
    client = _client()
    snapshot = build_snapshot(client, "AAPL")

    assert snapshot.quote is not None and snapshot.quote.price == 100.0
    assert snapshot.company is not None and snapshot.company.description is None
    assert snapshot.ratios is None  # no rows is not an error
    assert snapshot.next_earnings is not None
    assert snapshot.next_earnings.report_date == date(2026, 1, 29)
    assert snapshot.indicators is None and snapshot.analyst is None
    assert snapshot.errors["indicators"].code == "PROVIDER_QUOTA_EXHAUSTED"
    assert snapshot.errors["analyst"].code == "INSUFFICIENT_DATA"
    assert set(snapshot.errors) == {"indicators", "analyst"}


def test_options_summary_survives_missing_max_pain() -> None:
    client = _client()
    options = build_snapshot(client, "AAPL").options
    assert options is not None
    assert (options.gamma_flip, options.gamma_source) == (101.0, "black_scholes")
    assert options.max_pain_expiration == EXPIRY  # nearest expiration
    assert options.max_pain_strike is None
    client.get_max_pain.assert_called_once_with("AAPL", EXPIRY)


def test_without_options_skips_option_calls() -> None:
    client = _client()
    snapshot = build_snapshot(client, "AAPL", include_options=False)
    assert snapshot.options is None
    client.get_gex.assert_not_called()


def test_part_threads_report_cache_activity() -> None:
    with capture_cache_activity() as activity:
        build_snapshot(_client(), "AAPL", include_options=False)
    assert activity.metadata["cache_requests"] == [{"endpoint": "quote", "status": "exact"}]
