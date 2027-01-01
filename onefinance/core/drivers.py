"""Annual DCF inputs from date-aligned Yahoo statements."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    FinanceModel,
    IncomeStatement,
    StatementCitation,
)
from onefinance.core.trends import amount, divide, effective_tax
from onefinance.core.units import Statement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class DriverPeriod(FinanceModel):
    fiscal_date: date
    opening_balance_date: date | None
    currency: str
    revenue: float | None
    ebit: float | None
    ebit_margin: float | None
    effective_tax_rate: float | None
    nopat: float | None
    depreciation_and_amortization: float | None
    da_to_revenue: float | None
    capex: float | None
    capex_to_revenue: float | None
    operating_working_capital: float | None
    opening_operating_working_capital: float | None
    change_in_operating_working_capital: float | None
    reported_working_capital_cash_effect: float | None
    unlevered_fcf: float | None
    operating_cash_flow: float | None
    cash_after_capex: float | None
    exclusions: list[str]
    citations: dict[str, StatementCitation]


class DriverHistory(FinanceModel):
    symbol: str
    periods: list[DriverPeriod]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime
    working_capital_formula: str = "accounts_receivable + inventory - accounts_payable"
    unlevered_formula: str = (
        "EBIT * (1 - effective_tax_rate) + D&A - capex - change_in_operating_working_capital"
    )

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            data_quality="partial"
            if self.errors or any(p.exclusions for p in self.periods)
            else "complete",
        )


def annual_inputs(
    client: OneFinanceClient, symbol: str, no_cache: bool, *, cashflow: bool
) -> tuple[list[IncomeStatement], dict[date, BalanceSheet], dict[date, CashFlow], dict[str, str]]:
    errors = {}

    def fetch(kind: str) -> list[Statement]:
        try:
            result = client.get_financials(
                symbol, kind, "annual", provider="yfinance", no_cache=no_cache
            )
        except FinanceError as exc:
            if kind == "income":
                raise
            errors[kind] = exc.effective_code
            return []
        return sorted(
            [r for r in result if r.symbol == symbol and r.source == "yfinance"],
            key=lambda r: r.fiscal_date,
            reverse=True,
        )

    income = [
        r
        for r in fetch("income")
        if isinstance(r, IncomeStatement)
        and r.period_kind == "annual"
        and (r.citations.keys() & {"revenue", "ebit", "pretax_income", "income_tax_expense"})
    ]
    if not income:
        raise InsufficientDataError("No annual income statements.")
    sheets = {
        r.fiscal_date: r
        for r in fetch("balance")
        if isinstance(r, BalanceSheet) and r.period_kind == "instant"
    }
    flows = (
        {
            r.fiscal_date: r
            for r in fetch("cashflow")
            if isinstance(r, CashFlow) and r.period_kind == "annual"
        }
        if cashflow
        else {}
    )
    return income, sheets, flows, errors


def matching_balances(
    fy: IncomeStatement, sheets: dict[date, BalanceSheet]
) -> tuple[BalanceSheet | None, BalanceSheet | None]:
    compatible = [
        s
        for s in sheets.values()
        if s.currency == fy.currency
        and s.symbol == fy.symbol
        and s.currency_confirmed
        and fy.currency_confirmed
    ]
    opening = [s for s in compatible if 350 <= (fy.fiscal_date - s.fiscal_date).days <= 380]
    return (
        opening[0] if len(opening) == 1 else None,
        next((s for s in compatible if s.fiscal_date == fy.fiscal_date), None),
    )


def driver_period(
    fy: IncomeStatement, sheets: dict[date, BalanceSheet], cf: CashFlow | None
) -> DriverPeriod:
    opening, ending = matching_balances(fy, sheets)
    if cf and (
        cf.currency != fy.currency
        or cf.symbol != fy.symbol
        or cf.fiscal_date != fy.fiscal_date
        or cf.fiscal_start != fy.fiscal_start
        or not fy.currency_confirmed
    ):
        cf = None
    refs = {}

    def read(row: Statement | None, k: str, prefix: str = "") -> float | None:
        value = amount(row, k)
        if row and value is not None:
            refs[prefix + k] = row.citations[k]
        return value

    def working_capital(s: BalanceSheet | None, prefix: str) -> float | None:
        ar, inventory, ap = (
            read(s, k, prefix) for k in ("accounts_receivable", "inventory", "accounts_payable")
        )
        return (
            ar + inventory - ap
            if ar is not None and inventory is not None and ap is not None
            else None
        )

    start = working_capital(opening, "opening_")
    end = working_capital(ending, "")
    delta = end - start if start is not None and end is not None else None
    revenue, ebit = read(fy, "revenue"), read(fy, "ebit")
    read(fy, "income_tax_expense")
    read(fy, "pretax_income")
    tax = effective_tax(fy)
    nopat = ebit * (1 - tax) if ebit is not None and tax is not None else None
    da = read(cf, "depreciation_and_amortization")
    capex = read(cf, "capital_expenditure")
    if capex is not None and capex < 0:
        capex = None
    cfo = read(cf, "operating_cash_flow")
    unlevered = (
        nopat + da - capex - delta
        if nopat is not None and da is not None and capex is not None and delta is not None
        else None
    )
    required = dict(
        positive_revenue=divide(revenue, revenue),
        ebit=ebit,
        effective_tax_rate=tax,
        da=da,
        capex=capex,
        opening_working_capital=start,
        closing_working_capital=end,
        operating_cash_flow=cfo,
    )
    return DriverPeriod(
        fiscal_date=fy.fiscal_date,
        opening_balance_date=opening.fiscal_date if opening else None,
        currency=fy.currency,
        revenue=revenue,
        ebit=ebit,
        ebit_margin=divide(ebit, revenue),
        effective_tax_rate=tax,
        nopat=nopat,
        depreciation_and_amortization=da,
        da_to_revenue=divide(da, revenue),
        capex=capex,
        capex_to_revenue=divide(capex, revenue),
        operating_working_capital=end,
        opening_operating_working_capital=start,
        change_in_operating_working_capital=delta,
        reported_working_capital_cash_effect=read(cf, "change_in_working_capital"),
        unlevered_fcf=unlevered,
        operating_cash_flow=cfo,
        cash_after_capex=cfo - capex if cfo is not None and capex is not None else None,
        exclusions=[k for k, v in required.items() if v is None],
        citations=refs,
    )


def build_drivers(
    client: OneFinanceClient, symbol: str, limit: int, no_cache: bool
) -> DriverHistory:
    if not 1 <= limit <= 5:
        raise InvalidArgumentError("Choose 1–5 annual periods.")
    symbol = normalize_symbol(symbol)
    income, sheets, flows, errors = annual_inputs(client, symbol, no_cache, cashflow=True)
    if len(income) < limit:
        errors["income"] = "INSUFFICIENT_HISTORY"
    inputs: list[Statement] = [*income, *sheets.values(), *flows.values()]
    return DriverHistory(
        symbol=symbol,
        periods=[driver_period(fy, sheets, flows.get(fy.fiscal_date)) for fy in income[:limit]],
        errors=errors,
        sources=["yfinance"],
        fetched_at=min(r.fetched_at for r in inputs),
    )
