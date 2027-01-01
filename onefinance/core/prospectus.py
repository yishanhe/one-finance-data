"""Read actual, dated SEC registration statement columns with their display units."""

from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance.core.errors import InsufficientDataError
from onefinance.core.exhibits import document
from onefinance.core.filing_grid import Grid, cell_amount, column_period, grids
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    IncomeStatement,
    SecFiling,
    SecFilingDocument,
    StatementCell,
    StatementCitation,
)
from onefinance.core.units import Statement, statement_unit
from onefinance.providers._fiscal import statement_period
from onefinance.providers._statements import derive_cash_flows

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


_MODELS: dict[str, type[Statement]] = {
    "income": IncomeStatement,
    "balance": BalanceSheet,
    "cashflow": CashFlow,
}
_TITLES = {
    "income": r"statements? of (?:operations|income|earnings|loss)",
    "cashflow": r"statements? of cash flows?",
    "balance": r"balance sheets?|statements? of financial position",
}
# Match entire labels. In particular, adjusted earnings, segment totals and
# convertible notes are not substitutes for net earnings, revenue or total debt.
_FIELDS = {
    "income": {
        "revenue": r"(?:total )?(?:net )?(?:revenues?|sales)",
        "cost_of_revenue": r"cost of (?:revenues?|sales)",
        "gross_profit": r"gross profit",
        "operating_income": r"(?:operating (?:income|loss)(?: \((?:loss|income)\))?"
        r"|(?:income|loss) from operations)",
        "operating_expenses": r"total operating expenses",
        "interest_income": r"interest income",
        "interest_expense": r"interest expense",
        "pretax_income": r"(?:income|loss) before (?:provision for )?income taxes",
        "income_tax_expense": r"(?:provision for income taxes|income tax expense)",
        "net_income": r"net (?:income|loss)(?: \((?:loss|income)\))?",
    },
    "balance": {
        "total_assets": r"total assets",
        "total_liabilities": r"total liabilities",
        "total_equity": r"total "
        r"(?:stockholders['’]|shareholders['’]) (?:equity|deficit)(?: \(deficit\))?",
        "cash_and_equivalents": r"cash and cash equivalents",
        "total_current_assets": r"total current assets",
        "total_current_liabilities": r"total current liabilities",
        "short_term_investments": r"short-term investments",
        "net_ppe": r"property(?:, plant)?(?:,)? and equipment, net",
        "accounts_receivable": r"accounts receivable(?:, net)?",
        "goodwill": r"goodwill",
        "total_debt": r"total debt",
    },
    "cashflow": {
        "operating_cash_flow": r"net cash (?:provided by|used in)"
        r"(?: \((?:provided by|used in)\))? operating activities",
        "capital_expenditure": r"purchases? of property(?:, plant)?(?:,)? and equipment",
        "dividends_paid": r"(?:cash )?dividends paid",
    },
}
_EXCLUDE = re.compile(r"pro[ -]?forma|as adjusted|non[ -]?gaap|forecast|projected", re.I)
_MULTIPLIERS = {"thousands": 1000, "millions": 10**6, "billions": 10**9}
_SCALE = re.compile(r"\bin (thousands|millions|billions)\b", re.I)
_USD = r"(?:USD\b|U\.?S\.?\s*\$|(?:U\.?S\.?|United States) dollars)"
_REPORTS_USD = re.compile(
    r"(?:reporting currency (?:is|was) |(?:all amounts|financial statements) "
    r"(?:(?:are |were )?(?:reported|presented|expressed) )?in |"
    r"we report our (?:results|financial statements)[^.]{0,70} in )" + _USD,
    re.I,
)
_FOREIGN = re.compile(r"\b(?:EUR|GBP|CAD|AUD|RMB|CNY|HKD|JPY|Canadian dollars)\b|[£€¥]", re.I)


def load_prospectus(
    client: OneFinanceClient, symbol: str, statement: str, session: date | None, no_cache: bool
) -> list[Statement]:
    filing, doc = prospectus_document(client, symbol, session, no_cache)
    return parse_prospectus(filing, doc, statement, session)


def prospectus_document(
    client: OneFinanceClient, symbol: str, session: date | None, no_cache: bool
) -> tuple[SecFiling, SecFilingDocument]:
    """Choose one eligible vintage. Never backfill deleted columns from an earlier draft."""
    filings = client.get_sec_filings(
        symbol, form="S-1,S-1/A,424B4", provider="edgar", no_cache=no_cache
    )
    if session:
        cutoff = datetime.combine(session, time(16), ZoneInfo("America/New_York"))
        filings = [
            f
            for f in filings
            if (f.accepted_at <= cutoff if f.accepted_at else f.filing_date < session)
        ]
    if not filings:
        raise InsufficientDataError("No eligible S-1, S-1/A or 424B4 in recent SEC submissions.")
    filing = max(
        filings,
        key=lambda f: (
            f.filing_date,
            f.accepted_at is None,
            f.accepted_at.isoformat() if f.accepted_at else "",
            f.form_type == "424B4",
            f.accession or "",
        ),
    )
    if not filing.url or not filing.cik or not filing.accession:
        raise InsufficientDataError("Missing prospectus issuer, accession or primary document.")
    doc = document(client, filing, filing.url, no_cache)
    return filing, doc


