"""Unit tests for analyst target vintages, split revisions and coverage (R140)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

import pytest

from onefinance.core.action_history import ActionHistory, ActionPoint
from onefinance.core.models import AnalystData, RatingChange
from onefinance.core.target_history import assess_target_coverage, target_action_window

NOW = datetime(2026, 12, 31, 21, 0, tzinfo=UTC)
REF_DAY = date(2026, 12, 31)


def _analyst(
    *,
    count: int | None = 2,
    low: float | None = 100.0,
    high: float | None = 200.0,
    source: str = "verified",
) -> AnalystData:
    return AnalystData(
        symbol="AAPL",
        target_low=low,
        target_mean=150.0,
        target_median=150.0,
        target_high=high,
        target_analyst_count=count,
        reference_unit="USD",
        reference_price=120.0,
        reference_at=NOW,
        rating_buy=10,
        source=source,
        fetched_at=NOW,
    )


def _row(
    firm: str,
    day: date,
    *,
    target: float | None = 150.0,
    prior: float | None = None,
    action: str | None = "Raises",
    pub: date | None = None,
    unit: str | None = "USD",
    basis: Literal["as_reported", "split_adjusted"] | None = None,
    in_consensus: bool | None = True,
    source: str = "verified",
) -> RatingChange:
    return RatingChange(
        symbol="AAPL",
        date=day,
        graded_at=datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC),
        firm=firm,
        price_target_action=action,
        price_target=target,
        prior_price_target=prior,
        target_published_date=pub,
        price_target_unit=unit,
        price_target_split_basis=basis,
        in_consensus=in_consensus,
        source=source,
        fetched_at=NOW,
    )


def _history(
    start: date = date(2026, 1, 2),
    through: date | None = REF_DAY,
    *,
    splits: list[tuple[date, float]] | None = None,
    stale: bool = False,
    issues: list[str] | None = None,
    missing: list[date] | None = None,
    split_coverage: Literal["events", "none_reported", "unknown"] | None = None,
    observed_delta: int = 0,
    source: Literal["yfinance"] = "yfinance",
) -> ActionHistory:
    events = [
        ActionPoint(
            ex_session=d,
            kind="split",
            value=ratio,
            unit="new_shares_per_old_share",
            fetched_at=NOW,
        )
        for d, ratio in (splits or [])
    ]
    cov: Literal["events", "none_reported", "unknown"] = (
        split_coverage if split_coverage is not None else ("events" if events else "none_reported")
    )
    return ActionHistory(
        symbol="AAPL",
        start=start,
        end=through or REF_DAY,
        source=source,
        sessions=10,
        observed_sessions=10 - observed_delta,
        through=through,
        stale=stale,
        split_coverage=cov,
        dividend_coverage="none_reported",
        issues=issues or [],
        missing_sessions=missing or [],
        events=events,
        fetched_at=NOW,
        latest_fetch=NOW,
    )


def test_yahoo_shaped_rows_keep_quote_and_per_analyst_confirmation_separate() -> None:
    analyst = _analyst(count=2, source="yfinance")
    changes = [
        _row("Firm A", date(2026, 11, 1), pub=None, unit=None, in_consensus=None, source="yfinance")
    ]
    cov = assess_target_coverage(
        "AAPL",
        analyst,
        changes,
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=_history(start=date(2026, 11, 1)),
    )
    assert cov.reference_quote_confirmed is True
    assert cov.per_analyst_confirmed is False
    assert cov.consensus_analyst_count == 2
    assert cov.observed_firm_count == 1
    assert cov.verified_firm_count is None
    assert cov.verified_current_count is None
    assert cov.verified_current_share is None
    assert {
        "missing_target_publication_date",
        "missing_target_unit",
        "unverified_consensus_membership",
    }.issubset(cov.limitations)


@pytest.mark.parametrize(
    ("count", "rows", "exp_firm", "exp_curr", "exp_share", "exp_confirmed", "limitation"),
    [
        (
            None,
            [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1))],
            1,
            1,
            None,
            False,
            "missing_consensus_denominator",
        ),
        (
            0,
            [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1))],
            1,
            1,
            None,
            False,
            "invalid_consensus_denominator",
        ),
        (2, [], None, None, None, False, "no_target_rows"),
        (
            2,
            [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1), in_consensus=False)],
            None,
            None,
            None,
            False,
            "out_of_consensus",
        ),
        (
            1,
            [_row("A", date(2026, 5, 1), pub=date(2026, 5, 1))],
            1,
            0,
            0.0,
            True,
            None,
        ),
        (
            2,
            [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1))],
            1,
            1,
            0.5,
            False,
            "partial_individual_coverage",
        ),
        (
            2,
            [
                _row("A", date(2026, 11, 1), pub=date(2026, 11, 1)),
                _row("B", date(2026, 11, 2), pub=date(2026, 11, 2), target=180.0),
            ],
            2,
            2,
            1.0,
            True,
            None,
        ),
        (
            1,
            [
                _row("A", date(2026, 11, 1), pub=date(2026, 11, 1)),
                _row("B", date(2026, 11, 2), pub=date(2026, 11, 2), target=180.0),
            ],
            2,
            2,
            None,
            False,
            "consensus_pool_size_mismatch",
        ),
    ],
)
def test_coverage_counts_never_treat_unverified_as_zero(
    count: int | None,
    rows: list[RatingChange],
    exp_firm: int | None,
    exp_curr: int | None,
    exp_share: float | None,
    exp_confirmed: bool,
    limitation: str | None,
) -> None:
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=count),
        rows,
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=_history(start=date(2026, 5, 1)) if rows else None,
    )
    assert cov.verified_firm_count == exp_firm
    assert cov.verified_current_count == exp_curr
    assert cov.verified_current_share == exp_share
    assert cov.per_analyst_confirmed is exp_confirmed
    if limitation is not None:
        assert limitation in cov.limitations
    else:
        assert cov.limitations == []


@pytest.mark.parametrize(
    ("unit", "exp_status", "exp_issue"),
    [
        ("USD", "verified_current", None),
        ("CAD", "unit_mismatch", "target_unit_mismatch"),
        ("GBp", "unit_mismatch", "subunit_target_unit"),
        (None, "unverified", "missing_target_unit"),
    ],
)
def test_target_quote_units(unit: str | None, exp_status: str, exp_issue: str | None) -> None:
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=1),
        [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1), unit=unit)],
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=_history(start=date(2026, 11, 1)),
    )
    assert cov.targets[0].status == exp_status
    if exp_issue is not None:
        assert exp_issue in cov.targets[0].issues


@pytest.mark.parametrize(
    ("history", "action_error", "exp_cov", "exp_issue", "exp_status"),
    [
        (_history(start=date(2026, 11, 1)), None, "none_reported", None, "verified_current"),
        (
            _history(start=date(2026, 11, 1), issues=["unknown_dividend_coverage"]),
            None,
            "none_reported",
            None,
            "verified_current",
        ),
        (
            _history(start=date(2026, 11, 1), stale=True),
            None,
            "unknown",
            "stale_action_history",
            "unverified",
        ),
        (
            _history(start=date(2026, 11, 1), missing=[date(2026, 11, 10)]),
            None,
            "unknown",
            "incomplete_action_history",
            "unverified",
        ),
        (
            _history(start=date(2026, 11, 1), split_coverage="unknown"),
            None,
            "unknown",
            "unknown_split_coverage",
            "unverified",
        ),
        (None, "NETWORK_ERROR", "unknown", "action_history_unavailable", "unverified"),
    ],
)
def test_action_history_validation(
    history: ActionHistory | None,
    action_error: str | None,
    exp_cov: str,
    exp_issue: str | None,
    exp_status: str,
) -> None:
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=1),
        [_row("A", date(2026, 11, 1), pub=date(2026, 11, 1))],
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=history,
        action_error=action_error,
    )
    assert cov.split_coverage == exp_cov
    assert cov.split_history_issue == exp_issue
    assert cov.targets[0].status == exp_status


def test_non_us_symbol_reports_unsupported_split_calendar() -> None:
    window, issue = target_action_window(
        "AZN.L",
        [
            _row("CICC", date(2026, 8, 24), pub=date(2026, 8, 24)).model_copy(
                update={"symbol": "AZN.L"}
            )
        ],
        REF_DAY,
    )
    assert window is None and issue == "unsupported_split_calendar"


@pytest.mark.parametrize(
    ("prev_row", "curr_row", "exp_evidence", "exp_pct", "exp_issue"),
    [
        (
            _row("TD Cowen", date(2026, 5, 23), pub=date(2026, 5, 23), target=1200.0, prior=1100.0),
            _row(
                "TD Cowen",
                date(2026, 6, 12),
                pub=date(2026, 6, 12),
                target=140.0,
                prior=120.0,
                action="Adjusts",
            ),
            "prior_split_adjusted",
            16.67,
            None,
        ),
        (
            _row("Barclays", date(2026, 5, 22), pub=date(2026, 5, 22), target=180.0, prior=167.0),
            _row(
                "Barclays",
                date(2026, 6, 12),
                pub=date(2026, 6, 12),
                target=18.0,
                prior=180.0,
                action="Lowers",
            ),
            "pure_split_adjustment",
            0.0,
            "non_adjust_action_label",
        ),
        (
            _row("Deutsche", date(2026, 5, 25), pub=date(2026, 5, 25), target=1200.0, prior=1000.0),
            _row(
                "Deutsche",
                date(2026, 6, 12),
                pub=date(2026, 6, 12),
                target=140.0,
                prior=1200.0,
                action="Adjusts",
            ),
            "mixed_basis_adjustment",
            16.67,
            "mixed_prior_and_revised_split_basis",
        ),
        (
            _row("Cantor", date(2026, 5, 25), pub=date(2026, 5, 25), target=1875.0, prior=1700.0),
            _row(
                "Cantor",
                date(2026, 6, 11),
                pub=date(2026, 6, 11),
                target=2000.0,
                prior=1875.0,
                action="Raises",
            ),
            "unreconciled_post_split",
            None,
            "post_split_row_still_pre_split_scale",
        ),
    ],
)
def test_split_crossing_revision_evidence(
    prev_row: RatingChange,
    curr_row: RatingChange,
    exp_evidence: str,
    exp_pct: float | None,
    exp_issue: str | None,
) -> None:
    split_day = date(2026, 6, 10)
    history = _history(start=date(2026, 5, 1), splits=[(split_day, 10.0)])
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=1, low=10.0, high=250.0),
        [curr_row, prev_row],
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=history,
    )
    assert len(cov.split_revisions) == 1
    rev = cov.split_revisions[0]
    assert rev.evidence == exp_evidence
    assert rev.cumulative_split_factor == 10.0
    assert rev.split_ex_sessions == [split_day]
    assert rev.implied_post_split_change_pct == exp_pct
    if exp_issue is not None:
        assert exp_issue in rev.issues


def test_delayed_post_split_adjustment_reconciles_against_recent_split() -> None:
    split_day = date(2026, 6, 10)
    rows = [
        _row(
            "Cantor",
            date(2026, 6, 12),
            pub=date(2026, 6, 12),
            target=200.0,
            prior=2000.0,
            action="Adjusts",
        ),
        _row(
            "Cantor",
            date(2026, 6, 11),
            pub=date(2026, 6, 11),
            target=2000.0,
            prior=1875.0,
            action="Raises",
        ),
        _row(
            "Cantor",
            date(2026, 5, 25),
            pub=date(2026, 5, 25),
            target=1875.0,
            prior=1700.0,
            action="Raises",
        ),
    ]
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=1, low=100.0, high=250.0),
        rows,
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=_history(start=date(2026, 5, 1), splits=[(split_day, 10.0)]),
    )
    by_date = {r.revision_rating_date: r for r in cov.split_revisions}
    assert by_date[date(2026, 6, 11)].evidence == "unreconciled_post_split"
    assert by_date[date(2026, 6, 12)].evidence == "pure_split_adjustment"
    assert cov.targets[0].split_status == "reconciled_post_split"


@pytest.mark.parametrize(
    ("pub", "basis", "exp_split_status", "exp_status"),
    [
        (date(2026, 6, 5), "as_reported", "pre_split_unadjusted", "pre_split_unadjusted"),
        (date(2026, 6, 5), "split_adjusted", "split_adjusted", "stale"),
        (date(2026, 6, 5), None, "unverified", "unverified"),
        (date(2026, 6, 10), "split_adjusted", "unverified", "unverified"),
        (date(2026, 6, 15), None, "unverified", "unverified"),
    ],
)
def test_split_basis_and_date_ambiguity(
    pub: date,
    basis: Literal["as_reported", "split_adjusted"] | None,
    exp_split_status: str,
    exp_status: str,
) -> None:
    history = _history(start=date(2026, 5, 1), splits=[(date(2026, 6, 10), 10.0)])
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=1),
        [_row("Firm", pub, pub=pub, basis=basis)],
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=history,
    )
    assert cov.targets[0].split_status == exp_split_status
    assert cov.targets[0].status == exp_status


def test_removal_source_mismatch_and_bounds_mismatch() -> None:
    rows = [
        _row("Removed", date(2026, 11, 1), pub=date(2026, 11, 1), target=None, action="Removes"),
        _row("OtherSrc", date(2026, 11, 2), pub=date(2026, 11, 2), source="fmp"),
        _row("Outlier", date(2026, 11, 3), pub=date(2026, 11, 3), target=515.0),
    ]
    cov = assess_target_coverage(
        "AAPL",
        _analyst(count=3, low=100.0, high=200.0),
        rows,
        reference_session=REF_DAY,
        reference_quote_unit="USD",
        company_currency="USD",
        reference_quote_confirmed=True,
        action_history=_history(start=date(2026, 11, 1)),
    )
    by_firm = {t.firm: t for t in cov.targets}
    assert by_firm["Removed"].status == "target_removed"
    assert by_firm["OtherSrc"].status == "unverified"
    assert "source_mismatch_with_consensus" in by_firm["OtherSrc"].issues
    assert "consensus_target_bounds_mismatch" in by_firm["Outlier"].issues
    assert "consensus_target_bounds_mismatch" in cov.limitations
    assert cov.verified_firm_count == 2
    assert cov.verified_current_count == 1
    assert cov.verified_current_share == pytest.approx(0.3333)
