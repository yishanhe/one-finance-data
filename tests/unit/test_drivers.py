from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.core.drivers import driver_period
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import BalanceSheet, CashFlow, IncomeStatement, StatementCitation
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_valuation import SHEET


def yahoo[T: (IncomeStatement, BalanceSheet, CashFlow)](row: T, year: int, **values: float) -> T:
    end = date(year, 12, 31)
    refs = {k: StatementCitation(end=end, unit="USD", raw_value=v) for k, v in values.items()}
    return row.model_copy(
        update=dict(
            **values,
            source="yfinance",
            fiscal_date=end,
            fiscal_start=None,
            period_kind="instant" if isinstance(row, BalanceSheet) else "annual",
            currency_confirmed=True,
            citations=refs,
        )
    )


def annual_data() -> tuple[IncomeStatement, list[BalanceSheet], CashFlow]:
    r = row_fixture()
    assert r.cashflow
    fy = yahoo(
        r.income[0],
        2025,
        revenue=200.0,
        ebit=80.0,
        pretax_income=60.0,
        income_tax_expense=15.0,
        interest_expense=5.0,
    )
    sheets = [
        yahoo(
            SHEET,
            year,
            inventory=10.0,
            accounts_receivable=ar,
            accounts_payable=30.0,
            total_debt=debt,
        )
        for year, ar, debt in [(2025, 16.0, 110.0), (2024, 10.0, 90.0)]
    ]
    cf = yahoo(
        r.cashflow,
        2025,
        capital_expenditure=9.0,
        depreciation_and_amortization=5.0,
        operating_cash_flow=55.0,
        change_in_working_capital=-8.0,
    )
    return fy, sheets, cf


def test_drivers(tmp_path: Path) -> None:
    fy, sheets, cf = annual_data()
    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [
            [
                fy,
                fy.model_copy(
                    update={"citations": {"interest_expense": fy.citations["interest_expense"]}}
                ),
            ],
            sheets,
            [cf],
        ]
        result = client.get_drivers("abc")
        with pytest.raises(InvalidArgumentError):
            client.get_drivers("abc", limit=6)
    assert result.errors["income"] == "INSUFFICIENT_HISTORY"
    assert len(result.periods) == 1
    p = result.periods[0]
    assert p.ebit_margin == 0.4 and p.nopat == 60.0
    assert p.operating_working_capital == -4.0 and p.change_in_operating_working_capital == 6.0
    assert p.reported_working_capital_cash_effect == -8.0
    assert p.cash_after_capex == 46.0 and p.unlevered_fcf == 50.0
    assert p.citations["opening_inventory"].end.year == 2024
    assert not p.exclusions


def test_driver_input_alignment() -> None:
    fy, sheets, cf = annual_data()
    ending, opening = sheets
    p = driver_period(fy, {ending.fiscal_date: ending}, cf)
    assert p.unlevered_fcf is None and p.cash_after_capex == 46
    mixed = opening.model_copy(update={"currency": "EUR"})
    p = driver_period(
        fy, {s.fiscal_date: s for s in [ending, mixed]}, cf.model_copy(update={"currency": "EUR"})
    )
    assert p.cash_after_capex is None and p.opening_balance_date is None
    p = driver_period(
        fy.model_copy(update={"pretax_income": -1.0}), {s.fiscal_date: s for s in sheets}, cf
    )
    assert p.effective_tax_rate is None and p.unlevered_fcf is None
