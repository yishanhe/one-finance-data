"""Analyst sentiment changes: coverage vs revisions, dispersion (R045)."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.analyst_sentiment import build_analyst_sentiment
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import AnalystData, RatingChange

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def rating(
    firm: str,
    day: date,
    target: float | None,
    *,
    prior: float | None = None,
    to_grade: str | None = "Buy",
    from_grade: str | None = "Buy",
    action: str | None = "main",
    target_action: str | None = None,
) -> RatingChange:
    return RatingChange(
        symbol="ACME",
        date=day,
        firm=firm,
        to_grade=to_grade,
        from_grade=from_grade,
        action=action,
        price_target_action=target_action,
        price_target=target,
        prior_price_target=prior,
        source="test-provider",
        fetched_at=NOW,
    )


ANALYST = AnalystData(
    symbol="ACME",
    target_high=160.0,
    target_low=90.0,
    target_mean=125.0,
    target_median=120.0,
    target_analyst_count=10,
    reference_unit="USD",
    rating_buy=6,
    rating_hold=3,
    rating_sell=1,
    rating_strong_buy=2,
    rating_strong_sell=0,
    source="test-provider",
    fetched_at=NOW,
)


class FakeClient:
    def __init__(
        self,
        rows: list[RatingChange] | None = None,
        analyst: AnalystData | None = ANALYST,
    ) -> None:
        self.rows = rows or []
        self.analyst = analyst

    def get_rating_changes(
        self, symbol: str, *, provider: str | None = None, no_cache: bool = False
    ) -> list[RatingChange]:
        return self.rows

    def get_analyst_data(
        self, symbol: str, *, provider: str | None = None, no_cache: bool = False
    ) -> AnalystData:
        if self.analyst is None:
            raise InsufficientDataError("no analyst data")
        return self.analyst


ROWS = [
    rating("Alpha Bank", date(2026, 1, 5), 100.0, action="init", from_grade=None),
    rating("Beta Securities", date(2026, 1, 5), 110.0),
    rating("Gamma Capital", date(2026, 1, 5), 90.0, to_grade="Hold", from_grade="Hold"),
    # Alpha revises target and rating; Beta drops explicitly; Delta initiates.
    rating(
        "Alpha Bank",
        date(2026, 4, 5),
        120.0,
        prior=100.0,
        to_grade="Strong Buy",
        from_grade="Buy",
        action="up",
        target_action="Raises",
    ),
    rating(
        "Beta Securities",
        date(2026, 4, 5),
        None,
        to_grade=None,
        from_grade="Buy",
        action="drop",
    ),
    rating("Delta Research", date(2026, 4, 5), 130.0, action="init", from_grade=None),
    rating(
        "Gamma Capital",
        date(2026, 4, 5),
        90.0,
        to_grade="Hold",
        from_grade="Hold",
        action="reit",
        target_action="Maintains",
    ),
]


def build(inputs: dict[str, Any] | None = None, rows: list[RatingChange] | None = None) -> Any:
    return build_analyst_sentiment(
        FakeClient(ROWS if rows is None else rows),  # type: ignore[arg-type]
        "ACME",
        inputs=inputs or {"snapshot_dates": ["2026-01-05", "2026-04-05"]},
    )


def test_classification_separates_coverage_from_revisions() -> None:
    result = build()
    firms = {f.firm: f for f in result.firms}
    assert firms["Alpha Bank"].events[0].categories == ["initiation"]
    # No explicit initiation and no complete-history declaration.
    assert firms["Beta Securities"].events[0].categories == ["first_observed"]
    assert firms["Beta Securities"].state == "dropped"
    alpha = firms["Alpha Bank"].events[1]
    assert "target_revision" in alpha.categories
    assert "rating_change" in alpha.categories
    assert alpha.target_direction == "raises"
    assert alpha.target_change_pct == pytest.approx(20.0)
    assert alpha.rating_direction == "upgrade"
    assert result.event_counts["initiation"] == 2
    assert result.event_counts["drop"] == 1
    assert result.event_counts["target_revision"] == 1
    assert any("first_observed" in item for item in result.limitations)


def test_snapshots_distribution_and_decomposition() -> None:
    result = build()
    first, second = result.snapshots
    assert first.active_firms == 3 and second.active_firms == 3
    dist = first.target_distribution
    assert dist is not None and dist.count == 3
    assert dist.median == 100.0 and dist.low == 90.0 and dist.high == 110.0
    assert dist.computed_stddev == pytest.approx(10.0)
    assert dist.unit is None  # Provider states no unit; never assumed.
    assert first.rating_buckets == {"buy": 2, "hold": 1}
    change = result.coverage_changes[0]
    assert change.active_change == 0
    assert change.entered_initiation == ["Delta Research"]
    assert change.exited_explicit_drop == ["Beta Securities"]
    assert change.stayed_with_target_revision == ["Alpha Bank"]
    assert change.stayed_with_rating_change == ["Alpha Bank"]
    assert change.stayed_unchanged == ["Gamma Capital"]
    # Mean 100 -> 113.33; continuing revision +20/3, composition the rest.
    assert change.mean_change == pytest.approx(40 / 3)
    assert change.continuing_revision_effect == pytest.approx(20 / 3)
    assert change.composition_effect == pytest.approx(20 / 3)
    assert change.mean_unit is None
    # Reported aggregate stays separate, with its coverage gap disclosed.
    reported = result.reported_aggregates[0]
    assert reported.origin == "provider" and reported.mean == 125.0
    assert reported.reported_stddev is None
    assert reported.range_width == 70.0
    assert result.reported_analyst_count == 10
    assert result.coverage_gap == 10 - 3  # Active firms at last snapshot.
    assert result.target_vintages is not None


def test_stale_is_not_a_drop_and_complete_history_makes_initiations() -> None:
    rows = [
        rating("Old Firm", date(2025, 1, 5), 50.0),
        rating("Alpha Bank", date(2026, 6, 5), 100.0),
    ]
    result = build({"snapshot_dates": ["2025-01-05", "2026-06-05"], "stale_days": 180}, rows)
    firms = {f.firm: f for f in result.firms}
    assert firms["Old Firm"].state == "stale"
    assert "not a confirmed drop" in firms["Old Firm"].state_reason
    change = result.coverage_changes[0]
    assert change.exited_became_stale == ["Old Firm"]
    assert change.exited_explicit_drop == []
    assert change.entered_first_observed == ["Alpha Bank"]

    complete = build(
        {
            "snapshot_dates": ["2026-06-05"],
            "history_complete_from": "2025-01-01",
        },
        rows,
    )
    firms = {f.firm: f for f in complete.firms}
    assert firms["Alpha Bank"].events[0].categories == ["initiation"]


def test_caller_history_reported_stddev_and_units() -> None:
    result = build(
        {
            "snapshot_dates": ["2026-01-05"],
            "history": [
                dict(
                    firm="Caller Firm",
                    date="2026-01-05",
                    rating="Outperform",
                    target=105.0,
                    unit="USD",
                    source="caller feed",
                    definition="12-month target",
                )
            ],
            "reported": [
                dict(
                    as_of="2026-01-05",
                    source="caller feed",
                    definition="published consensus dispersion",
                    unit="USD",
                    mean=104.0,
                    reported_stddev=9.5,
                    contributors=12,
                )
            ],
        },
        rows=[],
    )
    snapshot = result.snapshots[0]
    assert snapshot.target_distribution is not None
    assert snapshot.target_distribution.unit == "USD"
    assert snapshot.target_distribution.computed_stddev is None  # One firm.
    caller_reported = [r for r in result.reported_aggregates if r.origin == "caller"]
    assert caller_reported[0].reported_stddev == 9.5
    assert result.firms[0].events[0].definition == "12-month target"

    with pytest.raises(InvalidArgumentError):
        build({"history": [dict(firm="X", date="2026-01-05", source="s", definition="d")]}, rows=[])
    with pytest.raises(InsufficientDataError):
        build_analyst_sentiment(
            FakeClient([], analyst=None),  # type: ignore[arg-type]
            "ACME",
        )
