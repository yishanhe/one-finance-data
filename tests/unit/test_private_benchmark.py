"""Private-company benchmarking (R101): mapping, flags, variance, covenants."""

from typing import Any, cast

import pytest

from onefinance.core.comps import PeerMetric, PeerRow
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.private_benchmark import (
    _parse,
    build_private_benchmark,
    calculate_private_benchmark,
    enrich_peer_row,
)

BASE: dict[str, Any] = {
    "name": "Acme Private (illustrative)",
    "illustrative": True,
    "currency": "USD",
    "unit": "USD millions",
    "accounting_basis": "US GAAP, audited",
    "source": "caller board pack",
    "fiscal_year_end": "12-31",
    "statements": [
        {
            "period_label": "FY2024",
            "period_start": "2024-01-01",
            "period_end": "2024-12-31",
            "source": "audited statements",
            "revenue": 100.0,
            "net_income": 10.0,
        },
        {
            "period_label": "FY2025",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "source": "audited statements",
            "revenue": 120.0,
            "gross_profit": 72.0,
            "operating_income": 24.0,
            "ebitda": 30.0,
            "net_income": 15.0,
            "operating_cash_flow": 28.0,
            "capex": 8.0,
            "cash": 10.0,
            "total_debt": 90.0,
            "interest_expense": 6.0,
            "scheduled_principal": 10.0,
        },
    ],
    "peers": [],
}


def peer(symbol: str, **metrics: float) -> PeerRow:
    units = {
        "revenue_growth": ("FY_YoY", "fraction"),
        "ebitda_margin": ("FY", "fraction"),
        "ev_to_sales": ("current_ev/FY", "multiple"),
        "ev_to_ebitda": ("current_ev/FY", "multiple"),
        "net_leverage_x": ("latest_balance/FY", "multiple"),
    }
    return PeerRow(
        symbol=symbol,
        fiscal_date=None,
        prior_fiscal_date=None,
        cashflow_date=None,
        balance_date=None,
        ratio_date=None,
        equity_at=None,
        currency="USD",
        equity_value=None,
        enterprise_value=None,
        sources={"income": "fmp"},
        fetched_at={},
        metrics={
            name: PeerMetric(value=value, basis=units[name][0], unit=units[name][1])
            for name, value in metrics.items()
        },
        exclusions={},
        warnings=[],
        errors={},
    )


PEERS = [
    peer(
        "AAA",
        revenue_growth=0.10,
        ebitda_margin=0.20,
        ev_to_sales=4.0,
        ev_to_ebitda=16.0,
        net_leverage_x=2.0,
    ),
    peer(
        "BBB",
        revenue_growth=0.30,
        ebitda_margin=0.30,
        ev_to_sales=6.0,
        ev_to_ebitda=20.0,
        net_leverage_x=4.0,
    ),
    peer(
        "CCC",
        revenue_growth=0.20,
        ebitda_margin=0.25,
        ev_to_sales=5.0,
        ev_to_ebitda=18.0,
        net_leverage_x=3.0,
    ),
]


def calc(inputs: dict[str, Any], peers: list[PeerRow] = PEERS) -> Any:
    return calculate_private_benchmark(_parse(inputs), peers)


