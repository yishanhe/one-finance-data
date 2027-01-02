"""Analyst target vintage verification and split-revision evidence (R140)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from math import isclose, isfinite, log, prod
from typing import Literal

from pydantic import Field

from onefinance.cache.manager import expected_sessions
from onefinance.core.action_history import ActionHistory, ActionPoint
from onefinance.core.models import AnalystData, FinanceModel, RatingChange
from onefinance.core.series import quotation

CURRENT_WINDOW_DAYS = 180
ACTION_LOOKBACK_DAYS = 1095
RECENT_SPLIT_WINDOW_DAYS = 90
IMMEDIATE_POST_SPLIT_GUARD_DAYS = 14

_EPOCH_MIN = datetime(1970, 1, 1, tzinfo=UTC)
_UNVERIFIED_ISSUES = frozenset(
    {
        "unverified_consensus_membership",
        "source_mismatch_with_consensus",
        "missing_target_publication_date",
        "missing_reference_session",
        "future_target_publication_date",
        "missing_target_unit",
        "unknown_split_coverage",
        "outside_split_history_window",
        "ambiguous_split_date",
        "missing_split_basis_over_split",
        "ambiguous_post_split_basis",
        "unreconciled_post_split",
        "split_after_reference_session",
        "action_history_unavailable",
        "missing_action_history",
        "action_history_mismatch",
        "stale_action_history",
        "incomplete_action_history",
        "invalid_split_event",
        "unsupported_split_calendar",
        "incomplete_split_coverage",
    }
)


class SplitRevisionEvidence(FinanceModel):
    """Evidence comparing a firm's target revision across verified R122 split(s)."""

    firm: str
    source: str
    prior_rating_date: date | None = None
    revision_rating_date: date
    prior_target_published_date: date | None = None
    revision_target_published_date: date | None = None
    price_target_action: str | None = None
    price_target_unit: str | None = None
    prior_row_target: float | None = None
    reported_prior_target: float | None = None
    revised_target: float
    split_ex_sessions: list[date]
    cumulative_split_factor: float
    evidence: Literal[
        "prior_split_adjusted",
        "pure_split_adjustment",
        "mixed_basis_adjustment",
        "unreconciled_post_split",
    ]
    implied_post_split_change_pct: float | None = None
    issues: list[str] = Field(default_factory=list)


class TargetVintage(FinanceModel):
    """Latest observed target-affecting row for one firm and its verification status."""

    firm: str
    source: str
    rating_date: date
    target_published_date: date | None = None
    price_target: float | None = None
    prior_price_target: float | None = None
    price_target_action: str | None = None
    price_target_unit: str | None = None
    price_target_split_basis: Literal["as_reported", "split_adjusted"] | None = None
    in_consensus: bool | None = None
    split_status: Literal[
        "no_split_since_publication",
        "split_adjusted",
        "reconciled_post_split",
        "pre_split_unadjusted",
        "unverified",
    ]
    status: Literal[
        "verified_current",
        "stale",
        "pre_split_unadjusted",
        "target_removed",
        "unit_mismatch",
        "out_of_consensus",
        "unverified",
    ]
    issues: list[str] = Field(default_factory=list)


class TargetCoverage(FinanceModel):
    """Per-analyst target coverage summary kept separate from reference quote matching."""

    reference_quote_confirmed: bool
    reference_quote_at: datetime | None = None
    reference_quote_unit: str | None = None
    per_analyst_confirmed: bool
    consensus_analyst_count: int | None = None
    observed_firm_count: int | None = None
    verified_firm_count: int | None = None
    verified_current_count: int | None = None
    verified_current_share: float | None = None
    current_window_days: int = CURRENT_WINDOW_DAYS
    split_coverage: Literal["events", "none_reported", "unknown"] = "unknown"
    split_history_start: date | None = None
    split_history_through: date | None = None
    splits_in_window: list[ActionPoint] = Field(default_factory=list)
    split_history_issue: str | None = None
    limitations: list[str] = Field(default_factory=list)
    split_revision_count: int = 0
    split_revisions: list[SplitRevisionEvidence] = Field(default_factory=list)
    targets: list[TargetVintage] = Field(default_factory=list)


