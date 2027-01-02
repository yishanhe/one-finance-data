"""Locate guidance in 8-K release text and hand unambiguous ranges to guidance."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from datetime import date, datetime
from itertools import groupby
from typing import TYPE_CHECKING

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.exhibits import load_exhibit
from onefinance.core.filing_grid import Cell, grids
from onefinance.core.guidance import Candidate as Candidate
from onefinance.core.guidance import GuidanceCell, GuidanceInputs, ReleaseRange, bounds
from onefinance.core.guidance import ReleaseGuidance as ReleaseGuidance
from onefinance.core.models import SecFiling, SecFilingDocument

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_SIGNAL = re.compile(
    r"\b(?:guidance|outlook|expects?|expected|projects?|forecasts?|guides?)\b", re.I
)
_METRICS = {
    "revenue": r"revenues?",
    "diluted_eps": r"diluted (?:eps|(?:earnings|net income) per share)",
    "gross_margin": r"gross margins?",
    "operating_margin": r"operating margins?",
    "operating_income": r"operating income|income from operations",
    "net_income": r"net income(?! per share)",
    "ebitda": r"ebitda",
    "free_cash_flow": r"free cash flow",
}
_METRIC = re.compile(
    r"\b(?:" + "|".join(_METRICS.values()) + r"|eps|earnings per share|net income per share)\b",
    re.I,
)
_QUARTER = r"(?:(?:first|second|third|fourth) quarter|f?q[1-4]|quarter|three months)"
_YEAR = r"(?:full[- ]year|fiscal year|twelve months)"
_PERIOD = re.compile(
    rf"\b(?:{_QUARTER}|{_YEAR})(?:[ -]+(?:of )?(?:(?:fiscal(?: year)?|fy)\s*)?\d{{2,4}})?\b"
    r"|\bfy\s*\d{2,4}\b",
    re.I,
)
type Intervals = list[tuple[str, date, date]]
_DATE = r"([a-z]+ \d{1,2}, \d{4}|\d{4}-\d\d-\d\d)"
_SPAN = re.compile(
    r"\b(?:from |beginning )?" + _DATE + r" (?:to|through|and ending) " + _DATE, re.I
)
_ADJUSTED = re.compile(r"non[- ]?gaap|adjusted|constant currency|pro forma|organic", re.I)
_QUALIFIED = re.compile(
    r"\b(?:product|subscription|recurring|commercial|segment|international|domestic|services?|software|cloud|growth|increase|decrease|decline|prior|previous|versus|compared|historical)\b",
    re.I,
)


def _date(value: str) -> date:
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError


def _interval(value: str | None) -> Intervals:
    intervals: Intervals = []
    if value is None:
        return intervals
    try:
        for item in value.split(","):
            label, _, dates = item.partition("=")
            label = label.strip()
            start, end = map(date.fromisoformat, dates.split("/"))
            if (
                not _PERIOD.search(label)
                or not re.search(r"\d{2}", label)
                or not (75 <= (end - start).days + 1 <= 105 or 350 <= (end - start).days + 1 <= 380)
                or any(label.casefold() == previous.casefold() for previous, _, _ in intervals)
            ):
                raise ValueError
            intervals.append((label, start, end))
    except ValueError as exc:
        raise InvalidArgumentError(
            "Use unique comma-separated fiscal intervals like Q4 2026=2026-10-01/2026-12-31."
        ) from exc
    return intervals


def _dates(text: str, supplied: Intervals) -> tuple[str, date, date, str] | str:
    spans = list(_SPAN.finditer(text))
    periods = _PERIOD.findall(text)
    if len(periods) > 1 or len(spans) > 1:
        return "ambiguous_period"
    quarter = bool(periods and re.match(_QUARTER, periods[0], re.I))
    labels = [
        (label, start, end)
        for label, start, end in supplied
        if re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text, re.I)
        and (not quarter or re.search(_QUARTER, label, re.I))
    ]
    if len(labels) > 1:
        return "ambiguous_period"
    if spans:
        try:
            start, end = map(_date, spans[0].groups())
        except ValueError:
            return "invalid_dates"
        if labels and (start, end) != labels[0][1:]:
            return "conflicting_period"
        source, label = "release", spans[0].group()
    elif labels:
        label, start, end = labels[0]
        source = "caller"
    else:
        return "unresolved_period"
    for printed in re.findall(r"\b(?:ending|ends|ended) " + _DATE, text, re.I):
        try:
            if _date(printed) != end:
                return "conflicting_period"
        except ValueError:
            return "invalid_dates"
    days = (end - start).days + 1
    if not (75 <= days <= 105 or 350 <= days <= 380):
        return "ambiguous_period"
    if periods and quarter != (days <= 105):
        return "conflicting_period"
    return source, start, end, label


def _range(c: Candidate, accepted: datetime | None, interval: Intervals) -> ReleaseRange | str:
    text = c.excerpt
    if _ADJUSTED.search(text):
        return "adjusted_or_mixed_definition"
    if not (c.cell or _SIGNAL.search(text)):
        return "unverified_guidance"
    hits = _METRIC.findall(text)
    if len(hits) != 1 or _QUALIFIED.search(text):
        return "ambiguous_metric"
    metric = next((key for key, pat in _METRICS.items() if re.fullmatch(pat, hits[0], re.I)), None)
    if metric is None:
        return "ambiguous_metric"
    if not accepted or not accepted.tzinfo:
        return "unknown_acceptance_time"
    resolved = _dates(text, interval)
    if isinstance(resolved, str):
        return resolved
    source, start, end, label = resolved
    days = (end - start).days + 1
    if end < accepted.date():
        return "past_period"
    unit = (
        "fraction"
        if metric.endswith("_margin")
        else "USD/share"
        if metric == "diluted_eps"
        else "USD"
    )
    dollar_header = bool(c.cell and re.search(r"\$|\bUSD\b", " ".join(c.cell.headers), re.I))
    if unit != "fraction" and (
        ("$" not in text and not dollar_header)
        or re.search(r"\b(?:CA|C|HK|AU|A|NZ|S)\$|\b(?:CAD|AUD|HKD|SGD|EUR|GBP)\b", text, re.I)
    ):
        return "unknown_currency"
    if not re.search(r"\bGAAP\b", text, re.I) and metric != "revenue":
        return "unverified_basis"
    display = None
    if c.cell:
        units = " ".join(c.cell.headers)
        if unit == "USD":
            scales = set(re.findall(r"\b(?:thousands?|millions?|billions?)\b", units, re.I))
            if len(scales) > 1:
                return "ambiguous_unit"
            display = next(iter(scales), None)
        elif unit == "fraction" and "%" in units:
            display = "%"
    row = ReleaseRange(
        display_unit=display,
        period_source="release" if source == "release" else "caller",
        period_label=label,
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
        and not dollar_header
        or re.search(r"\d", text[text.index(matched) + len(matched) :])
    ):
        return "ambiguous_range"
    if len(matched) > 256:
        return "long_excerpt"
    return row.model_copy(update={"range_text": matched})


_ENDPOINT = re.compile(r"\b(low|high)(?: end)?\s*$", re.I)
_UNIT_HINT = re.compile(r"(?:[$%]|\b(?:thousands?|millions?|billions?)\b)", re.I)


def _table_candidates(doc: SecFilingDocument) -> Iterator[Candidate]:
    """Use only the headers covering each amount, before any reported values."""
    if not doc.html or not doc.html.strip():
        return
    for grid in grids(doc.html):
        if re.search(r"reconcil", grid.title, re.I):
            continue
        first = next(
            (i for i, r in enumerate(grid.rows) if len(r) > 1 and _METRIC.search(r[0].text)), None
        )
        if first is None:
            continue
        shared = [c.text for row in grid.rows[:first] for c in row if c.column == 0]
        for cells in grid.rows[first:]:
            if len(cells) < 2 or not _METRIC.search(cells[0].text):
                continue
            label = cells[0].text

            def path(cell: Cell) -> list[str]:
                return grid.headings(first, cell.column)

            def group(cell: Cell) -> tuple[str, ...]:
                return tuple(s for h in path(cell) if (s := _ENDPOINT.sub("", h).strip()))

            for key, grouped in groupby(cells[1:], group):
                parts = list(grouped)
                headers = list(dict.fromkeys(h for part in parts for h in path(part)))
                values = [p.text for p in parts]
                if not any(re.search(r"\d", v) for v in values):
                    continue
                column = " ".join(key)
                signal = _SIGNAL.search(" ".join([label, column, grid.title]))
                if not signal or (
                    re.search(r"financial results|historical results", column, re.I)
                    and not _SIGNAL.search(column)
                ):
                    continue
                context = list(key)
                if not (_PERIOD.search(column) or _SPAN.search(column)):
                    context.extend(h for h in shared if _PERIOD.search(h) or _SPAN.search(h))
                    if not (_PERIOD.search(" ".join(context)) or _SPAN.search(" ".join(context))):
                        context.append(grid.title)
                for text in [*shared, grid.title]:
                    if _UNIT_HINT.search(text) and text not in context and not _METRIC.search(text):
                        context.append(text)
                if (
                    re.search(r"\bGAAP\b", grid.title, re.I)
                    and not _ADJUSTED.search(grid.title)
                    and "GAAP" not in column.upper()
                ):
                    context.append("GAAP")
                reason = None
                if re.search(r"\b(?:actuals?|reported|prior|previous|historical)\b", column, re.I):
                    reason = "not_current_guidance"
                if _ADJUSTED.search(grid.title) and not re.search(
                    r"\bGAAP\b", column + " " + label, re.I
                ):
                    reason = "adjusted_or_mixed_definition"
                endpoints = [m[1].lower() for h in headers if (m := _ENDPOINT.search(h))]
                value = " ".join(values)
                if endpoints:
                    if endpoints == ["low", "high"] and len(values) == 2:
                        value = " to ".join(values)
                    else:
                        reason = "ambiguous_range"
                row = cells[0].row
                cols = [p.column for p in parts]
                location = f"table={grid.number} row={row} columns={','.join(map(str, cols))}"
                cell = GuidanceCell(
                    table=grid.number,
                    row=row,
                    columns=cols,
                    headers=list(dict.fromkeys([*headers, *context])),
                    title=grid.title,
                    label=label,
                    values=values,
                )
                yield Candidate(
                    excerpt=" ".join([*context, label, value]),
                    citation=f"{doc.url} {location}",
                    cell=cell,
                    review_reason=reason,
                )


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
    return parse_guidance(filing, doc, supplied)


def parse_guidance(
    filing: SecFiling, doc: SecFilingDocument, supplied: Intervals
) -> ReleaseGuidance:
    candidates = list(_table_candidates(doc))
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
    possible = []
    for idx, c in enumerate(candidates):
        if c.review_reason:
            continue
        result = (
            _range(c, filing.accepted_at, supplied) if len(c.excerpt) <= 4096 else "long_excerpt"
        )
        if isinstance(result, str):
            candidates[idx] = c.model_copy(update={"review_reason": result})
        else:
            possible.append((idx, result))
    # A flattened HTML row may repeat an identical table reading in doc.text.
    # Prefer the located cells while retaining true duplicate table or prose claims.
    table_ranges = {
        (r.metric, r.fiscal_start, r.fiscal_date, r.basis, r.range_text, r.display_unit)
        for i, r in possible
        if candidates[i].cell
    }
    distinct = []
    for i, r in possible:
        if (
            not candidates[i].cell
            and (r.metric, r.fiscal_start, r.fiscal_date, r.basis, r.range_text, r.display_unit)
            in table_ranges
        ):
            candidates[i] = candidates[i].model_copy(
                update={"review_reason": "repeated_table_range"}
            )
        else:
            distinct.append((i, r))
    counts = Counter((r.metric, r.fiscal_start, r.fiscal_date, r.basis) for _, r in distinct)
    releases = []
    for idx, r in distinct:
        c = candidates[idx]
        if counts[r.metric, r.fiscal_start, r.fiscal_date, r.basis] > 1:
            candidates[idx] = c.model_copy(update={"review_reason": "duplicate_range"})
        else:
            candidates[idx] = c.model_copy(update={"period_source": r.period_source})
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
