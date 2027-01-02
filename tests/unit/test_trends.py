from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from onefinance.core.borrowing_notes import BorrowingNoteEvidence, BorrowingNoteResolver
from onefinance.core.models import IncomeStatement, StatementCitation
from onefinance.core.trends import trend_period
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_valuation import SHEET


def income(year: int, revenue: float, q: int = 0) -> IncomeStatement:
    start = date(year, 3 * q - 2 if q else 1, 1)
    end = date(year, 3 * q if q else 12, 30 if q in (2, 3) else 31)
    values = dict(
        revenue=float(revenue),
        operating_income=float(revenue - 60),
        gross_profit=float(revenue - 30),
        net_income_attributable=float(revenue - 80),
        pretax_income=40.0,
        income_tax_expense=10.0,
    )
    refs = {k: StatementCitation(start=start, end=end, unit="USD") for k in values}
    return (
        row_fixture()
        .income[0]
        .model_copy(
            update=dict(
                **values,
                source="edgar",
                period_kind="quarterly" if q else "annual",
                fiscal_start=start,
                fiscal_date=end,
                citations=refs,
            )
        )
    )


def test_annual_trends(tmp_path: Path) -> None:
    rows = [income(2025 - i, r) for i, r in enumerate([120, 100, 80, 60])]
    sheets = []
    for row in rows[:2]:
        values = dict(total_equity=100.0, total_debt=50.0, cash_and_equivalents=10.0)
        refs = {
            k: StatementCitation(
                unit="USD",
                end=row.fiscal_date,
                source_field="StockholdersEquity" if k == "total_equity" else k,
            )
            for k in values
        }
        sheets.append(
            SHEET.model_copy(
                update=dict(
                    **values,
                    source="edgar",
                    period_kind="instant",
                    fiscal_date=row.fiscal_date,
                    citations=refs,
                )
            )
        )
    cash = row_fixture().cashflow
    assert cash
    fy = rows[0]
    cf = cash.model_copy(
        update=dict(
            source="edgar",
            period_kind="annual",
            fiscal_start=fy.fiscal_start,
            fiscal_date=fy.fiscal_date,
            operating_cash_flow=50.0,
            citations={
                "operating_cash_flow": StatementCitation(
                    start=fy.fiscal_start, end=fy.fiscal_date, unit="USD"
                )
            },
        )
    )
    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [rows, [], sheets, [cf]]
        result = client.get_trends("abc", limit=1)
    assert result.metadata()["data_quality"] == "partial"
    m = result.periods[0].metrics
    assert m["revenue_yoy"] == pytest.approx(0.2)
    assert m["revenue_yoy_acceleration_pp"] == pytest.approx(-5)
    assert m["revenue_cagr_3y"] == pytest.approx(2 ** (1 / 3) - 1)
    assert m["operating_margin_yoy_bps"] == pytest.approx(1000)
    assert m["incremental_operating_margin_yoy"] == 1
    assert m["roe"] == 0.4 and m["roic"] == pytest.approx(45 / 140)
    debt = result.periods[0].roic_debt
    assert debt and debt.complete and debt.closing.basis == "reported"
    assert m["cash_conversion"] == 1.25
    assert m["net_income_attributable_cagr_3y"] is None


@pytest.mark.parametrize(("debt_notes", "roic"), [(False, None), (True, 45 / 140)])
def test_debt_notes_are_opt_in(tmp_path: Path, debt_notes: bool, roic: float | None) -> None:
    rows = [income(2025 - i, r) for i, r in enumerate([120, 100])]
    sheets = []
    notes = {}
    for row in rows:
        values = dict(total_equity=100.0, long_term_debt=50.0, cash_and_equivalents=10.0)
        refs = {
            k: StatementCitation(
                unit="USD",
                end=row.fiscal_date,
                cik="0000000001",
                accession="a",
                source_field="StockholdersEquity" if k == "total_equity" else k,
            )
            for k in values
        }
        sheet = SHEET.model_copy(
            update=dict(
                **values,
                total_debt=None,
                source="edgar",
                period_kind="instant",
                fiscal_date=row.fiscal_date,
                citations=refs,
            )
        )
        sheets.append(sheet)
        notes[row.fiscal_date] = BorrowingNoteEvidence(
            accession="a",
            cik="0000000001",
            fiscal_date=row.fiscal_date,
            currency="USD",
            scope_status="verified_complete",
            short_term_scope="explicit_zero",
            observed={"long_term_debt": 50.0},
            citations={"long_term_debt": refs["long_term_debt"]},
        )
    with (
        research_client(tmp_path) as client,
        patch.object(
            BorrowingNoteResolver, "resolve", lambda self, sheet, **kw: notes[sheet.fiscal_date]
        ),
    ):
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [rows, [], sheets, []]
        period = client.get_trends("abc", limit=1, debt_notes=debt_notes).periods[0]
    assert period.metrics["roic"] == (pytest.approx(roic) if roic else None)
    assert period.roic_debt and period.roic_debt.complete is debt_notes


