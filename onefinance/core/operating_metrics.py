"""Cited issuer operating metrics in original table units and wording."""

from __future__ import annotations

import re
from collections import defaultdict

from pydantic import ConfigDict

from onefinance.core.filing_grid import Cell, Grid, cell_amount, grids
from onefinance.core.metric_prose import NarrativeValue, narrative_values
from onefinance.core.models import FinanceModel

_PATTERNS = {
    "arr": r"annual(?:ized)? recurring revenue|ARR",
    "retention": r"(?:(?:dollar|revenue)[ -]based )?(?:gross|net)"
    r"(?: dollar| revenue)? retention(?: rate)?",
    "rpo": r"remaining performance obligations?|RPO",
    "comparable_sales": r"(?:same[ -]store|comparable(?: store)?) sales",
    "backlog": r"backlog",
    "net_interest_margin": r"net interest margin|NIM",
    "net_interest_yield": r"net interest yield",
    "net_charge_off_rate": r"net charge[ -]?off (?:rate|ratio)",
    "nonperforming_loans": r"non[ -]?performing loans?",
    "payment_volume": r"payments? volume",
    "transaction_volume": r"processed transactions|transaction volume",
    "merchandise_volume": r"gross merchandise (?:volume|value)|GMV",
    "deliveries": r"(?:vehicle|aircraft) deliveries",
}
METRICS = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in _PATTERNS.items()}
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_UNITS = re.compile(
    r"\b(?:thousands?|millions?|billions?|dollars|USD|percent|basis points)\b|\(\$[BM]\)", re.I
)


class MetricValue(FinanceModel):
    column: int
    headers: list[str]
    displayed: str
    amount: float
    marker: str | None


class MetricRow(FinanceModel):
    table: int
    row: int
    title: str
    section: str | None
    label: str
    unit_labels: list[str]
    notes: list[str]
    values: list[MetricValue]


class MetricPassage(FinanceModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    kind: str
    start: int
    end: int
    text: str


class OperatingMetric(FinanceModel):
    accession: str
    metric: str
    rows: list[MetricRow]
    narrative_values: list[NarrativeValue]
    passages: list[MetricPassage]
    passage_matches: int


def _passages(text: str, pattern: re.Pattern[str]) -> tuple[list[MetricPassage], int]:
    # Keep definition leads distinct from numeric mentions, including forward guidance.
    definitions: list[MetricPassage] = []
    mentions: list[MetricPassage] = []
    count = 0
    for m in pattern.finditer(text):
        before = text[max(0, m.start() - 85) : m.start()]
        after = text[m.end() : m.end() + 120]
        definition = re.search(
            r"\b(?:define|calculate|measure|determine)\b[^.;]{0,55}$", before, re.I
        ) or re.match(
            r"\s+(?:(?:is|are) (?:defined|calculated|measured|based)|refers to|"
            r"represents?|includes?|consists? of|reflects?)\b",
            after,
            re.I,
        )
        if not definition and not re.search(
            r"\d[.,\d%]|\$\d|\d+\s+(?:million|billion|percent)", before[-20:] + after, re.I
        ):
            continue
        count += 1
        dest = definitions if definition else mentions
        if len(dest) >= 3:
            continue
        start, end = max(0, m.start() - 85), min(len(text), m.end() + (600 if definition else 180))
        dest.append(
            MetricPassage(
                kind="definition_candidate" if definition else "numeric_mention",
                start=start,
                end=end,
                text=text[start:end],
            )
        )
    return definitions + mentions, count


def _values(grid: Grid, row: list[Cell]) -> list[MetricValue]:
    values = []
    for i, cell in enumerate(row[1:], 1):
        # A display dash can mean unavailable. Do not coerce it to a reported zero.
        if not re.search(r"\d", cell.text):
            continue
        numeric = (
            cell.model_copy(update={"text": cell.text.replace("%", "")})
            if "%" in cell.text
            else cell
        )
        amount = cell_amount([numeric], cell.column)
        if amount is None:
            continue
        headers = grid.headings(cell.row, cell.column)
        # Exclude comparison columns, including absolute and percentage change.
        if not any(_YEAR.search(h) for h in headers) or any(
            re.search(r"\bvs\b|\bchange\b|\bvariance\b", h, re.I) for h in headers
        ):
            continue
        previous = row[i - 1].text if i > 1 else ""
        following = row[i + 1].text if i + 1 < len(row) else ""
        marker = following if following in ("%", "bps") else None
        if "%" in cell.text:
            marker = "%"
        if not marker and (previous == "$" or "$" in cell.text):
            marker = "$"
        values.append(
            MetricValue(
                column=cell.column,
                headers=headers,
                displayed=cell.text,
                amount=amount,
                marker=marker,
            )
        )
    return values


def operating_metrics(
    markup: str, text: str, accession: str, query: str | None
) -> list[OperatingMetric]:
    selected = {k: v for k, v in METRICS.items() if not query or k == query}
    rows: dict[str, list[MetricRow]] = defaultdict(list)
    for grid in grids(markup):
        section = None
        active = None
        for row in grid.rows:
            if not row or row[0].column != 0:
                continue
            label = row[0].text
            direct = next((k for k, v in METRICS.items() if v.search(label)), None)
            if len(row) == 1:
                section = label
                active = direct if label.endswith(":") else None
                continue
            key = direct or active
            if (
                key is None
                or key not in selected
                or len(label) > 180
                or re.search(r"/(?:net interest )?income|\bgrowth\b", label, re.I)
            ):
                continue
            values = _values(grid, row)
            if not values:
                continue
            labels = [
                grid.title,
                *(h for v in values for h in v.headers),
                *(
                    r[0].text
                    for r in grid.rows[: row[0].row]
                    if r
                    and r[0].column == 0
                    and (len(r) == 1 or r[0].text.startswith("("))
                    and _UNITS.search(r[0].text)
                ),
                label,
            ]
            units = list(dict.fromkeys(s for s in labels if _UNITS.search(s)))
            rows[key].append(
                MetricRow(
                    table=grid.number,
                    row=row[0].row,
                    title=grid.title,
                    section=section if active else None,
                    label=label,
                    unit_labels=units,
                    notes=grid.notes,
                    values=values,
                )
            )
    results = []
    for key, pattern in selected.items():
        passages, count = _passages(text, pattern)
        prose = narrative_values(text, key, _PATTERNS[key]) if pattern.search(text) else []
        if rows[key] or passages or prose:
            results.append(
                OperatingMetric(
                    accession=accession,
                    metric=key,
                    rows=rows[key],
                    narrative_values=prose,
                    passages=passages,
                    passage_matches=count,
                )
            )
    return results
