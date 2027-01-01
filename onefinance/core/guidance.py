"""Normalize cited release excerpts and compare like-for-like management ranges."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, FiniteFloat, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel, Symbol
from onefinance.core.review import Evidence

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class PeriodEvidence(Evidence):
    frequency: Literal["quarterly", "annual"]
    fiscal_start: date
    fiscal_date: date

    @model_validator(mode="after")
    def ordered(self) -> PeriodEvidence:
        if self.fiscal_date < self.fiscal_start:
            raise ValueError("Reversed period.")
        return self

    def matches(self, other: PeriodEvidence) -> bool:
        return (
            self.comparable(other)
            and self.frequency == other.frequency
            and self.fiscal_start == other.fiscal_start
            and self.fiscal_date == other.fiscal_date
        )


class ReleaseRange(PeriodEvidence):
    excerpt: str = Field(min_length=1, max_length=4096)
    range_text: str | None = Field(default=None, min_length=1, max_length=256)


class Observation(PeriodEvidence):
    value: FiniteFloat


class GuidanceInputs(FinanceModel):
    symbol: Symbol
    releases: list[ReleaseRange] = Field(min_length=1)
    consensus: list[Observation] = Field(default_factory=list)
    actuals: list[Observation] = Field(default_factory=list)


class Candidate(FinanceModel):
    excerpt: str
    start: int
    end: int
    citation: str
    period_source: str | None = None
    review_reason: str | None = None


class ReleaseGuidance(FinanceModel):
    symbol: str
    accession: str | None
    url: str
    accepted_at: datetime | None
    fetched_at: datetime
    candidates: list[Candidate]
    packet: GuidanceInputs | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            data_quality="partial"
            if not self.packet or any(c.review_reason for c in self.candidates)
            else "complete",
        )


class Residual(FinanceModel):
    fiscal_start: date
    fiscal_date: date
    low: float
    high: float
    actuals: list[Observation]


class GuidanceRevision(FinanceModel):
    release: ReleaseRange
    range_text: str
    low: float
    high: float
    midpoint: float
    previous_citation: str | None
    midpoint_change: float | None
    consensus: Observation | None
    midpoint_minus_consensus: float | None
    residual: Residual | None
    residual_exclusion: str | None


class GuidanceHistory(FinanceModel):
    symbol: str
    history: list[GuidanceRevision]

    release: ReleaseGuidance | None = None
    sources: list[str] = ["caller"]
    fetched_at: datetime | None = None

    def metadata(self) -> dict[str, Any]:
        partial = (
            not self.history
            or any(
                r.consensus is None or r.residual_exclusion == "incomplete_quarters"
                for r in self.history
            )
            or (self.release and any(c.review_reason for c in self.release.candidates))
        )
        meta = dict(sources=self.sources, data_quality="partial" if partial else "complete")
        if "edgar" not in self.sources:
            meta["cache_status"] = "bypass"
        return meta


_SCALE = {"million": 1e6, "billion": 1e9, "thousand": 1e3, "%": 0.01, "": 1.0}
_NUMBER = r"(-?)(\$?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(million|billion|thousand|%))?"
_RANGE = re.compile(
    r"(?<![\w$.,(+-])" + _NUMBER + r"\s*(?:to|and|–|—|-)\s*" + _NUMBER + r"(?![\w%]|[.,-]\d)",
    re.IGNORECASE,
)
_ADDITIVE = {
    "revenue",
    "operating_income",
    "net_income",
    "ebit",
    "ebitda",
    "capital_expenditure",
    "operating_cash_flow",
    "free_cash_flow",
}


def bounds(r: ReleaseRange) -> tuple[str, float, float]:
    if r.range_text and r.range_text not in r.excerpt:
        raise InvalidArgumentError("The selected range must occur in its cited excerpt.")
    matches = list(_RANGE.finditer(r.excerpt))
    if r.range_text:
        matches = [m for m in matches if m.group() == r.range_text]
    if len(matches) != 1 or (r.range_text and matches[0].group() != r.range_text):
        raise InvalidArgumentError("Select exactly one explicit numeric range per excerpt.")
    match = matches[0]
    if re.search(r"\band\b", match.group(), re.I) and not re.search(
        r"\bbetween\s*$", r.excerpt[: match.start()], re.I
    ):
        raise InvalidArgumentError("Use between ... and ... for a range.")
    if re.match(r"\s*(?:bps|basis points|trillion|mn|bn|[kmb])\b", r.excerpt[match.end() :], re.I):
        raise InvalidArgumentError("Unsupported scale.")
    parts = match.groups()
    left, right = (x.lower() if x else "" for x in (parts[4], parts[9]))
    if left and right and left != right:
        raise InvalidArgumentError("Use the same scale for both bounds.")
    scale = left or right
    if (
        (scale == "%") != (r.unit == "fraction")
        or (parts[1] or parts[6])
        and r.unit not in {"USD", "USD/share"}
        or (scale and scale != "%" and r.unit == "USD/share")
    ):
        raise InvalidArgumentError("Range scale conflicts with its stated unit.")

    def number(i: int) -> float:
        return (
            float(parts[i] + parts[i + 2].replace(",", "") + (parts[i + 3] or "")) * _SCALE[scale]
        )

    lo, hi = number(0), number(5)
    if not isfinite(lo) or not isfinite(hi) or lo > hi:
        raise InvalidArgumentError("Expected ordered finite guidance bounds.")
    return match.group(), lo, hi


def residual(
    r: ReleaseRange, lo: float, hi: float, actuals: list[Observation]
) -> tuple[Residual | None, str | None]:
    if r.frequency != "annual":
        return None, "not_annual"
    if r.metric not in _ADDITIVE or r.unit != "USD":
        return None, "non_additive_or_unsupported_unit"
    if not 350 <= (r.fiscal_date - r.fiscal_start).days + 1 <= 380:
        return None, "irregular_year"
    available = [
        a
        for a in actuals
        if a.frequency == "quarterly"
        and a.comparable(r)
        and a.as_of <= r.as_of
        and r.fiscal_start <= a.fiscal_start <= a.fiscal_date < r.fiscal_date
        and a.fiscal_date <= a.as_of.astimezone(ZoneInfo("America/New_York")).date()
    ]
    cursor = r.fiscal_start
    used = []
    for _ in range(3):
        candidates = [
            a
            for a in available
            if a.fiscal_start == cursor and 75 <= (a.fiscal_date - cursor).days + 1 <= 105
        ]
        if len({a.fiscal_date for a in candidates}) != 1:
            return None, "incomplete_quarters"
        latest = max(candidates, key=lambda a: a.as_of)
        used.append(latest)
        cursor = latest.fiscal_date + timedelta(days=1)
    if not 75 <= (r.fiscal_date - cursor).days + 1 <= 105:
        return None, "incomplete_quarters"
    total = sum(a.value for a in used)
    return Residual(
        fiscal_start=cursor,
        fiscal_date=r.fiscal_date,
        low=lo - total,
        high=hi - total,
        actuals=used,
    ), None


def build_guidance(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None,
    no_cache: bool,
    release: str | None = None,
    exhibit: str | None = None,
    interval: str | None = None,
) -> GuidanceHistory:
    symbol = normalize_symbol(symbol)
    if release is not None:
        from onefinance.core.exhibits import earnings_release
        from onefinance.core.release_guidance import _interval, parse_guidance

        if inputs is not None:
            raise InvalidArgumentError("Choose release or saved guidance inputs.")
        supplied = _interval(interval)
        filing, doc = earnings_release(client, symbol, release, exhibit, no_cache)
        return release_history(symbol, parse_guidance(filing, doc, supplied))
    if exhibit is not None or interval is not None or inputs is None:
        raise InvalidArgumentError("Supply inputs or select a release for exhibit and interval.")
    try:
        if inputs.get("command") == "release-guidance":
            saved = ReleaseGuidance.model_validate(inputs.get("data"))
            return release_history(symbol, saved, saved_input=True)
        packet = GuidanceInputs.model_validate(inputs)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Supply dated releases and cited observations with fiscal intervals."
        ) from exc
    return GuidanceHistory(symbol=symbol, history=_history(symbol, packet))


def release_history(
    symbol: str, release: ReleaseGuidance, *, saved_input: bool = False
) -> GuidanceHistory:
    if release.symbol != symbol:
        raise InvalidArgumentError("Release symbol mismatch.")
    return GuidanceHistory(
        symbol=symbol,
        history=_history(symbol, release.packet) if release.packet else [],
        release=release,
        sources=["caller"] if saved_input else ["edgar"],
        fetched_at=release.fetched_at,
    )


def _history(symbol: str, packet: GuidanceInputs) -> list[GuidanceRevision]:
    if symbol != packet.symbol:
        raise InvalidArgumentError("Release symbol mismatch.")
    for group in (packet.releases, packet.consensus, packet.actuals):
        if len(
            {
                (v.metric, v.unit, v.basis, v.frequency, v.fiscal_start, v.fiscal_date, v.as_of)
                for v in group
            }
        ) != len(group):
            raise InvalidArgumentError("Duplicate observation for a period and timestamp.")
    history: list[GuidanceRevision] = []
    for r in sorted(packet.releases, key=lambda r: r.as_of):
        text, lo, hi = bounds(r)
        center = lo / 2 + hi / 2
        previous = next((v for v in reversed(history) if v.release.matches(r)), None)
        consensus = max(
            (v for v in packet.consensus if v.matches(r) and v.as_of < r.as_of),
            key=lambda v: v.as_of,
            default=None,
        )
        implied, reason = residual(r, lo, hi, packet.actuals)
        history.append(
            GuidanceRevision(
                release=r,
                range_text=text,
                low=lo,
                high=hi,
                midpoint=center,
                previous_citation=previous.release.citation if previous else None,
                midpoint_change=center - previous.midpoint if previous else None,
                consensus=consensus,
                midpoint_minus_consensus=center - consensus.value if consensus else None,
                residual=implied,
                residual_exclusion=reason,
            )
        )
    return history