def test_same_basis_metrics_and_peer_stats() -> None:
    r = calc(BASE)
    assert r.private_metrics["revenue_growth"].value == pytest.approx(0.20)
    assert r.private_metrics["ebitda_margin"].value == pytest.approx(0.25)
    assert r.private_metrics["fcf_margin"].value == pytest.approx(20 / 120)
    assert r.private_metrics["fcf_margin"].source_field == "operating_cash_flow-capex"
    assert r.private_metrics["cash_conversion"].value == pytest.approx(20 / 30)
    assert r.private_metrics["net_leverage_x"].value == pytest.approx(80 / 30)
    assert r.private_metrics["interest_coverage"].value == pytest.approx(5.0)
    assert r.private_metrics["rule_of_40"].value == pytest.approx(45.0)
    stats = r.statistics["revenue_growth"]
    assert stats.count == 3
    assert stats.median == pytest.approx(0.20)
    assert stats.p25 == pytest.approx(0.15)
    assert stats.p75 == pytest.approx(0.25)
    assert stats.target_premium_pct == pytest.approx(0.0)
    # No caller valuation: EV multiples missing, never peer-estimated,
    # but peer medians and implied EV are still shown with n.
    assert r.private_exclusions["ev_to_sales"] == "valuation_input_missing"
    assert "valuation.enterprise_value" in r.missing_inputs
    implied = {row.metric: row for row in r.implied_valuation}
    assert implied["ev_to_sales"].implied_enterprise_value == pytest.approx(5.0 * 120)
    assert implied["ev_to_ebitda"].implied_enterprise_value == pytest.approx(18.0 * 30)
    assert implied["ev_to_ebitda"].peer_count == 3
    assert r.privacy.sent_to_providers is False
    assert r.privacy.cached_in_shared_layer is False
    assert r.company.origin == "caller_supplied_private"
    assert r.status == "partial"  # budget/covenants/kpis/valuation missing


def test_valuation_enables_ev_multiples() -> None:
    r = calc(
        {
            **BASE,
            "valuation": {
                "enterprise_value": 600.0,
                "as_of": "2026-01-15",
                "basis": "caller transaction indication",
                "source": "caller",
            },
        }
    )
    assert r.private_metrics["ev_to_sales"].value == pytest.approx(5.0)
    assert r.private_metrics["ev_to_ebitda"].value == pytest.approx(20.0)
    assert r.statistics["ev_to_ebitda"].target_premium_pct == pytest.approx((20 / 18 - 1) * 100)
    stale = calc(
        {
            **BASE,
            "valuation": {
                "enterprise_value": 600.0,
                "source": "caller",
            },
        }
    )
    assert stale.private_exclusions["ev_to_sales"] == "valuation_as_of_missing"


def test_accounting_flags_field_level_and_declared() -> None:
    inputs = {
        **BASE,
        "accounting_differences": [
            {
                "code": "owner_compensation",
                "description": "Owner salary below market by caller estimate.",
                "affected_fields": ["operating_income"],
                "quantified_amount": 2.0,
            }
        ],
        "statements": [
            BASE["statements"][0],
            {
                **BASE["statements"][1],
                "stock_compensation": 5.0,
                "capitalized_costs": 3.0,
                "non_recurring_items": -4.0,
                "related_party_revenue": 12.0,
            },
        ],
    }
    r = calc(inputs)
    codes = {(f.code, f.origin) for f in r.accounting_flags}
    assert ("owner_compensation", "caller_declared") in codes
    assert ("sbc_treatment_unknown", "field_level") in codes
    assert ("capitalized_costs", "field_level") in codes
    assert ("non_recurring_included", "field_level") in codes
    assert ("related_party", "field_level") in codes
    # Flagged, not adjusted: EBITDA margin unchanged.
    assert r.private_metrics["ebitda_margin"].value == pytest.approx(0.25)


def test_adjusted_ebitda_excluded_from_peer_stats() -> None:
    stmt = {k: v for k, v in BASE["statements"][1].items() if k != "ebitda"}
    stmt["adjusted_ebitda"] = 36.0
    r = calc({**BASE, "statements": [BASE["statements"][0], stmt]})
    assert r.private_metrics["ebitda_margin"].basis == "FY_caller_adjusted"
    stats = r.statistics["ebitda_margin"]
    assert stats.count == 0
    assert set(stats.excluded) == {"AAA", "BBB", "CCC"}
    assert any(f.code == "adjusted_ebitda" for f in r.accounting_flags)
    # Implied EV still uses the labelled adjusted base.
    implied = {row.metric: row for row in r.implied_valuation}
    assert implied["ev_to_ebitda"].private_base_field == "adjusted_ebitda"
    assert implied["ev_to_ebitda"].implied_enterprise_value == pytest.approx(18.0 * 36)


