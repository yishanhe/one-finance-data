"""Unit economics: payback, LTV, cohorts, concentration (R052)."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.filing_tables import FilingSource, FilingTables
from onefinance.core.models import FinancialRatios, IncomeStatement
from onefinance.core.operating_metrics import MetricPassage, OperatingMetric
from onefinance.core.unit_economics import build_unit_economics

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def income() -> IncomeStatement:
    return IncomeStatement(
        symbol="CRM",
        period="annual",
        fiscal_date=date(2026, 1, 31),
        revenue=40_000.0,
        cost_of_revenue=10_000.0,
        gross_profit=30_000.0,
        operating_income=8_000.0,
        net_income=6_000.0,
        eps_basic=6.0,
        eps_diluted=5.8,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        selling_and_marketing=12_000.0,
        sga_expenses=16_000.0,
        research_and_development=6_000.0,
    )


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def get_financials(
        self, symbol: str, statement: str, period: str, *, no_cache: bool = False
    ) -> list[IncomeStatement]:
        if self.fail:
            raise InsufficientDataError("no statements")
        return [income()]

    def get_ratios(
        self, symbol: str, period: str, *, no_cache: bool = False
    ) -> list[FinancialRatios]:
        return [
            FinancialRatios(
                symbol="CRM",
                period="annual",
                fiscal_date=date(2026, 1, 31),
                gross_margin=0.74,
                source="test-provider",
                fetched_at=NOW,
            )
        ]

    def get_filing_tables(
        self,
        symbol: str,
        *,
        form: str,
        scope: str,
        query: str | None = None,
        limit: int = 30,
        no_cache: bool = False,
    ) -> FilingTables:
        metrics = []
        if query == "retention":
            metrics = [
                OperatingMetric(
                    accession="acc-1",
                    metric="retention",
                    rows=[],
                    narrative_values=[],
                    passages=[
                        MetricPassage(
                            kind="numeric_mention",
                            start=0,
                            end=60,
                            text="net revenue retention was 108% for the period",
                        )
                    ],
                    passage_matches=1,
                )
            ]
        return FilingTables(
            symbol=symbol,
            form=form,
            scope=scope,
            query=query,
            filings=[
                FilingSource(
                    form_type=form,
                    cik="1",
                    predecessor_excerpt=None,
                    accession="acc-1",
                    filing_date=date(2026, 3, 1),
                    period_end=date(2026, 1, 31),
                    url="https://example.invalid/filing",
                    fetched_at=NOW,
                    matches=len(metrics),
                )
            ],
            filing_history={},
            total_matches=len(metrics),
            offset=0,
            next_offset=None,
            cells=[],
            snippets=[],
            segments=[],
            metrics=metrics,
            debt=[],
        )


CALLER = {
    "churn": {
        "rate": 12,
        "unit": "percent",
        "period": "annual",
        "basis": "logo_churn",
        "source": "caller model",
        "definition": "illustrative annual logo churn",
    },
    "arpu": {
        "value": 1200,
        "period": "annual",
        "unit": "USD",
        "source": "caller model",
        "definition": "illustrative ARPU per customer per year",
    },
    "cac": {
        "value": 600,
        "unit": "USD",
        "source": "caller model",
        "definition": "illustrative fully loaded CAC",
    },
}


def build(inputs: dict[str, Any] | None = None, client: FakeClient | None = None) -> Any:
    return build_unit_economics(client or FakeClient(), "CRM", inputs=inputs)  # type: ignore[arg-type]


def test_disclosed_margin_and_blended_math() -> None:
    result = build(CALLER)
    assert result.disclosed.latest_gross_margin == pytest.approx(0.75)
    assert result.disclosed.ratio_gross_margin == pytest.approx(0.74)
    assert result.disclosed.periods[0].selling_and_marketing == 12_000.0
    assert any(e.kind == "retention" for e in result.disclosed.operating_metric_evidence)
    blended = result.blended
    assert blended is not None and blended.basis == "blended"
    # ARPU 100/mo, margin 75% -> 75/mo gross; CAC 600 -> 8 months simple.
    assert blended.payback_months_simple == pytest.approx(8.0)
    assert blended.monthly_churn == pytest.approx(1 - 0.88 ** (1 / 12))
    assert blended.annual_churn == pytest.approx(0.12)
    assert blended.ltv_infinite is not None and blended.ltv_horizon is not None
    assert blended.ltv_horizon < blended.ltv_infinite
    assert blended.ltv_cac_horizon == pytest.approx(blended.ltv_horizon / 600)
    assert blended.payback_months_churn_adjusted is not None
    assert blended.payback_months_churn_adjusted > blended.payback_months_simple
    names = {table.name for table in result.sensitivity}
    assert names == {"churn_x_margin", "cac_x_arpu"}
    churn_table = next(t for t in result.sensitivity if t.name == "churn_x_margin")
    assert len(churn_table.cells) == 25
    # Higher churn at the same margin means lower LTV.
    same_margin = [c for c in churn_table.cells if c.column_value == pytest.approx(0.75)]
    ltvs = [c.ltv for c in sorted(same_margin, key=lambda c: c.row_value)]
    assert ltvs == sorted(ltvs, reverse=True)


def test_disclosed_only_is_partial_with_missing_inputs() -> None:
    result = build()
    assert result.status == "partial"
    assert result.blended is not None  # margin disclosed, rest missing
    assert set(result.missing_inputs) >= {"arpu_monthly", "cac", "monthly_churn"}
    assert result.blended.ltv_horizon is None
    assert result.blended.payback_months_simple is None
    assert any("not cohort" in note for note in result.limitations)


def test_cohort_curve_truncates_and_is_not_blended() -> None:
    inputs = {
        **CALLER,
        "cohorts": [
            {
                "name": "2025 cohort (illustrative)",
                "initial_customers": 1000,
                "retention_curve": [1.0, 0.95, 0.92, 0.90],
                "source": "caller cohort export",
                "definition": "monthly logo survival, illustrative",
            },
            {
                "name": "no curve cohort",
                "source": "caller",
                "definition": "named cohort without a curve",
            },
        ],
    }
    result = build(inputs)
    cohort = result.cohorts[0]
    assert cohort.economics.basis == "cohort"
    # 100 * 0.75 * (1 + .95 + .92 + .90), undiscounted.
    assert cohort.economics.ltv_horizon == pytest.approx(75 * 3.77)
    assert cohort.economics.ltv_infinite is None
    assert any("truncates" in note for note in cohort.economics.notes)
    assert cohort.economics.status == "partial"
    empty = result.cohorts[1]
    assert empty.economics.ltv_horizon is None
    assert "retention_curve" in empty.economics.missing


def test_survivors_and_tail_churn() -> None:
    inputs = {
        **CALLER,
        "cohorts": [
            {
                "name": "survivors cohort",
                "initial_customers": 100,
                "survivors": [100, 90, 85],
                "tail_churn": {
                    "rate": 0.02,
                    "period": "monthly",
                    "basis": "logo_churn",
                    "source": "caller",
                    "definition": "assumed tail churn",
                },
                "source": "caller",
                "definition": "monthly survivors",
            }
        ],
    }
    result = build(inputs)
    cohort = result.cohorts[0]
    assert cohort.survival == [1.0, 0.9, 0.85]
    assert cohort.economics.ltv_infinite is not None
    assert cohort.economics.ltv_horizon is not None
    assert cohort.economics.ltv_horizon > 75 * 2.75


def test_net_retention_above_100_and_discount() -> None:
    inputs = {
        "retention": {
            "rate": 1.08,
            "period": "annual",
            "basis": "net_retention",
            "source": "caller",
            "definition": "net revenue retention",
        },
        "arpu": CALLER["arpu"],
        "cac": CALLER["cac"],
        "discount_rate_annual": 0.10,
    }
    result = build(inputs)
    blended = result.blended
    assert blended is not None
    assert blended.monthly_churn is not None and blended.monthly_churn < 0
    assert blended.expected_lifetime_months is None
    assert blended.ltv_infinite is not None  # discount exceeds expansion
    assert any("net retention" in note for note in result.limitations)


def test_concentration_flagged_not_adjusted() -> None:
    inputs = {
        **CALLER,
        "concentration": [
            {
                "label": "largest customer",
                "share": 30,
                "unit": "percent",
                "source": "caller",
                "definition": "share of revenue",
            }
        ],
    }
    with_concentration = build(inputs)
    without = build(CALLER)
    assert with_concentration.concentration[0].flag == "elevated"
    assert with_concentration.concentration[0].share == pytest.approx(0.30)
    assert with_concentration.blended is not None and without.blended is not None
    assert with_concentration.blended.ltv_horizon == without.blended.ltv_horizon


def test_cac_derivations_are_labeled() -> None:
    spend = {
        "churn": CALLER["churn"],
        "arpu": CALLER["arpu"],
        "acquisition_spend": {
            "value": 1_200_000,
            "unit": "USD",
            "source": "caller",
            "definition": "paid acquisition spend",
        },
        "new_customers": {
            "value": 2000,
            "source": "caller",
            "definition": "new logos",
        },
    }
    result = build(spend)
    assert result.blended is not None and result.blended.cac == pytest.approx(600.0)
    cac_assumption = next(a for a in result.assumptions if a.name == "cac")
    assert cac_assumption.origin == "derived"
    # Disclosed S&M is not used without the explicit flag.
    no_flag = build(
        {
            "churn": CALLER["churn"],
            "arpu": CALLER["arpu"],
            "new_customers": spend["new_customers"],
        }
    )
    assert no_flag.blended is not None and no_flag.blended.cac is None
    flagged = build(
        {
            "churn": CALLER["churn"],
            "arpu": CALLER["arpu"],
            "new_customers": spend["new_customers"],
            "use_disclosed_sm_as_acquisition_spend": True,
        }
    )
    assert flagged.blended is not None
    assert flagged.blended.cac == pytest.approx(12_000.0 / 2000)


def test_validation_and_no_inputs() -> None:
    with pytest.raises(InvalidArgumentError):
        build({"churn": CALLER["churn"], "retention": CALLER["churn"]})
    with pytest.raises(InvalidArgumentError):
        build(
            {
                "gross_margin": {
                    "value": 1.5,
                    "source": "caller",
                    "definition": "bad margin",
                }
            }
        )
    with pytest.raises(InsufficientDataError):
        build({"include_provider": False}, client=FakeClient(fail=True))
