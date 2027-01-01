"""Reconstruct additive EDGAR flows without subtracting per-share data."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import CashFlow, IncomeStatement, StatementCitation
from onefinance.core.units import Statement, comparable_values

_ADDITIVE = (
    "revenue",
    "cost_of_revenue",
    "gross_profit",
    "operating_income",
    "net_income",
    "net_income_attributable",
    "net_income_common",
    "pretax_income",
    "income_tax_expense",
    "interest_income",
    "interest_expense",
    "net_interest_income",
    "operating_expenses",
    "nonoperating_income",
    "preferred_dividends",
    "operating_cash_flow",
    "capital_expenditure",
    "dividends_paid",
)


def discrete_quarters(
    reported: list[Statement],
    cumulative: list[Statement],
    annual: list[Statement],
    *,
    vintages: bool,
) -> list[Statement]:
    """Prefer the reported quarter. Fill missing amounts only with compatible facts."""
    output = {row.fiscal_date: row for row in reported if row.period_kind == "quarterly"}
    prior = {
        (row.fiscal_year, row.fiscal_start, row.fiscal_quarter): row
        for row in cumulative
        if row.fiscal_start and row.fiscal_year and row.period_kind in {"quarterly", "ytd"}
    }
    for current in [*cumulative, *annual]:
        if current.period_kind not in {"ytd", "annual"}:
            continue
        q = 4 if current.period_kind == "annual" else current.fiscal_quarter
        if not q or not current.fiscal_year or not current.fiscal_start:
            continue
        previous = prior.get((current.fiscal_year, current.fiscal_start, q - 1))
        if previous is None or not 80 <= (current.fiscal_date - previous.fiscal_date).days <= 100:
            continue
        start = previous.fiscal_date + timedelta(days=1)
        direct = output.get(current.fiscal_date)
        if direct and (direct.fiscal_start != start or direct.fiscal_quarter != q):
            continue
        refs = dict(direct.citations) if direct else {}
        history = dict(direct.vintages) if direct else {}
        values: dict[str, Any] = {}
        for field in _ADDITIVE:
            if field in refs or field not in current.citations or field not in previous.citations:
                continue
            latest, earlier = current.citations[field], previous.citations[field]
            if not latest.tag or latest.tag != earlier.tag:
                continue
            if latest.filed and earlier.filed and earlier.filed > latest.filed:
                # A subsequent comparative may repeat the identical value.
                # Cite the original if it already supported this subtraction.
                matches = [
                    v
                    for v in previous.vintages.get(field, ())
                    if v.filed
                    and v.filed <= latest.filed
                    and v.tag == earlier.tag
                    and v.unit == earlier.unit
                    and v.start == earlier.start
                ]
                if not matches or matches[-1].raw_value != earlier.raw_value:
                    continue
                earlier = matches[-1]
            try:
                total, prior_total = comparable_values([current, previous], field)
            except InsufficientDataError:
                continue
            values[field] = total - prior_total
            refs[field] = StatementCitation(
                unit=current.currency,
                start=start,
                end=current.fiscal_date,
                formula="current - previous",
                inputs=("current", "previous"),
                components={"current": latest, "previous": earlier},
            )
            for key, row in (("current", current), ("previous", previous)):
                if vintages and field in row.vintages:
                    history[f"{field}.{key}"] = row.vintages[field]
        anchor = "revenue" if isinstance(current, IncomeStatement) else "operating_cash_flow"
        if anchor not in refs or not values:
            continue
        if direct:
            values.update({field: getattr(direct, field) for field in direct.citations})
        if isinstance(current, CashFlow) and "capital_expenditure" in refs:
            values["free_cash_flow"] = values["operating_cash_flow"] - values["capital_expenditure"]
            refs["free_cash_flow"] = StatementCitation(
                unit=current.currency,
                start=start,
                end=current.fiscal_date,
                formula="operating_cash_flow - capital_expenditure",
                inputs=("operating_cash_flow", "capital_expenditure"),
            )
        # Build synthetic rows from metadata only. Cumulative EPS and shares
        # must never be copied into the new quarter.
        if not direct:
            values.update(
                period=f"{current.fiscal_year}-Q{q}",
                fiscal_quarter=q,
                period_kind="quarterly",
                fiscal_start=start,
                period_days=(current.fiscal_date - start).days + 1,
            )
            for name in current.citations:
                values.setdefault(name, None)
        output[current.fiscal_date] = (direct or current).model_copy(
            update={**values, "citations": refs, "vintages": history}
        )
    return list(output.values())