def _norm_firm(firm: str) -> str:
    return " ".join(firm.split()).casefold()


def _is_positive(value: float | None) -> bool:
    return value is not None and isfinite(value) and value > 0


def _is_removal(row: RatingChange) -> bool:
    return (row.price_target_action or "").strip().casefold() == "removes"


def _is_adjusts(row: RatingChange) -> bool:
    return (row.price_target_action or "").strip().casefold() == "adjusts"


def _is_target_bearing(row: RatingChange) -> bool:
    return (
        _is_positive(row.price_target)
        or _is_positive(row.prior_price_target)
        or bool((row.price_target_action or "").strip())
    )


def _utc_stamp(value: datetime | None) -> datetime:
    if value is None:
        return _EPOCH_MIN
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _close(a: float, b: float) -> bool:
    return isclose(a, b, rel_tol=0.005, abs_tol=0.02)


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


def target_action_window(
    symbol: str,
    changes: Sequence[RatingChange],
    reference_session: date | None,
) -> tuple[tuple[date, date] | None, str | None]:
    """Return the bounded R122 split window needed for recent target rows."""
    if reference_session is None:
        return None, None
    earliest = reference_session - timedelta(days=ACTION_LOOKBACK_DAYS)
    obs_dates = [
        obs
        for r in changes
        if r.symbol == symbol
        and _is_target_bearing(r)
        and earliest <= (obs := r.target_published_date or r.date) <= reference_session
    ]
    if not obs_dates:
        return None, None
    start_d = min(obs_dates)
    sessions = expected_sessions(symbol, start_d, reference_session)
    if sessions is None:
        return None, "unsupported_split_calendar"
    if not sessions:
        return None, "incomplete_split_coverage"
    return (start_d, reference_session), None


def _validate_action_history(
    symbol: str,
    history: ActionHistory | None,
    action_error: str | None,
    required_window: tuple[date, date] | None,
) -> tuple[list[ActionPoint], Literal["events", "none_reported", "unknown"], str | None]:
    if action_error:
        return [], "unknown", "action_history_unavailable"
    if history is None:
        return [], "unknown", "missing_action_history"
    if history.symbol != symbol or history.source != "yfinance":
        return [], "unknown", "action_history_mismatch"
    if history.stale:
        return [], "unknown", "stale_action_history"
    if history.split_coverage not in {"events", "none_reported"}:
        return [], "unknown", "unknown_split_coverage"
    if (
        [i for i in history.issues if i != "unknown_dividend_coverage"]
        or history.missing_sessions
        or history.observed_sessions != history.sessions
        or history.through is None
    ):
        return [], "unknown", "incomplete_action_history"
    splits: list[ActionPoint] = []
    seen: set[date] = set()
    for event in history.events:
        if event.kind != "split":
            continue
        if (
            event.unit != "new_shares_per_old_share"
            or not isfinite(event.value)
            or event.value <= 0
            or event.value == 1
            or not history.start <= event.ex_session <= history.through
            or event.ex_session in seen
        ):
            return [], "unknown", "invalid_split_event"
        seen.add(event.ex_session)
        splits.append(event)
    if required_window is not None:
        req_start, req_end = required_window
        sessions = expected_sessions(symbol, req_start, req_end)
        if sessions is None:
            return [], "unknown", "unsupported_split_calendar"
        if not sessions or history.start > sessions[0] or history.through < sessions[-1]:
            return [], "unknown", "incomplete_split_coverage"
    return sorted(splits, key=lambda e: e.ex_session), history.split_coverage, None


