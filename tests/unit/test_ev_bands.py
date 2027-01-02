"""EV bands: debt tag assemblies, preferred/minority evidence, disclosure."""

from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    CorporateAction,
    IncomeStatement,
    PriceBar,
    StatementCitation,
)
from onefinance.indicators.historical import historical_rows

END = date(2025, 2, 28)
FISCAL = date(2024, 12, 31)
STAMP = datetime(2025, 3, 1, tzinfo=UTC)
BAR = PriceBar(
    symbol="ABC",
    date=END,
    open=10,
    high=10,
    low=10,
    close=10,
    adj_close=10,
    volume=1,
    source="yfinance",
    split_adjusted=True,
    fetched_at=STAMP,
)
ACTION = CorporateAction(
    symbol="ABC",
    date=date(2024, 1, 2),
    source="yfinance",
    action_type="dividend",
    fetched_at=STAMP,
)


def _cite(field: str, tag: str) -> StatementCitation:
    return StatementCitation(
        unit="shares" if field.startswith("shares_") else "USD",
        source_field=tag,
        split_basis="as_reported" if field == "shares_outstanding_end" else None,
        end=FISCAL,
        filed=date(2025, 2, 1),
    )


def _rows(balance: dict[str, Any], tags: dict[str, str], flow: dict[str, Any]) -> Any:
    sheet = BalanceSheet(
        symbol="ABC",
        period="2024-FY",
        fiscal_date=FISCAL,
        period_kind="instant",
        as_of=END,
        currency="USD",
        currency_confirmed=True,
        source="edgar",
        fetched_at=STAMP,
        total_assets=balance.pop("total_assets", 1000.0),
        total_liabilities=balance.pop("total_liabilities", 600.0),
        total_equity=balance.pop("total_equity", 400.0),
        cash_and_equivalents=balance.pop("cash_and_equivalents", 50.0),
        total_debt=balance.pop("total_debt", None),
        shares_outstanding_end=10.0,
        citations={
            **{k: _cite(k, tags.get(k, k)) for k in balance},
            "total_assets": _cite("total_assets", "Assets"),
            "total_liabilities": _cite("total_liabilities", "Liabilities"),
            "total_equity": _cite("total_equity", "StockholdersEquity"),
            "cash_and_equivalents": _cite(
                "cash_and_equivalents", "CashAndCashEquivalentsAtCarryingValue"
            ),
            "shares_outstanding_end": _cite(
                "shares_outstanding_end", "CommonStockSharesOutstanding"
            ),
            "total_debt": _cite("total_debt", "DebtLongtermAndShorttermCombinedAmount"),
        },
        **balance,
    )
    income = IncomeStatement(
        symbol="ABC",
        period="2024-FY",
        fiscal_date=FISCAL,
        fiscal_start=date(2024, 1, 1),
        period_kind="annual",
        as_of=END,
        currency="USD",
        currency_confirmed=True,
        source="edgar",
        fetched_at=STAMP,
        revenue=200.0,
        cost_of_revenue=None,
        gross_profit=None,
        operating_income=40.0,
        net_income=None,
        eps_basic=None,
        eps_diluted=None,
        citations={
            "revenue": _cite("revenue", "Revenues"),
            "operating_income": _cite("operating_income", "OperatingIncomeLoss"),
        },
    )
    cashflow = CashFlow(
        symbol="ABC",
        period="2024-FY",
        fiscal_date=FISCAL,
        fiscal_start=date(2024, 1, 1),
        period_kind="annual",
        as_of=END,
        currency="USD",
        currency_confirmed=True,
        source="edgar",
        fetched_at=STAMP,
        operating_cash_flow=60.0,
        capital_expenditure=5.0,
        free_cash_flow=55.0,
        dividends_paid=None,
        citations={k: _cite(k, tags.get(k, k)) for k in flow},
        **flow,
    )

    class Client:
        def get_financials(self, symbol: str, kind: str, period: str, **kw: Any) -> list[Any]:
            rows: dict[str, list[Any]] = {
                "balance": [sheet],
                "income": [income],
                "cashflow": [cashflow],
            }
            return rows[kind]

        def get_corporate_actions(self, symbol: str, **kw: Any) -> list[Any]:
            return [ACTION]

    from onefinance.core.client import OneFinanceClient

    client = cast(OneFinanceClient, Client())
    return historical_rows(client, "ABC", [END], [BAR], {"ev_to_sales", "ev_to_ebitda"}, False)[END]


