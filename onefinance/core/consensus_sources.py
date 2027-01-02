"""Dated consensus by source, including metrics no provider reports.

Live probe 2027-01-02 (MSFT): FMP ``analyst-estimates`` (annual) dates EPS,
revenue, EBITDA, EBIT, net income and SG&A expense with low/high/mean and
EPS/revenue contributor counts; Alpha Vantage ``EARNINGS_ESTIMATES`` dates
EPS and revenue; Yahoo dates neither (horizon labels only) for EPS and
revenue; Finnhub EPS/revenue estimate endpoints answer 403 on the free plan;
Twelve Data has no estimates endpoint. None of them reports dated DPS,
margin or segment estimates, contributor-level estimate values, or a
standard deviation. Those arrive as caller-supplied dated rows with their
source definition preserved verbatim, and their absence is disclosed in
``coverage`` instead of being filled from another metric.

A reported standard deviation, a standard deviation computed from supplied
contributor values, and the low-to-high range are three separate fields.
None is derived from another: a range never becomes a standard deviation.
"""

from __future__ import annotations

from datetime import date, datetime
from statistics import mean, median, stdev
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Frequency = Literal["annual", "quarterly"]

METRICS = {
    "eps",
    "revenue",
    "ebitda",
    "ebit",
    "net_income",
    "sga_expense",
    "dps",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "segment_revenue",
    "segment_operating_income",
}
_MARGINS = {"gross_margin", "operating_margin", "net_margin"}
_SEGMENTS = {"segment_revenue", "segment_operating_income"}


class CallerEstimate(FinanceModel):
    """One caller row: an aggregate, or one contributor's value.

    ``definition`` is the source's own wording (basis, inclusions, margin
    denominator) and is required, because a DPS or margin number without it
    cannot be compared with anything. ``unit`` is likewise explicit, e.g.
    ``USD/share``, ``fraction`` or ``percent``; values are never rescaled.
    """

    symbol: str | None = None
    fiscal_date: date
    frequency: Frequency
    metric: str
    segment: Label | None = None
    as_of: AwareDatetime
    source: Label
    definition: Label
    unit: Label
    contributor: Label | None = None
    value: Finite | None = None
    mean: Finite | None = None
    median: Finite | None = None
    low: Finite | None = None
    high: Finite | None = None
    reported_stddev: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    contributors: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.metric not in METRICS:
            raise ValueError(f"metric must be one of {sorted(METRICS)}")
        if (self.metric in _SEGMENTS) != (self.segment is not None):
            raise ValueError("segment metrics require segment; others must omit it")
        aggregate = (self.mean, self.median, self.low, self.high, self.reported_stddev)
        if self.contributor is not None or self.value is not None:
            if self.contributor is None or self.value is None:
                raise ValueError("contributor rows require contributor and value together")
            if any(v is not None for v in aggregate) or self.contributors is not None:
                raise ValueError("contributor rows carry value only, not aggregate fields")
        elif all(v is None for v in aggregate):
            raise ValueError("aggregate rows require at least one of mean/median/low/high/stddev")
        return self


class ConsensusEntry(FinanceModel):
    """One metric for one fiscal period from one source and definition."""

    metric: str
    segment: str | None
    fiscal_date: date | None  # None: provider horizon label only, undated.
    frequency: Frequency | None
    horizon: str | None
    as_of: datetime | None  # Estimate vintage when the source dates it.
    source: str
    origin: Literal["provider", "caller_aggregate", "caller_contributors"]
    definition: str | None  # Verbatim; None when the provider does not state it.
    unit: str | None
    mean: float | None
    median: float | None
    low: float | None
    high: float | None
    range_width: float | None  # high - low, when both are reported.
    reported_stddev: float | None  # As published by the source; never derived.
    computed_stddev: float | None  # Sample stdev of supplied contributor values.
    contributors: int | None
    contributor_values: dict[str, float] | None
    superseded_contributor_rows: int
    issue: str | None


class Coverage(FinanceModel):
    category: str
    status: Literal["present", "absent"]
    sources: list[str]
    reason: str | None


class ConsensusSources(FinanceModel):
    symbol: str
    entries: list[ConsensusEntry]
    coverage: list[Coverage]
    provider: str | None
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted({e.source for e in self.entries}),
            data_quality="complete"
            if all(c.status == "present" for c in self.coverage) and not self.errors
            else "partial",
        )


def _issue(
    mean_: float | None, median_: float | None, low: float | None, high: float | None
) -> str | None:
    if low is not None and high is not None:
        if low > high:
            return "inverted_range"
        if any(v is not None and not low <= v <= high for v in (mean_, median_)):
            return "center_outside_range"
    return None


def _width(low: float | None, high: float | None) -> float | None:
    return high - low if low is not None and high is not None and low <= high else None


