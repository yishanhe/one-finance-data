"""Cited uses of free cash flow and comparable ending share counts."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

from onefinance.core.action_history import ActionHistory
from onefinance.core.allocation_shares import ShareBasis, share_change
from onefinance.core.earnings_quality import Observation
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    FinanceModel,
    IncomeStatement,
    StatementCitation,
)
from onefinance.core.quality import statement_quality
from onefinance.core.units import Statement

if TYPE_CHECKING:
    from onefinance.core.trends import TrendPeriod


class AllocationPeriod(FinanceModel):
    fiscal_start: date
    fiscal_date: date
    period_kind: str
    currency: str
    inputs: dict[str, Observation]
    metrics: dict[str, float | None]
    to_fcf: dict[str, float | None]
    debt_scope: list[str]
    exclusions: dict[str, str]
    share_basis: ShareBasis | None = None


def _tag(ref: StatementCitation) -> str | None:
    return ref.components.get("current", ref).source_field


def _net_repayment(inputs: dict[str, Observation]) -> tuple[float | None, list[str]]:
    """Only combine a like-for-like gross pair and nonoverlapping net borrowings."""
    issued, paid = inputs.get("debt_issued"), inputs.get("debt_repaid")
    if issued is None or paid is None:
        return None, []
    pair = (_tag(issued.citation), _tag(paid.citation))
    repayment = -paid.value - issued.value
    if pair == ("ProceedsFromIssuanceOfDebt", "RepaymentsOfDebt"):
        return repayment, ["debt"]
    if pair == ("ProceedsFromIssuanceOfLongTermDebt", "RepaymentsOfLongTermDebt"):
        scope = ["long_term"]
        for key, label in (
            ("net_short_term_debt_issuance", "short_term"),
            ("net_commercial_paper_issuance", "commercial_paper"),
        ):
            if key in inputs:
                return repayment - inputs[key].value, [*scope, label]
        return repayment, scope
    if pair == (
        "ProceedsFromDebtMaturingInMoreThanThreeMonths",
        "RepaymentsOfDebtMaturingInMoreThanThreeMonths",
    ):
        short = inputs.get("net_debt_issuance_three_months_or_less")
        if short:
            return repayment - short.value, ["over_three_months", "three_months_or_less"]
        return repayment, ["over_three_months"]
    return None, []


def allocation_period(
    period: TrendPeriod,
    income: IncomeStatement,
    flow: CashFlow | None,
    sheets: dict[date, BalanceSheet],
    *,
    action_history: ActionHistory | None = None,
    action_error: str | None = None,
) -> AllocationPeriod:
    from onefinance.core.trends import amount, divide

    inputs: dict[str, Observation] = {}
    exclusions: dict[str, str] = {}
    metrics: dict[str, float | None] = {}
    start, end = period.fiscal_start, period.fiscal_date

    def read(row: Statement | None, key: str, prefix: str = "") -> float | None:
        if not row or row.symbol != income.symbol or row.currency != period.currency:
            return None
        if not isinstance(row, BalanceSheet) and (
            row.fiscal_start != start
            or row.fiscal_date != end
            or row.period_kind != period.period_kind
        ):
            return None
        value = amount(row, key)
        if value is not None:
            inputs[prefix + key] = Observation(value=value, citation=row.citations[key])
        return value

    def debt(sheet: BalanceSheet | None, prefix: str) -> float | None:
        if not sheet:
            return None
        if sheet.total_debt is not None:
            return read(sheet, "total_debt", prefix)
        for c in statement_quality([sheet])["derived_candidates"]:
            if c["field"] == "total_debt" and all(
                read(sheet, k, prefix) is not None for k in c["inputs"]
            ):
                return float(c["value"])
        return None

    open_d = start - timedelta(days=1)
    opening, closing = sheets.get(open_d), sheets.get(end)
    delta, pct, share_basis = share_change(
        income.symbol, period, sheets, inputs, action_history, action_error
    )
    if share_basis.reason:
        exclusions["net_share_change"] = share_basis.reason
    metrics.update(net_share_change=delta, net_share_change_pct=pct)

    initial, final = debt(opening, "opening_"), debt(closing, "closing_")
    metrics["debt_balance_reduction"] = (
        initial - final
        if initial is not None and final is not None and min(initial, final) >= 0
        else None
    )
    if metrics["debt_balance_reduction"] is None:
        exclusions["debt_balance_reduction"] = "missing_or_invalid_debt_balance"

    cfo, capex = read(flow, "operating_cash_flow"), read(flow, "capital_expenditure")
    fcf = cfo - capex if cfo is not None and capex is not None and capex >= 0 else None
    metrics["free_cash_flow"] = fcf
    if read(flow, "productive_asset_purchases") is not None:
        metrics["cash_after_productive_asset_purchases"] = read(
            flow, "cash_after_productive_asset_purchases"
        )
    if fcf is None:
        exclusions["free_cash_flow"] = "missing_operating_cash_or_invalid_capex"
    if fcf is None or fcf <= 0:
        exclusions["to_fcf"] = "requires_positive_free_cash_flow"
    for name in (
        "debt_issued",
        "debt_repaid",
        "net_short_term_debt_issuance",
        "net_commercial_paper_issuance",
        "net_debt_issuance_three_months_or_less",
    ):
        read(flow, name)
    repayment, scope = _net_repayment(inputs)
    if repayment is None:
        exclusions["observed_net_repayment"] = "missing_or_mismatched_debt_flows"
    dividends, buybacks = read(flow, "dividends_paid"), read(flow, "common_stock_repurchased")
    issued = read(flow, "common_stock_issued")
    if issued is not None and buybacks is not None:
        metrics["buybacks_less_issuance_proceeds"] = buybacks - issued
    payouts = dividends + buybacks if dividends is not None and buybacks is not None else None
    acquisitions = read(flow, "business_purchases")
    metrics.update(
        dividends_paid=dividends,
        buybacks=buybacks,
        distributions=payouts,
        fcf_after_distributions=fcf - payouts if fcf is not None and payouts is not None else None,
        stock_based_compensation=read(flow, "stock_based_compensation"),
        capital_expenditure=capex,
        acquisition_outlay=-acquisitions if acquisitions is not None else None,
        research_and_development=read(income, "research_and_development"),
        observed_net_repayment=repayment,
    )
    to_fcf = {}
    for name in (
        "dividends_paid",
        "buybacks",
        "distributions",
        "stock_based_compensation",
        "capital_expenditure",
        "acquisition_outlay",
        "research_and_development",
        "observed_net_repayment",
        "debt_balance_reduction",
    ):
        value = metrics[name]
        if value is None:
            exclusions.setdefault(name, "missing_or_incompatible_inputs")
        to_fcf[name] = divide(value, fcf)
    return AllocationPeriod(
        fiscal_start=start,
        fiscal_date=end,
        period_kind=period.period_kind,
        currency=period.currency,
        inputs=inputs,
        metrics=metrics,
        to_fcf=to_fcf,
        debt_scope=scope,
        exclusions=exclusions,
        share_basis=share_basis,
    )
