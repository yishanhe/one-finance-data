"""Distinguish issuer reconciliations from vendor-normalized income."""

from __future__ import annotations

from datetime import date, datetime
from math import isclose
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, FiniteFloat, TypeAdapter, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    CashFlow,
    Currency,
    FinanceModel,
    IncomeStatement,
    StatementCitation,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Adjustment(FinanceModel):
    category: Literal["exceptional", "amortization", "sbc", "tax", "other"]
    label: str = Field(min_length=1)
    amount: FiniteFloat
    citation: str = Field(min_length=1)


class Disclosure(FinanceModel):
    symbol: str
    fiscal_date: date
    currency: Currency
    metric: Literal["eps_diluted", "ebit", "ebitda"]
    reported: FiniteFloat
    adjusted: FiniteFloat
    citation: str = Field(min_length=1)
    items: list[Adjustment] = Field(min_length=1)


class Reconciliation(FinanceModel):
    disclosure: Disclosure
    calculated: float
    residual: float
    status: str


class AdjustmentPeriod(FinanceModel):
    fiscal_date: date
    currency: str
    reported: dict[str, float | None]
    vendor_normalized: dict[str, float | None]
    context: dict[str, float | None]
    citations: dict[str, StatementCitation]
    issuer: dict[str, Reconciliation]
    exclusions: dict[str, str]


class AdjustmentBridge(FinanceModel):
    symbol: str
    periods: list[AdjustmentPeriod]
    sources: list[str]
    fetched_at: datetime
    errors: dict[str, str]

    def metadata(self) -> dict[str, Any]:
        partial = self.errors or any(p.exclusions for p in self.periods)
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def build_adjustments(
    client: OneFinanceClient,
    symbol: str,
    limit: int,
    no_cache: bool,
    disclosures: list[dict[str, Any]] | None,
    period: str = "annual",
) -> AdjustmentBridge:
    symbol = normalize_symbol(symbol)
    if period not in ("annual", "quarterly"):
        raise InvalidArgumentError("Choose annual or quarterly.")
    if not 1 <= limit <= 20:
        raise InvalidArgumentError("Choose 1–20 periods.")
    try:
        supplied = TypeAdapter(list[Disclosure]).validate_python(disclosures or [])
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Invalid disclosure. Supply signed, cited adjustment items."
        ) from exc
    if any(normalize_symbol(d.symbol) != symbol for d in supplied) or len(
        {(d.fiscal_date, d.metric) for d in supplied}
    ) != len(supplied):
        raise InvalidArgumentError(
            "Disclosures require a matching ticker and unique period/metric."
        )
    income = [
        r
        for r in client.get_financials(
            symbol, "income", period, provider="yfinance", no_cache=no_cache
        )
        if isinstance(r, IncomeStatement) and r.period_kind == period
    ][:limit]
    if not income:
        raise InsufficientDataError("No matching income statements.")
    if any(d.fiscal_date not in {r.fiscal_date for r in income} for d in supplied):
        raise InvalidArgumentError("Disclosure must match an included fiscal end exactly.")
    errors = {}
    try:
        cash = {
            r.fiscal_date: r
            for r in client.get_financials(
                symbol, "cashflow", period, provider="yfinance", no_cache=no_cache
            )
            if isinstance(r, CashFlow) and r.period_kind == period
        }
    except FinanceError as exc:
        cash = {}
        errors["cashflow"] = exc.effective_code
    periods = []
    stamps = [r.fetched_at for r in income]
    for row in income:
        reported = {k: getattr(row, k) for k in ("eps_diluted", "ebit", "ebitda")}
        normalized = {k: getattr(row, k) for k in ("normalized_income", "normalized_ebitda")}
        context = {
            k: getattr(row, k)
            for k in ("unusual_items", "unusual_tax_effect", "intangible_amortization")
        }
        refs = {
            k: v
            for k, v in row.citations.items()
            if k in reported or k in normalized or k in context
        }
        context["stock_based_compensation"] = None
        excluded = {}
        cf = cash.get(row.fiscal_date)
        if not row.currency_confirmed:
            excluded["currency"] = "unconfirmed"
        if cf and cf.currency_confirmed and row.currency_confirmed and cf.currency == row.currency:
            stamps.append(cf.fetched_at)
            if "stock_based_compensation" in cf.citations:
                context["stock_based_compensation"] = cf.stock_based_compensation
                refs["stock_based_compensation"] = cf.citations["stock_based_compensation"]
        for field, value in {**reported, **normalized, **context}.items():
            if value is None:
                excluded[field] = "missing_or_incompatible"
        issuer = {}
        for d in supplied:
            if d.fiscal_date != row.fiscal_date:
                continue
            if not row.currency_confirmed or d.currency != row.currency:
                raise InvalidArgumentError("Disclosure currency is unconfirmed or mismatched.")
            base = reported[d.metric]
            result = d.reported + sum(item.amount for item in d.items)
            tol = 0.005
            if base is None:
                status = "unverified_base"
            elif not isclose(d.reported, base, abs_tol=tol, rel_tol=1e-12):
                status = "base_mismatch"
            elif not isclose(result, d.adjusted, abs_tol=tol, rel_tol=1e-12):
                status = "unreconciled"
            else:
                status = "reconciled"
            issuer[d.metric] = Reconciliation(
                disclosure=d, calculated=result, residual=d.adjusted - result, status=status
            )
        for field in reported:
            if field not in issuer or issuer[field].status != "reconciled":
                excluded["issuer." + field] = (
                    issuer[field].status if field in issuer else "no_disclosure"
                )
        periods.append(
            AdjustmentPeriod(
                fiscal_date=row.fiscal_date,
                currency=row.currency,
                reported=reported,
                vendor_normalized=normalized,
                context=context,
                citations=refs,
                issuer=issuer,
                exclusions=excluded,
            )
        )
    return AdjustmentBridge(
        symbol=symbol,
        periods=periods,
        sources=["yfinance"] + (["caller"] if supplied else []),
        fetched_at=min(stamps),
        errors=errors,
    )
