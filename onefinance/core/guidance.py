"""Normalize cited release excerpts and compare like-for-like management ranges."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import ConfigDict, Field, FiniteFloat, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.input_schemas import parse_inputs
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
    period_source: Literal["release", "caller"] | None = None
    period_label: str | None = None
    display_unit: str | None = None
    excerpt: str = Field(min_length=1, max_length=4096)
    range_text: str | None = Field(default=None, min_length=1, max_length=256)


class Observation(PeriodEvidence):
    value: FiniteFloat


class GuidanceInputs(FinanceModel):
    symbol: Symbol
    releases: list[ReleaseRange] = Field(min_length=1)
    consensus: list[Observation] = Field(default_factory=list)
    actuals: list[Observation] = Field(default_factory=list)


class GuidanceCell(FinanceModel):
    table: int
    row: int
    columns: list[int]
    headers: list[str]
    title: str
    label: str
    values: list[str]


class Candidate(FinanceModel):
    excerpt: str
    start: int | None = None
    end: int | None = None
    cell: GuidanceCell | None = None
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


class SavedReleaseGuidanceInput(FinanceModel):
    """A saved ``release-guidance`` CLI envelope pasted back as inputs.

    Extra envelope keys (``schema_version``, ``metadata``, ...) are
    tolerated so a whole saved envelope works; ``data`` itself is strict.
    This is the one inputs wrapper that does not forbid extra keys.
    """

    model_config = ConfigDict(extra="allow")

    command: Literal["release-guidance"]
    data: ReleaseGuidance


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
    tolerance: float | None = None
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
_NUMBER = r"(-?)(\$\s*)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(million|billion|thousand|%))?"
_RANGE = re.compile(
    r"(?<![\w$.,(+-])" + _NUMBER + r"\s*(?:to|and|–|—|-)\s*" + _NUMBER + r"(?![\w%]|[.,-]\d)",
    re.IGNORECASE,
)
_PLUS = r"(?:±|\+\s*/\s*[-−]|plus or minus)"
_TOLERANCE = re.compile(
    r"(?<![\w$.,(+-])"
    + _NUMBER
    + r",?\s*"
    + _PLUS
    + r"\s*"
    + _NUMBER
    + r"(?:\s*(bps|basis points?|percentage points?))?(?![\w%]|[.,-]\d)",
    re.I,
)
_DISPLAY_SCALE = re.compile(r"\b(thousand|million|billion)s?\b|%", re.I)


def _header_scale(r: ReleaseRange) -> str:
    if not r.display_unit:
        return ""
    units = _DISPLAY_SCALE.findall(r.display_unit)
    if r.display_unit not in r.excerpt or len(units) != 1:
        raise InvalidArgumentError("The display scale must occur in the cited excerpt.")
    return units[0].lower() or "%"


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
    matches = [*_RANGE.finditer(r.excerpt), *_TOLERANCE.finditer(r.excerpt)]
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
    header = _header_scale(r)
    tolerance = match.re is _TOLERANCE
    spread = (parts[10] or "").lower() if tolerance else ""
    relative = tolerance and right == "%" and r.unit in {"USD", "USD/share"}
    if tolerance:
        if right and spread or parts[5] or (not left and right and not relative and not header):
            raise InvalidArgumentError("Ambiguous or negative tolerance.")
        if (spread and (r.unit != "fraction" or parts[6])) or (relative and parts[6]):
            raise InvalidArgumentError("Tolerance conflicts with the metric unit.")
        if right == "%" and not relative:
            raise InvalidArgumentError("Specify basis or percentage points for a margin.")
    if left and right and left != right and not relative:
        raise InvalidArgumentError("Use the same scale for both bounds.")
    scale = left or ("" if relative else right) or header
    if header and header != scale:
        raise InvalidArgumentError("The display and range scales disagree.")
    if (
        (scale == "%") != (r.unit == "fraction")
        or (parts[1] or parts[6])
        and r.unit not in {"USD", "USD/share"}
        or (scale and scale != "%" and r.unit == "USD/share")
    ):
        raise InvalidArgumentError("Range scale conflicts with its stated unit.")

    def number(i: int) -> float:
        return float(parts[i] + parts[i + 2].replace(",", "") + (parts[i + 3] or ""))

    lo, hi = number(0) * _SCALE[scale], number(5) * _SCALE[scale]
    if tolerance:
        if relative:
            hi = abs(lo) * number(5) / 100
        elif spread:
            hi = number(5) / (100 if spread.startswith("percentage") else 10000)
        elif r.unit == "fraction":
            raise InvalidArgumentError("Margin tolerance needs a point unit.")
        elif left and not right and not header:
            raise InvalidArgumentError("Repeat the display scale on the tolerance.")
        elif parts[1] and not parts[6] and not right:
            raise InvalidArgumentError("Supply an explicit dollar or percentage tolerance.")
        lo, hi = lo - hi, lo + hi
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
    if inputs.get("command") == "release-guidance":
        saved = parse_inputs(SavedReleaseGuidanceInput, inputs).data
        return release_history(symbol, saved, saved_input=True)
    packet = parse_inputs(GuidanceInputs, inputs)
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
                tolerance=hi / 2 - lo / 2 if _TOLERANCE.fullmatch(text) else None,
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