def test_budget_variance_exact_period_only() -> None:
    budget = {
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "source": "FY2025 budget",
        "lines": [
            {"field": "revenue", "amount": 110.0},
            {"field": "capex", "amount": 10.0},
            {"field": "ebitda", "amount": 0.0},
            {"field": "gross_profit", "amount": 80.0},
        ],
    }
    r = calc({**BASE, "budget": budget})
    assert r.budget_variance.status == "computed"
    rows = {row.field: row for row in r.budget_variance.rows}
    assert rows["revenue"].variance == pytest.approx(10.0)
    assert rows["revenue"].variance_pct == pytest.approx(10 / 110 * 100)
    assert rows["revenue"].favourable is True
    assert rows["capex"].favourable is True  # spent less than budget
    assert rows["ebitda"].variance_pct is None
    assert rows["ebitda"].exclusion == "zero_budget_pct_undefined"
    assert rows["gross_profit"].favourable is False

    mismatched = {**budget, "period_end": "2025-09-30"}
    r2 = calc({**BASE, "budget": mismatched})
    assert r2.budget_variance.status == "period_mismatch"
    assert all(row.variance is None for row in r2.budget_variance.rows)

    wrong_unit = {**budget, "unit": "USD thousands"}
    assert calc({**BASE, "budget": wrong_unit}).budget_variance.status == "unit_mismatch"


def test_covenant_headroom_waiver_and_step_up() -> None:
    covenants = [
        {  # net leverage 80/30 = 2.667 <= 3.0 compliant
            "name": "net leverage",
            "metric": "net_leverage",
            "operator": "<=",
            "threshold_x": 3.0,
            "test_date": "2025-12-31",
            "agreement": "Credit Agreement",
            "source": "caller terms",
        },
        {  # interest coverage 5.0, strict > 5.0 is a breach
            "name": "interest coverage",
            "metric": "interest_coverage",
            "operator": ">",
            "threshold_x": 5.0,
            "test_date": "2025-12-31",
            "source": "caller terms",
        },
        {  # waiver covering test date excludes the test
            "name": "waived leverage",
            "metric": "total_leverage",
            "operator": "<=",
            "threshold_x": 2.0,
            "test_date": "2025-12-31",
            "waiver_until": "2026-03-31",
            "source": "caller terms",
        },
        {  # unverified step-up must not select a threshold
            "name": "step-up leverage",
            "metric": "total_leverage",
            "operator": "<=",
            "threshold_x": 2.5,
            "test_date": "2025-12-31",
            "step_up": {"threshold_x": 3.5, "condition": "acquisition", "triggered": None},
            "source": "caller terms",
        },
        {  # verified step-up applies: total leverage 3.0 <= 3.5
            "name": "verified step-up",
            "metric": "total_leverage",
            "operator": "<=",
            "threshold_x": 2.5,
            "test_date": "2025-12-31",
            "step_up": {
                "threshold_x": 3.5,
                "condition": "acquisition",
                "triggered": True,
                "effective_from": "2025-06-01",
            },
            "source": "caller terms",
        },
        {  # test date without a matching statement is not computed
            "name": "mid-year test",
            "metric": "net_leverage",
            "operator": "<=",
            "threshold_x": 3.0,
            "test_date": "2025-06-30",
            "source": "caller terms",
        },
        {  # caller actual needs its definition
            "name": "defined ratio",
            "metric": "caller_defined",
            "operator": "<=",
            "threshold_x": 4.0,
            "test_date": "2025-12-31",
            "actual_x": 3.2,
            "source": "caller terms",
        },
    ]
    r = calc({**BASE, "covenants": covenants})
    rows = {row.name: row for row in r.covenants}
    assert rows["net leverage"].status == "compliant"
    assert rows["net leverage"].headroom_x == pytest.approx(3.0 - 80 / 30)
    assert rows["interest coverage"].status == "breach"
    assert rows["interest coverage"].compliant is False
    assert rows["waived leverage"].status == "waived"
    assert rows["waived leverage"].applicable_threshold_x is None
    assert rows["waived leverage"].compliant is None
    assert rows["step-up leverage"].status == "excluded"
    assert rows["step-up leverage"].exclusion == "unverified_step_up"
    assert rows["verified step-up"].status == "compliant"
    assert rows["verified step-up"].applicable_threshold_x == pytest.approx(3.5)
    assert rows["mid-year test"].status == "unavailable"
    assert rows["mid-year test"].exclusion == "test_date_mismatch"
    assert rows["defined ratio"].exclusion == "caller_actual_definition_missing"


