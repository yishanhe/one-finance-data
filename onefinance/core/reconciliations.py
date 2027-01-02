"""Conservative extraction of signed GAAP-to-adjusted release bridges."""

from __future__ import annotations

import re
from datetime import date
from math import isclose
from typing import TYPE_CHECKING, Any

from onefinance.core.adjustments import Adjustment, BridgeMetric, Disclosure
from onefinance.core.adjustments import IssuerBridge as IssuerBridge
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.exhibits import load_exhibit
from onefinance.core.filing_grid import Cell, Grid, cell_amount, column_period, grids
from onefinance.core.models import SecFiling, SecFilingDocument

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


def _adjustment(label: str, v: float, ref: str) -> Adjustment:
    key = label.lower()
    if "tax" in key:
        return Adjustment(category="tax", label=label, amount=v, citation=ref)
    if "amortiz" in key:
        return Adjustment(category="amortization", label=label, amount=v, citation=ref)
    if re.search(r"(stock|share)[- ]based compensation", key):
        return Adjustment(category="sbc", label=label, amount=v, citation=ref)
    return Adjustment(category="other", label=label, amount=v, citation=ref)


_GAAP = re.compile(r"^(?:GAAP\b|(?:as )?reported \(GAAP\))", re.I)
_ADJUSTED = re.compile(
    r"^(?:non[- ]?GAAP\b|(?:as )?adjusted\b(?: \(non-GAAP\))?|comparable \(non-GAAP\))", re.I
)
_SECTION = re.compile(
    r"^(?:plus|add|non-GAAP adjustments|adjusted for specified items"
    r"|items impacting comparability):$",
    re.I,
)


def _metric(label: str, header: str) -> BridgeMetric | None:
    """Resolve each endpoint using its own column. A shared label can name several metrics."""
    label = label.lower().strip()
    header = re.sub(r"\b(income|eps|share)\d+\b", r"\1", header.lower())
    header = re.sub(r"except (?:for )?per share (?:amounts|data)", "", header)
    if re.search(r"%|percent|margin|growth|tax rate|shares outstanding|sales|expense", header):
        return None
    eps = r"\beps\b|per (?:(?:basic|diluted) )?share\b"
    if label not in {"", "results", "net income"} and not re.search(eps, label):
        if label in {"ebit", "ebitda"} and not re.search(eps + r"|net income", header):
            return "ebitda" if label == "ebitda" else "ebit"
        return None
    if re.search(r"\b(?:amount|net income)\b", header) and not re.search(eps, header):
        if "attributable" in header or re.search(r"\b(?:basic|diluted)\b", header):
            return None
        if "net income" in header and label in {"", "results", "net income"}:
            return "net_income"
        if "net income" in label and ("/" in label or label == "net income"):
            return "net_income"
        return None
    if re.search(eps, header + " " + label):
        if re.search(r"(?:pre|after)[- ]tax", header):
            return None
        # Explicit subcolumns may split a combined row, but cannot reverse a single basis.
        row_basis = set(re.findall(r"\b(?:basic|diluted)\b", label))
        col_basis = set(re.findall(r"\b(?:basic|diluted)\b", header))
        if col_basis and row_basis and not col_basis <= row_basis:
            return None
        if not col_basis and "/" in label:
            return None
        basis = col_basis or row_basis
        if len(basis) != 1:
            return None
        return "eps_basic" if "basic" in basis else "eps_diluted"
    if label == "net income" and not re.search(r"basic|diluted|(?:pre|after)[- ]tax", header):
        return "net_income"
    return None


def _value(row: list[Cell], col: int, columns: set[int]) -> float | None:
    # A merged adjustment may cover its currency sign, never two distinct values.
    for c in row:
        if c.column <= col < c.column + c.colspan:
            if any(k != col and c.column <= k < c.column + c.colspan for k in columns):
                return None
            return cell_amount(row, col)
    return None


