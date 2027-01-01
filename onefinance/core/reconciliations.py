"""Conservative extraction of signed GAAP-to-adjusted release bridges."""

from __future__ import annotations

import re
from datetime import date, datetime
from math import isclose
from typing import TYPE_CHECKING, Any, Literal

from onefinance.core.adjustments import Adjustment, Disclosure
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.exhibits import load_exhibit
from onefinance.core.filing_grid import Cell, Grid, grids
from onefinance.core.models import FinanceModel, SecFiling

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class IssuerBridge(FinanceModel):
    filing: SecFiling
    url: str
    period: str
    disclosures: list[Disclosure]
    unverified: list[dict[str, Any]]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            data_quality="complete" if self.disclosures and not self.unverified else "partial",
        )


def _amount(cells: list[Cell], column: int) -> float | None:
    cell = next((c for c in cells if c.column <= column < c.column + c.colspan), None)
    if not cell:
        return None
    value = cell.text.replace(",", "").replace("$", "").replace(" ", "").replace("−", "-")
    if value in {"—", "–", "-"}:
        return 0.0
    if not re.fullmatch(r"(?:[+-]?\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\))", value):
        return None
    return -float(value[1:-1]) if value.startswith("(") else float(value)


def _period(header: str) -> tuple[str | None, date | None]:
    kind = None
    if re.search(r"(three months|quarter|13 weeks) ended", header, re.I):
        kind = "quarterly"
    elif re.search(r"(year|twelve months|5[23] weeks) ended", header, re.I):
        kind = "annual"
    dates = re.findall(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s*(20\d\d)\b", header)
    if dates:
        month, day, year = dates[-1]
        try:
            return kind, datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y").date()
        except ValueError:
            pass
    return kind, None


def _adjustment(label: str, v: float, ref: str) -> Adjustment:
    key = label.lower()
    if "tax" in key:
        return Adjustment(category="tax", label=label, amount=v, citation=ref)
    if "amortiz" in key:
        return Adjustment(category="amortization", label=label, amount=v, citation=ref)
    if re.search(r"(stock|share)[- ]based compensation", key):
        return Adjustment(category="sbc", label=label, amount=v, citation=ref)
    return Adjustment(category="other", label=label, amount=v, citation=ref)


def extract(
    grid: Grid, symbol: str, url: str, period: str
) -> tuple[list[Disclosure], list[dict[str, Any]]]:
    out = []
    issues = []
    for i, row in enumerate(grid.rows):
        if len(row) < 2 or not re.match(r"^GAAP\b", row[0].text, re.I):
            continue
        label = row[0].text.lower()
        metric: Literal["eps_diluted", "ebit", "ebitda"]
        if re.search(r"per share|\beps\b", label):
            metric = "eps_diluted"
            if "diluted" not in label or "/" in label:
                issues.append(dict(table=grid.number, row=i, reason="ambiguous_eps_definition"))
                continue
        elif label in ("gaap ebit", "gaap ebitda"):
            metric = "ebitda" if label.endswith("da") else "ebit"
        else:
            continue
        end = next(
            (
                j
                for j in range(i + 1, len(grid.rows))
                if grid.rows[j]
                and re.match(r"^(non[- ]?gaap|adjusted|gaap)\b", grid.rows[j][0].text, re.I)
            ),
            None,
        )
        if end is None:
            continue
        final = grid.rows[end]
        if not re.match(r"^(non[- ]?gaap|adjusted)\b", final[0].text, re.I) or not (
            "diluted" in final[0].text.lower() and re.search("eps|per share", final[0].text, re.I)
            if metric == "eps_diluted"
            else re.search(r"\b" + metric + r"\b", final[0].text, re.I)
        ):
            continue
        for c in row[1:]:
            col = c.column
            base = _amount(row, col)
            if base is None:
                continue
            header = " ".join(grid.headings(i, col))
            kind, fiscal = _period(header)
            if kind and kind != period:
                continue
            loc = dict(table=grid.number, row=i, column=col, end_row=end, header=header)
            prefix = f"{url} table={grid.number} column={col}"
            adjusted = _amount(final, col)
            if not fiscal or not kind or adjusted is None:
                issues.append(dict(**loc, reason="unknown_period_or_value"))
                continue
            if not ("$" in " ".join(x.text for x in row) or "USD" in header) or re.search(
                r"CAD|AUD|HK\$|C\$|Canadian", header, re.I
            ):
                issues.append(dict(**loc, reason="unknown_currency"))
                continue
            scale = 1
            if metric != "eps_diluted":
                scale = (
                    1000000
                    if "million" in header.lower()
                    else 1000
                    if "thousand" in header.lower()
                    else 0
                )
                if not scale:
                    issues.append(dict(**loc, reason="unknown_scale"))
                    continue
            items: list[Adjustment] = []
            for line in grid.rows[i + 1 : end]:
                if not line or (len(line) == 1 and line[0].text.lower() in {"plus:", "add:"}):
                    continue
                value = _amount(line, col)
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