def test_ev_complete_adbe_style() -> None:
    # DebtCurrent + LongTermDebt - current maturities; preferred tagged
    # zero; minority untagged but assets - liabilities - parent = 0.
    row = _rows(
        dict(current_debt=0.0, long_term_debt=100.0, current_maturities=0.0, preferred_equity=0.0),
        {},
        dict(depreciation_and_amortization=10.0),
    )
    ev = row["inputs"]["enterprise_value"]
    assert ev["missing"] == [] and ev["value"] == pytest.approx(100 + 100 - 50)
    assert ev["components"]["debt_formula"] == (
        "current_debt + long_term_debt - current_maturities"
    )
    assert ev["components"]["minority_basis"] == "assets_less_liabilities_and_parent_equity"
    assert row["values"]["ev_to_sales"] == pytest.approx(150 / 200)
    assert row["values"]["ev_to_ebitda"] == pytest.approx(150 / 50)


def test_ev_untagged_preferred_and_missing_cp_block() -> None:
    # MSFT FY2026 style: no CommercialPaper fact, preferred untagged.
    row = _rows(
        dict(long_term_debt=100.0, current_maturities=10.0, noncurrent_debt=90.0),
        {},
        dict(depreciation=8.0, intangible_amortization=2.0),
    )
    ev = row["inputs"]["enterprise_value"]
    assert ev["value"] is None
    assert ev["missing"] == ["debt", "preferred_equity"]
    assert row["values"] == {"ev_to_ebitda": None, "ev_to_sales": None}
    assert row["exclusions"]["ev_to_sales"] == "missing_ev_components"


def test_ev_lease_inclusive_debt_labeled() -> None:
    # KO style: lease-inclusive total + CP + other ST; minority tagged.
    row = _rows(
        dict(
            long_term_debt_and_leases_incl_current=100.0,
            commercial_paper=5.0,
            other_short_term_borrowings=1.0,
            minority_interest=7.0,
            shares_preferred_outstanding=0.0,
        ),
        {},
        dict(depreciation_and_amortization=10.0),
    )
    ev = row["inputs"]["enterprise_value"]
    assert ev["components"]["debt"] == 106.0
    assert ev["components"]["debt_includes_finance_leases"] is True
    assert ev["components"]["preferred_basis"] == "preferred_shares_outstanding_zero"
    assert ev["value"] == pytest.approx(100 + 106 + 7 - 50)


def test_ev_cat_style_and_minority_residual() -> None:
    row = _rows(
        dict(
            short_term_borrowings=200_000_000.0,
            noncurrent_debt=800_000_000.0,
            preferred_equity=30_000_000.0,
            total_assets=10_000_000_000.0,
            total_liabilities=5_000_000_000.0,
            total_equity=4_000_000_000.0,
        ),
        {},
        dict(depreciation_and_amortization=10.0),
    )
    ev = row["inputs"]["enterprise_value"]
    assert ev["components"]["debt"] == 1_000_000_000.0
    # Residual is disclosed, not booked as minority interest.
    assert ev["missing"] == ["minority_interest"]
    assert ev["components"]["minority_zero_test"]["residual"] == 1_000_000_000.0
    assert ev["value"] is None


def test_ev_ebitda_separate_da_parts() -> None:
    row = _rows(
        dict(total_debt=100.0, preferred_equity=0.0, minority_interest=0.0),
        {},
        dict(depreciation=8.0, intangible_amortization=2.0),
    )
    ev = row["inputs"]["enterprise_value"]
    assert ev["ebitda"] == 50.0
    assert ev["ebitda_formula"] == "operating_income + depreciation + intangible_amortization"
    assert row["values"]["ev_to_ebitda"] == pytest.approx(150 / 50)