def _span(header: str) -> tuple[int, date] | None:
    """Only complete calendar-month intervals with unambiguous column dates."""
    if (
        _EXCLUDE.search(header)
        or "weeks" in header.lower()
        or len(re.findall(r"\b20\d\d\b", header)) != 1
    ):
        return None
    kind, end = column_period(header)
    if not end or end.day != monthrange(end.year, end.month)[1]:
        return None
    if kind == "annual":
        return 12, end
    if kind == "quarterly":
        return 3, end
    if re.search(r"\b(?:six|6) months ended", header, re.I):
        return 6, end
    if re.search(r"\b(?:nine|9) months ended", header, re.I):
        return 9, end
    if re.search(r"\bas of\b", header, re.I):
        return 0, end
    return None


def _columns(grid: Grid) -> dict[int, tuple[int, date, list[str]]]:
    # Stop at the first numeric data row. A displayed amount such as 2025
    # must not become a year heading for every subsequent observation.
    result = {}
    for i, row in enumerate(grid.rows):
        if (
            len(row) < 2
            or row[0].column
            or not any(cell_amount(row, c.column) is not None for c in row[1:])
        ):
            continue
        if _SCALE.search(row[0].text) or "ended" in row[0].text.lower():
            continue
        for cell in row[1:]:
            headers = grid.headings(i, cell.column)
            span = _span(" ".join(headers))
            if span:
                result[cell.column] = (*span, headers)
        if result:
            break
    return result


def _row_metrics(statement: str, label: str, units: str, scale: int) -> tuple[list[str], int]:
    for key, pattern in _FIELDS[statement].items():
        if re.fullmatch(pattern, label, re.I):
            return [key], scale
    if statement != "income":
        return [], scale
    # Some issuers explicitly combine basic and diluted amounts on one line.
    match = re.fullmatch(
        r"(net (?:income|loss) per share(?: attributable to common stockholders)?"
        r"|weighted[- ]average (?:number of )?shares outstanding), "
        r"(basic|diluted|basic and diluted)",
        label.lower(),
    )
    if not match:
        return [], scale
    basis = match[2].split(" and ")
    if match[1].startswith("net"):
        return ["eps_" + kind for kind in basis], 1
    shares = re.search(
        r"share amounts (?:which are )?in (thousands|millions|billions)", units, re.I
    )
    if shares:
        scale = _MULTIPLIERS[shares[1].lower()]
    elif re.search(r"except (?:for )?share (?:and |amounts)", units, re.I):
        scale = 1
    else:
        return [], scale
    return ["weighted_avg_shares_" + kind for kind in basis], scale


