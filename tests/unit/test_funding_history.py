"""Funding history: caller rounds, dedup conflicts, coverage, Form D."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.funding_history import build_funding_history
from onefinance.core.models import SecFiling

NOW = datetime(2027, 1, 2, tzinfo=UTC)


class StubClient:
    def __init__(self) -> None:
        self.form_d_calls: list[tuple[str, str | None]] = []

    def get_sec_filings(
        self, symbol: str, *, form: str | None = None, no_cache: bool = False
    ) -> list[SecFiling]:
        self.form_d_calls.append((symbol, form))
        return [
            SecFiling(
                symbol=symbol,
                filing_date=date(2025, 3, 1),
                form_type="D",
                accession="0001234567-25-000001",
                cik=symbol,
                url="https://www.sec.gov/example",
                source="edgar",
                fetched_at=NOW,
            )
        ]


def build(inputs: dict[str, Any], client: StubClient | None = None) -> Any:
    return build_funding_history(client or StubClient(), inputs)  # type: ignore[arg-type]


def round_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "recipient": {"name": "Acme Robotics", "role": "issuer"},
        "round_date": "2024-05-01",
        "date_basis": "announced",
        "round_type": "Series A",
        "amount": 10_000_000,
        "currency": "USD",
        "valuation_amount": 40_000_000,
        "valuation_basis": "post_money",
        "valuation_currency": "USD",
        "investors": [{"name": "North Peak Capital", "role": "lead investor"}],
        "terms": {
            "instrument": "preferred equity",
            "liquidation_preference": "1x non-participating",
        },
        "source": "caller export",
        "license": "caller-authorized",
    }
    row.update(overrides)
    return row


def test_dedup_merges_investors_and_conflicts_stay_side_by_side() -> None:
    report = build(
        {
            "rounds": [
                round_row(),
                round_row(
                    amount=12_000_000,
                    investors=[
                        {"name": "North Peak Capital", "role": "participant"},
                        {"name": "Angel One", "role": "angel"},
                    ],
                    terms={"instrument": "preferred equity", "board_seats": 2},
                    source="second source",
                ),
                round_row(
                    round_date="2025-06-01",
                    round_type="Series B",
                    amount=30_000_000,
                    valuation_amount=None,
                    valuation_currency=None,
                    valuation_basis="unknown",
                ),
            ],
            "declared_round_count": 4,
            "illustrative": True,
        }
    )
    assert report.coverage.rows_supplied == 3
    assert report.coverage.rounds_deduplicated == 2
    assert report.coverage.duplicate_rows_merged == 1
    assert report.coverage.round_coverage_ratio == pytest.approx(0.5)
    series_a = report.rounds[0]
    # Conflicting amounts are listed, merged amount null, never averaged.
    assert series_a.amount is None
    assert series_a.amount_values == [10_000_000, 12_000_000]
    assert {c.field for c in series_a.conflicts} >= {"amount", "investor_role:North Peak Capital"}
    assert [i.name for i in series_a.investors] == ["Angel One", "North Peak Capital"]
    north = next(i for i in series_a.investors if i.name == "North Peak Capital")
    assert north.role is None
    assert sorted(north.role_values) == ["lead investor", "participant"]
    assert series_a.terms["liquidation_preference"] == "1x non-participating"
    assert series_a.terms["board_seats"] == 2
    assert series_a.sources == ["caller export", "second source"]
    # Cumulative raised counts only the complete Series B.
    acme = report.recipients[0]
    assert acme.cumulative_raised[0].total == 30_000_000
    assert acme.cumulative_raised[0].rounds_included == 1
    assert report.status == "partial"
    assert any("declared rounds not supplied" in g for g in report.coverage.gaps)
    assert any("missing valuation" in g for g in report.coverage.gaps)


def test_source_and_license_required_and_amount_needs_currency() -> None:
    with pytest.raises(InvalidArgumentError):
        build({"rounds": [round_row(source="")]})
    row = round_row()
    del row["license"]
    with pytest.raises(InvalidArgumentError):
        build({"rounds": [row]})
    with pytest.raises(InvalidArgumentError):
        build({"rounds": [round_row(currency=None)]})
    with pytest.raises(InvalidArgumentError):
        build(None)  # type: ignore[arg-type]


def test_parent_chain_conflict_and_investor_history() -> None:
    report = build(
        {
            "rounds": [
                round_row(
                    recipient={
                        "name": "Acme Robotics",
                        "role": "subsidiary",
                        "parent_name": "Acme Holdings",
                    }
                ),
                round_row(
                    recipient={"name": "Beta Health"},
                    round_date="2024-09-01",
                    round_type="Seed",
                    amount=2_000_000,
                    investors=[
                        {
                            "name": "North Peak Capital",
                            "role": "lead",
                            "amount": 1_500_000,
                            "currency": "USD",
                        }
                    ],
                ),
            ],
            "entities": [
                {
                    "name": "Acme Holdings",
                    "parent_name": "Acme Group",
                    "relation": "wholly owned",
                    "source": "caller export",
                    "license": "caller-authorized",
                },
                {
                    "name": "Beta Health",
                    "parent_name": "Beta Parent One",
                    "source": "caller export",
                    "license": "caller-authorized",
                },
                {
                    "name": "Beta Health",
                    "parent_name": "Beta Parent Two",
                    "source": "other source",
                    "license": "caller-authorized",
                },
            ],
        }
    )
    acme = next(r for r in report.rounds if r.recipient_name == "Acme Robotics")
    assert acme.parent_chain == ["Acme Holdings", "Acme Group"]
    assert acme.recipient_role == "subsidiary"
    assert [c.field for c in report.parent_conflicts] == ["parent:Beta Health"]
    north = next(i for i in report.investors if i.name == "North Peak Capital")
    assert north.rounds == 2
    assert north.recipients == ["Acme Robotics", "Beta Health"]
    assert north.participation_totals[0].total == 1_500_000
    assert "lead" in north.role_categories
    assert report.coverage.round_coverage_ratio is None
    assert "declared_universe" in report.missing


def test_as_of_excludes_later_rounds() -> None:
    report = build(
        {
            "rounds": [
                round_row(),
                round_row(round_date="2026-01-01", round_type="Series C"),
            ],
            "as_of": "2025-12-31",
        }
    )
    assert report.coverage.rounds_excluded_after_as_of == 1
    assert len(report.rounds) == 1


def test_form_d_supplement_separate_from_rounds() -> None:
    client = StubClient()
    report = build({"rounds": [round_row()], "form_d_ciks": ["1234567"]}, client)
    assert client.form_d_calls == [("CIK0001234567", "D,D/A")]
    assert len(report.form_d_filings) == 1
    assert report.form_d_filings[0].form_type == "D"
    assert "not a funding round" in report.form_d_filings[0].note
    # Form D never merges into the timeline or cumulative raised.
    assert len(report.rounds) == 1
    assert report.recipients[0].cumulative_raised[0].total == 10_000_000
    with pytest.raises(InvalidArgumentError):
        build({"rounds": [round_row()], "form_d_ciks": ["not-a-cik"]})


def test_unknowns_stay_null_not_zero() -> None:
    report = build(
        {
            "rounds": [
                {
                    "recipient": {"name": "Mystery Co"},
                    "source": "caller export",
                    "license": "caller-authorized",
                }
            ]
        }
    )
    round_ = report.rounds[0]
    assert round_.amount is None and round_.amount_values == []
    assert round_.valuation_amount is None
    assert round_.round_date is None
    assert report.recipients[0].cumulative_raised == []
    assert report.coverage.missing_amount_rounds == 1
    assert report.coverage.missing_terms_rounds == 1
    assert report.status == "partial"
