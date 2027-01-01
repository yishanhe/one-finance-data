"""Locate guidance in 8-K release text and hand unambiguous ranges to guidance."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.exhibits import load_exhibit
from onefinance.core.guidance import GuidanceInputs, ReleaseRange, bounds
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_SIGNAL = re.compile(
    r"\b(?:guidance|outlook|expects?|expected|projects?|forecasts?|guides?)\b", re.I
)
_METRICS = {
    "revenue": r"revenues?",
    "diluted_eps": r"diluted (?:eps|earnings per share)",
    "gross_margin": r"gross margins?",
    "operating_margin": r"operating margins?",
    "operating_income": r"operating income|income from operations",
    "net_income": r"net income",
    "ebitda": r"ebitda",
    "free_cash_flow": r"free cash flow",
}
_METRIC = re.compile(r"\b(?:" + "|".join(_METRICS.values()) + r"|eps|earnings per share)\b", re.I)
_PERIOD = re.compile(
    r"\b(?:(?:first|second|third|fourth) quarter|q[1-4]|quarter|"
    r"(?:three|twelve) months|full[- ]year|fiscal year|fy\s*\d{2,4})\b",
    re.I,
)
_DATE = r"([a-z]+ \d{1,2}, \d{4}|\d{4}-\d\d-\d\d)"
_SPAN = re.compile(
    r"\b(?:from |beginning )?" + _DATE + r" (?:to|through|and ending) " + _DATE, re.I
)
_ADJUSTED = re.compile(r"non[- ]?gaap|adjusted|constant currency|pro forma|organic", re.I)
_QUALIFIED = re.compile(
    r"\b(?:product|subscription|recurring|commercial|segment|international|domestic|services?|software|cloud|growth|increase|decrease|decline|prior|previous|versus|compared|historical)\b",
    re.I,
)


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


def _date(value: str) -> date:
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError


def _interval(value: str | None) -> tuple[str, date, date] | None:
    if value is None:
        return None
    label, _, dates = value.partition("=")
    try:
        start, end = map(date.fromisoformat, dates.split("/"))
        if (
            not _PERIOD.search(label)
            or not re.search(r"\d{2}", label)
            or not (75 <= (end - start).days + 1 <= 105 or 350 <= (end - start).days + 1 <= 380)
        ):
            raise ValueError
    except ValueError as exc:
        raise InvalidArgumentError(
            "Use a labeled fiscal interval like Q4 2026=2026-10-01/2026-12-31."
        ) from exc
    return label.strip(), start, end


def _range(
    c: Candidate, accepted: datetime | None, interval: tuple[str, date, date] | None
) -> ReleaseRange | str:
    text = c.excerpt
    if _ADJUSTED.search(text):
        return "adjusted_or_mixed_definition"
    if not _SIGNAL.search(text):
        return "unverified_guidance"
    hits = _METRIC.findall(text)
    if len(hits) != 1 or _QUALIFIED.search(text):
        return "ambiguous_metric"
    metric = next((key for key, pat in _METRICS.items() if re.fullmatch(pat, hits[0], re.I)), None)
    if metric is None:
        return "ambiguous_metric"
    if not accepted or not accepted.tzinfo:
        return "unknown_acceptance_time"
    spans = _SPAN.findall(text)
    if len(spans) == 1:
        try:
            start, end = map(_date, spans[0])
        except ValueError:
            return "invalid_dates"
    elif (
        interval
        and not spans
        and re.search(r"(?<!\w)" + re.escape(interval[0]) + r"(?!\w)", text, re.I)
    ):
        _, start, end = interval
    else:
        return "unresolved_period"
    days = (end - start).days + 1
    if not (75 <= days <= 105 or 350 <= days <= 380) or len(_PERIOD.findall(text)) > 1:
        return "ambiguous_period"
    if _PERIOD.search(text) and bool(re.search(r"quarter|q[1-4]|three months", text, re.I)) != (
        days <= 105
    ):
        return "conflicting_period"
    if end < accepted.date():
        return "past_period"
    unit = (
        "fraction"
        if metric.endswith("_margin")
        else "USD/share"
        if metric == "diluted_eps"
        else "USD"
    )
    if unit != "fraction" and (
        "$" not in text or re.search(r"\b(?:CA|C|HK|AU|A|NZ|S)\$", text, re.I)
    ):
        return "unknown_currency"
    if not re.search(r"\bGAAP\b", text, re.I) and metric != "revenue":
        return "unverified_basis"
    row = ReleaseRange(
        metric=metric,
        unit=unit,
        basis="gaap" if re.search(r"\bGAAP\b", text, re.I) else "as_stated",
        as_of=accepted,
        citation=c.citation,
        frequency="quarterly" if days <= 105 else "annual",
        fiscal_start=start,
        fiscal_date=end,
        excerpt=text,
    )
    try:
        matched, _, _ = bounds(row)
    except InvalidArgumentError:
        return "ambiguous_range"
    if (
        unit != "fraction"
        and "$" not in matched
        or re.search(r"\d", text[text.index(matched) + len(matched) :])
    ):
        return "ambiguous_range"
    return row


def build_release_guidance(
    client: OneFinanceClient,
    symbol: str,
    *,
    accession: str | None,
    exhibit: str,
    interval: str | None,
    no_cache: bool,
) -> ReleaseGuidance:
    supplied = _interval(interval)
    filing, _, _, doc = load_exhibit(client, symbol, accession, "2.02", exhibit, no_cache)
    candidates = []
    possible = []
    heading = None
    active = -1
    for index, line in enumerate(re.finditer(r"[^\r\n]+", doc.text)):
        value = line.group()
        if _SIGNAL.search(value):
            active = index + 8
        if _PERIOD.search(value):
            heading = line
        if index > active or not _METRIC.search(value) or not re.search(r"[$%±]|\d\.\d", value):
            continue
        start = line.start()
        if (
            heading
            and line.end() - heading.start() <= 1200
            and not _METRIC.search(heading.group())
            and not _METRIC.search(doc.text[heading.end() : start])
        ):
            start = heading.start()
        end = line.end()
        c = Candidate(
            excerpt=doc.text[start:end],
            start=start,
            end=end,
            citation=f"{doc.url} chars={start}:{end}",
        )
        candidates.append(c)
        result = _range(c, filing.accepted_at, supplied) if end - start <= 4096 else "long_excerpt"
        if isinstance(result, str):
            candidates[-1] = c.model_copy(update={"review_reason": result})
        else:
            possible.append((len(candidates) - 1, result))
    counts = Counter((r.metric, r.fiscal_start, r.fiscal_date, r.basis) for _, r in possible)
    releases = []
    for idx, r in possible:
        c = candidates[idx]
        if counts[r.metric, r.fiscal_start, r.fiscal_date, r.basis] > 1:
            candidates[idx] = c.model_copy(update={"review_reason": "duplicate_range"})
        else:
            candidates[idx] = c.model_copy(
                update={"period_source": "release" if _SPAN.search(c.excerpt) else "caller"}
            )
            releases.append(r)
    return ReleaseGuidance(
        symbol=filing.symbol,
        accession=filing.accession,
        url=doc.url,
        accepted_at=filing.accepted_at,
        fetched_at=doc.fetched_at,
        candidates=candidates,
        packet=GuidanceInputs(symbol=filing.symbol, releases=releases) if releases else None,
    )
