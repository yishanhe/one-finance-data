"""Bounded EDGAR table and plain-text search, with document-local coordinates."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict

from onefinance.core._symbols import normalize_symbol
from onefinance.core.debt import DebtReport, debt_report
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.filing_grid import Cell, grids
from onefinance.core.filing_history import filing_history, form_types, predecessor_excerpt
from onefinance.core.models import FinanceModel
from onefinance.core.operating_metrics import METRICS, OperatingMetric, operating_metrics
from onefinance.core.segments import SegmentPeriod, segment_periods

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class FilingSource(FinanceModel):
    form_type: str
    cik: str | None
    predecessor_excerpt: str | None
    accession: str
    filing_date: date
    period_end: date | None
    url: str
    fetched_at: datetime
    matches: int


class TableCell(Cell):
    accession: str
    table: int
    title: str
    notes: list[str]
    row_label: str
    column_headers: list[str]
    unit_labels: list[str]


class TextHit(FinanceModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    accession: str
    start: int
    end: int
    text: str
    match_start: int
    match_end: int


class FilingTables(FinanceModel):
    symbol: str
    form: str
    scope: str
    query: str | None
    filings: list[FilingSource]
    filing_history: dict[str, Any]
    total_matches: int
    offset: int
    next_offset: int | None
    cells: list[TableCell]
    snippets: list[TextHit]
    segments: list[SegmentPeriod]
    metrics: list[OperatingMetric]
    debt: list[DebtReport]

    def metadata(self) -> dict[str, Any]:
        if self.scope in ("segments", "metrics", "debt"):
            return dict(
                sources=["edgar"],
                data_quality="partial",
                amount_basis="as_displayed" if self.scope == "metrics" else "base_currency_units",
            )
        return dict(
            sources=["edgar"],
            data_quality="complete"
            if self.total_matches and not self.filing_history["warnings"]
            else "partial",
        )


_UNITS = re.compile(
    r"(?:\b(?:thousands?|millions?|billions?|units?|USD|EUR|shares|percent|dollars)\b|[$%€])", re.I
)


def _cells(
    markup: str,
    accession: str,
    query: str | None,
    table: int | None,
    offset: int,
    limit: int,
    output: list[TableCell],
) -> int:
    count = 0
    for grid in grids(markup, resolve_facts=True):
        if table is not None and grid.number != table:
            continue
        all_rows = not query or query in grid.title.casefold()
        labels = [grid.title] + [c.text for row in grid.rows[:5] for c in row if c.colspan > 1]
        units = list(dict.fromkeys(v for v in labels if _UNITS.search(v) and len(v) > 1))
        for row in grid.rows:
            if query and not all_rows and query not in " ".join(c.text for c in row).casefold():
                continue
            for cell in row:
                if offset <= count < offset + limit:
                    headers = grid.headings(cell.row, cell.column) if cell.column else []
                    output.append(
                        TableCell(
                            **cell.model_dump(),
                            accession=accession,
                            table=grid.number,
                            title=grid.title,
                            notes=grid.notes,
                            row_label=row[0].text,
                            column_headers=headers,
                            unit_labels=units
                            + [h for h in headers if _UNITS.search(h) and h not in units],
                        )
                    )
                count += 1
    return count


def build_filing_tables(
    client: OneFinanceClient,
    symbol: str,
    *,
    form: str,
    accession: str | None,
    filings: int,
    query: str | None,
    scope: str,
    table: int | None,
    offset: int,
    limit: int,
    no_cache: bool,
    shock_bps: float | None,
) -> FilingTables:
    from onefinance.core.client import _pick_filing

    forms = form_types(form)
    form = ",".join(forms)
    if not set(forms) <= {"10-K", "10-Q", "8-K", "S-1", "S-1/A", "424B4"} or scope not in (
        "tables",
        "text",
        "segments",
        "metrics",
        "debt",
    ):
        raise InvalidArgumentError(
            "Use 10-K, 10-Q, 8-K, S-1, S-1/A or 424B4 with scope tables, text, "
            "segments, metrics or debt."
        )
    if not 1 <= filings <= 5 or (accession is not None and filings != 1):
        raise InvalidArgumentError("Search 1 to 5 filings or give one accession.")
    if offset < 0 or not 1 <= limit <= 200 or (table is not None and table < 0):
        raise InvalidArgumentError("Use nonnegative offset and table and limit of 1 to 200.")
    if query is not None:
        query = query.strip()
        if not 1 <= len(query) <= 256:
            raise InvalidArgumentError("Query must contain 1 to 256 characters.")
    if scope == "debt":
        if table is not None or query is not None:
            raise InvalidArgumentError("Debt uses the whole filing. Omit query and table.")
        if shock_bps is not None and (not math.isfinite(shock_bps) or abs(shock_bps) > 10000):
            raise InvalidArgumentError("Use a finite shock between -10000 and 10000 basis points.")
    elif shock_bps is not None:
        raise InvalidArgumentError("Use shock_bps only with scope debt.")
    if scope == "text" and (not query or table is not None):
        raise InvalidArgumentError("Text search requires a query and no table filter.")
    if scope == "metrics":
        if table is not None:
            raise InvalidArgumentError("Metrics include document passages. Omit the table filter.")
        if query:
            query = query.casefold()
            if query not in METRICS:
                raise InvalidArgumentError("Use a metric key: " + ", ".join(METRICS))
    symbol = normalize_symbol(symbol)
    rows = client.get_sec_filings(symbol, form=form, provider="edgar", no_cache=no_cache)
    reports = [
        f
        for f in client._with_archived(rows, symbol, form, accession, no_cache)
        if f.form_type in forms and f.url and f.accession
    ]
    if accession is not None:
        chosen, _ = _pick_filing(reports, accession)
        reports = [chosen] if chosen else []
    if not reports:
        raise InsufficientDataError(
            "No matching report. Pass accession to search older SEC archives."
        )
    sources = []
    cells: list[TableCell] = []
    snippets = []
    segments = []
    metrics = []
    debt = []
    total = 0
    for f in reports[:filings]:
        assert f.url and f.accession
        doc = document(client, f, f.url, no_cache)
        if scope == "debt":
            count = 1
            if offset <= total < offset + limit:
                debt.append(debt_report(f, doc, 100.0 if shock_bps is None else shock_bps))
        elif scope == "metrics":
            results = operating_metrics(doc.html or "<html/>", doc.text, f.accession, query)
            count = len(results)
            metrics.extend(results[max(0, offset - total) : max(0, offset + limit - total)])
        elif scope == "segments":
            count = 0
            for group in segment_periods(doc.html or "<html/>", f.accession, f.cik):
                if table is not None and group.table != table:
                    continue
                if query and not any(
                    query.casefold() in term.casefold()
                    for term in (group.axis, group.metric, *(m.member or "" for m in group.members))
                ):
                    continue
                if offset <= total + count < offset + limit:
                    segments.append(group)
                count += 1
        elif scope == "text":
            assert query
            count = 0
            for m in re.finditer(re.escape(query), doc.text, re.I):
                if offset <= total + count < offset + limit:
                    start, end = max(0, m.start() - 120), min(len(doc.text), m.end() + 120)
                    snippets.append(
                        TextHit(
                            accession=f.accession,
                            start=start,
                            end=end,
                            text=doc.text[start:end],
                            match_start=m.start(),
                            match_end=m.end(),
                        )
                    )
                count += 1
        else:
            count = _cells(
                doc.html or "<html/>",
                f.accession,
                query.casefold() if query else None,
                table,
                offset - total,
                limit,
                cells,
            )
        sources.append(
            FilingSource(
                form_type=f.form_type,
                cik=f.cik,
                predecessor_excerpt=predecessor_excerpt(doc.text),
                accession=f.accession,
                filing_date=f.filing_date,
                period_end=f.period_end,
                url=doc.url,
                fetched_at=doc.fetched_at,
                matches=count,
            )
        )
        total += count
    return FilingTables(
        symbol=symbol,
        form=form,
        scope=scope,
        query=query,
        filings=sources,
        filing_history=filing_history(reports[:filings], form, filings)["filing_history"],
        total_matches=total,
        offset=offset,
        next_offset=offset + limit if total > offset + limit else None,
        cells=cells,
        snippets=snippets,
        segments=segments,
        metrics=metrics,
        debt=debt,
    )
