"""Peer read-through evidence: release order, exposure, no inference (R046)."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.filing_tables import FilingSource, FilingTables
from onefinance.core.guidance import GuidanceHistory, GuidanceRevision, ReleaseRange
from onefinance.core.models import EarningsCalendarEntry, EarningsRecord
from onefinance.core.operating_metrics import (
    MetricPassage,
    MetricRow,
    MetricValue,
    OperatingMetric,
)
from onefinance.core.peer_readthrough import build_peer_read_through
from onefinance.core.segments import SegmentFact, SegmentPeriod
from onefinance.core.transcript import build_transcript

NOW = datetime(2027, 1, 2, tzinfo=UTC)
DRIVER = {
    "name": "AI accelerator demand",
    "definition": "demand for AI accelerators and related networking",
    "keywords": ["AI accelerator", "data center"],
}


def earnings(symbol: str, report: date, revenue: float, estimate: float) -> EarningsRecord:
    return EarningsRecord(
        symbol=symbol,
        period="quarterly",
        fiscal_date=date(2026, 10, 31),
        report_date=report,
        eps_actual=1.0,
        eps_estimate=0.9,
        revenue_actual=revenue,
        revenue_estimate=estimate,
        source="test-provider",
        fetched_at=NOW,
    )


def guidance(symbol: str, excerpt: str) -> GuidanceHistory:
    release = ReleaseRange(
        metric="revenue",
        unit="USD",
        basis="GAAP",
        as_of=datetime(2026, 11, 20, tzinfo=UTC),
        citation=f"{symbol} 8-K EX-99.1",
        frequency="quarterly",
        fiscal_start=date(2026, 11, 1),
        fiscal_date=date(2027, 1, 31),
        excerpt=excerpt,
    )
    return GuidanceHistory(
        symbol=symbol,
        history=[
            GuidanceRevision(
                release=release,
                range_text="$10 billion to $11 billion",
                low=10e9,
                high=11e9,
                midpoint=10.5e9,
                previous_citation=None,
                midpoint_change=None,
                consensus=None,
                midpoint_minus_consensus=None,
                residual=None,
                residual_exclusion="not_annual",
            )
        ],
        sources=["edgar"],
        fetched_at=NOW,
    )


def filing(symbol: str, scope: str, **kwargs: Any) -> FilingTables:
    return FilingTables(
        symbol=symbol,
        form="10-Q",
        scope=scope,
        query=None,
        filings=[
            FilingSource(
                form_type="10-Q",
                cik="1",
                predecessor_excerpt=None,
                accession=f"acc-{symbol}",
                filing_date=date(2026, 11, 25),
                period_end=date(2026, 10, 31),
                url="https://example.invalid/filing",
                fetched_at=NOW,
                matches=1,
            )
        ],
        filing_history={},
        total_matches=1,
        offset=0,
        next_offset=None,
        cells=[],
        snippets=[],
        segments=kwargs.get("segments", []),
        metrics=kwargs.get("metrics", []),
        debt=[],
    )


def segments(symbol: str) -> FilingTables:
    def fact(member: str, value: float, mix: float, growth: float) -> SegmentFact:
        return SegmentFact(
            member=member,
            consolidation=None,
            role="member",
            tag="us-gaap:Revenues",
            value=value,
            table=1,
            row=1,
            column=1,
            context="c1",
            mix_pct=mix,
            growth_pct=growth,
        )

    period = SegmentPeriod(
        accession=f"acc-{symbol}",
        table=1,
        axis="business",
        metric="revenue",
        start=date(2026, 8, 1),
        end=date(2026, 10, 31),
        currency="USD",
        members=[
            fact("acme:DataCenterMember", 800.0, 80.0, 25.0),
            fact("acme:GamingMember", 200.0, 20.0, -5.0),
        ],
        adjustments=[],
        consolidated=None,
        member_sum=1000.0,
        residual=None,
        reconciled=None,
        issues=[],
    )
    return filing(symbol, "segments", segments=[period])


def metrics(symbol: str) -> FilingTables:
    metric = OperatingMetric(
        accession=f"acc-{symbol}",
        metric="backlog",
        rows=[
            MetricRow(
                table=2,
                row=3,
                title="Backlog",
                section=None,
                label="AI accelerator backlog",
                unit_labels=["in millions"],
                notes=[],
                values=[
                    MetricValue(
                        column=1,
                        headers=["October 31, 2026"],
                        displayed="5,000",
                        amount=5000.0,
                        marker="$",
                    )
                ],
            )
        ],
        narrative_values=[],
        passages=[
            MetricPassage(
                kind="numeric_mention",
                start=10,
                end=80,
                text="data center backlog grew during the quarter",
            )
        ],
        passage_matches=1,
    )
    return filing(symbol, "metrics", metrics=[metric])


class FakeClient:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        self.reports = {
            "NVDA": earnings("NVDA", date(2026, 11, 19), 57e9, 55e9),
            "AMD": earnings("AMD", date(2026, 11, 4), 9e9, 10e9),
            "AVGO": earnings("AVGO", date(2026, 12, 11), 18e9, 17e9),
        }

    def get_earnings(self, symbol: str, *, no_cache: bool = False) -> list[EarningsRecord]:
        if "earnings" in self.fail:
            raise InsufficientDataError("no earnings")
        return [self.reports[symbol]]

    def get_guidance(
        self, symbol: str, *, release: str | None = None, no_cache: bool = False
    ) -> GuidanceHistory:
        if "guidance" in self.fail:
            raise InsufficientDataError("no guidance")
        return guidance(symbol, f"{symbol} expects AI accelerator revenue to grow")

    def get_filing_tables(
        self,
        symbol: str,
        *,
        form: str,
        scope: str,
        limit: int = 30,
        no_cache: bool = False,
    ) -> FilingTables:
        if scope in self.fail:
            raise InsufficientDataError(f"no {scope}")
        return segments(symbol) if scope == "segments" else metrics(symbol)

    def get_next_earnings(self, symbol: str, *, no_cache: bool = False) -> EarningsCalendarEntry:
        return EarningsCalendarEntry(
            symbol=symbol,
            report_date=date(2027, 2, 25),
            date_is_estimate=True,
            source="test-provider",
            fetched_at=NOW,
        )

    def get_transcript_evidence(
        self, symbol: str, *, inputs: dict[str, Any] | None = None, no_cache: bool = False
    ) -> Any:
        return build_transcript(self, symbol, inputs=inputs, no_cache=no_cache)  # type: ignore[arg-type]


def build(inputs: dict[str, Any] | None = None, client: FakeClient | None = None) -> Any:
    payload: dict[str, Any] = {"driver": DRIVER}
    payload.update(inputs or {})
    return build_peer_read_through(
        client or FakeClient(),  # type: ignore[arg-type]
        "NVDA",
        ["AMD", "AVGO"],
        inputs=payload,
    )


def test_release_order_exposure_and_no_inference() -> None:
    result = build(
        {
            "exposure": [
                {
                    "symbol": "NVDA",
                    "segment_member": "DataCenterMember",
                    "source": "caller mapping",
                    "definition": "data center segment carries AI accelerator sales",
                }
            ]
        }
    )
    assert [slot.symbol for slot in result.release_order] == ["AMD", "NVDA", "AVGO"]
    assert result.release_order[0].days_vs_target == -15
    assert result.release_order[2].days_vs_target == 22
    assert result.inference.status == "left_to_agent"
    assert result.inference.conclusion is None
    target = result.companies[0]
    assert target.exposure.status == "mapped"
    assert target.exposure.driver_revenue_share_pct == 80.0
    peer = result.companies[1]
    assert peer.exposure.status == "unmapped"
    assert peer.exposure.driver_revenue_share_pct is None
    assert peer.exposure.segments  # shares listed, none claimed


def test_evidence_kinds_directions_and_citations() -> None:
    result = build()
    amd = next(c for c in result.companies if c.symbol == "AMD")
    revenue = next(i for i in amd.evidence if i.kind == "earnings" and i.metric == "revenue")
    assert revenue.direction == "down"  # actual below consensus estimate
    assert revenue.unit is None
    assert "provider_unit_unstated" in revenue.issues
    guide = next(i for i in amd.evidence if i.kind == "guidance")
    assert guide.keyword_match and guide.low == 10e9 and guide.citation
    segment = next(i for i in amd.evidence if i.metric == "segment_revenue:DataCenterMember")
    assert segment.direction == "up" and segment.accession == "acc-AMD"
    backlog = [i for i in amd.evidence if i.kind == "operating_metric"]
    assert backlog and all(i.keyword_match for i in backlog)


def test_comparison_groups_keep_unlike_definitions_separate() -> None:
    result = build(
        {
            "evidence": [
                {
                    "symbol": "AMD",
                    "metric": "driver_growth",
                    "value": 30.0,
                    "unit": "percent",
                    "direction": "up",
                    "reported_at": "2026-11-04",
                    "source": "AMD release",
                    "definition": "AI accelerator revenue growth, year over year",
                },
                {
                    "symbol": "AVGO",
                    "metric": "driver_growth",
                    "value": 40.0,
                    "unit": "percent",
                    "direction": "up",
                    "reported_at": "2026-12-11",
                    "source": "AVGO release",
                    "definition": "AI semiconductor revenue growth, year over year",
                },
                {
                    "symbol": "NVDA",
                    "metric": "driver_growth",
                    "value": 50.0,
                    "unit": "percent",
                    "direction": "up",
                    "reported_at": "2026-11-19",
                    "source": "NVDA release",
                    "definition": "AI accelerator revenue growth, year over year",
                },
            ]
        }
    )
    groups = [g for g in result.comparison if g.metric == "driver_growth"]
    # AMD+NVDA share one definition; AVGO's different definition is separate
    # and, alone, does not form a comparison group.
    assert len(groups) == 1
    assert {v.symbol for v in groups[0].values} == {"AMD", "NVDA"}
    assert groups[0].comparable
    revenue = [g for g in result.comparison if g.metric == "revenue" and g.unit is None]
    assert revenue and not revenue[0].comparable


def test_transcript_keyword_turns_are_cited() -> None:
    result = build(
        {
            "transcripts": [
                {
                    "symbol": "AMD",
                    "inputs": {
                        "source": "caller feed",
                        "license": "caller-authorized",
                        "call_date": "2026-11-04",
                        "text": (
                            "Prepared Remarks\n"
                            "Lisa Su -- Chief Executive Officer: AI accelerator "
                            "demand remains strong into next quarter.\n"
                            "Questions and Answers\n"
                            "Analyst: How is gaming?\n"
                        ),
                    },
                }
            ]
        }
    )
    amd = next(c for c in result.companies if c.symbol == "AMD")
    turns = [i for i in amd.evidence if i.kind == "transcript"]
    assert turns and turns[0].span_start is not None
    assert "AI accelerator" in (turns[0].excerpt or "")


def test_provider_failures_are_disclosed_not_fatal() -> None:
    result = build(client=FakeClient(fail={"guidance", "metrics"}))
    assert result.errors
    assert all(c.errors.get("guidance") for c in result.companies)
    assert result.companies[0].evidence  # earnings and segments remain


def test_validation_errors() -> None:
    with pytest.raises(InvalidArgumentError):
        build_peer_read_through(FakeClient(), "NVDA", [], inputs={"driver": DRIVER})  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_peer_read_through(FakeClient(), "NVDA", ["NVDA"], inputs={"driver": DRIVER})  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_peer_read_through(FakeClient(), "NVDA", ["AMD"])  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build(
            {
                "evidence": [
                    {
                        "symbol": "TSM",
                        "metric": "x",
                        "value": 1.0,
                        "unit": "USD",
                        "source": "s",
                        "definition": "d",
                    }
                ]
            }
        )


def test_driver_argument_without_definition_is_disclosed() -> None:
    result = build_peer_read_through(
        FakeClient(),  # type: ignore[arg-type]
        "NVDA",
        ["AMD"],
        driver="AI accelerator",
    )
    assert "no definition supplied" in result.driver.definition
    assert result.search_terms == ["AI accelerator"]
