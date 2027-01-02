"""Reconstruct additive EDGAR flows without subtracting per-share data."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import CashFlow, IncomeStatement, StatementCitation
from onefinance.core.units import Statement, comparable_values, same_concept
from onefinance.providers._statements import EDGAR_SIGNED_OUTFLOWS, derive_cash_flows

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
    "research_and_development",
    "sga_expenses",
    "selling_and_marketing",
    "general_and_administrative",
    "net_nonoperating_interest",
    "consolidated_net_income",
    "nonoperating_income",
    "preferred_dividends",
    "operating_cash_flow",
    "depreciation_and_amortization",
    "stock_based_compensation",
    "depreciation_amortization_accretion",
    "deferred_tax_adjustment",
    "investment_gain_loss",
    "increase_in_accounts_and_other_receivables",
    "increase_in_retail_inventory",
    "increase_in_accrued_liabilities",
    "increase_in_accrued_taxes",
    "increase_in_accrued_income_taxes",
    "increase_in_contract_liability",
    "increase_in_other_current_assets",
    "increase_in_other_noncurrent_assets",
    "increase_in_other_current_liabilities",
    "increase_in_other_noncurrent_liabilities",
    "deferred_tax_expense",
    "other_noncash_income",
    "increase_in_receivables",
    "increase_in_other_receivables",
    "increase_in_inventory",
    "increase_in_other_operating_assets",
    "increase_in_payables",
    "increase_in_other_operating_liabilities",
    "capital_expenditure",
    "productive_asset_purchases",
    "dividends_paid",
    "common_stock_repurchased",
    "common_stock_issued",
    "business_purchases",
    "debt_issued",
    "debt_repaid",
    "net_short_term_debt_issuance",
    "net_commercial_paper_issuance",
    "net_debt_issuance_three_months_or_less",
    "cash_interest_paid_excluding_capitalized",
)


def discrete_quarters(
    reported: list[Statement],
    cumulative: list[Statement],
    annual: list[Statement],
    *,
    vintages: bool,
    reconciled_draft_fields: frozenset[str] = frozenset(),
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
        if direct and (
            direct.fiscal_start != start
            or direct.fiscal_quarter != q
            or direct.currency != current.currency
        ):
            continue
        refs = dict(direct.citations) if direct else {}
        history = dict(direct.vintages) if direct else {}
        values: dict[str, Any] = {}
        for field in _ADDITIVE:
            if field in refs or field not in current.citations or field not in previous.citations:
                continue
            latest, earlier = current.citations[field], previous.citations[field]
            if field not in reconciled_draft_fields and not same_concept([latest, earlier]):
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
                formula="previous - current"
                if field in EDGAR_SIGNED_OUTFLOWS
                else "current - previous",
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
        if isinstance(current, CashFlow):
            derive_cash_flows(values, refs, current.currency, start, current.fiscal_date)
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
