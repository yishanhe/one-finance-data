"""Public deal events (R095): cited timeline, terms only as stated.

Snippets mirror the Capital One / Discover 8-K wording (Item 1.01
announcement 2024-02-22, Item 2.01 closing 2025-05-19).
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from onefinance.core import deal_events
from onefinance.core.deal_events import (
    build_public_deal_events,
    extract_consideration,
    parse_deal_filing,
)
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ROOT = "https://www.sec.gov/Archives/edgar/data/927628/000119312524042826/"


def filing(form: str, items: list[str], filed: date, period: date, accession: str) -> SecFiling:
    return SecFiling(
        symbol="COF",
        filing_date=filed,
        form_type=form,
        accession=accession,
        cik="0000927628",
        items=items,
        period_end=period,
        url=ROOT + "doc.htm",
        source="edgar",
        fetched_at=NOW,
    )


ANNOUNCE = (
    "Item 1.01 Entry into a Material Definitive Agreement. On February 19, "
    "2024, Capital One Financial Corporation, a Delaware corporation "
    "(“Capital One”), entered into an Agreement and Plan of Merger (the "
    "“Merger Agreement”) with Discover Financial Services, a Delaware "
    "corporation (“Discover”) and Vega Merger Sub, Inc. The Merger "
    "Agreement provides that Merger Sub will merge with and into Discover, "
    "with Discover continuing as the surviving corporation. Each share of "
    "common stock, par value $0.01 per share, of Discover will be converted "
    "into the right to receive 1.0192 shares (the “Exchange Ratio”) of "
    "common stock of Capital One. The completion of the Merger is subject "
    "to customary conditions, including (1) receipt of the Discover "
    "Stockholder Approval and the Capital One Stockholder Approval, and "
    "(2) receipt of all required regulatory approvals. The transaction is "
    "not subject to a financing condition. The Merger Agreement provides "
    "that a termination fee of $1,380,000,000 will be payable by either "
    "Capital One or Discover under certain circumstances. Either party may "
    "terminate if the Merger is not consummated by February 19, 2025, the "
    "outside date."
)
CLOSE = (
    "Item 2.01 Completion of Acquisition. On May 18, 2025, Capital One "
    "Financial Corporation completed its previously announced acquisition "
    "of Discover Financial Services, a Delaware corporation, pursuant to "
    "the Agreement and Plan of Merger dated as of February 19, 2024. Each "
    "share of Discover Common Stock was converted into the right to "
    "receive 1.0192 shares (the “Exchange Ratio”) of Capital One common "
    "stock."
)
CASH_DEAL = (
    "Item 1.01 Entry into a Material Definitive Agreement. On March 1, "
    "2026, Buyer Corp agreed to acquire the Company pursuant to an "
    "Agreement and Plan of Merger. Each share of Company Common Stock "
    "will be converted into the right to receive $95.00 in cash, without "
    "interest, representing an aggregate consideration of approximately "
    "$68.7 billion. The merger is subject to conditions including HSR "
    "antitrust clearance and shareholder approval."
)
TERMINATED = (
    "Item 1.02 Termination of a Material Definitive Agreement. On June 1, "
    "2026, the Merger Agreement was terminated by mutual agreement. A "
    "termination fee of $250 million was paid."
)


def test_parse_announcement_stock_deal() -> None:
    step = parse_deal_filing(
        filing("8-K", ["1.01", "9.01"], date(2024, 2, 22), date(2024, 2, 19), "a1"),
        ANNOUNCE,
        "COF",
    )
    assert step is not None
    assert step.kind == "announced"
    assert step.event_date == date(2024, 2, 19)
    assert step.target == "Discover"
    assert step.buyer == "registrant (COF)"
    assert step.consideration is not None
    assert step.consideration.kind == "stock"
    assert step.consideration.exchange_ratio == 1.0192
    assert step.consideration.cash_per_share is None  # par value is not consideration
    assert step.conditions is not None
    assert step.conditions.shareholder_approval is True
    assert step.conditions.regulatory_approval is True
    assert step.conditions.financing_condition is False
    assert step.termination is not None
    assert step.termination.fee_amount == 1_380_000_000.0
    assert step.termination.outside_date == date(2025, 2, 19)
    assert step.excerpt and step.accession == "a1"


def test_parse_closing_and_termination() -> None:
    step = parse_deal_filing(
        filing("8-K", ["2.01"], date(2025, 5, 19), date(2025, 5, 18), "a2"),
        CLOSE,
        "COF",
    )
    assert step is not None and step.kind == "closed"
    assert step.event_date == date(2025, 5, 18)
    assert step.target is not None and "Discover" in step.target
    step = parse_deal_filing(
        filing("8-K", ["1.02"], date(2026, 6, 2), date(2026, 6, 1), "a3"),
        TERMINATED,
        "COF",
    )
    assert step is not None and step.kind == "terminated"
    assert step.termination is not None
    assert step.termination.fee_amount == 250_000_000.0
    assert "counterparty_not_extracted" in step.missing_reasons


def test_parse_cash_deal_target_side() -> None:
    step = parse_deal_filing(
        filing("8-K", ["1.01"], date(2026, 3, 2), date(2026, 3, 1), "a4"),
        CASH_DEAL,
        "ATVI",
    )
    assert step is not None
    assert step.buyer == "Buyer Corp"
    assert step.target == "registrant (ATVI)"
    assert step.consideration is not None
    assert step.consideration.kind == "cash"
    assert step.consideration.cash_per_share == 95.0
    assert step.consideration.aggregate_value_stated == 68.7e9
    assert step.conditions is not None
    assert step.conditions.regulatory_approval is True


def test_non_deal_filing_returns_none() -> None:
    step = parse_deal_filing(
        filing("8-K", ["1.01"], date(2026, 1, 5), date(2026, 1, 2), "a5"),
        "Item 1.01 The Company entered into a credit agreement with lenders.",
        "COF",
    )
    assert step is None


def test_consideration_mix_and_collar() -> None:
    result = extract_consideration(
        "Each share will be converted into the right to receive $40.00 in "
        "cash and 0.5000 shares of Buyer stock, subject to a collar based "
        "on the average trading price."
    )
    assert result is not None
    assert result.kind == "mix"
    assert result.cash_per_share == 40.0
    assert result.exchange_ratio == 0.5
    assert result.collar_text is not None and "collar" in result.collar_text


class FakeClient:
    def get_sec_filing_history(self, symbol: str, **kw: Any) -> SimpleNamespace:
        return SimpleNamespace(
            filings=[
                filing("8-K", ["2.01"], date(2025, 5, 19), date(2025, 5, 18), "a2"),
                filing("8-K", ["1.01"], date(2024, 2, 22), date(2024, 2, 19), "a1"),
                filing("425", [], date(2024, 3, 1), date(2024, 3, 1), "a6"),
            ],
            coverage=None,
        )


def test_build_timeline_grouping_and_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    texts = {
        "a1": ANNOUNCE,
        "a2": CLOSE,
        "a6": "Merger Agreement update: stockholders have approved the merger.",
    }
    monkeypatch.setattr(
        deal_events,
        "document",
        lambda client, f, url, no_cache: SimpleNamespace(text=texts[f.accession]),
    )
    result = build_public_deal_events(
        cast(Any, FakeClient()),
        "COF",
        since=date(2024, 1, 1),
        inputs={
            "supplements": [
                {
                    "kind": "caller_note",
                    "description": "caller closing note",
                    "source": "caller file",
                }
            ]
        },
    )
    assert [s.kind for s in result.timeline] == ["announced", "communication", "closed"]
    # The 425 step names no counterparty, so it stays its own group
    # rather than being attributed to the Discover deal.
    assert len(result.deals) == 2
    deal = next(d for d in result.deals if d.status == "closed")
    assert deal.status == "closed"
    assert deal.announced_date == date(2024, 2, 19)
    assert deal.closed_date == date(2025, 5, 18)
    assert deal.total_value_computed is None
    assert deal.consideration is not None
    assert deal.consideration.exchange_ratio == 1.0192
    assert deal.termination is not None
    assert deal.termination.fee_amount == 1_380_000_000.0
    assert len(result.supplements) == 1
    assert result.coverage.documents_parsed == 3


def test_build_pending_never_closed_by_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        deal_events,
        "document",
        lambda client, f, url, no_cache: SimpleNamespace(
            text=ANNOUNCE if f.accession == "a1" else "Merger Agreement communication."
        ),
    )

    class AnnounceOnly(FakeClient):
        def get_sec_filing_history(self, symbol: str, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(
                filings=[filing("8-K", ["1.01"], date(2024, 2, 22), date(2024, 2, 19), "a1")],
                coverage=None,
            )

    result = build_public_deal_events(cast(Any, AnnounceOnly()), "COF")
    assert result.deals[0].status == "pending"
    assert result.deals[0].closed_date is None


def test_build_rejects_bad_bounds() -> None:
    with pytest.raises(InvalidArgumentError):
        build_public_deal_events(cast(Any, FakeClient()), "COF", limit=0)
    with pytest.raises(InvalidArgumentError):
        build_public_deal_events(
            cast(Any, FakeClient()),
            "COF",
            since=date(2026, 2, 1),
            until=date(2026, 1, 1),
        )
