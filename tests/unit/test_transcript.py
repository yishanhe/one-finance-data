"""Transcript evidence: authorized input, indexing, promise verdicts (R044)."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import EarningsRecord
from onefinance.core.transcript import build_transcript

TEXT = """Acme Corporation Q3 2026 earnings call.

Operator: Good afternoon. We will begin with prepared remarks from management.

Prepared Remarks

[00:01:30] Jane Doe -- Chief Executive Officer: Revenue grew strongly this quarter.
We expect full-year 2026 revenue of $10.0 billion to $10.5 billion.
We also expect gross margin of approximately 42 percent.

John Roe, Chief Financial Officer: We anticipate capital expenditures of at least
$800 million in fiscal 2026.

Questions and Answers

Mary Analyst -- Example Bank: Jane, can you discuss revenue durability?
Jane Doe: Revenue durability comes from subscriptions. We expect revenue to
remain resilient, though I will not guide beyond the range already given.
"""


def inputs(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        source="caller-authorized sample transcript",
        license="sample; caller asserts authorization",
        definition="verbatim call transcript",
        call_date="2026-10-29",
        text=TEXT,
    )
    base.update(over)
    return base


class FakeClient:
    def __init__(self, records: list[EarningsRecord] | None = None) -> None:
        self.records = records or []

    def get_earnings(self, symbol: str, *, no_cache: bool = False) -> list[EarningsRecord]:
        return self.records


def build(**kw: Any) -> Any:
    return build_transcript(FakeClient(), "ACME", inputs=inputs(), **kw)  # type: ignore[arg-type]


def test_sections_speakers_timestamps_and_spans() -> None:
    result = build()
    for segment in result.segments:
        assert TEXT[segment.span_start : segment.span_end] == segment.text
    by_speaker = {s.speaker: s for s in result.segments if s.speaker}
    assert by_speaker["Operator"].section == "unknown"
    jane = [s for s in result.segments if s.speaker == "Jane Doe"]
    assert jane[0].section == "prepared_remarks"
    assert jane[0].speaker_title == "Chief Executive Officer"
    assert jane[0].timestamp == "00:01:30"
    assert jane[0].start_seconds == 90.0
    assert jane[1].section == "qna"
    assert jane[1].timestamp is None and jane[1].start_seconds is None
    assert by_speaker["Mary Analyst"].section == "qna"
    assert result.segments[0].section == "preamble"
    assert result.segments[0].speaker is None
    speakers = {s.speaker: s for s in result.speakers}
    assert speakers["Jane Doe"].turns == 2
    assert speakers["Jane Doe"].sections == ["prepared_remarks", "qna"]
    sections = {s.section: s.turns for s in result.sections}
    assert sections["prepared_remarks"] == 2 and sections["qna"] == 2
    assert any("timestamps on 1 of" in item for item in result.limitations)


def test_search_and_filters() -> None:
    result = build(query="revenue", speaker="Jane Doe", section="qna")
    assert result.returned_segments == 1
    assert result.total_segments > 1
    assert result.search_hits
    for hit in result.search_hits:
        assert TEXT[hit.span_start : hit.span_end].casefold() == "revenue"
    assert {h.section for h in result.search_hits} == {"prepared_remarks", "qna"}
    with pytest.raises(InvalidArgumentError):
        build(section="closing")
    with pytest.raises(InvalidArgumentError):
        build(query="  ")


def test_extracted_promises_cited_and_unresolved_without_outcome() -> None:
    result = build()
    promises = {(p.metric, p.comparator): p for p in result.promises}
    revenue = promises[("revenue", "range")]
    assert revenue.origin == "extracted_guidance_like"
    assert revenue.low == 10.0e9 and revenue.high == 10.5e9
    assert revenue.unit == "USD"
    assert revenue.period_label is not None and "2026" in revenue.period_label
    assert TEXT[revenue.span_start : revenue.span_end] == revenue.quote
    assert revenue.verdict == "unresolved"
    assert revenue.verdict_reason == "no_outcome_supplied"
    margin = promises[("gross_margin", None)]
    assert margin.value == 42.0 and margin.unit == "percent"
    capex = promises[("capex", "at_least")]
    assert capex.value == 800e6
    # The Q&A "expect revenue to remain resilient" has no amount: no promise.
    assert all("resilient" not in p.quote for p in result.promises)


def test_caller_promise_and_outcome_verdicts() -> None:
    result = build_transcript(
        FakeClient(),  # type: ignore[arg-type]
        "ACME",
        inputs=inputs(
            promises=[
                dict(
                    metric="revenue",
                    period_label="full-year 2026",
                    low=10.0e9,
                    high=10.5e9,
                    unit="USD",
                    quote="We expect full-year 2026 revenue of $10.0 billion to $10.5 billion.",
                ),
                dict(
                    metric="gross_margin",
                    period_label="full-year 2026",
                    value=42.0,
                    comparator="around",
                    tolerance_pct=5,
                    unit="percent",
                    quote="We also expect gross margin of approximately 42 percent.",
                ),
                dict(
                    metric="capex",
                    period_label="fiscal 2026",
                    value=800e6,
                    comparator="at_most",
                    unit="USD",
                    quote="capital expenditures of at least",
                ),
            ],
            outcomes=[
                dict(
                    metric="revenue",
                    period_label="full-year 2026",
                    value=10.2e9,
                    unit="USD",
                    source="caller 10-K extract",
                    definition="reported revenue",
                    reported_at="2027-02-01",
                ),
                dict(
                    metric="gross_margin",
                    period_label="full-year 2026",
                    value=38.0,
                    unit="percent",
                    source="caller 10-K extract",
                    definition="reported gross margin",
                    reported_at="2027-02-01",
                ),
                dict(
                    metric="capex",
                    period_label="fiscal 2026",
                    value=900e6,
                    unit="USD millions",
                    source="caller extract",
                    definition="reported capex in millions",
                    reported_at="2027-02-01",
                ),
            ],
        ),
    )
    by_metric = {p.metric: p for p in result.promises if p.origin == "caller_annotated"}
    assert by_metric["revenue"].verdict == "met"
    assert by_metric["revenue"].outcome_position == "within"
    assert by_metric["revenue"].outcome_source == "caller 10-K extract"
    assert by_metric["gross_margin"].verdict == "missed"
    assert by_metric["gross_margin"].outcome_position == "below"
    # Unit mismatch is never rescaled into a verdict.
    assert by_metric["capex"].verdict == "unresolved"
    assert by_metric["capex"].verdict_reason == "unit_mismatch_not_rescaled"
    # Extracted duplicates of caller-cited sentences are superseded.
    assert result.superseded_extracted_promises >= 2


def test_rows_input_spans_and_validation() -> None:
    result = build_transcript(
        FakeClient(),  # type: ignore[arg-type]
        "ACME",
        inputs=dict(
            source="authorized feed",
            license="feed license X",
            rows=[
                dict(
                    speaker="Jane Doe",
                    speaker_title="CEO",
                    section="prepared remarks",
                    timestamp="02:05",
                    text="We expect revenue of $5 billion to $6 billion in 2027.",
                ),
                dict(section="q&a", text="Unattributed question."),
            ],
        ),
    )
    assert result.input_kind == "rows"
    assert result.constructed_text is not None
    for segment in result.segments:
        assert result.constructed_text[segment.span_start : segment.span_end] == segment.text
    assert result.segments[0].start_seconds == 125.0
    assert result.segments[1].speaker is None
    assert result.segments[1].section == "qna"
    assert result.promises[0].low == 5e9

    with pytest.raises(InvalidArgumentError):
        build_transcript(FakeClient(), "ACME", inputs=None)  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):  # text and rows together
        build_transcript(
            FakeClient(),  # type: ignore[arg-type]
            "ACME",
            inputs=inputs(rows=[dict(text="hello")]),
        )
    with pytest.raises(InvalidArgumentError):  # no license
        build_transcript(
            FakeClient(),  # type: ignore[arg-type]
            "ACME",
            inputs=dict(source="x", text=TEXT),
        )
    with pytest.raises(InvalidArgumentError):  # quote not in document
        build_transcript(
            FakeClient(),  # type: ignore[arg-type]
            "ACME",
            inputs=inputs(
                promises=[dict(metric="revenue", low=1, high=2, unit="USD", quote="not present")]
            ),
        )
    with pytest.raises(InvalidArgumentError):  # symbol mismatch
        build_transcript(FakeClient(), "ACME", inputs=inputs(symbol="OTHER"))  # type: ignore[arg-type]


def test_provider_outcome_requires_period_end_and_flags_unit() -> None:
    record = EarningsRecord(
        symbol="ACME",
        period="FY2026",
        fiscal_date=date(2026, 12, 31),
        report_date=date(2027, 2, 1),
        revenue_actual=10.7e9,
        source="test-provider",
        fetched_at=datetime(2027, 2, 2, tzinfo=UTC),
    )
    result = build_transcript(
        FakeClient([record]),  # type: ignore[arg-type]
        "ACME",
        inputs=inputs(
            extract_promises=False,
            use_provider_outcomes=True,
            promises=[
                dict(
                    metric="revenue",
                    period_end="2026-12-31",
                    low=10.0e9,
                    high=10.5e9,
                    unit="USD",
                    quote="We expect full-year 2026 revenue of $10.0 billion to $10.5 billion.",
                )
            ],
        ),
    )
    promise = result.promises[0]
    assert promise.verdict == "missed"
    assert promise.outcome_position == "above"
    assert promise.outcome_source == "test-provider"
    assert "provider_unit_unstated" in promise.issues
    assert result.fetched_at is not None


def test_outcome_predating_transcript_is_unresolved() -> None:
    result = build_transcript(
        FakeClient(),  # type: ignore[arg-type]
        "ACME",
        inputs=inputs(
            extract_promises=False,
            promises=[
                dict(
                    metric="revenue",
                    period_label="full-year 2026",
                    low=10.0e9,
                    high=10.5e9,
                    unit="USD",
                    quote="We expect full-year 2026 revenue of $10.0 billion to $10.5 billion.",
                )
            ],
            outcomes=[
                dict(
                    metric="revenue",
                    period_label="full-year 2026",
                    value=10.2e9,
                    unit="USD",
                    source="old extract",
                    definition="reported revenue",
                    reported_at="2026-01-01",
                )
            ],
        ),
    )
    assert result.promises[0].verdict == "unresolved"
    assert result.promises[0].verdict_reason == "outcome_predates_transcript"