def _row_issues(row: RatingChange, extra: Sequence[str] = ()) -> list[str]:
    issues = list(extra)
    if row.target_published_date is None:
        issues.append("missing_target_publication_date")
    if not row.price_target_unit:
        issues.append("missing_target_unit")
    return _dedupe(issues)


def _classify_crossing_split(
    prev: RatingChange,
    curr: RatingChange,
    crossing: list[ActionPoint],
) -> SplitRevisionEvidence:
    assert prev.price_target is not None and curr.price_target is not None
    prev_target = prev.price_target
    revised = curr.price_target
    reported_prior = curr.prior_price_target if _is_positive(curr.prior_price_target) else None
    factor = prod(s.value for s in crossing)
    adj_prev = prev_target / factor
    closer_to_post = abs(log(revised / adj_prev)) < abs(log(revised / prev_target))
    extra: list[str] = []
    implied: float | None = None

    evidence: Literal[
        "prior_split_adjusted",
        "pure_split_adjustment",
        "mixed_basis_adjustment",
        "unreconciled_post_split",
    ]
    if reported_prior is not None and _close(reported_prior, adj_prev) and closer_to_post:
        evidence = "prior_split_adjusted"
        implied = round(100 * (revised / reported_prior - 1), 2)
    elif (
        reported_prior is not None
        and _close(reported_prior, prev_target)
        and _close(revised, adj_prev)
    ):
        evidence = "pure_split_adjustment"
        implied = round(100 * (revised / adj_prev - 1), 2)
        if curr.price_target_action and not _is_adjusts(curr):
            extra.append("non_adjust_action_label")
    elif (
        _is_adjusts(curr)
        and reported_prior is not None
        and _close(reported_prior, prev_target)
        and closer_to_post
    ):
        evidence = "mixed_basis_adjustment"
        implied = round(100 * (revised / (reported_prior / factor) - 1), 2)
        extra.append("mixed_prior_and_revised_split_basis")
    else:
        evidence = "unreconciled_post_split"
        if reported_prior is None:
            extra.append("missing_prior_target_for_reconciliation")
        elif _close(reported_prior, prev_target) and not closer_to_post:
            extra.append("post_split_row_still_pre_split_scale")
        else:
            extra.append("unreconciled_prior_target")

    return SplitRevisionEvidence(
        firm=curr.firm,
        source=curr.source,
        prior_rating_date=prev.date,
        revision_rating_date=curr.date,
        prior_target_published_date=prev.target_published_date,
        revision_target_published_date=curr.target_published_date,
        price_target_action=curr.price_target_action,
        price_target_unit=curr.price_target_unit,
        prior_row_target=prev_target,
        reported_prior_target=reported_prior,
        revised_target=revised,
        split_ex_sessions=[s.ex_session for s in crossing],
        cumulative_split_factor=factor,
        evidence=evidence,
        implied_post_split_change_pct=implied,
        issues=_row_issues(curr, extra),
    )