def parse_prospectus(
    filing: SecFiling, doc: SecFilingDocument, statement: str, session: date | None
) -> list[Statement]:
    """Map actual statement tables. Ignore unsupported layouts rather than infer a scale."""
    tables = []
    year_ends: set[int] = set()
    for grid in grids(doc.html or "<html/>"):
        if _EXCLUDE.search(grid.title) or not any(
            re.search(pattern, grid.title, re.I) for pattern in _TITLES.values()
        ):
            continue
        columns = _columns(grid)
        year_ends.update(end.month for months, end, _ in columns.values() if months == 12)
        if columns and re.search(_TITLES[statement], grid.title, re.I):
            tables.append((grid, columns))
    if len(year_ends) != 1:
        raise InsufficientDataError("No unambiguous fiscal year-end in prospectus statements.")
    year_end = year_ends.pop()
    reports_usd = bool(_REPORTS_USD.search(" ".join(doc.text.split())))
    unconfirmed: set[tuple[date, int]] = set()
    groups: dict[tuple[date, int], dict[str, StatementCitation]] = {}
    anchor = next(iter(_FIELDS[statement]))
    for grid, columns in tables:
        # Prefer primary financial statements over repeated summary data.
        if re.search(r"\b(?:summary|data for the periods|operations data)\b", grid.title, re.I):
            continue
        if (
            not any(
                row and re.fullmatch(_FIELDS[statement][anchor], row[0].text, re.I)
                for row in grid.rows
            )
            and "(continued)" not in grid.title.lower()
        ):
            continue
        labels = [grid.title, *(c.text for row in grid.rows[:5] for c in row if c.column == 0)]
        unit_label = next((label for label in labels if _SCALE.search(label)), "")
        scale = _SCALE.search(unit_label)
        context = " ".join(labels)
        if not scale or _FOREIGN.search(context):
            continue
        confirmed = reports_usd or bool(re.search(_USD, context, re.I))
        if not confirmed and not any("$" in c.text for row in grid.rows for c in row):
            continue
        money_scale = _MULTIPLIERS[scale[1].lower()]
        for row in grid.rows:
            if not row or row[0].column != 0:
                continue
            label = row[0].text
            fields, multiplier = _row_metrics(statement, label, unit_label, money_scale)
            if not fields:
                continue
            unit = statement_unit(fields[0], "USD")
            for cell in row[1:]:
                if cell.column not in columns:
                    continue
                months, end, headers = columns[cell.column]
                raw = cell_amount(row, cell.column)
                if raw is None or end > min(session or filing.filing_date, filing.filing_date):
                    continue
                if (statement == "balance") != (months == 0):
                    continue
                start = None
                if months:
                    index = end.year * 12 + end.month - months
                    start = date(index // 12, index % 12 + 1, 1)
                ref = StatementCitation(
                    unit=unit,
                    split_basis=filing.accession if unit != "USD" else None,
                    cik=filing.cik,
                    source_field=label,
                    raw_value=raw,
                    start=start,
                    end=end,
                    form=filing.form_type,
                    filed=filing.filing_date,
                    accepted_at=filing.accepted_at,
                    accession=filing.accession,
                    url=filing.url,
                    cell=StatementCell(
                        table=grid.number,
                        row=cell.row,
                        column=cell.column,
                        headers=headers,
                        displayed=cell.text,
                        unit_label=unit_label,
                        multiplier=multiplier,
                    ),
                )
                if not confirmed:
                    unconfirmed.add((end, months))
                refs = groups.setdefault((end, months), {})
                for field in fields:
                    prior = refs.get(field)
                    if prior and _scaled(prior) != _scaled(ref):
                        raise InsufficientDataError(
                            f"Conflicting prospectus {field} values for {end}."
                        )
                    refs[field] = ref

    rows: list[Statement] = []
    for (end, months), refs in groups.items():
        if anchor not in refs:
            continue
        elapsed = (end.month - year_end) % 12 or 12
        if elapsed % 3 or (months not in (0, 3) and elapsed != months):
            continue
        annual = months == 12 or (not months and elapsed == 12)
        start = refs[anchor].start
        calendar = statement_period(
            year=end.year + (end.month > year_end),
            part="FY" if annual else f"Q{elapsed // 3}",
            start=start,
            end=end,
            instant=not months,
            filed=filing.filing_date,
            accepted=filing.accepted_at.isoformat() if filing.accepted_at else None,
        )
        values: dict[str, Any] = {k: _scaled(ref) for k, ref in refs.items()}
        if statement == "cashflow":
            if "capital_expenditure" in values:
                values["capital_expenditure"] *= -1
            if "dividends_paid" in values:
                values["dividends_paid"] = abs(values["dividends_paid"])
            derive_cash_flows(values, refs, "USD", start, end)
        model = _MODELS[statement]
        payload = dict(
            symbol=filing.symbol,
            **calendar,
            citations=refs,
            currency="USD",
            currency_confirmed=(end, months) not in unconfirmed,
            source="edgar",
            fetched_at=doc.fetched_at,
            as_of=session,
            **values,
        )
        for name, info in model.model_fields.items():
            if info.is_required():
                payload.setdefault(name, None)
        rows.append(model.model_validate(payload))
    if not rows:
        raise InsufficientDataError(f"No supported actual {statement} table in {filing.accession}.")
    return rows


def _scaled(ref: StatementCitation) -> float:
    assert ref.cell and ref.raw_value is not None
    return ref.raw_value * ref.cell.multiplier


def merge_periods(
    periodic: list[Statement], supplement: list[Statement], mode: str, cik: int, vintages: bool
) -> list[Statement]:
    """Keep one row per end within the requested duration. Never mix rows field by field."""
    selected = {r.fiscal_date: r for r in periodic}
    for row in supplement:
        if any(ref.cell and ref.cik != f"{cik:010d}" for ref in row.citations.values()):
            raise InsufficientDataError("Prospectus and periodic report issuers differ.")
        if mode == "ytd":
            eligible = row.period_kind == "ytd" or (
                row.period_kind == "quarterly" and row.fiscal_quarter == 1
            )
        elif mode == "annual":
            eligible = row.period_kind == "annual" or (
                row.period_kind == "instant" and row.fiscal_quarter is None
            )
        else:
            eligible = row.period_kind == "quarterly" or (
                row.period_kind == "instant" and row.fiscal_quarter is not None
            )
        if not eligible:
            continue
        winner = selected.get(row.fiscal_date, row)
        if vintages and winner.fiscal_start == row.fiscal_start:
            history = dict(winner.vintages)
            for key, ref in row.citations.items():
                if ref.cell:
                    history[key] = sorted(
                        [ref, *history.get(key, [])], key=lambda r: r.filed or date.min
                    )
            winner = winner.model_copy(update={"vintages": history})
        selected[row.fiscal_date] = winner
    return list(selected.values())
