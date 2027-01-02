"""Analyst sentiment changes by firm: coverage versus revisions (R045).

Provider rating-change rows and caller-supplied history rows are merged
into one timeline per firm. Changed coverage is kept separate from
revisions to an existing estimate: an initiation is claimed only on an
explicit initiation action, a caller coverage marker, or a first
appearance inside a caller-declared complete history window; otherwise
a firm's first row is ``first_observed``, because provider histories
are truncated. A drop is claimed only on an explicit drop/removal;
a firm that merely stops appearing becomes stale, which is disclosed
as a data gap, not coverage loss.

Snapshots carry the target distribution (quantiles) and dispersion of
the firms active at that date. A standard deviation computed from the
observed firm targets, a standard deviation a source reported, and the
low-to-high range are separate fields, as in R108; none is derived
from another. The provider aggregate (mean/median/high/low/count) is
reported beside, never blended into, the observed-firm distribution,
and the gap between the reported analyst count and the observed firm
count is disclosed. R140 target vintages ride along for the current
window. Missing history is disclosed, never backfilled.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from statistics import mean, median, quantiles, stdev
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import AnalystData, FinanceModel, RatingChange
from onefinance.core.target_history import (
    CURRENT_WINDOW_DAYS,
    TargetCoverage,
    assess_target_coverage,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Category = Literal[
    "initiation",
    "reinitiation",
    "first_observed",
    "drop",
    "target_removed",
    "rating_change",
    "target_revision",
    "reiteration",
    "other",
]

_INIT_ACTIONS = {"init", "initiates", "initiation", "initiated", "new", "starts", "start"}
_DROP_ACTIONS = {
    "drop",
    "dropped",
    "drops",
    "remove",
    "removes",
    "removed",
    "terminates",
    "terminated",
    "discontinues",
    "discontinued",
    "suspends",
    "suspended",
}
_BUCKETS: list[tuple[str, set[str]]] = [
    ("strong_buy", {"strong buy", "conviction buy", "top pick"}),
    ("buy", {"buy", "outperform", "overweight", "positive", "accumulate", "add"}),
    (
        "hold",
        {
            "hold",
            "neutral",
            "equal weight",
            "equal-weight",
            "market perform",
            "sector perform",
            "in-line",
            "inline",
            "peer perform",
        },
    ),
    ("sell", {"sell", "underperform", "underweight", "negative", "reduce"}),
    ("strong_sell", {"strong sell"}),
]


class CallerHistoryRow(FinanceModel):
    """One caller history row; source and definition preserved verbatim."""

    firm: Label
    date: date
    rating: Label | None = None
    from_rating: Label | None = None
    target: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    prior_target: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    action: Label | None = None
    price_target_action: Label | None = None
    coverage: Literal["initiated", "active", "dropped"] | None = None
    unit: Label | None = None
    source: Label
    definition: Label

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (
            self.rating is None
            and self.target is None
            and self.action is None
            and self.price_target_action is None
            and self.coverage is None
        ):
            raise ValueError("a history row needs a rating, target, action or coverage marker")
        return self


class ReportedSnapshot(FinanceModel):
    """A caller-reported aggregate; reported_stddev is never computed here."""

    as_of: date
    source: Label
    definition: Label
    unit: Label | None = None
    mean: Finite | None = None
    median: Finite | None = None
    low: Finite | None = None
    high: Finite | None = None
    reported_stddev: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    contributors: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if all(
            v is None for v in (self.mean, self.median, self.low, self.high, self.reported_stddev)
        ):
            raise ValueError("a reported snapshot needs at least one aggregate value")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("low must not exceed high")
        return self


class SentimentInputs(FinanceModel):
    history: list[CallerHistoryRow] = Field(default_factory=list)
    reported: list[ReportedSnapshot] = Field(default_factory=list)
    history_complete_from: date | None = None
    snapshot_dates: list[date] = Field(default_factory=list)
    stale_days: Annotated[int, Field(ge=1, le=3650)] = CURRENT_WINDOW_DAYS


class FirmEvent(FinanceModel):
    date: date
    firm: str
    categories: list[Category]
    rating: str | None
    from_rating: str | None
    rating_direction: Literal["upgrade", "downgrade", "unchanged"] | None
    target: float | None
    prior_target: float | None
    target_change_pct: float | None
    target_direction: Literal["raises", "lowers", "maintains"] | None
    action: str | None
    price_target_action: str | None
    unit: str | None
    origin: Literal["provider", "caller"]
    source: str
    definition: str | None
    issues: list[str]


class FirmTimeline(FinanceModel):
    firm: str
    first_observed: date
    last_observed: date
    events: list[FirmEvent]
    latest_rating: str | None
    latest_target: float | None
    latest_unit: str | None
    state: Literal["active", "stale", "dropped"]
    state_reason: str


class Distribution(FinanceModel):
    """Computed from observed firm targets only; reported stays separate."""

    unit: str | None
    count: int
    mean: float | None
    median: float | None
    p25: float | None
    p75: float | None
    low: float | None
    high: float | None
    range_width: float | None
    iqr: float | None
    computed_stddev: float | None  # Sample stdev; None below two firms.
    firms: list[str]


class Snapshot(FinanceModel):
    as_of: date
    active_firms: int
    stale_firms: list[str]
    dropped_firms: list[str]
    target_distribution: Distribution | None
    other_unit_distributions: list[Distribution]
    rating_counts: dict[str, int]
    rating_buckets: dict[str, int]


class CoverageChange(FinanceModel):
    """Decomposition between consecutive snapshots; revisions move no count."""

    from_date: date
    to_date: date
    active_before: int
    active_after: int
    active_change: int
    entered_initiation: list[str]
    entered_first_observed: list[str]
    entered_reinitiation: list[str]
    entered_return_from_stale: list[str]
    exited_explicit_drop: list[str]
    exited_became_stale: list[str]
    stayed_with_target_revision: list[str]
    stayed_with_rating_change: list[str]
    stayed_unchanged: list[str]
    mean_unit: str | None
    mean_target_before: float | None
    mean_target_after: float | None
    mean_change: float | None
    continuing_revision_effect: float | None
    composition_effect: float | None


class ReportedAggregate(FinanceModel):
    as_of: date | None
    origin: Literal["provider", "caller"]
    source: str
    definition: str | None
    unit: str | None
    mean: float | None
    median: float | None
    low: float | None
    high: float | None
    range_width: float | None
    reported_stddev: float | None
    contributors: int | None
    rating_counts: dict[str, int] | None


class AnalystSentimentChanges(FinanceModel):
    symbol: str
    history_start: date | None
    history_end: date | None
    history_complete_from: date | None
    stale_days: int
    event_counts: dict[str, int]
    duplicate_rows: int
    firms: list[FirmTimeline]
    snapshots: list[Snapshot]
    snapshot_basis: str
    coverage_changes: list[CoverageChange]
    reported_aggregates: list[ReportedAggregate]
    observed_firm_count: int
    reported_analyst_count: int | None
    coverage_gap: int | None
    target_vintages: TargetCoverage | None
    coverage: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted({e.source for f in self.firms for e in f.events}),
            data_quality="complete" if not self.limitations and not self.errors else "partial",
        )


def _norm(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _bucket(rating: str | None) -> str:
    key = _norm(rating)
    for name, words in _BUCKETS:
        if key in words:
            return name
    return "unknown"


_RANK = {"strong_sell": 0, "sell": 1, "hold": 2, "buy": 3, "strong_buy": 4}


def _rating_direction(
    from_rating: str | None, to_rating: str | None, action: str | None
) -> Literal["upgrade", "downgrade", "unchanged"] | None:
    act = _norm(action)
    if act in {"up", "upgrade", "upgraded", "raises"}:
        return "upgrade"
    if act in {"down", "downgrade", "downgraded", "lowers"}:
        return "downgrade"
    if from_rating and to_rating:
        if _norm(from_rating) == _norm(to_rating):
            return "unchanged"
        before, after = _bucket(from_rating), _bucket(to_rating)
        if before in _RANK and after in _RANK and before != after:
            return "upgrade" if _RANK[after] > _RANK[before] else "downgrade"
        return None  # Different wording, same/unknown bucket: not ranked.
    return None


def _events(
    provider_rows: list[RatingChange],
    caller_rows: list[CallerHistoryRow],
    complete_from: date | None,
) -> tuple[list[FirmEvent], int]:
    raw: list[dict[str, Any]] = []
    for caller_row in caller_rows:
        raw.append(
            dict(
                date=caller_row.date,
                firm=caller_row.firm.strip(),
                rating=caller_row.rating,
                from_rating=caller_row.from_rating,
                target=caller_row.target,
                prior_target=caller_row.prior_target,
                action=caller_row.action,
                price_target_action=caller_row.price_target_action,
                coverage=caller_row.coverage,
                unit=caller_row.unit,
                origin="caller",
                source=caller_row.source,
                definition=caller_row.definition,
            )
        )
    for provider_row in provider_rows:
        raw.append(
            dict(
                date=provider_row.target_published_date or provider_row.date,
                firm=provider_row.firm.strip(),
                rating=provider_row.to_grade,
                from_rating=provider_row.from_grade,
                target=provider_row.price_target
                if provider_row.price_target and provider_row.price_target > 0
                else None,
                prior_target=(
                    provider_row.prior_price_target
                    if provider_row.prior_price_target and provider_row.prior_price_target > 0
                    else None
                ),
                action=provider_row.action,
                price_target_action=provider_row.price_target_action,
                coverage=None,
                unit=provider_row.price_target_unit,
                origin="provider",
                source=provider_row.source,
                definition=None,
            )
        )
    raw = [r for r in raw if r["firm"]]
    raw.sort(key=lambda r: (r["date"], _norm(r["firm"]), r["origin"]))

    seen: set[tuple[Any, ...]] = set()
    deduped: list[dict[str, Any]] = []
    duplicates = 0
    for item in raw:
        key = (
            _norm(item["firm"]),
            item["date"],
            _norm(item["rating"]),
            item["target"],
            _norm(item["action"]),
            _norm(item["price_target_action"]),
        )
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        deduped.append(item)

    events: list[FirmEvent] = []
    prior_by_firm: dict[str, dict[str, Any]] = {}
    dropped: set[str] = set()
    for item in deduped:
        firm_key = _norm(item["firm"])
        prior = prior_by_firm.get(firm_key)
        action = _norm(item["action"])
        target_action = _norm(item["price_target_action"])
        categories: list[Category] = []
        issues: list[str] = []
        explicit_drop = action in _DROP_ACTIONS or item["coverage"] == "dropped"
        target_removed = target_action in _DROP_ACTIONS
        explicit_init = action in _INIT_ACTIONS or item["coverage"] == "initiated"
        if explicit_drop:
            categories.append("drop")
        elif explicit_init and firm_key in dropped:
            categories.append("reinitiation")
        elif explicit_init:
            categories.append("initiation")
        elif prior is None:
            if complete_from is not None and item["date"] >= complete_from:
                categories.append("initiation")
            else:
                categories.append("first_observed")
        elif firm_key in dropped:
            categories.append("reinitiation")
            issues.append("return_after_drop_without_initiation_action")
        if target_removed and not explicit_drop:
            categories.append("target_removed")

        rating_direction = _rating_direction(
            item["from_rating"] or (prior["rating"] if prior else None),
            item["rating"],
            item["action"],
        )
        rating_changed = item["rating"] is not None and (
            (item["from_rating"] and _norm(item["from_rating"]) != _norm(item["rating"]))
            or (
                prior is not None
                and prior["rating"]
                and _norm(prior["rating"]) != _norm(item["rating"])
            )
            or action in {"up", "down", "upgrade", "downgrade"}
        )
        if rating_changed and not explicit_drop:
            categories.append("rating_change")

        prior_target = item["prior_target"]
        if prior_target is None and prior is not None:
            prior_target = prior["target"]
        target_direction: Literal["raises", "lowers", "maintains"] | None = None
        change_pct: float | None = None
        if item["target"] is not None and prior_target is not None:
            if item["target"] > prior_target:
                target_direction = "raises"
            elif item["target"] < prior_target:
                target_direction = "lowers"
            else:
                target_direction = "maintains"
            change_pct = (item["target"] / prior_target - 1) * 100
            if target_direction in ("raises", "lowers") and prior is not None:
                categories.append("target_revision")
            elif target_direction in ("raises", "lowers") and item["prior_target"]:
                categories.append("target_revision")
            if target_action in {"raises", "lowers", "maintains"} and (
                target_action != target_direction
            ):
                issues.append("price_target_action_disagrees_with_targets")
        elif target_action in {"raises", "lowers"} and item["target"] is not None:
            target_direction = target_action  # type: ignore[assignment]
            categories.append("target_revision")
            issues.append("revision_without_prior_target_value")
        if (
            not categories or categories == ["first_observed"] or categories == ["initiation"]
        ) and prior is not None:
            categories.append("reiteration")
        if not categories:
            categories.append("other")

        events.append(
            FirmEvent(
                date=item["date"],
                firm=item["firm"],
                categories=categories,
                rating=item["rating"],
                from_rating=item["from_rating"],
                rating_direction=rating_direction,
                target=item["target"],
                prior_target=prior_target,
                target_change_pct=change_pct,
                target_direction=target_direction,
                action=item["action"],
                price_target_action=item["price_target_action"],
                unit=item["unit"],
                origin=item["origin"],
                source=item["source"],
                definition=item["definition"],
                issues=issues,
            )
        )
        if explicit_drop:
            dropped.add(firm_key)
        elif "initiation" in categories or "reinitiation" in categories:
            dropped.discard(firm_key)
        prior_by_firm[firm_key] = item
    return events, duplicates


def _distribution(unit: str | None, pairs: list[tuple[str, float]]) -> Distribution:
    values = sorted(v for _firm, v in pairs)
    if not values:
        return Distribution(
            unit=unit,
            count=0,
            mean=None,
            median=None,
            p25=None,
            p75=None,
            low=None,
            high=None,
            range_width=None,
            iqr=None,
            computed_stddev=None,
            firms=[],
        )
    if len(values) >= 4:
        p25, _med, p75 = quantiles(values, n=4, method="inclusive")
    elif len(values) >= 2:
        p25, p75 = values[0], values[-1]
    else:
        p25 = p75 = values[0]
    return Distribution(
        unit=unit,
        count=len(values),
        mean=mean(values),
        median=median(values),
        p25=p25,
        p75=p75,
        low=values[0],
        high=values[-1],
        range_width=values[-1] - values[0],
        iqr=p75 - p25,
        computed_stddev=stdev(values) if len(values) >= 2 else None,
        firms=sorted(firm for firm, _v in pairs),
    )


def _snapshot(
    as_of: date, events: list[FirmEvent], stale_days: int
) -> tuple[Snapshot, dict[str, FirmEvent]]:
    latest: dict[str, FirmEvent] = {}
    for event in events:
        if event.date <= as_of:
            latest[_norm(event.firm)] = event
    active: dict[str, FirmEvent] = {}
    stale, dropped = [], []
    for event in latest.values():
        if "drop" in event.categories:
            dropped.append(event.firm)
        elif (as_of - event.date).days > stale_days:
            stale.append(event.firm)
        else:
            active[_norm(event.firm)] = event
    by_unit: dict[str | None, list[tuple[str, float]]] = {}
    for event in active.values():
        if event.target is not None and "target_removed" not in event.categories:
            by_unit.setdefault(event.unit, []).append((event.firm, event.target))
    distributions = [
        _distribution(unit, pairs)
        for unit, pairs in sorted(by_unit.items(), key=lambda kv: (-len(kv[1]), kv[0] or ""))
    ]
    ratings = Counter(e.rating for e in active.values() if e.rating)
    buckets = Counter(_bucket(e.rating) for e in active.values() if e.rating)
    snapshot = Snapshot(
        as_of=as_of,
        active_firms=len(active),
        stale_firms=sorted(stale),
        dropped_firms=sorted(dropped),
        target_distribution=distributions[0] if distributions else None,
        other_unit_distributions=distributions[1:],
        rating_counts=dict(sorted(ratings.items())),
        rating_buckets=dict(sorted(buckets.items())),
    )
    return snapshot, active


def _coverage_change(
    before: Snapshot,
    after: Snapshot,
    active_before: dict[str, FirmEvent],
    active_after: dict[str, FirmEvent],
    events: list[FirmEvent],
) -> CoverageChange:
    entered = {k: v for k, v in active_after.items() if k not in active_before}
    exited = {k: v for k, v in active_before.items() if k not in active_after}
    stayed = {k: v for k, v in active_after.items() if k in active_before}

    def entry_reason(event: FirmEvent) -> str:
        interval = [
            e
            for e in events
            if _norm(e.firm) == _norm(event.firm) and before.as_of < e.date <= after.as_of
        ]
        cats = {c for e in interval for c in e.categories}
        if "reinitiation" in cats:
            return "reinitiation"
        if "initiation" in cats:
            return "initiation"
        if "first_observed" in cats:
            return "first_observed"
        return "return_from_stale"

    def exit_reason(firm_key: str) -> str:
        interval = [
            e for e in events if _norm(e.firm) == firm_key and before.as_of < e.date <= after.as_of
        ]
        if any("drop" in e.categories for e in interval):
            return "explicit_drop"
        return "became_stale"

    def interval_categories(firm_key: str) -> set[str]:
        return {
            c
            for e in events
            if _norm(e.firm) == firm_key and before.as_of < e.date <= after.as_of
            for c in e.categories
        }

    entered_by: dict[str, list[str]] = {
        "initiation": [],
        "first_observed": [],
        "reinitiation": [],
        "return_from_stale": [],
    }
    for event in entered.values():
        entered_by[entry_reason(event)].append(event.firm)
    exited_by: dict[str, list[str]] = {"explicit_drop": [], "became_stale": []}
    for key, event in exited.items():
        exited_by[exit_reason(key)].append(event.firm)
    revised, rating_changed, unchanged = [], [], []
    for key, event in stayed.items():
        cats = interval_categories(key)
        if "target_revision" in cats:
            revised.append(event.firm)
        if "rating_change" in cats:
            rating_changed.append(event.firm)
        if "target_revision" not in cats and "rating_change" not in cats:
            unchanged.append(event.firm)

    def targets(active: dict[str, FirmEvent], unit: str | None) -> dict[str, float]:
        return {
            k: e.target
            for k, e in active.items()
            if e.target is not None and e.unit == unit and "target_removed" not in e.categories
        }

    # Mean decomposition stays inside one unit group (the larger one at
    # the later snapshot); targets in other units are never blended in.
    unit_counts = Counter(
        e.unit
        for e in active_after.values()
        if e.target is not None and "target_removed" not in e.categories
    ) or Counter(
        e.unit
        for e in active_before.values()
        if e.target is not None and "target_removed" not in e.categories
    )
    mean_unit = (
        sorted(unit_counts.items(), key=lambda kv: (-kv[1], kv[0] or ""))[0][0]
        if unit_counts
        else None
    )
    before_targets = targets(active_before, mean_unit)
    after_targets = targets(active_after, mean_unit)
    mean_before = mean(before_targets.values()) if before_targets else None
    mean_after = mean(after_targets.values()) if after_targets else None
    mean_change = (
        mean_after - mean_before if mean_before is not None and mean_after is not None else None
    )
    continuing = set(before_targets) & set(after_targets)
    revision_effect: float | None = None
    composition_effect: float | None = None
    if mean_change is not None and after_targets:
        revision_effect = sum(after_targets[k] - before_targets[k] for k in continuing) / len(
            after_targets
        )
        composition_effect = mean_change - revision_effect
    return CoverageChange(
        from_date=before.as_of,
        to_date=after.as_of,
        active_before=before.active_firms,
        active_after=after.active_firms,
        active_change=after.active_firms - before.active_firms,
        entered_initiation=sorted(entered_by["initiation"]),
        entered_first_observed=sorted(entered_by["first_observed"]),
        entered_reinitiation=sorted(entered_by["reinitiation"]),
        entered_return_from_stale=sorted(entered_by["return_from_stale"]),
        exited_explicit_drop=sorted(exited_by["explicit_drop"]),
        exited_became_stale=sorted(exited_by["became_stale"]),
        stayed_with_target_revision=sorted(revised),
        stayed_with_rating_change=sorted(rating_changed),
        stayed_unchanged=sorted(unchanged),
        mean_unit=mean_unit,
        mean_target_before=mean_before,
        mean_target_after=mean_after,
        mean_change=mean_change,
        continuing_revision_effect=revision_effect,
        composition_effect=composition_effect,
    )


def build_analyst_sentiment(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    provider: str | None = None,
    no_cache: bool = False,
) -> AnalystSentimentChanges:
    symbol = normalize_symbol(symbol)
    try:
        parsed = SentimentInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    errors: dict[str, str] = {}
    provider_rows: list[RatingChange] = []
    analyst: AnalystData | None = None
    try:
        provider_rows = [
            r
            for r in client.get_rating_changes(symbol, provider=provider, no_cache=no_cache)
            if r.symbol == symbol
        ]
    except FinanceError as exc:
        errors["rating_changes"] = exc.effective_code
    try:
        analyst = client.get_analyst_data(symbol, provider=provider, no_cache=no_cache)
    except FinanceError as exc:
        errors["analyst_data"] = exc.effective_code

    events, duplicates = _events(provider_rows, parsed.history, parsed.history_complete_from)
    if not events and analyst is None:
        raise InsufficientDataError(
            f"No analyst sentiment history for {symbol}"
            + (f" (errors: {errors})" if errors else "")
        )
    events.sort(key=lambda e: (e.date, _norm(e.firm)))
    history_start = events[0].date if events else None
    history_end = events[-1].date if events else None

    if parsed.snapshot_dates:
        snapshot_dates = sorted(set(parsed.snapshot_dates))
        basis = "caller-supplied snapshot_dates"
    elif events:
        distinct = sorted({e.date for e in events})
        if len(distinct) <= 31:
            snapshot_dates = distinct
            basis = "each distinct event date"
        else:
            by_month: dict[tuple[int, int], date] = {}
            for day in distinct:
                by_month[(day.year, day.month)] = day
            snapshot_dates = sorted(by_month.values())
            basis = "last event date of each month (event dates exceed 31)"
    else:
        snapshot_dates = []
        basis = "no events; provider aggregate only"

    snapshots: list[Snapshot] = []
    actives: list[dict[str, FirmEvent]] = []
    for day in snapshot_dates:
        snapshot, active = _snapshot(day, events, parsed.stale_days)
        snapshots.append(snapshot)
        actives.append(active)
    changes = [
        _coverage_change(snapshots[i], snapshots[i + 1], actives[i], actives[i + 1], events)
        for i in range(len(snapshots) - 1)
    ]

    reference = history_end or (analyst.fetched_at.date() if analyst else None)
    timelines: list[FirmTimeline] = []
    by_firm: dict[str, list[FirmEvent]] = {}
    for event in events:
        by_firm.setdefault(_norm(event.firm), []).append(event)
    for group in sorted(by_firm.values(), key=lambda g: _norm(g[0].firm)):
        latest = group[-1]
        state: Literal["active", "stale", "dropped"]
        if "drop" in latest.categories:
            state, reason = "dropped", "explicit drop/removal is the latest event"
        elif reference and (reference - latest.date).days > parsed.stale_days:
            state = "stale"
            reason = (
                f"no event for {(reference - latest.date).days} days "
                f"(> stale_days={parsed.stale_days}); disappearance is a data "
                "gap, not a confirmed drop"
            )
        else:
            state, reason = "active", "latest event inside the stale window"
        timelines.append(
            FirmTimeline(
                firm=latest.firm,
                first_observed=group[0].date,
                last_observed=latest.date,
                events=group,
                latest_rating=latest.rating,
                latest_target=latest.target,
                latest_unit=latest.unit,
                state=state,
                state_reason=reason,
            )
        )

    reported: list[ReportedAggregate] = []
    if analyst is not None:
        rating_counts = {
            name: value
            for name, value in (
                ("strong_buy", analyst.rating_strong_buy),
                ("buy", analyst.rating_buy),
                ("hold", analyst.rating_hold),
                ("sell", analyst.rating_sell),
                ("strong_sell", analyst.rating_strong_sell),
            )
            if value is not None
        }
        reported.append(
            ReportedAggregate(
                as_of=analyst.reference_at.date() if analyst.reference_at else None,
                origin="provider",
                source=analyst.source,
                definition=None,
                unit=analyst.reference_unit,
                mean=analyst.target_mean,
                median=analyst.target_median,
                low=analyst.target_low,
                high=analyst.target_high,
                range_width=(
                    analyst.target_high - analyst.target_low
                    if analyst.target_high is not None
                    and analyst.target_low is not None
                    and analyst.target_high >= analyst.target_low
                    else None
                ),
                reported_stddev=None,
                contributors=analyst.target_analyst_count,
                rating_counts=rating_counts or None,
            )
        )
    for row in parsed.reported:
        reported.append(
            ReportedAggregate(
                as_of=row.as_of,
                origin="caller",
                source=row.source,
                definition=row.definition,
                unit=row.unit,
                mean=row.mean,
                median=row.median,
                low=row.low,
                high=row.high,
                range_width=(
                    row.high - row.low if row.high is not None and row.low is not None else None
                ),
                reported_stddev=row.reported_stddev,
                contributors=row.contributors,
                rating_counts=None,
            )
        )

    vintages: TargetCoverage | None = None
    if provider_rows or analyst is not None:
        vintages = assess_target_coverage(
            symbol,
            analyst,
            provider_rows,
            reference_session=reference,
            reference_quote_unit=analyst.reference_unit if analyst else None,
            company_currency=None,
            reference_quote_confirmed=False,
            rating_changes_error=errors.get("rating_changes"),
            current_window_days=parsed.stale_days,
        )

    observed = len(by_firm)
    reported_count = analyst.target_analyst_count if analyst else None
    active_at_end = snapshots[-1].active_firms if snapshots else 0
    gap = reported_count - active_at_end if reported_count is not None and events else None
    counts = Counter(c for e in events for c in e.categories)
    limitations: list[str] = []
    if parsed.history_complete_from is None and counts.get("first_observed"):
        limitations.append(
            "provider/caller history is not declared complete; first_observed "
            "is not an initiation and earlier coverage is unknown"
        )
    if gap is not None and gap > 0:
        limitations.append(
            f"reported analyst count {reported_count} exceeds {active_at_end} "
            "firms active at the last snapshot; the computed distribution "
            "covers the observed subset only"
        )
    if any(t.state == "stale" for t in timelines):
        limitations.append(
            "stale firms stopped appearing without an explicit drop; treated "
            "as a data gap, not coverage loss"
        )
    if analyst is not None and analyst.target_mean is not None:
        limitations.append(
            "provider aggregate reports no standard deviation; reported_stddev "
            "is null and range_width is not a substitute"
        )
    if events and all(e.unit is None for e in events if e.target is not None):
        limitations.append("no source states a target unit; distribution unit is null, not assumed")
    if not parsed.history:
        limitations.append(
            "no caller history supplied; history is limited to provider rows "
            f"({history_start} to {history_end}) and is not backfilled"
        )
    coverage = [
        f"{len(events)} firm events for {observed} firms ({history_start} to {history_end})",
        "coverage changes (initiation/drop/first_observed/stale) are "
        "classified separately from rating and target revisions",
        "computed dispersion comes from observed firm targets; reported "
        "aggregates and reported_stddev stay separate",
    ]
    stamps = [r.fetched_at for r in provider_rows]
    if analyst is not None:
        stamps.append(analyst.fetched_at)
    return AnalystSentimentChanges(
        symbol=symbol,
        history_start=history_start,
        history_end=history_end,
        history_complete_from=parsed.history_complete_from,
        stale_days=parsed.stale_days,
        event_counts=dict(sorted(counts.items())),
        duplicate_rows=duplicates,
        firms=timelines,
        snapshots=snapshots,
        snapshot_basis=basis,
        coverage_changes=changes,
        reported_aggregates=reported,
        observed_firm_count=observed,
        reported_analyst_count=reported_count,
        coverage_gap=gap,
        target_vintages=vintages,
        coverage=coverage,
        limitations=limitations,
        errors=errors,
        fetched_at=min(stamps) if stamps else None,
    )
