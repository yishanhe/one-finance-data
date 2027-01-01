"""Cited, definition-aware comparisons for an earnings release."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, FiniteFloat, ValidationError, model_validator

from onefinance._clock import get_clock
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import EarningsRecord, FinanceModel, Symbol
from onefinance.core.ntm import mean
from onefinance.core.revisions import EstimateSnapshot

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Evidence(FinanceModel):
    metric: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    as_of: AwareDatetime
    citation: str = Field(min_length=1)

    def comparable(self, other: Evidence) -> bool:
        return (self.metric, self.unit, self.basis) == (
            other.metric,
            other.unit,
            other.basis,
        ) and all(
            x.casefold() not in {"unknown", "n/a", "unspecified"} for x in [self.basis, self.unit]
        )


class Reading(Evidence):
    kind: Literal["actual", "consensus", "guidance", "model"]
    value: FiniteFloat | None = None
    low: FiniteFloat | None = None
    high: FiniteFloat | None = None

    @model_validator(mode="after")
    def validate_range(self) -> Reading:
        if self.kind == "guidance":
            if (
                self.value is not None
                or self.low is None
                or self.high is None
                or self.low > self.high
            ):
                raise ValueError("Expected ordered guidance bounds.")
        elif self.value is None or self.low is not None or self.high is not None:
            raise ValueError("Expected one point value.")
        return self

    def center(self) -> float:
        if self.value is not None:
            return self.value
        assert self.low is not None and self.high is not None
        return self.low / 2 + self.high / 2


class Release(FinanceModel):
    symbol: Symbol
    fiscal_date: date
    release_at: AwareDatetime
    items: list[Reading]
    snapshot: EstimateSnapshot | None = None


class Variance(FinanceModel):
    metric: str
    actual: Reading | None
    reference: Reading
    difference: float | None
    variance_pct: float | None
    range_position: str | None
    exclusion: str | None


class EarningsReview(FinanceModel):
    symbol: str
    fiscal_date: date | None
    release_at: datetime | None
    provider_record: EarningsRecord | None
    items: list[Reading]
    comparisons: list[Variance]
    exclusions: list[str]
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.exclusions or not self.comparisons or any(c.exclusion for c in self.comparisons)
        )
        return dict(
            sources=self.sources,
            data_quality="partial" if partial else "complete",
            **({"cache_status": "bypass"} if not self.provider_record else {}),
        )


def variance(actual: Reading | None, reference: Reading, release: datetime) -> Variance:
    reason = None
    delta = pct = position = None
    if reference.as_of >= release:
        reason = "not_pre_release"
    elif not actual:
        reason = "missing_actual"
    elif actual.as_of < release:
        reason = "premature_actual"
    elif not actual.comparable(reference):
        reason = "incompatible_definition_or_unit"
    else:
        base = reference.center()
        value = actual.center()
        delta = value - base
        pct = 100 * delta / abs(base) if base else None
        if reference.low is not None and reference.high is not None:
            position = (
                "below"
                if value < reference.low
                else "above"
                if value > reference.high
                else "inside"
            )
    return Variance(
        metric=reference.metric,
        actual=actual,
        reference=reference,
        difference=delta,
        variance_pct=pct,
        range_position=position,
        exclusion=reason,
    )


def build_review(
    client: OneFinanceClient, symbol: str, *, inputs: dict[str, Any] | None, no_cache: bool
) -> EarningsReview:
    symbol = normalize_symbol(symbol)
    if inputs is None:
        today = get_clock().now().astimezone(ZoneInfo("America/New_York")).date()
        records = client.get_earnings(symbol, no_cache=no_cache)
        current = max(
            (
                r
                for r in records
                if r.symbol == symbol
                and (r.report_date or r.fiscal_date or date.max) <= today
                and (r.eps_actual is not None or r.revenue_actual is not None)
            ),
            key=lambda r: r.report_date or r.fiscal_date or date.min,
            default=None,
        )
        if current is None:
            raise InsufficientDataError("No completed report with actuals.")
        return EarningsReview(
            symbol=symbol,
            fiscal_date=current.fiscal_date,
            release_at=None,
            provider_record=current,
            items=[],
            comparisons=[],
            exclusions=["unverified_estimate_time_and_basis"],
            sources=[current.source],
            fetched_at=current.fetched_at,
        )

    try:
        packet = Release.model_validate(inputs)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Supply a dated release with cited point values or guidance bounds."
        ) from exc
    if (
        packet.symbol != symbol
        or packet.fiscal_date > packet.release_at.astimezone(ZoneInfo("America/New_York")).date()
    ):
        raise InvalidArgumentError("Match the symbol and fiscal end to the release.")
    items = list(packet.items)
    sources = ["caller"]
    exclusions = []
    snap = packet.snapshot
    if snap:
        if (
            snap.symbol != symbol
            or snap.fetched_at >= packet.release_at
            or (snap.release_at and snap.release_at != packet.release_at)
        ):
            raise InvalidArgumentError("Snapshot must precede and match this release.")
        sources.append(snap.source)
        row = next(
            (
                r
                for r in snap.rows
                if r.frequency == "quarterly" and r.fiscal_date == packet.fiscal_date
            ),
            None,
        )
        if not row:
            exclusions.append("no_matching_quarter")
        else:
            if row.estimate_as_of and (
                row.estimate_as_of.tzinfo is None or row.estimate_as_of > snap.fetched_at
            ):
                raise InvalidArgumentError("Invalid consensus timestamp.")
            for key in ("eps", "revenue"):
                value = mean(row, key)
                if value is None:
                    continue
                currency = row.eps_currency if key == "eps" else row.revenue_currency
                items.append(
                    Reading(
                        metric=key,
                        kind="consensus",
                        value=value,
                        as_of=row.estimate_as_of or snap.fetched_at,
                        citation=f"{snap.source} {snap.fetched_at.isoformat()} {row.period}",
                        unit=(currency + ("/share" if key == "eps" else ""))
                        if currency
                        else "unknown",
                        basis=(row.eps_basis if key == "eps" else None) or "unknown",
                    )
                )
    actuals = [r for r in items if r.kind == "actual"]
    if not actuals:
        raise InvalidArgumentError("Provide at least one actual result.")
    if len({(a.metric, a.unit, a.basis) for a in actuals}) != len(actuals):
        raise InvalidArgumentError("Duplicate actual for the same metric, basis and unit.")
    comparisons = []
    for ref in items:
        if ref.kind == "actual":
            continue
        candidates = [a for a in actuals if a.metric == ref.metric]
        match = next((a for a in candidates if a.comparable(ref)), None)
        comparisons.append(
            variance(
                match or (candidates[0] if len(candidates) == 1 else None), ref, packet.release_at
            )
        )
    for kind in ("consensus", "guidance", "model"):
        if not any(r.kind == kind for r in items):
            exclusions.append("missing_" + kind)
    return EarningsReview(
        symbol=symbol,
        fiscal_date=packet.fiscal_date,
        release_at=packet.release_at,
        provider_record=None,
        items=items,
        comparisons=comparisons,
        exclusions=exclusions,
        sources=sources,
        fetched_at=snap.fetched_at if snap else None,
    )
