"""Special situations calendar (R067).

Every date needs actual terms or a labeled estimate; announced_date
stays separate from event_date and as_of never backdates later terms.
"""

from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import (
    SecFiling,
    SecFilingDocument,
    SecSubmissionsCoverage,
    SecSubmissionsResult,
)
from onefinance.core.special_situations import build_special_situations, parse_special

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ROOT = "https://www.sec.gov/Archives/edgar/data/66740/000006674024000001/"


def filing(
    form: str,
    items: list[str],
    filed: date,
    accession: str,
) -> SecFiling:
    return SecFiling(
        symbol="MMM",
        filing_date=filed,
        form_type=form,
        accession=accession,
        cik="0000066740",
        items=items,
        period_end=filed,
        url=ROOT + accession + ".htm",
        source="edgar",
        fetched_at=NOW,
    )


SPIN_8K = (
    "Item 8.01 Other Events. The Company completed the spin-off of its "
    "Health Care business. Holders received 0.25 shares of Solventum "
    "common stock for each share of Company common stock held as of "
    "the record date, March 18, 2024. The distribution date was "
    "April 1, 2024, and trading began on an ex-distribution date of "
    "April 2, 2024."
)
PROXY = (
    "The annual meeting of stockholders will be held on May 14, 2026. "
    "The record date is March 20, 2026. Proposal 1: Election of "
    "Directors. Proposal 2: Ratification of the independent auditor. "
    "Proposal 3: Advisory vote on executive compensation."
)
S1 = (
    "Shares subject to lock-up agreements. Our directors and officers "
    "have agreed to a lock-up period of 180 days after the date of "
    "this prospectus. In total, 45,000,000 shares are subject to the "
    "lock-up agreements."
)
RESTRUCTURING = (
    "Item 2.05 Costs Associated with Exit or Disposal Activities. "
    "The Company approved a restructuring plan expected to reduce "
    "the workforce by approximately 6,000 positions. The Company "
    "expects to record restructuring charges of $450 million. The "
    "plan is expected to be completed by December 31, 2026."
)
INVESTOR = (
    "Item 7.01 Regulation FD Disclosure. The Company will host an "
    "investor day on June 10, 2026 in New York. The FDA has set a "
    "PDUFA target action date of September 15, 2026 for the drug."
)


def test_parse_spin_off_terms() -> None:
    events = parse_special(filing("8-K", ["8.01"], date(2024, 4, 1), "s1"), SPIN_8K)
    spin = next(e for e in events if e.kind == "spin_off")
    assert spin.event_date == date(2024, 4, 1)
    assert spin.date_status == "actual_terms"
    assert spin.confirmation == "confirmed"
    assert spin.announced_date == date(2024, 4, 1)
    assert spin.terms["distribution_ratio"] == pytest.approx(0.25)
    assert spin.terms["record_date"] == "2024-03-18"
    assert spin.terms["ex_date"] == "2024-04-02"
    assert spin.accession == "s1"
    assert spin.excerpt is not None and "spin-off" in spin.excerpt
    # Word-form ratio and expected-occurrence distribution date.
    word = parse_special(
        filing("8-K", ["8.01"], date(2024, 3, 8), "s3"),
        "The planned spin-off of its Health Care business. The "
        "distribution is expected to occur prior to the opening of "
        "trading on April 1, 2024. Holders will receive one share of "
        "Solventum common stock for every four shares held as of "
        "March 18, 2024, the record date for the distribution.",
    )[0]
    assert word.terms["distribution_ratio"] == pytest.approx(0.25)
    assert word.event_date == date(2024, 4, 1)
    # A proxy mentioning a past spin-off beside its meeting record
    # date is not a spin-off event.
    proxy_spin = parse_special(
        filing("DEF 14A", [], date(2026, 3, 23), "s4"),
        "Following the spin-off of the Health Care business, the "
        "annual meeting of stockholders will be held on May 13, 2026. "
        "The record date is March 16, 2026.",
    )
    assert all(e.kind != "spin_off" for e in proxy_spin)
    # A bare mention with no terms or dates is not an event.
    assert (
        parse_special(
            filing("8-K", ["8.01"], date(2024, 4, 1), "s2"),
            "The Company may consider a spin-off in the future.",
        )
        == []
    )


def test_parse_vote_lockup_restructuring() -> None:
    vote = parse_special(filing("DEF 14A", [], date(2026, 3, 25), "p1"), PROXY)[0]
    assert vote.kind == "shareholder_vote"
    assert vote.event_date == date(2026, 5, 14)
    assert vote.terms["record_date"] == "2026-03-20"
    assert len(vote.terms["proposals"]) == 3

    lockup = parse_special(filing("S-1", [], date(2026, 1, 10), "l1"), S1)[0]
    assert lockup.kind == "lockup_expiry"
    assert lockup.date_status == "labeled_estimate"
    assert lockup.confirmation == "estimated"
    assert lockup.event_date == date(2026, 7, 9)
    assert lockup.estimate_basis is not None and "180-day" in lockup.estimate_basis
    assert lockup.terms["shares_locked"] == 45_000_000
    assert lockup.terms["pct_float"] is None

    restructuring = parse_special(filing("8-K", ["2.05"], date(2026, 2, 1), "r1"), RESTRUCTURING)[0]
    assert restructuring.kind == "restructuring"
    assert restructuring.item == "2.05"
    assert restructuring.terms["charges_amount"] == 450_000_000
    assert restructuring.terms["positions_affected"] == 6000
    assert restructuring.event_date == date(2026, 12, 31)
    assert restructuring.date_status == "labeled_estimate"

    # Item code alone, no document: indexed without inventing a date.
    bare = parse_special(filing("8-K", ["2.05"], date(2026, 2, 1), "r2"), None)
    assert bare[0].event_date is None
    assert bare[0].date_status == "unknown_date"