def test_kpi_mapping_and_missing_inputs() -> None:
    r = calc(
        {
            **BASE,
            "kpis": [
                {
                    "name": "EBITDA margin (KPI)",
                    "value": 0.25,
                    "unit": "fraction",
                    "period_end": "2025-12-31",
                    "definition": "EBITDA / revenue",
                    "source": "board pack",
                    "peer_metric": "ebitda_margin",
                },
                {
                    "name": "NRR",
                    "value": 1.12,
                    "unit": "fraction",
                    "period_end": "2025-12-31",
                    "source": "board pack",
                },
                {
                    "name": "Bad unit",
                    "value": 25.0,
                    "unit": "percent",
                    "period_end": "2025-12-31",
                    "definition": "x",
                    "source": "board pack",
                    "peer_metric": "ebitda_margin",
                },
            ],
        }
    )
    rows = {row.name: row for row in r.kpis}
    assert rows["EBITDA margin (KPI)"].mapping_status == "mapped"
    assert rows["EBITDA margin (KPI)"].peer_median == pytest.approx(0.25)
    assert rows["NRR"].mapping_status == "unmapped"
    assert rows["Bad unit"].exclusion == "unit_mismatch"
    assert "kpis[NRR].definition" in r.missing_inputs


def test_no_peers_and_no_provider_calls() -> None:
    # object() client: any provider call would fail; private data is
    # never sent anywhere and peers are simply missing.
    r = build_private_benchmark(cast(Any, object()), inputs=BASE)
    assert r.peers == []
    assert "peers" in r.missing_inputs
    assert r.statistics["revenue_growth"].count == 0
    assert r.private_metrics["revenue_growth"].value == pytest.approx(0.20)


def test_invalid_inputs_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        build_private_benchmark(cast(Any, object()), inputs=None)
    dup = {**BASE, "statements": [BASE["statements"][1], BASE["statements"][1]]}
    with pytest.raises(InvalidArgumentError):
        _parse(dup)
    with pytest.raises(InvalidArgumentError):
        _parse({**BASE, "currency": "usd"})
    with pytest.raises(InvalidArgumentError):
        _parse({**BASE, "statements": []})


def test_stub_period_basis_not_compared_to_fy() -> None:
    stub = {
        **BASE["statements"][1],
        "period_label": "9M2025",
        "period_start": "2025-04-01",
        "period_type": "ytd",
    }
    r = calc({**BASE, "statements": [BASE["statements"][0], stub]})
    assert r.private_metrics["ebitda_margin"].basis == "YTD"
    assert r.statistics["ebitda_margin"].count == 0
    assert r.private_exclusions["revenue_growth"] == "non_annual_period"
    assert any(f.code == "fiscal_period_misalignment" for f in r.accounting_flags)


def test_peer_ebitda_derived_from_operating_income_plus_da() -> None:
    from tests.unit.test_comps import row_fixture

    row = row_fixture()
    fy, prior = row.income
    assert row.cashflow is not None
    derived = row.model_copy(
        update={
            "income": [fy.model_copy(update={"ebitda": None}), prior],
            "cashflow": row.cashflow.model_copy(update={"depreciation_and_amortization": 20.0}),
        }
    )
    peer_row = enrich_peer_row(derived)
    # Operating income 80 + D&A 20 = EBITDA 100 on revenue 500.
    assert peer_row.metrics["ebitda_margin"].value == pytest.approx(0.20)
    assert (
        peer_row.metrics["ebitda_margin"].source_field
        == "operating_income+depreciation_and_amortization"
    )
    assert peer_row.metrics["cash_conversion"].value == pytest.approx(0.60)
    assert peer_row.metrics["gross_leverage_x"].value == pytest.approx(2.0)
    assert "ebitda_derived_operating_income_plus_da" in peer_row.warnings
