"""Cited issuer operating metrics in original table units and wording."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from pydantic import ConfigDict

from onefinance.core.filing_grid import Cell, Grid, cell_amount, column_period, grids
from onefinance.core.metric_prose import (
    BALANCE_KEYS,
    DATE_PATTERN,
    MetricCellRef,
    NarrativeValue,
    balance_scope,
    narrative_values,
)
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


_SCALES = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12}


def _balance_cell(
    value: NarrativeValue, rows: list[MetricRow], metric: str
) -> MetricCellRef | None:
    # Require the issuer to state both the unit and subject on the row and
    # the date on the column. A year alone does not identify a balance.
    if not value.unit.startswith("$ "):
        return None
    scale = _SCALES[value.unit[2:]]
    amount = Decimal(value.reported_number.replace(",", "")).scaleb(scale)
    precision = scale - len(value.reported_number.partition(".")[2])
    half_step = Decimal("0.5").scaleb(precision)
    matches = []
    for row in rows:
        label = re.fullmatch(
            rf"(?P<scope>total company |total |commercial |current )?(?:{metric}) "
            r"\(in (?P<unit>thousand|million|billion|trillion)s\)(?: *\(\d+\))?",
            row.label,
            re.I,
        )
        if not label or row.section or row.title:
            continue
        if balance_scope(label["scope"]) != value.scope:
            continue
        cell_scale = _SCALES[label["unit"].lower()]
        for cell in row.values:
            if cell.marker != "$" or len(cell.headers) != 1:
                continue
            header = cell.headers[0]
            if not re.fullmatch(DATE_PATTERN, header, re.I):
                continue
            if column_period(header)[1] != value.as_of:
                continue
            number = cell.displayed.translate(str.maketrans("", "", "$, "))
            if not re.fullmatch(r"\d+(?:\.\d+)?", number):
                continue
            exact = Decimal(number).scaleb(cell_scale)
            # Exclude ambiguous half increments and cells with no extra precision.
            finer = cell_scale - len(number.partition(".")[2]) < precision
            if finer and abs(exact - amount) < half_step:
                matches.append(MetricCellRef(table=row.table, row=row.row, column=cell.column))
    return matches[0] if len(matches) == 1 else None


def _link_balances(values: list[NarrativeValue], rows: list[MetricRow], metric: str) -> None:
    first: dict[tuple[date, str, str, Decimal], int] = {}
    for i, value in enumerate(values):
        key = (
            value.as_of,
            value.scope,
            value.unit,
            Decimal(value.reported_number.replace(",", "")),
        )
        index = first.setdefault(key, i)
        values[i] = value.model_copy(
            update={
                "duplicate_of": index if index != i else None,
                "table_match": _balance_cell(value, rows, metric),
            }
        )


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
        if key in BALANCE_KEYS:
            _link_balances(prose, rows[key], _PATTERNS[key])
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
