"""Sum-of-the-parts: segment assumptions, one-time deductions, sensitivity."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.filing_tables import FilingTables
from onefinance.core.models import BalanceSheet, CompanyInfo, Quote
from onefinance.core.segments import SegmentFact, SegmentPeriod
from onefinance.core.sotp import SumOfParts
from tests.unit.test_research import research_client

NOW = datetime(2027, 1, 2, tzinfo=UTC)
PROFILE = CompanyInfo(
    symbol="ABC",
    name="ABC",
    sector="Technology",
    industry="Internet Content",
    currency="USD",
    market_cap=1000.0,
    shares_outstanding=100,
    source="test",
    fetched_at=NOW,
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
BALANCE = BalanceSheet(
    symbol="ABC",
    period="Q4",
    fiscal_date=date(2026, 12, 31),
    period_kind="instant",
    total_assets=2000.0,
    total_liabilities=1200.0,
    total_equity=800.0,
    cash_and_equivalents=100.0,
    total_debt=300.0,
    short_term_investments=50.0,
    preferred_equity=0.0,
    minority_interest=20.0,
    shares_outstanding_end=100.0,
    currency="USD",
    currency_confirmed=True,
    source="test",
    fetched_at=NOW,
)


def fact(member: str | None, value: float, **kw: Any) -> SegmentFact:
    fields: dict[str, Any] = dict(
        member=member,
        consolidation=None,
        role="member",
        tag="us-gaap:Revenues",
        value=value,
        table=1,
        row=1,
        column=1,
        context="c1",
    )
    fields.update(kw)
    return SegmentFact(**fields)


def period(
    metric: str, members: list[SegmentFact], adjustments: list[SegmentFact], consolidated: float
) -> SegmentPeriod:
    member_sum = sum(m.value for m in members)
    residual = consolidated - member_sum - sum(a.value for a in adjustments)
    return SegmentPeriod(
        accession="0000000000-27-000001",
        table=1,
        axis="business",
        metric=metric,
        start=date(2026, 1, 1),
        end=date(2026, 12, 31),
        currency="USD",
        members=members,
        adjustments=adjustments,
        consolidated=fact(None, consolidated, role="total"),
        member_sum=member_sum,
        residual=residual,
        reconciled=residual == 0,
        issues=[],
    )


SEGMENTS = [
    period(
        "revenue",
        [
            fact("abc:CoreMember", 400.0),
            fact("abc:CloudMember", 100.0),
            fact("us-gaap:AllOtherSegmentsMember", 10.0),
        ],
        [
            fact(
                None, -5.0, role="adjustment", consolidation="us-gaap:IntersegmentEliminationMember"
            )
        ],
        505.0,
    ),
    period(
        "operating_income",
        [
            fact("abc:CoreMember", 120.0),
            fact("abc:CloudMember", 20.0),
            fact("us-gaap:AllOtherSegmentsMember", -8.0),
        ],
        [fact(None, -12.0, role="adjustment", consolidation="us-gaap:CorporateNonSegmentMember")],
        120.0,
    ),
]
FILING = FilingTables(
    symbol="ABC",
    form="10-K",
    scope="segments",
    query=None,
    filings=[],
    filing_history={},
    total_matches=0,
    offset=0,
    next_offset=None,
    cells=[],
    snippets=[],
    segments=SEGMENTS,
    metrics=[],
    debt=[],
)

ASSUMPTIONS: dict[str, Any] = {
    "segments": [
        {
            "member": "CoreMember",
            "method": "ev_to_operating_income",
            "multiple": 10,
            "peers": ["META"],
            "source": "analyst model",
            "definition": "peer EV/operating income",
        },
        {
            "member": "abc:CloudMember",
            "method": "ev_to_sales",
            "multiple": 8,
            "ownership_pct": 80,
            "source": "analyst model",
            "definition": "peer EV/sales on filed revenue",
        },
        {
            "member": "us-gaap:AllOtherSegmentsMember",
            "method": "fixed_value",
            "value": 30.0,
            "source": "analyst model",
            "definition": "option value",
        },
    ],
    "corporate": {
        "method": "capitalize",
        "multiple": 10,
        "source": "analyst model",
        "definition": "capitalized corporate cost",
    },
}


def run(
    tmp_path: Path, inputs: dict[str, Any] | None, balance: BalanceSheet = BALANCE
) -> SumOfParts:
    with research_client(tmp_path) as client:
        with (
            patch.object(client, "get_info", return_value=PROFILE),
            patch.object(client, "get_quote", return_value=QUOTE),
            patch.object(client, "get_filing_tables", return_value=FILING),
            patch("onefinance.core.sotp.load_balance", return_value=balance),
        ):
            return client.get_sum_of_parts("ABC", inputs=inputs)


def test_complete_sotp_deducts_corporate_and_net_debt_once(tmp_path: Path) -> None:
    report = run(tmp_path, ASSUMPTIONS)
    by_member = {s.member: s for s in report.segments}
    assert by_member["abc:CoreMember"].value == 1200.0
    assert by_member["abc:CoreMember"].ownership_source == "assumed_full"
    cloud = by_member["abc:CloudMember"]
    assert cloud.value == pytest.approx(100 * 8 * 0.8)
    assert cloud.ownership_pct == 80 and cloud.base_source == "filed_segment_revenue"
    assert by_member["us-gaap:AllOtherSegmentsMember"].value == 30.0
    # Corporate -12 capitalized at 10x, deducted once.
    assert report.corporate_expense == -12.0 and report.corporate_value == -120.0
    # Net debt = 300 debt + 0 preferred + 20 minority - 100 cash, once.
    assert report.net_debt.value == 220.0 and report.net_debt.status == "ok"
    assert report.net_debt.short_term_investments == 50.0
    expected = 1200 + 640 + 30 - 120 - 220
    assert report.status == "ok" and report.equity_value == pytest.approx(expected)
    assert report.implied_value_per_share == pytest.approx(expected / 100)
    assert report.implied_upside_pct == pytest.approx((expected / 1000 - 1) * 100)
    # Eliminations reconciled and disclosed, not deducted again.
    revenue_rec = report.reconciliation[0]
    assert revenue_rec.adjustments[0].kind == "elimination"
    assert revenue_rec.adjustments[0].value == -5.0 and revenue_rec.reconciled
    # Sensitivity scales multiples, not the fixed-value segment.
    scales = {row.multiple_scale: row for row in report.sensitivity}
    assert scales[1.0].equity_value == pytest.approx(expected)
    assert scales[1.2].equity_value == pytest.approx((1200 + 640) * 1.2 + 30 - 120 - 220)
    assert scales[0.8].implied_upside_pct is not None


def test_missing_assumption_and_corporate_treatment_are_partial(tmp_path: Path) -> None:
    inputs = {"segments": ASSUMPTIONS["segments"][:2]}
    report = run(tmp_path, inputs)
    other = report.segments[2]
    assert other.value is None and other.status == "unavailable"
    assert "no caller valuation assumption" in (other.reason or "")
    assert report.corporate_value is None and report.corporate_expense == -12.0
    assert report.status == "partial" and report.equity_value is None
    assert set(report.missing) == {"segment_assumptions", "corporate_treatment"}
    # Known components are shown without inventing the missing pieces.
    assert report.known_components_total == pytest.approx(1200 + 640 - 220)
    assert all(row.equity_value is None for row in report.sensitivity)


def test_no_assumptions_at_all(tmp_path: Path) -> None:
    report = run(tmp_path, None)
    assert report.status == "unavailable" and report.segment_value_total is None
    assert all(s.value is None for s in report.segments)


def test_net_debt_assembly_and_override(tmp_path: Path) -> None:
    sheet = BALANCE.model_copy(
        update={
            "total_debt": None,
            "commercial_paper": 0.0,
            "current_maturities": 10.0,
            "noncurrent_debt": 290.0,
        }
    )
    report = run(tmp_path, ASSUMPTIONS, balance=sheet)
    assert report.net_debt.debt == 300.0
    assert report.net_debt.debt_formula == (
        "commercial_paper + current_maturities + noncurrent_debt"
    )
    unknown = BALANCE.model_copy(
        update={"total_debt": None, "preferred_equity": None, "shares_preferred_outstanding": None}
    )
    report = run(tmp_path, ASSUMPTIONS, balance=unknown)
    assert report.net_debt.value is None and report.status == "partial"
    assert "net_debt" in report.missing
    assert set(report.net_debt.missing) == {"debt", "preferred_equity"}
    override = dict(
        ASSUMPTIONS,
        net_debt={
            "value": 150.0,
            "source": "analyst model",
            "definition": "debt plus leases less cash and investments",
        },
    )
    report = run(tmp_path, override, balance=unknown)
    assert report.net_debt.value == 150.0 and report.net_debt.basis == "caller_override"
    assert report.status == "ok"
    assert report.net_debt.definition is not None


def test_loss_segment_multiple_rejected_and_ebitda_base(tmp_path: Path) -> None:
    inputs = {
        "segments": [
            {
                "member": "us-gaap:AllOtherSegmentsMember",
                "method": "ev_to_operating_income",
                "multiple": 10,
                "source": "analyst model",
                "definition": "peer multiple",
            },
            {
                "member": "abc:CloudMember",
                "method": "ev_to_ebitda",
                "multiple": 12,
                "base_value": 30.0,
                "source": "supplemental",
                "definition": "segment EBITDA as reconciled by the issuer",
            },
        ],
        "corporate": {
            "method": "fixed_value",
            "value": -100.0,
            "source": "analyst model",
            "definition": "corporate drag",
        },
    }
    report = run(tmp_path, inputs)
    by_member = {s.member: s for s in report.segments}
    loss = by_member["us-gaap:AllOtherSegmentsMember"]
    assert loss.value is None and "non-positive" in (loss.reason or "")
    cloud = by_member["abc:CloudMember"]
    assert cloud.value == 360.0 and cloud.base_source == "caller"
    assert report.corporate_value == -100.0


def test_invalid_assumptions(tmp_path: Path) -> None:
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            {
                "segments": [
                    {
                        "member": "NopeMember",
                        "method": "ev_to_sales",
                        "multiple": 5,
                        "source": "x",
                        "definition": "y",
                    }
                ]
            },
        )
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            {
                "segments": [
                    {
                        "member": "CoreMember",
                        "method": "ev_to_ebitda",
                        "multiple": 5,
                        "source": "x",
                        "definition": "y",
                    }
                ]
            },
        )
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            {
                "segments": [
                    {
                        "member": "CoreMember",
                        "method": "ev_to_sales",
                        "source": "x",
                        "definition": "y",
                    }
                ]
            },
        )
