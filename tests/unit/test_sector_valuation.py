"""Sector-specific valuation: classification, formulas and unsuitable marks."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    IncomeStatement,
    Quote,
)
from onefinance.core.sector_valuation import SectorValuation, classify
from onefinance.core.valuation import EnterpriseValue
from tests.unit.test_research import research_client

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def profile(sector: str, industry: str, **kw: Any) -> CompanyInfo:
    return CompanyInfo(
        symbol="ABC",
        name="ABC",
        sector=sector,
        industry=industry,
        currency="USD",
        market_cap=1000.0,
        shares_outstanding=100,
        source="test",
        fetched_at=NOW,
        **kw,
    )


QUOTE = Quote(
    symbol="ABC",
    price=10.0,
    volume=1,
    timestamp=NOW,
    market_cap=1000.0,
    source="test",
    fetched_at=NOW,
)


def balance(when: date, **kw: Any) -> BalanceSheet:
    fields: dict[str, Any] = dict(
        symbol="ABC",
        period="Q4",
        fiscal_date=when,
        period_kind="instant",
        total_assets=5000.0,
        total_liabilities=4500.0,
        total_equity=500.0,
        cash_and_equivalents=50.0,
        total_debt=200.0,
        currency="USD",
        currency_confirmed=True,
        source="test",
        fetched_at=NOW,
    )
    fields.update(kw)
    return BalanceSheet(**fields)


def income(when: date, kind: str = "annual", **kw: Any) -> IncomeStatement:
    fields: dict[str, Any] = dict(
        symbol="ABC",
        period="FY",
        fiscal_date=when,
        period_kind=kind,
        revenue=400.0,
        cost_of_revenue=100.0,
        gross_profit=300.0,
        operating_income=120.0,
        net_income=60.0,
        net_income_common=55.0,
        eps_basic=0.55,
        eps_diluted=0.55,
        currency="USD",
        currency_confirmed=True,
        source="test",
        fetched_at=NOW,
    )
    fields.update(kw)
    return IncomeStatement(**fields)


def cashflow(when: date, kind: str = "annual", **kw: Any) -> CashFlow:
    fields: dict[str, Any] = dict(
        symbol="ABC",
        period="FY",
        fiscal_date=when,
        period_kind=kind,
        operating_cash_flow=150.0,
        capital_expenditure=-80.0,
        free_cash_flow=70.0,
        dividends_paid=-20.0,
        depreciation_and_amortization=90.0,
        currency="USD",
        currency_confirmed=True,
        source="test",
        fetched_at=NOW,
    )
    fields.update(kw)
    return CashFlow(**fields)


def ev(**kw: Any) -> EnterpriseValue:
    fields: dict[str, Any] = dict(
        symbol="ABC",
        fetched_at=NOW,
        currency="USD",
        currency_source="test",
        equity_value=1000.0,
        equity_source="test",
        equity_timestamp=NOW,
        equity_fetched_at=NOW,
        balance_date=date(2026, 9, 30),
        balance_filed=None,
        balance_source="test",
        balance_currency="USD",
        balance_fetched_at=NOW,
        debt=200.0,
        debt_formula="total_debt",
        preferred_equity=0.0,
        minority_interest=0.0,
        available_cash=50.0,
        equity_plus_net_debt=1150.0,
        enterprise_value=1150.0,
        missing=[],
        exclusions=[],
        warnings=[],
        vendor_ev=None,
        vendor_currency=None,
        vendor_source=None,
        vendor_fetched_at=None,
        difference=None,
        difference_pct=None,
        citations={},
    )
    fields.update(kw)
    return EnterpriseValue(**fields)


def run(
    tmp_path: Path,
    prof: CompanyInfo,
    statements: dict[tuple[str, str], list[Any]],
    *,
    enterprise: EnterpriseValue | None = None,
    **kwargs: Any,
) -> SectorValuation:
    def financials(symbol: str, statement: str, period: str, **kw: Any) -> list[Any]:
        return statements.get((statement, period), [])

    with research_client(tmp_path) as client:
        with (
            patch.object(client, "get_info", return_value=prof),
            patch.object(client, "get_quote", return_value=QUOTE),
            patch.object(client, "get_financials", side_effect=financials),
            patch.object(client, "get_enterprise_value", return_value=enterprise or ev()),
        ):
            return client.get_sector_valuation("ABC", **kwargs)


def metrics(report: SectorValuation) -> dict[str, Any]:
    return {m.name: m for m in report.metrics}


BANK_BALANCE = [
    balance(
        date(2026, 12, 31),
        goodwill=60.0,
        intangible_assets=40.0,
        preferred_equity=50.0,
        shares_outstanding_end=100.0,
    )
]
BANK_ANNUAL_BALANCE = [
    BANK_BALANCE[0],
    balance(
        date(2025, 12, 31),
        total_equity=400.0,
        goodwill=60.0,
        intangible_assets=40.0,
        preferred_equity=50.0,
    ),
]
BANK_INCOME = [income(date(2026, 12, 31))]


def test_bank_metrics_and_unsuitable(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        profile("Financial Services", "Banks - Diversified"),
        {
            ("balance", "quarterly"): BANK_BALANCE,
            ("balance", "annual"): BANK_ANNUAL_BALANCE,
            ("income", "annual"): BANK_INCOME,
        },
    )
    assert report.classification == "bank" and report.classification_source == "profile"
    by_name = metrics(report)
    # Tangible common equity = 500 - 50 - 60 - 40 = 350.
    ptbv = by_name["price_to_tangible_book"]
    assert ptbv.status == "ok" and ptbv.value == pytest.approx(1000 / 350)
    assert ptbv.inputs["tangible_common_equity"] == 350.0 and not ptbv.missing
    assert by_name["tangible_book_per_share"].value == pytest.approx(3.5)
    # ROE on average equity (500 + 400) / 2; ROTCE on average tangible
    # common equity (350 + 250) / 2.
    roe = by_name["return_on_equity"]
    assert roe.status == "ok" and roe.value == pytest.approx(55 / 450 * 100)
    rotce = by_name["return_on_tangible_common_equity"]
    assert rotce.value == pytest.approx(55 / 300 * 100)
    for name in ("ffo", "nav_per_share", "ev_to_sales", "rule_of_40"):
        assert by_name[name].status == "unsuitable" and by_name[name].value is None
        assert by_name[name].reason


def test_bank_missing_components_are_partial_not_zero(tmp_path: Path) -> None:
    sheet = [balance(date(2026, 12, 31), shares_outstanding_end=100.0)]
    report = run(
        tmp_path,
        profile("Financial Services", "Banks - Regional"),
        {
            ("balance", "quarterly"): sheet,
            ("balance", "annual"): sheet,
            ("income", "annual"): BANK_INCOME,
        },
    )
    ptbv = metrics(report)["price_to_tangible_book"]
    assert ptbv.status == "partial"
    assert set(ptbv.missing) == {"preferred_equity", "goodwill", "intangible_assets"}
    assert "not deducted" in ptbv.formula
    # Nothing deducted because nothing was reported: TBV is the equity.
    assert ptbv.inputs["tangible_common_equity"] == 500.0


def test_bank_negative_tangible_book(tmp_path: Path) -> None:
    sheet = [
        balance(
            date(2026, 12, 31),
            total_equity=100.0,
            goodwill=150.0,
            intangible_assets=0.0,
            preferred_equity=0.0,
            shares_outstanding_end=100.0,
        )
    ]
    report = run(
        tmp_path,
        profile("Financial Services", "Banks - Diversified"),
        {("balance", "quarterly"): sheet, ("income", "annual"): BANK_INCOME},
    )
    by_name = metrics(report)
    assert by_name["price_to_tangible_book"].status == "unavailable"
    assert by_name["tangible_book_per_share"].value == pytest.approx(-0.5)


REIT_STATEMENTS: dict[tuple[str, str], list[Any]] = {
    ("balance", "quarterly"): [balance(date(2026, 12, 31), shares_outstanding_end=100.0)],
    ("income", "annual"): [income(date(2026, 12, 31))],
    ("cashflow", "annual"): [cashflow(date(2026, 12, 31))],
}


def test_reit_ffo_partial_and_affo_nav_unavailable(tmp_path: Path) -> None:
    report = run(tmp_path, profile("Real Estate", "REIT - Industrial"), REIT_STATEMENTS)
    assert report.classification == "reit"
    by_name = metrics(report)
    ffo = by_name["ffo"]
    # 55 net income to common + 90 D&A; gains/impairments unknown.
    assert ffo.value == 145.0 and ffo.status == "partial"
    assert set(ffo.missing) == {"gains_on_sale", "impairments"}
    assert by_name["price_to_ffo"].value == pytest.approx(1000 / 145)
    assert by_name["ffo_per_share"].value == pytest.approx(1.45)
    affo = by_name["affo"]
    assert affo.status == "unavailable" and affo.missing == ["recurring_capex"]
    assert affo.inputs["capital_expenditure_total"] == -80.0
    assert by_name["nav_per_share"].status == "unavailable"
    assert by_name["price_to_tangible_book"].status == "unsuitable"
    assert by_name["ev_to_sales"].status == "unsuitable"


def test_reit_caller_adjustments_affo_and_nav(tmp_path: Path) -> None:
    inputs = {
        "ffo": {
            "gains_on_sale": 20.0,
            "impairments": 5.0,
            "source": "10-K supplemental",
            "definition": "Nareit FFO as reconciled by the issuer",
        },
        "affo": {
            "recurring_capex": 30.0,
            "straight_line_rent": 2.0,
            "source": "10-K supplemental",
            "definition": "maintenance capex and leasing costs",
        },
        "nav": {
            "asset_value": 2000.0,
            "other_assets": 100.0,
            "liabilities": 900.0,
            "preferred_equity": 0.0,
            "minority_interest": 50.0,
            "currency": "USD",
            "as_of": "2027-01-01T00:00:00Z",
            "source": "analyst model",
            "definition": "cap-rate value of in-place NOI",
        },
    }
    report = run(
        tmp_path,
        profile("Real Estate", "REIT - Industrial"),
        REIT_STATEMENTS,
        inputs=inputs,
    )
    by_name = metrics(report)
    ffo = by_name["ffo"]
    assert ffo.value == 130.0 and ffo.status == "ok"
    assert ffo.definition == "Nareit FFO as reconciled by the issuer"
    affo = by_name["affo"]
    assert affo.value == 98.0 and affo.status == "ok"
    assert by_name["price_to_affo"].value == pytest.approx(1000 / 98)
    nav = by_name["nav_per_share"]
    # (2000 + 100 - 900 - 0 - 50) / 100 shares.
    assert nav.value == pytest.approx(11.5) and nav.status == "ok"
    assert nav.source == "analyst model"
    price_nav = by_name["price_to_nav"]
    assert price_nav.value == pytest.approx(10 / 11.5)
    assert price_nav.inputs["premium_pct"] == pytest.approx((10 / 11.5 - 1) * 100)


def test_software_metrics(tmp_path: Path) -> None:
    statements = {
        ("income", "annual"): [
            income(date(2026, 12, 31), revenue=500.0, operating_income=150.0),
            income(date(2025, 12, 31), revenue=400.0, operating_income=100.0),
        ]
    }
    report = run(tmp_path, profile("Technology", "Software - Application"), statements)
    assert report.classification == "software"
    by_name = metrics(report)
    assert by_name["ev_to_sales"].value == pytest.approx(1150 / 500)
    assert by_name["ev_to_sales"].status == "ok"
    assert by_name["revenue_growth"].value == pytest.approx(25.0)
    assert by_name["operating_margin"].value == pytest.approx(30.0)
    rule = by_name["rule_of_40"]
    assert rule.value == pytest.approx(55.0) and rule.status == "ok"
    assert "revenue_growth_pct + operating_margin_pct" in rule.formula
    for name in ("price_to_tangible_book", "ffo", "nav_per_share", "return_on_equity"):
        assert by_name[name].status == "unsuitable"


def test_software_vendor_ev_fallback_is_partial(tmp_path: Path) -> None:
    statements = {
        ("income", "annual"): [
            income(date(2026, 12, 31), revenue=500.0, operating_income=150.0),
            income(date(2025, 12, 31), revenue=400.0, operating_income=100.0),
        ]
    }
    vendor = ev(
        enterprise_value=None,
        equity_plus_net_debt=None,
        vendor_ev=1200.0,
        vendor_currency="USD",
        vendor_source="yfinance",
        missing=["debt", "preferred_equity", "minority_interest"],
    )
    report = run(
        tmp_path,
        profile("Technology", "Software - Infrastructure"),
        statements,
        enterprise=vendor,
    )
    metric = metrics(report)["ev_to_sales"]
    assert metric.status == "partial" and metric.value == pytest.approx(1200 / 500)
    assert metric.missing == ["ev_definition"] and metric.source == "yfinance"


def test_other_and_caller_override(tmp_path: Path) -> None:
    report = run(tmp_path, profile("Consumer Cyclical", "Auto Manufacturers"), {})
    assert report.classification == "other"
    assert all(m.status == "unsuitable" for m in report.metrics)
    # A real-estate operating company is not classified as a REIT.
    assert classify(profile("Real Estate", "Real Estate - Development")) == "other"
    override = run(
        tmp_path,
        profile("Consumer Cyclical", "Auto Manufacturers"),
        REIT_STATEMENTS,
        classification="reit",
    )
    assert override.classification == "reit"
    assert override.classification_source == "caller"
    assert metrics(override)["ffo"].value == 145.0


def test_invalid_inputs_and_classification(tmp_path: Path) -> None:
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            profile("Real Estate", "REIT - Industrial"),
            REIT_STATEMENTS,
            classification="insurance",
        )
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            profile("Real Estate", "REIT - Industrial"),
            REIT_STATEMENTS,
            inputs={"nav": {"asset_value": 1.0}},
        )
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            profile("Real Estate", "REIT - Industrial"),
            REIT_STATEMENTS,
            inputs={"bogus": {}},
        )


def test_reit_annual_pair_when_ltm_da_missing(tmp_path: Path) -> None:
    statements: dict[tuple[str, str], list[Any]] = {
        ("balance", "quarterly"): [balance(date(2026, 12, 31), shares_outstanding_end=100.0)],
        ("income", "ltm"): [income(date(2026, 9, 30), kind="ltm", net_income_common=70.0)],
        ("cashflow", "ltm"): [
            cashflow(
                date(2026, 9, 30),
                kind="ltm",
                depreciation_and_amortization=None,
                intangible_amortization=10.0,
            )
        ],
        ("income", "annual"): [income(date(2025, 12, 31))],
        ("cashflow", "annual"): [
            cashflow(
                date(2025, 12, 31),
                depreciation_and_amortization=None,
                depreciation=80.0,
                intangible_amortization=10.0,
            )
        ],
    }
    report = run(tmp_path, profile("Real Estate", "REIT - Specialty"), statements)
    ffo = metrics(report)["ffo"]
    # Annual pair: 55 + 80 + 10, not the LTM income with missing D&A.
    assert ffo.value == 145.0 and ffo.period == "annual ending 2025-12-31"
    assert ffo.inputs["depreciation"] == 80.0
