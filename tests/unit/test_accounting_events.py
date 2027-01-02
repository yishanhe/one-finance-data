"""Accounting/governance events: EDGAR evidence index (R058).

8-K text snippets mirror the standard Item 4.01/4.02/5.02 wording
(e.g. an auditor resignation and a nonreliance notice); conclusions
must stay null throughout.
"""

from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from onefinance.core.accounting_events import (
    build_accounting_events,
    material_weakness_state,
    parse_8k,
    related_party_state,
)
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import (
    SecFiling,
    SecFilingDocument,
    SecSubmissionsCoverage,
    SecSubmissionsResult,
)

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ROOT = "https://www.sec.gov/Archives/edgar/data/1375365/000137536524000099/"


def filing(
    form: str,
    items: list[str],
    filed: date,
    period: date | None,
    accession: str,
) -> SecFiling:
    return SecFiling(
        symbol="SMCI",
        filing_date=filed,
        form_type=form,
        accession=accession,
        cik="0001375365",
        items=items,
        period_end=period,
        url=ROOT + "doc.htm",
        source="edgar",
        fetched_at=NOW,
    )


AUDITOR_8K = (
    "Item 4.01 Changes in Registrant's Certifying Accountant. "
    "On October 24, 2024, Ernst & Young LLP resigned as the Company's "
    "independent registered public accounting firm. The Company engaged "
    "BDO USA, P.C. as its independent registered public accounting firm."
)
NONRELIANCE_8K = (
    "Item 4.02 Non-Reliance on Previously Issued Financial Statements. "
    "The Audit Committee concluded that the financial statements for the "
    "fiscal years ended June 30, 2023 and June 30, 2024 should no longer "
    "be relied upon."
)
MGMT_8K = (
    "Item 5.02 Departure of Directors or Certain Officers. "
    "On March 1, 2026, Jane Doe resigned as Chief Financial Officer. "
    "The Board appointed John Smith as Chief Financial Officer."
)


def test_parse_8k_auditor_change() -> None:
    events = parse_8k(
        filing("8-K", ["4.01", "9.01"], date(2024, 10, 30), date(2024, 10, 24), "a1"),
        AUDITOR_8K,
    )
    assert len(events) == 1
    event = events[0]
    assert event.kind == "auditor_change"
    assert event.stated_wording == "resigned"
    assert event.predecessor_auditor is not None
    assert "Ernst & Young" in event.predecessor_auditor
    assert event.successor_auditor is not None
    assert "BDO" in event.successor_auditor
    assert event.conclusion is None
    assert event.evidence.item == "4.01"
    assert event.evidence.filing_date == date(2024, 10, 30)
    assert event.evidence.event_date == date(2024, 10, 24)
    assert event.evidence.excerpt is not None
    assert event.evidence.span_start is not None


def test_parse_8k_nonreliance_and_management() -> None:
    events = parse_8k(
        filing("8-K", ["4.02"], date(2024, 11, 1), date(2024, 10, 31), "a2"),
        NONRELIANCE_8K,
    )
    assert events[0].kind == "nonreliance"
    assert events[0].stated_wording == "should no longer be relied upon"
    assert events[0].detail is not None and "fiscal years" in events[0].detail
    events = parse_8k(filing("8-K", ["5.02"], date(2026, 3, 3), date(2026, 3, 1), "a3"), MGMT_8K)
    assert events[0].kind == "management_transition"
    assert "John Smith" in events[0].persons
    # Item codes alone still index the event, without an excerpt.
    events = parse_8k(filing("8-K", ["4.01"], date(2024, 10, 30), date(2024, 10, 24), "a1"), None)
    assert events[0].evidence.excerpt is None
    assert events[0].stated_wording is None


def test_material_weakness_states() -> None:
    state, _ = material_weakness_state(
        "Management identified a material weakness in internal control."
    )
    assert state == "identified"
    state, _ = material_weakness_state(
        "Management identified a material weakness and has remediated the "
        "material weakness as of year end."
    )
    assert state == "identified_and_remediation_described"
    state, _ = material_weakness_state(
        "There were no material weaknesses identified during the period."
    )
    assert state == "explicit_none"
    state, match = material_weakness_state("Internal control was effective.")
    assert state == "not_mentioned" and match is None