def _caller_entries(symbol: str, raw: list[dict[str, Any]] | None) -> list[ConsensusEntry]:
    if raw is None:
        return []
    try:
        rows = TypeAdapter(list[CallerEstimate]).validate_python(raw)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if any(r.symbol is not None and normalize_symbol(r.symbol) != symbol for r in rows):
        raise InvalidArgumentError("Caller rows must match the requested symbol.")
    entries: list[ConsensusEntry] = []
    aggregates: dict[tuple[Any, ...], CallerEstimate] = {}
    contributors: dict[tuple[Any, ...], dict[str, CallerEstimate]] = {}
    superseded: dict[tuple[Any, ...], int] = {}
    for row in rows:
        key = (
            row.metric,
            row.segment,
            row.fiscal_date,
            row.frequency,
            row.source,
            row.definition,
            row.unit,
        )
        if row.contributor is None:
            prior = aggregates.get(key)
            if prior is not None and prior != row:
                raise InvalidArgumentError(
                    "Conflicting aggregate rows for one metric, period, source and definition."
                )
            aggregates[key] = row
            continue
        group = contributors.setdefault(key, {})
        prior = group.get(row.contributor)
        if prior is not None:
            superseded[key] = superseded.get(key, 0) + 1
            if row.as_of < prior.as_of:
                continue
            if row.as_of == prior.as_of and row.value != prior.value:
                raise InvalidArgumentError("Conflicting same-vintage values for one contributor.")
        group[row.contributor] = row
    for key, row in aggregates.items():
        entries.append(
            ConsensusEntry(
                metric=row.metric,
                segment=row.segment,
                fiscal_date=row.fiscal_date,
                frequency=row.frequency,
                horizon=None,
                as_of=row.as_of,
                source=row.source,
                origin="caller_aggregate",
                definition=row.definition,
                unit=row.unit,
                mean=row.mean,
                median=row.median,
                low=row.low,
                high=row.high,
                range_width=_width(row.low, row.high),
                reported_stddev=row.reported_stddev,
                computed_stddev=None,
                contributors=row.contributors,
                contributor_values=None,
                superseded_contributor_rows=0,
                issue=_issue(row.mean, row.median, row.low, row.high),
            )
        )
    for key, group in contributors.items():
        values = {name: r.value for name, r in sorted(group.items()) if r.value is not None}
        sample = list(values.values())
        entries.append(
            ConsensusEntry(
                metric=key[0],
                segment=key[1],
                fiscal_date=key[2],
                frequency=key[3],
                horizon=None,
                as_of=max(r.as_of for r in group.values()),
                source=key[4],
                origin="caller_contributors",
                definition=key[5],
                unit=key[6],
                mean=mean(sample),
                median=median(sample),
                low=min(sample),
                high=max(sample),
                range_width=max(sample) - min(sample),
                reported_stddev=None,
                computed_stddev=stdev(sample) if len(sample) >= 2 else None,
                contributors=len(sample),
                contributor_values=values,
                superseded_contributor_rows=superseded.get(key, 0),
                issue=None,
            )
        )
    return entries


def _provider_entries(
    client: OneFinanceClient, symbol: str, provider: str | None, no_cache: bool
) -> tuple[list[ConsensusEntry], datetime | None]:
    rows = client.get_forward_estimates(symbol, provider=provider, no_cache=no_cache)
    entries: list[ConsensusEntry] = []
    for row in rows:
        for metric, m in sorted(row.consensus.items()):
            entries.append(
                ConsensusEntry(
                    metric=metric,
                    segment=None,
                    fiscal_date=row.fiscal_date,
                    frequency=row.frequency,
                    horizon=row.horizon,
                    as_of=row.estimate_as_of,
                    source=row.source,
                    origin="provider",
                    definition=row.eps_basis if metric == "eps" else None,
                    unit=row.eps_currency
                    if metric == "eps"
                    else row.revenue_currency
                    if metric == "revenue"
                    else None,
                    mean=m.mean,
                    median=m.median,
                    low=m.low,
                    high=m.high,
                    range_width=m.dispersion,
                    reported_stddev=m.reported_stddev,
                    computed_stddev=None,
                    contributors=m.contributors,
                    contributor_values=None,
                    superseded_contributor_rows=0,
                    issue=m.issue,
                )
            )
    stamps = [r.fetched_at for r in rows]
    return entries, (min(stamps) if stamps else None)


_CATEGORIES: dict[str, tuple[Any, str]] = {
    "dated": (
        lambda e: e.fiscal_date is not None,
        "no dated fiscal period from the provider or caller rows",
    ),
    "dps": (
        lambda e: e.metric == "dps",
        "no configured provider reports dated DPS estimates; supply caller rows",
    ),
    "margin": (
        lambda e: e.metric in _MARGINS,
        "no configured provider reports dated margin estimates; supply caller rows",
    ),
    "segment": (
        lambda e: e.metric in _SEGMENTS,
        "no configured provider reports segment estimates; supply caller rows",
    ),
    "contributor_level": (
        lambda e: e.origin == "caller_contributors",
        "no configured provider reports contributor-level estimate values; "
        "supply caller contributor rows",
    ),
    "reported_stddev": (
        lambda e: e.reported_stddev is not None,
        "no source reported a standard deviation; range_width is not a substitute",
    ),
}


def build_consensus_sources(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: list[dict[str, Any]] | None = None,
    provider: str | None = None,
    no_cache: bool = False,
) -> ConsensusSources:
    symbol = normalize_symbol(symbol)
    entries = _caller_entries(symbol, inputs)
    errors: dict[str, str] = {}
    fetched_at = None
    try:
        provider_entries, fetched_at = _provider_entries(client, symbol, provider, no_cache)
        entries.extend(provider_entries)
    except FinanceError as exc:
        errors["provider"] = exc.effective_code
    if not entries:
        raise InsufficientDataError(
            f"No consensus estimates for {symbol}"
            + (f" (provider error: {errors['provider']})" if errors else "")
        )
    entries.sort(
        key=lambda e: (
            e.fiscal_date is None,
            e.fiscal_date or date.min,
            e.metric,
            e.segment or "",
            e.source,
            e.definition or "",
        )
    )
    coverage = []
    for category, (present, reason) in _CATEGORIES.items():
        sources = sorted({e.source for e in entries if present(e)})
        coverage.append(
            Coverage(
                category=category,
                status="present" if sources else "absent",
                sources=sources,
                reason=None if sources else reason,
            )
        )
    return ConsensusSources(
        symbol=symbol,
        entries=entries,
        coverage=coverage,
        provider=provider,
        errors=errors,
        fetched_at=fetched_at,
    )
