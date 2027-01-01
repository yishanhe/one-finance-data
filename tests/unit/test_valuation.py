"""Valuation evidence, currency checks and public entry points."""

from datetime import UTC, datetime

import pytest

from onefinance.core.models import CompanyInfo, FinancialRatios, Quote
from onefinance.core.valuation import bridge
from onefinance.providers.fmp import FMPProvider

NOW = datetime(2026, 1, 2, 18, tzinfo=UTC)
PROFILE = CompanyInfo(
    symbol="ABC", name="ABC", currency="USD", market_cap=900, source="fmp", fetched_at=NOW
)
QUOTE = Quote(
    symbol="ABC", price=25, volume=20, timestamp=NOW, market_cap=1000, source="fake", fetched_at=NOW
)
RATIOS = FinancialRatios(
    symbol="ABC",
    period="TTM",
    enterprise_value=1100,
    enterprise_value_currency="USD",
    source="yfinance",
    fetched_at=NOW,
)
SHEET = FMPProvider(api_key="test")._normalise_balance(
    {
        "date": "2025-12-15",
        "reportedCurrency": "USD",
        "preferredStock": 0,
        "minorityInterest": 5,
        "totalDebt": 200,
        "cashAndCashEquivalents": 40,
        "shortTermInvestments": 500,
    },
    "ABC",
    NOW,
)


def test_bridge_keeps_reported_zero_and_avoids_double_counting() -> None:
    sheet = SHEET.model_copy(
        update={"current_debt": 50, "noncurrent_debt": 150, "restricted_cash": 80}
    )
    result = bridge("ABC", QUOTE, PROFILE, sheet, RATIOS, {})
    assert result.equity_value == 1000 and result.equity_timestamp == NOW
    assert result.enterprise_value == 1165 and result.debt_formula == "total_debt"
    assert result.preferred_equity == 0 and not result.missing
    assert result.citations["minority_interest"].source_field == "minorityInterest"
    assert result.difference == 65 and result.difference_pct == pytest.approx(65 / 11)
    partial = sheet.model_copy(update={"total_debt": None, "preferred_equity": None})
    result = bridge("ABC", None, PROFILE, partial, RATIOS, {})
    assert (
        result.equity_plus_net_debt == 1060
        and result.debt_formula == "current_debt + noncurrent_debt"
    )
    assert result.missing == ["preferred_equity"] and result.enterprise_value is None
    assert result.equity_timestamp is None and result.difference is None


def test_bridge_excludes_unknown_currency_or_restricted_cash() -> None:
    updates: list[dict[str, object]] = [
        {"currency": "JPY"},
        {"currency_confirmed": False},
        {"cash_and_equivalents": None, "cash_including_restricted": 8},
    ]
    for update in updates:
        result = bridge("ABC", QUOTE, PROFILE, SHEET.model_copy(update=update), RATIOS, {})
        assert result.enterprise_value is None and result.difference is None
    result = bridge(
        "ABC",
        QUOTE,
        PROFILE,
        SHEET,
        RATIOS.model_copy(update={"enterprise_value_currency": None}),
        {},
    )
    assert result.enterprise_value == 1165 and result.difference is None