def test_parse_investor_day_and_pdufa() -> None:
    events = parse_special(filing("8-K", ["7.01"], date(2026, 5, 1), "i1"), INVESTOR)
    kinds = {e.kind: e for e in events}
    assert kinds["investor_day"].event_date == date(2026, 6, 10)
    assert kinds["regulatory_decision"].event_date == date(2026, 9, 15)
    assert kinds["regulatory_decision"].terms["agency"] == "FDA"


class _FakeClient:
    def __init__(self) -> None:
        self.filings = [
            filing("8-K", ["8.01"], date(2024, 4, 1), "s1"),
            filing("DEF 14A", [], date(2026, 3, 25), "p1"),
            filing("S-1", [], date(2026, 1, 10), "l1"),
            filing("8-K", ["2.05"], date(2026, 2, 1), "r1"),
            filing("8-K", ["7.01"], date(2026, 5, 1), "i1"),
        ]
        self.texts = {"s1": SPIN_8K, "p1": PROXY, "l1": S1, "r1": RESTRUCTURING, "i1": INVESTOR}

    def get_sec_filing_history(self, symbol: str, **kwargs: Any) -> SecSubmissionsResult:
        return SecSubmissionsResult(
            symbol=symbol,
            cik="0000066740",
            filings=self.filings,
            coverage=SecSubmissionsCoverage(
                cik="0000066740",
                cik_verified=True,
                scope="recent_only",
                max_archive_requests=8,
            ),
        )

    def _cached_fetch(self, **kwargs: Any) -> SecFilingDocument:
        fetch = kwargs["fetch_fn"]
        texts = self.texts

        class _Provider:
            def get_sec_filing_text(inner, filing: SecFiling) -> SecFilingDocument:
                return SecFilingDocument(
                    symbol=filing.symbol,
                    form_type=filing.form_type,
                    filing_date=filing.filing_date,
                    url=filing.url or "",
                    text=texts[filing.accession or ""],
                    source="edgar",
                    fetched_at=NOW,
                )

        return cast(SecFilingDocument, fetch(_Provider()))


CALLER = {
    "events": [
        {
            "kind": "regulatory_decision",
            "title": "FDA PDUFA for caller drug",
            "event_date": "2027-03-01",
            "announced_date": "2026-11-01",
            "source": "caller research",
            "definition": "PDUFA target action date stated by issuer",
            "terms": {"agency": "FDA", "drug": "example"},
        },
        {
            "kind": "conference",
            "title": "Example investor conference",
            "event_date": "2027-01-20",
            "announced_date": "2026-12-01",
            "source": "caller research",
            "definition": "conference participation",
            "estimate_basis": "organizer listed the week; exact day estimated",
        },
    ]
}


def test_build_end_to_end_and_caller_terms() -> None:
    result = build_special_situations(_FakeClient(), "MMM", inputs=CALLER)  # type: ignore[arg-type]
    kinds = [e.kind for e in result.events]
    for expected in (
        "spin_off",
        "shareholder_vote",
        "lockup_expiry",
        "restructuring",
        "investor_day",
        "regulatory_decision",
        "conference",
    ):
        assert expected in kinds
    caller = [e for e in result.events if e.source_type == "caller"]
    assert caller[0].date_status == "actual_terms" or caller[1].date_status == "actual_terms"
    estimated = next(e for e in caller if e.kind == "conference")
    assert estimated.date_status == "labeled_estimate"
    assert estimated.estimate_basis is not None
    dates = [e.event_date for e in result.events if e.event_date]
    assert dates == sorted(dates)
    assert result.coverage.documents_parsed == 5


def test_as_of_never_backdates_later_terms() -> None:
    result = build_special_situations(
        _FakeClient(),  # type: ignore[arg-type]
        "MMM",
        as_of=date(2026, 2, 15),
        inputs=CALLER,
    )
    announced = [e.announced_date for e in result.events]
    assert all(d is not None and d <= date(2026, 2, 15) for d in announced)
    assert result.coverage.excluded_announced_after_as_of >= 3
    # Caller event without announced_date is excluded under as_of.
    inputs = {
        "events": [
            {
                "kind": "investor_day",
                "title": "Undated announcement",
                "event_date": "2027-05-01",
                "source": "caller",
                "definition": "investor day",
                "terms": {"location": "NYC"},
            }
        ]
    }
    result = build_special_situations(
        _FakeClient(),  # type: ignore[arg-type]
        "MMM",
        as_of=date(2026, 12, 31),
        inputs=inputs,
    )
    assert result.coverage.excluded_unknown_announced == 1
    assert all(e.title != "Undated announcement" for e in result.events)


def test_bare_caller_date_rejected_and_bounds() -> None:
    with pytest.raises(InvalidArgumentError):
        build_special_situations(
            _FakeClient(),  # type: ignore[arg-type]
            "MMM",
            inputs={
                "events": [
                    {
                        "kind": "regulatory_decision",
                        "title": "Bare PDUFA date",
                        "event_date": "2027-03-01",
                        "source": "caller",
                        "definition": "PDUFA",
                    }
                ]
            },
        )
    with pytest.raises(InvalidArgumentError):
        build_special_situations(_FakeClient(), "MMM", limit=0)  # type: ignore[arg-type]
    bounded = build_special_situations(_FakeClient(), "MMM", max_documents=1)  # type: ignore[arg-type]
    assert bounded.status == "partial"
    assert bounded.coverage.documents_skipped_bounded >= 1
    # The Item 2.05 restructuring survives without its document.
    assert any(e.kind == "restructuring" for e in bounded.events)