def test_related_party_states() -> None:
    state, _ = related_party_state(
        "Certain Relationships and Related Transactions. There were no "
        "related party transactions during the year."
    )
    assert state == "explicit_none"
    state, _ = related_party_state(
        "Related Party Transactions. The Company entered into a lease "
        "agreement with an entity owned by a director for $120,000."
    )
    assert state == "disclosed"
    state, _ = related_party_state("No such section here.")
    assert state == "not_found"


class _FakeClient:
    def __init__(self) -> None:
        self.filings = [
            filing("8-K", ["4.01"], date(2024, 10, 30), date(2024, 10, 24), "a1"),
            filing("10-K/A", [], date(2025, 2, 25), date(2024, 6, 30), "a4"),
            filing("10-K", [], date(2025, 8, 29), date(2025, 6, 30), "a5"),
            filing("10-K", [], date(2024, 9, 15), date(2024, 6, 30), "a6"),
        ]
        self.texts = {
            "a1": AUDITOR_8K,
            "a4": "Explanatory Note. This Amendment No. 1 amends the annual report.",
            "a5": (
                "Management identified a material weakness in internal control. "
                "Related Party Transactions. The Company entered into an "
                "agreement with a director-owned entity for $50,000."
            ),
            "a6": (
                "There were no material weaknesses identified. "
                "Certain Relationships and Related Transactions. There were "
                "no related party transactions during the year."
            ),
        }

    def get_sec_filing_history(self, symbol: str, **kwargs: Any) -> SecSubmissionsResult:
        return SecSubmissionsResult(
            symbol=symbol,
            cik="0001375365",
            filings=self.filings,
            coverage=SecSubmissionsCoverage(
                cik="0001375365",
                cik_verified=True,
                scope="recent_only",
                max_archive_requests=8,
            ),
        )

    def _cached_fetch(self, **kwargs: Any) -> SecFilingDocument:
        fetch = kwargs["fetch_fn"]

        class _Provider:
            def get_sec_filing_text(inner, filing: SecFiling) -> SecFilingDocument:
                return SecFilingDocument(
                    symbol=filing.symbol,
                    form_type=filing.form_type,
                    filing_date=filing.filing_date,
                    url=filing.url or "",
                    text=self.texts[filing.accession or ""],
                    source="edgar",
                    fetched_at=NOW,
                )

        return cast(SecFilingDocument, fetch(_Provider()))


def test_build_end_to_end() -> None:
    result = build_accounting_events(
        _FakeClient(),  # type: ignore[arg-type]
        "SMCI",
        inputs={
            "supplements": [
                {
                    "kind": "auditor_change",
                    "description": "caller note",
                    "source": "caller",
                    "definition": "manual",
                }
            ]
        },
    )
    kinds = [e.kind for e in result.events]
    assert "auditor_change" in kinds
    assert "amendment" in kinds
    assert "material_weakness" in kinds
    assert "related_party_change" in kinds
    assert all(e.conclusion is None for e in result.events)
    flip = next(e for e in result.events if e.kind == "related_party_change")
    assert flip.stated_wording == "disclosed after explicit_none"
    assert flip.evidence.accession == "a5"
    assert flip.prior_evidence is not None
    assert flip.prior_evidence.accession == "a6"
    weakness = next(e for e in result.events if e.kind == "material_weakness")
    assert weakness.stated_severity == "material weakness"
    assert result.coverage.documents_parsed == 4
    assert len(result.supplements) == 1
    # Paging.
    page = build_accounting_events(_FakeClient(), "SMCI", limit=2, offset=1)  # type: ignore[arg-type]
    assert page.coverage.events_returned == 2
    assert page.coverage.events_total == result.coverage.events_total


def test_build_bounded_documents_and_validation() -> None:
    result = build_accounting_events(_FakeClient(), "SMCI", max_documents=1)  # type: ignore[arg-type]
    assert result.status == "partial"
    assert result.coverage.documents_skipped_bounded == 3
    # The 8-K item event survives without its document.
    assert any(e.kind == "auditor_change" for e in result.events)
    with pytest.raises(InvalidArgumentError):
        build_accounting_events(_FakeClient(), "SMCI", limit=0)  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_accounting_events(
            _FakeClient(),  # type: ignore[arg-type]
            "SMCI",
            since=date(2026, 1, 1),
            until=date(2025, 1, 1),
        )