def _classify_recent_split(
    prev: RatingChange | None,
    curr: RatingChange,
    curr_d: date,
    splits: list[ActionPoint],
    *,
    allow_any_action: bool,
) -> SplitRevisionEvidence | None:
    if not _is_positive(curr.price_target) or not _is_positive(curr.prior_price_target):
        return None
    assert curr.price_target is not None and curr.prior_price_target is not None
    if not allow_any_action and not _is_adjusts(curr):
        return None
    reported_prior = curr.prior_price_target
    revised = curr.price_target
    recent = [s for s in splits if 0 < (curr_d - s.ex_session).days <= RECENT_SPLIT_WINDOW_DAYS]
    for split in reversed(recent):
        scaled = reported_prior / split.value
        if _close(revised, scaled):
            extra = (
                ["non_adjust_action_label"]
                if curr.price_target_action and not _is_adjusts(curr)
                else []
            )
            return SplitRevisionEvidence(
                firm=curr.firm,
                source=curr.source,
                prior_rating_date=prev.date if prev else None,
                revision_rating_date=curr.date,
                prior_target_published_date=prev.target_published_date if prev else None,
                revision_target_published_date=curr.target_published_date,
                price_target_action=curr.price_target_action,
                price_target_unit=curr.price_target_unit,
                prior_row_target=prev.price_target if prev else None,
                reported_prior_target=reported_prior,
                revised_target=revised,
                split_ex_sessions=[split.ex_session],
                cumulative_split_factor=split.value,
                evidence="pure_split_adjustment",
                implied_post_split_change_pct=round(100 * (revised / scaled - 1), 2),
                issues=_row_issues(curr, extra),
            )
        if (
            _is_adjusts(curr)
            and abs(log(reported_prior / revised) - log(split.value))
            < abs(log(reported_prior / revised))
            and abs(log(revised / scaled)) <= log(2.0)
        ):
            return SplitRevisionEvidence(
                firm=curr.firm,
                source=curr.source,
                prior_rating_date=prev.date if prev else None,
                revision_rating_date=curr.date,
                prior_target_published_date=prev.target_published_date if prev else None,
                revision_target_published_date=curr.target_published_date,
                price_target_action=curr.price_target_action,
                price_target_unit=curr.price_target_unit,
                prior_row_target=prev.price_target if prev else None,
                reported_prior_target=reported_prior,
                revised_target=revised,
                split_ex_sessions=[split.ex_session],
                cumulative_split_factor=split.value,
                evidence="mixed_basis_adjustment",
                implied_post_split_change_pct=round(100 * (revised / scaled - 1), 2),
                issues=_row_issues(curr, ["mixed_prior_and_revised_split_basis"]),
            )
    return None


def _split_revisions(
    indexed_rows: Sequence[tuple[int, RatingChange]],
    splits: list[ActionPoint],
    split_start: date,
    split_through: date,
) -> tuple[list[SplitRevisionEvidence], dict[int, SplitRevisionEvidence]]:
    if not splits:
        return [], {}
    grouped: dict[str, list[tuple[int, RatingChange]]] = {}
    for idx, row in indexed_rows:
        if not row.firm.strip() or not _is_positive(row.price_target):
            continue
        obs = row.target_published_date or row.date
        if not split_start <= obs <= split_through:
            continue
        grouped.setdefault(_norm_firm(row.firm), []).append((idx, row))

    revisions: list[SplitRevisionEvidence] = []
    by_idx: dict[int, SplitRevisionEvidence] = {}
    for items in grouped.values():
        items.sort(key=lambda pair: (pair[1].date, _utc_stamp(pair[1].graded_at), -pair[0]))
        prev_row: RatingChange | None = None
        prev_was_pre_split = False
        for idx, curr in items:
            curr_d = curr.target_published_date or curr.date
            rev: SplitRevisionEvidence | None = None
            if prev_row is not None:
                prev_d = prev_row.target_published_date or prev_row.date
                crossing = [s for s in splits if prev_d < s.ex_session <= curr_d]
                if crossing:
                    rev = _classify_crossing_split(prev_row, curr, crossing)
                else:
                    rev = _classify_recent_split(
                        prev_row,
                        curr,
                        curr_d,
                        splits,
                        allow_any_action=prev_was_pre_split,
                    )
            else:
                rev = _classify_recent_split(None, curr, curr_d, splits, allow_any_action=True)
            if rev is not None:
                revisions.append(rev)
                by_idx[idx] = rev
                prev_was_pre_split = "post_split_row_still_pre_split_scale" in rev.issues
            else:
                prev_was_pre_split = False
            prev_row = curr
    revisions.sort(key=lambda r: (r.revision_rating_date, r.firm), reverse=True)
    return revisions, by_idx