def extract(
    grid: Grid, symbol: str, url: str, period: str
) -> tuple[list[Disclosure], list[dict[str, Any]]]:
    out = []
    issues = []
    for i, row in enumerate(grid.rows):
        if len(row) < 2 or not _GAAP.match(row[0].text):
            continue
        label = _GAAP.sub("", row[0].text).strip()
        if label and not re.search(
            r"\beps\b|per share|net income|^ebit(?:da)?$|^results$", label, re.I
        ):
            continue
        end = next(
            (
                j
                for j in range(i + 1, len(grid.rows))
                if len(grid.rows[j]) >= 2
                and (_ADJUSTED.match(grid.rows[j][0].text) or _GAAP.match(grid.rows[j][0].text))
            ),
            None,
        )
        if end is None or not _ADJUSTED.match(grid.rows[end][0].text):
            continue
        final = grid.rows[end]
        endpoint = _ADJUSTED.sub("", final[0].text).strip()
        # Repeated blocks in one table can have different dates and column definitions.
        start = next(
            (
                j
                for j in range(i - 1, -1, -1)
                if any(re.search(r"\bended\b", cell.text, re.I) for cell in grid.rows[j])
            ),
            0,
        )
        block = Grid(grid.number, grid.rows[start:i], grid.title, [])
        units = " ".join(
            [
                grid.title,
                *(
                    r[0].text
                    for r in grid.rows[:i]
                    if r
                    and r[0].column == 0
                    and re.search(r"\b(?:millions?|thousands?|USD)\b", r[0].text, re.I)
                ),
            ]
        )
        columns = {c.column for c in row[1:] if cell_amount(row, c.column) is not None}
        for n, c in enumerate(row[1:], 1):
            col = c.column
            base = cell_amount(row, col)
            if base is None:
                continue
            header = " ".join(block.headings(len(block.rows), col))
            kind, fiscal = column_period(header)
            if kind and kind != period:
                continue
            if not re.search(
                r"\beps\b|per share|net income|ebit|basic|diluted|amount",
                label + " " + header,
                re.I,
            ):
                continue
            loc = dict(table=grid.number, row=i, column=col, end_row=end, header=header)
            metric = _metric(label, header)
            if not metric or _metric(endpoint, header) != metric:
                issues.append(
                    dict(
                        **loc,
                        reason="ambiguous_eps_definition"
                        if re.search(r"eps|per share|diluted|basic", label + " " + header, re.I)
                        else "unsupported_metric",
                    )
                )
                continue
            prefix = f"{url} table={grid.number} column={col}"
            adjusted = _value(final, col, columns)
            if not fiscal or not kind or adjusted is None:
                issues.append(dict(**loc, reason="unknown_period_or_value"))
                continue
            prev = row[n - 1]
            currency = (
                prev.text if prev.column + prev.colspan == col and prev.text.endswith("$") else ""
            )
            context = f"{units} {header} {currency} {c.text}"
            if not ("$" in context or "USD" in context) or re.search(
                r"\b(?:CAD|AUD|EUR|GBP|Canadian)\b|HK\$|C\$|€|£", context, re.I
            ):
                issues.append(dict(**loc, reason="unknown_currency"))
                continue
            scale = 1
            if not metric.startswith("eps_"):
                scales = set(re.findall(r"\b(thousand|million)s?\b", context.lower()))
                if len(scales) != 1:
                    issues.append(dict(**loc, reason="unknown_scale"))
                    continue
                scale = 1000000 if "million" in scales else 1000
            items: list[Adjustment] = []
            for line in grid.rows[i + 1 : end]:
                if not line or (len(line) == 1 and _SECTION.match(line[0].text)):
                    continue
                value = _value(line, col, columns)
                if (
                    len(line) < 2
                    or value is None
                    or re.match(r"^(?:total|less|subtotal)\b", line[0].text, re.I)
                ):
                    items = []
                    break
                items.append(
                    _adjustment(line[0].text, value * scale, f"{prefix} row={line[0].row}")
                )
            if not items or not isclose(
                base * scale + sum(x.amount for x in items),
                adjusted * scale,
                abs_tol=0.005,
                rel_tol=0,
            ):
                issues.append(dict(**loc, reason="unverified_adjustments"))
                continue
            out.append(
                Disclosure(
                    symbol=symbol,
                    fiscal_date=fiscal,
                    currency="USD",
                    metric=metric,
                    reported=base * scale,
                    adjusted=adjusted * scale,
                    citation=f"{prefix} rows={i}-{end}",
                    items=items,
                )
            )
    return out, issues


def build_reconciliations(
    client: OneFinanceClient,
    symbol: str,
    *,
    accession: str | None,
    exhibit: str,
    period: str,
    no_cache: bool,
) -> IssuerBridge:
    if period not in ("annual", "quarterly") or not exhibit:
        raise InvalidArgumentError("Choose annual or quarterly and a named exhibit.")
    filing, _, _, doc = load_exhibit(client, symbol, accession, "2.02", exhibit, no_cache)
    return parse_reconciliations(filing, doc, period)


def parse_reconciliations(filing: SecFiling, doc: SecFilingDocument, period: str) -> IssuerBridge:
    found: dict[tuple[date, str], list[Disclosure]] = {}
    issues = []
    for grid in grids(doc.html or "<html/>"):
        rows, excluded = extract(grid, filing.symbol, doc.url, period)
        issues.extend(excluded)
        for d in rows:
            found.setdefault((d.fiscal_date, d.metric), []).append(d)
    result = []
    for key, group in found.items():
        if len(group) == 1:
            result.append(group[0])
        else:
            issues.append(dict(fiscal_date=key[0], metric=key[1], reason="multiple_bridges"))
    if not found and not issues:
        issues.append(dict(reason="no_supported_bridge"))
    return IssuerBridge(
        filing=filing,
        url=doc.url,
        period=period,
        disclosures=result,
        unverified=issues,
        fetched_at=doc.fetched_at,
    )