def test_quarterly_chain() -> None:
    rows = [income(2025 - i // 4, 120 - i * 10, 4 - i % 4) for i in range(6)]
    m = trend_period(rows, {}, {}).metrics
    assert m["revenue_qoq"] == pytest.approx(120 / 110 - 1)
    assert m["revenue_yoy"] == 0.5 and m["net_income_attributable_yoy"] is None
    assert m["revenue_yoy_acceleration_pp"] == pytest.approx(100 * (0.5 - (110 / 70 - 1)))
    rows.pop(2)
    gap = trend_period(rows, {}, {})
    assert gap.exclusions["revenue_yoy"] == "insufficient_contiguous_periods"
    assert gap.metrics["revenue_qoq"] is not None
    rows[1] = rows[1].model_copy(update={"currency": "EUR"})
    assert trend_period(rows, {}, {}).metrics["revenue_qoq"] is None


def test_quality_cash_cycle_prior_balances_and_gap() -> None:
    from onefinance.core.earnings_quality import build_quality
    from onefinance.core.models import BalanceSheet

    rows = [income(2025 - i // 4, 120 if i == 0 else 100, 4 - i % 4) for i in range(5)]
    current = rows[0]
    rows[0] = current.model_copy(
        update=dict(
            cost_of_revenue=60.0,
            citations={**current.citations, "cost_of_revenue": current.citations["revenue"]},
        )
    )
    sheets: dict[date, BalanceSheet] = {}
    for i, ar, inv in [(0, 15, 12), (1, 9, 6), (4, 10, 10)]:
        end = rows[i].fiscal_date
        values = dict(accounts_receivable=float(ar), inventory=float(inv), accounts_payable=6.0)
        sheets[end] = SHEET.model_copy(
            update=dict(
                **values,
                source="edgar",
                period_kind="instant",
                fiscal_date=end,
                citations={k: StatementCitation(unit="USD", end=end) for k in values},
            )
        )
    periods = [trend_period(rows[i:], sheets, {}) for i in range(5)]
    q = build_quality(periods, rows, sheets, [])
    m = q.periods[0].metrics
    assert m["accounts_receivable_vs_revenue_pp"] == pytest.approx(30)
    assert m["inventory_vs_revenue_pp"] == pytest.approx(0)
    assert m["cash_conversion_cycle_days"] == pytest.approx(92 * (12 / 120 + 9 / 60 - 6 / 60))
    assert m["free_cash_flow"] is None and q.periods[0].net_to_cash.status == "unavailable"
    assert q.quarters["operating_income_qoq_change"].status == "single_positive"
    rows.pop(1)
    broken = build_quality([trend_period(rows[i:], sheets, {}) for i in range(4)], rows, sheets, [])
    assert broken.gaps == [{"after": date(2025, 6, 30), "before": date(2025, 10, 1)}]
    assert broken.quarters["operating_income"].status == "positive_unconfirmed"
    assert broken.periods[0].metrics["accounts_receivable_vs_revenue_pp"] is None


def test_allocation_share_basis_and_negative_fcf() -> None:
    from onefinance.core.allocation import allocation_period

    fy = income(2025, 120)
    period = trend_period([fy], {}, {})

    def shares(year: int, filing: str, count: float) -> StatementCitation:
        return StatementCitation(
            end=date(year, 12, 31),
            source_field="CommonStockSharesOutstanding",
            unit="shares",
            raw_value=count,
            split_basis=filing,
            accession=filing,
        )

    key = "shares_outstanding_end"
    sheets = {}
    for year, debt, refs in [
        (2024, 60.0, [shares(2024, "A", 10), shares(2024, "B", 100)]),
        (2025, 45.0, [shares(2025, "B", 102), shares(2025, "C", 204)]),
    ]:
        end = date(year, 12, 31)
        sheets[end] = SHEET.model_copy(
            update=dict(
                source="edgar",
                fiscal_date=end,
                period_kind="instant",
                total_debt=debt,
                citations={key: refs[-1], "total_debt": StatementCitation(end=end, unit="USD")},
                vintages={key: refs},
            )
        )
    cash = row_fixture().cashflow
    assert cash
    amounts = dict(
        operating_cash_flow=5.0,
        capital_expenditure=10.0,
        common_stock_repurchased=20.0,
        dividends_paid=0.0,
        stock_based_compensation=8.0,
    )
    flow = cash.model_copy(
        update=dict(
            **amounts,
            fiscal_start=fy.fiscal_start,
            fiscal_date=fy.fiscal_date,
            source="edgar",
            period_kind="annual",
            citations={
                k: StatementCitation(start=fy.fiscal_start, end=fy.fiscal_date, unit="USD")
                for k in amounts
            },
        )
    )
    result = allocation_period(period, fy, flow, sheets)
    assert result.metrics["buybacks"] == 20 and result.metrics["net_share_change"] == 2
    assert result.metrics["net_share_change_pct"] == 2
    assert result.inputs["closing_shares_outstanding"].citation.accession == "B"
    assert result.metrics["debt_balance_reduction"] == 15
    assert result.metrics["observed_net_repayment"] is None
    assert result.metrics["fcf_after_distributions"] == -25
    assert all(v is None for v in result.to_fcf.values())
    sheets[fy.fiscal_date] = sheets[fy.fiscal_date].model_copy(update={"vintages": {}})
    mismatch = allocation_period(period, fy, flow, sheets)
    assert mismatch.metrics["net_share_change"] is None
    assert mismatch.exclusions["net_share_change"] == "no_common_split_basis"
    assert mismatch.inputs["closing_shares_outstanding"].value == 204