def _evaluate_split_status(
    row: RatingChange,
    rev: SplitRevisionEvidence | None,
    *,
    is_removal: bool,
    split_coverage: Literal["events", "none_reported", "unknown"],
    split_history_issue: str | None,
    split_after_last_bar: bool,
    history: ActionHistory | None,
    splits: list[ActionPoint],
    reference_session: date | None,
    issues: list[str],
) -> Literal[
    "no_split_since_publication",
    "split_adjusted",
    "reconciled_post_split",
    "pre_split_unadjusted",
    "unverified",
]:
    if split_after_last_bar:
        issues.append("split_after_reference_session")
        return "unverified"
    if (
        split_coverage not in {"events", "none_reported"}
        or history is None
        or history.through is None
        or split_history_issue is not None
    ):
        issues.append(split_history_issue or "unknown_split_coverage")
        return "unverified"
    pub = row.target_published_date
    if is_removal:
        if (
            pub is not None
            and reference_session is not None
            and history.start <= pub <= history.through
            and not any(s.ex_session > pub for s in splits if s.ex_session <= reference_session)
        ):
            return "no_split_since_publication"
        return "unverified"
    if pub is None:
        if rev is not None and rev.evidence == "unreconciled_post_split":
            issues.append("unreconciled_post_split")
            return "unverified"
        if rev is not None:
            return "reconciled_post_split"
        return "unverified"
    if reference_session is None or not history.start <= pub <= history.through:
        issues.append("outside_split_history_window")
        return "unverified"
    same_day = [s for s in splits if s.ex_session == pub]
    if same_day:
        issues.append("ambiguous_split_date")
        return "unverified"
    later = [s for s in splits if pub < s.ex_session <= reference_session]
    if later:
        if row.price_target_split_basis == "as_reported":
            issues.append("pre_split_target")
            return "pre_split_unadjusted"
        if row.price_target_split_basis == "split_adjusted":
            return "split_adjusted"
        issues.append("missing_split_basis_over_split")
        return "unverified"
    if rev is not None and rev.evidence == "unreconciled_post_split":
        issues.append("unreconciled_post_split")
        return "unverified"
    if rev is not None:
        return "reconciled_post_split"
    recent_prior = [
        s for s in splits if 0 < (pub - s.ex_session).days <= IMMEDIATE_POST_SPLIT_GUARD_DAYS
    ]
    if recent_prior and row.price_target_split_basis is None:
        issues.append("ambiguous_post_split_basis")
        return "unverified"
    return "no_split_since_publication"


def assess_target_coverage(
    symbol: str,
    analyst: AnalystData | None,
    rating_changes: Sequence[RatingChange],
    *,
    reference_session: date | None,
    reference_quote_unit: str | None,
    company_currency: str | None,
    reference_quote_confirmed: bool,
    split_after_last_bar: bool = False,
    action_history: ActionHistory | None = None,
    action_error: str | None = None,
    rating_changes_error: str | None = None,
    current_window_days: int = CURRENT_WINDOW_DAYS,
) -> TargetCoverage:
    """Assess individual target vintages, split revisions and coverage share."""
    limitations: list[str] = []
    raw_count = analyst.target_analyst_count if analyst else None
    denominator: int | None
    if raw_count is None:
        denominator = None
        limitations.append("missing_consensus_denominator")
    elif raw_count <= 0:
        denominator = None
        limitations.append("invalid_consensus_denominator")
    else:
        denominator = raw_count

    sym_indexed = [(i, r) for i, r in enumerate(rating_changes) if r.symbol == symbol]
    req_window, window_issue = target_action_window(
        symbol, [r for _, r in sym_indexed], reference_session
    )
    if req_window is None and action_history is None and action_error is None:
        splits: list[ActionPoint] = []
        split_coverage: Literal["events", "none_reported", "unknown"] = "unknown"
        split_history_issue = window_issue
    elif window_issue and action_history is None and action_error is None:
        splits = []
        split_coverage = "unknown"
        split_history_issue = window_issue
    else:
        splits, split_coverage, split_history_issue = _validate_action_history(
            symbol, action_history, action_error, req_window
        )
    if split_history_issue:
        limitations.append(split_history_issue)
    if split_after_last_bar:
        limitations.append("split_after_reference_session")

    split_revisions: list[SplitRevisionEvidence] = []
    rev_by_idx: dict[int, SplitRevisionEvidence] = {}
    if (
        split_coverage == "events"
        and action_history is not None
        and action_history.through is not None
        and splits
    ):
        split_revisions, rev_by_idx = _split_revisions(
            sym_indexed, splits, action_history.start, action_history.through
        )

    observed_firm_count: int | None
    targets: list[TargetVintage] = []
    if rating_changes_error:
        observed_firm_count = None
        limitations.append("rating_changes_unavailable")
    else:
        latest_by_firm: dict[str, tuple[int, RatingChange]] = {}
        for idx, row in sym_indexed:
            if not row.firm.strip() or not (_is_positive(row.price_target) or _is_removal(row)):
                continue
            key = _norm_firm(row.firm)
            prev = latest_by_firm.get(key)
            if prev is None or (row.date, _utc_stamp(row.graded_at), -idx) > (
                prev[1].date,
                _utc_stamp(prev[1].graded_at),
                -prev[0],
            ):
                latest_by_firm[key] = (idx, row)
        observed_firm_count = len(latest_by_firm)
        if observed_firm_count == 0:
            limitations.append("no_target_rows")

        ref_ccy, ref_scale = quotation(reference_quote_unit)
        for idx, row in sorted(
            latest_by_firm.values(),
            key=lambda pair: (pair[1].date, _utc_stamp(pair[1].graded_at), pair[1].firm),
            reverse=True,
        ):
            issues: list[str] = []
            removal = _is_removal(row)
            if row.in_consensus is False:
                issues.append("out_of_consensus")
            elif row.in_consensus is None:
                issues.append("unverified_consensus_membership")
            if analyst is not None and row.source != analyst.source:
                issues.append("source_mismatch_with_consensus")
            if row.target_published_date is None:
                issues.append("missing_target_publication_date")
            elif reference_session is None:
                issues.append("missing_reference_session")
            elif row.target_published_date > reference_session:
                issues.append("future_target_publication_date")
            if not removal:
                if not row.price_target_unit:
                    issues.append("missing_target_unit")
                else:
                    t_ccy, t_scale = quotation(row.price_target_unit)
                    if not t_ccy or t_scale != 1:
                        issues.append("subunit_target_unit")
                    elif reference_quote_unit is not None and (
                        row.price_target_unit != reference_quote_unit or ref_scale != 1
                    ):
                        issues.append("target_unit_mismatch")
                    elif company_currency is not None and t_ccy != company_currency:
                        issues.append("target_unit_mismatch")
                    elif ref_ccy is not None and t_ccy != ref_ccy:
                        issues.append("target_unit_mismatch")

            split_status = _evaluate_split_status(
                row,
                rev_by_idx.get(idx),
                is_removal=removal,
                split_coverage=split_coverage,
                split_history_issue=split_history_issue,
                split_after_last_bar=split_after_last_bar,
                history=action_history,
                splits=splits,
                reference_session=reference_session,
                issues=issues,
            )
            deduped_issues = _dedupe(issues)
            status: Literal[
                "verified_current",
                "stale",
                "pre_split_unadjusted",
                "target_removed",
                "unit_mismatch",
                "out_of_consensus",
                "unverified",
            ]
            if row.in_consensus is False:
                status = "out_of_consensus"
            elif (
                "unit_mismatch" in deduped_issues
                or "target_unit_mismatch" in deduped_issues
                or "subunit_target_unit" in deduped_issues
            ):
                status = "unit_mismatch"
            elif removal:
                if (
                    row.in_consensus is True
                    and row.target_published_date is not None
                    and reference_session is not None
                    and row.target_published_date <= reference_session
                    and "source_mismatch_with_consensus" not in deduped_issues
                ):
                    status = "target_removed"
                else:
                    status = "unverified"
            elif split_status == "pre_split_unadjusted":
                status = "pre_split_unadjusted"
            elif any(code in _UNVERIFIED_ISSUES for code in deduped_issues):
                status = "unverified"
            elif (
                row.target_published_date is not None
                and reference_session is not None
                and (reference_session - row.target_published_date).days > current_window_days
            ):
                deduped_issues.append("stale_target")
                status = "stale"
            else:
                status = "verified_current"

            if (
                not removal
                and row.in_consensus is True
                and row.price_target is not None
                and status in {"verified_current", "stale"}
                and analyst is not None
                and (
                    (
                        analyst.target_low is not None
                        and row.price_target < analyst.target_low - 0.01
                    )
                    or (
                        analyst.target_high is not None
                        and row.price_target > analyst.target_high + 0.01
                    )
                )
            ):
                deduped_issues.append("consensus_target_bounds_mismatch")
                limitations.append("consensus_target_bounds_mismatch")

            targets.append(
                TargetVintage(
                    firm=row.firm,
                    source=row.source,
                    rating_date=row.date,
                    target_published_date=row.target_published_date,
                    price_target=row.price_target,
                    prior_price_target=row.prior_price_target,
                    price_target_action=row.price_target_action,
                    price_target_unit=row.price_target_unit,
                    price_target_split_basis=row.price_target_split_basis,
                    in_consensus=row.in_consensus,
                    split_status=split_status,
                    status=status,
                    issues=deduped_issues,
                )
            )

    verified_in_consensus = [
        t
        for t in targets
        if t.status in {"verified_current", "stale", "pre_split_unadjusted", "target_removed"}
    ]
    verified_firm_count: int | None
    verified_current_count: int | None
    verified_current_share: float | None
    per_analyst_confirmed: bool
    if not verified_in_consensus:
        verified_firm_count = None
        verified_current_count = None
        verified_current_share = None
        per_analyst_confirmed = False
        for t in targets:
            for issue in t.issues:
                if issue in _UNVERIFIED_ISSUES or issue in {
                    "target_unit_mismatch",
                    "subunit_target_unit",
                    "out_of_consensus",
                }:
                    limitations.append(issue)
    else:
        verified_firm_count = len(verified_in_consensus)
        verified_current_count = sum(
            1 for t in verified_in_consensus if t.status == "verified_current"
        )
        if denominator is not None and verified_firm_count > denominator:
            limitations.append("consensus_pool_size_mismatch")
            verified_current_share = None
            per_analyst_confirmed = False
        elif denominator is not None:
            verified_current_share = round(verified_current_count / denominator, 4)
            if verified_firm_count < denominator:
                limitations.append("partial_individual_coverage")
                per_analyst_confirmed = False
            else:
                per_analyst_confirmed = True
        else:
            verified_current_share = None
            per_analyst_confirmed = False

    return TargetCoverage(
        reference_quote_confirmed=reference_quote_confirmed,
        reference_quote_at=analyst.reference_at if analyst else None,
        reference_quote_unit=analyst.reference_unit if analyst else None,
        per_analyst_confirmed=per_analyst_confirmed,
        consensus_analyst_count=denominator,
        observed_firm_count=observed_firm_count,
        verified_firm_count=verified_firm_count,
        verified_current_count=verified_current_count,
        verified_current_share=verified_current_share,
        current_window_days=current_window_days,
        split_coverage=split_coverage,
        split_history_start=action_history.start
        if action_history and split_coverage != "unknown"
        else None,
        split_history_through=(
            action_history.through if action_history and split_coverage != "unknown" else None
        ),
        splits_in_window=splits,
        split_history_issue=split_history_issue,
        limitations=_dedupe(limitations),
        split_revision_count=len(split_revisions),
        split_revisions=split_revisions,
        targets=targets,
    )
