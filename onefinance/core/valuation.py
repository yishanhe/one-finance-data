"""Current equity value reconciled with one dated balance sheet."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from pydantic import Field

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError
from onefinance.core.models import (
    BalanceSheet,
    CompanyInfo,
    FinanceModel,
    FinancialRatios,
    Quote,
    StatementCitation,
)
from onefinance.core.quality import statement_quality
from onefinance.core.units import foreign_filing

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class EnterpriseValue(FinanceModel):
    symbol: str
    fetched_at: datetime | None
    currency: str | None
    currency_source: str | None
    equity_value: float | None
    equity_source: str | None
    equity_timestamp: datetime | None
    equity_fetched_at: datetime | None
    balance_date: date | None
    balance_filed: date | None
    balance_source: str | None
    balance_currency: str | None
    balance_fetched_at: datetime | None
    debt: float | None
    debt_formula: str | None
    preferred_equity: float | None
    minority_interest: float | None
    available_cash: float | None
    equity_plus_net_debt: float | None
    enterprise_value: float | None
    formula: str = "equity_value + debt + preferred_equity + minority_interest - available_cash"
    missing: list[str]
    exclusions: list[str]
    warnings: list[str]
    vendor_ev: float | None
    vendor_currency: str | None
    vendor_source: str | None
    vendor_fetched_at: datetime | None
    difference: float | None
    difference_pct: float | None
    citations: dict[str, StatementCitation]
    errors: dict[str, str] = Field(default_factory=dict)

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted(
                {
                    s
                    for s in (
                        self.equity_source,
                        self.currency_source,
                        self.balance_source,
                        self.vendor_source,
                    )
                    if s
                }
            ),
            data_quality="complete" if self.difference is not None else "partial",
        )


def load_balance(
    client: OneFinanceClient, symbol: str, no_cache: bool, charge: Callable[[], None] | None = None
) -> BalanceSheet:
    """Prefer a single current quarterly sheet with explicit capital components."""
    candidates = client.providers.candidates("financials")
    last_error: FinanceError | None = None
    for provider in ("fmp", "edgar", None):
        if provider and provider not in candidates:
            continue
        if charge:
            charge()
        try:
            rows = client.get_financials(
                symbol,
                "balance",
                "ltm" if provider == "edgar" else "quarterly",
                provider=provider,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            last_error = exc
            continue
        # Foreign SEC facts can trail the routed quarterly sheet by years.
        if provider == "edgar" and rows and foreign_filing(rows[0]):
            continue
        if rows and isinstance(rows[0], BalanceSheet):
            return rows[0]
    raise last_error or InsufficientDataError("No balance sheet available")


def load_ratios(
    client: OneFinanceClient, symbol: str, no_cache: bool, charge: Callable[[], None] | None = None
) -> FinancialRatios:
    """Prefer a snapshot with EV and a stated currency."""
    if "yfinance" in client.providers.candidates("ratios"):
        if charge:
            charge()
        try:
            rows = client.get_ratios(symbol, provider="yfinance", no_cache=no_cache)
            if rows:
                return rows[0]
        except FinanceError:
            pass
    if charge:
        charge()
    rows = client.get_ratios(symbol, no_cache=no_cache)
    if not rows:
        raise InsufficientDataError("No ratios available")
    return rows[0]


def bridge(
    symbol: str,
    quote: Quote | None,
    profile: CompanyInfo | None,
    balance: BalanceSheet | None,
    ratios: FinancialRatios | None,
    errors: dict[str, str],
) -> EnterpriseValue:
    equity: Quote | CompanyInfo | None = (
        quote if quote and quote.market_cap is not None else profile
    )
    cap = equity.market_cap if equity else None
    equity_source = equity.source if equity else None
    equity_fetched = equity.fetched_at if equity else None
    equity_timestamp = None
    if isinstance(equity, Quote):
        equity_source = equity.market_cap_source or equity.price_source
        equity_timestamp = equity.market_cap_timestamp or equity.timestamp
        equity_fetched = equity.market_cap_fetched_at or equity.fetched_at
    currency = profile.currency if profile else None
    debt = balance.total_debt if balance else None
    debt_fields = ["total_debt"] if debt is not None else []
    exclusions = []
    if balance:
        checks = statement_quality([balance])
        if any(issue["code"] == "unit_mismatch" for issue in checks["quality_issues"]):
            exclusions.append("unit_mismatch")
        for candidate in checks["derived_candidates"]:
            if candidate["field"] == "total_debt" and debt is None:
                debt = candidate["value"]
                debt_fields = candidate["inputs"]
    cash = balance.cash_and_equivalents if balance else None
    preferred = balance.preferred_equity if balance else None
    minority = balance.minority_interest if balance else None
    components = dict(
        equity_value=cap,
        debt=debt,
        available_cash=cash,
        preferred_equity=preferred,
        minority_interest=minority,
    )
    missing = [name for name, value in components.items() if value is None]
    if not currency or not balance or not balance.currency_confirmed:
        exclusions.append("unconfirmed_currency")
    elif balance.currency != currency:
        exclusions.append("currency_mismatch")
    if cap is not None and cap <= 0:
        exclusions.append("invalid_market_cap")
    subtotal = ev = delta = None
    if not exclusions and cap is not None and debt is not None and cash is not None:
        subtotal = cap + debt - cash
        if preferred is not None and minority is not None:
            ev = subtotal + preferred + minority
    vendor = ratios.enterprise_value if ratios else None
    vendor_currency = ratios.enterprise_value_currency if ratios else None
    if vendor is None:
        exclusions.append("vendor_ev_unavailable")
    elif not vendor_currency or vendor_currency != currency:
        exclusions.append("vendor_currency_unconfirmed_or_mismatched")
    elif ev is not None:
        delta = ev - vendor
    used = {*debt_fields, "cash_and_equivalents", "preferred_equity", "minority_interest"}
    stamps = [r.fetched_at for r in (profile, balance, ratios) if r]
    if equity_fetched is not None:
        stamps.append(equity_fetched)
    return EnterpriseValue(
        symbol=symbol,
        currency=currency,
        **components,
        fetched_at=min(stamps, default=None),
        currency_source=profile.source if profile else None,
        equity_source=equity_source,
        equity_timestamp=equity_timestamp,
        equity_fetched_at=equity_fetched,
        balance_date=balance.fiscal_date if balance else None,
        balance_filed=balance.filing_date if balance else None,
        balance_currency=balance.currency if balance else None,
        balance_source=balance.source if balance else None,
        balance_fetched_at=balance.fetched_at if balance else None,
        debt_formula=" + ".join(debt_fields) or None,
        equity_plus_net_debt=subtotal,
        enterprise_value=ev,
        missing=missing,
        exclusions=exclusions,
        warnings=["bank_debt_definition"]
        if profile and "bank" in (profile.industry or "").lower()
        else [],
        vendor_ev=vendor,
        vendor_currency=vendor_currency,
        vendor_source=ratios.source if ratios else None,
        vendor_fetched_at=ratios.fetched_at if ratios else None,
        difference=delta,
        difference_pct=delta / vendor * 100
        if delta is not None and vendor and vendor > 0
        else None,
        citations={k: v for k, v in balance.citations.items() if k in used} if balance else {},
        errors=errors,
    )


def build_ev(client: OneFinanceClient, symbol: str, no_cache: bool) -> EnterpriseValue:
    symbol = normalize_symbol(symbol)
    errors: dict[str, str] = {}
    parts: dict[str, Any] = {}
    jobs: dict[str, Callable[[], Any]] = {
        "quote": lambda: client.get_quote(symbol, no_cache=no_cache, enrich=False),
        "profile": lambda: client.get_info(symbol, no_cache=no_cache),
        "balance": lambda: load_balance(client, symbol, no_cache),
        "ratios": lambda: load_ratios(client, symbol, no_cache),
    }
    for name, fetch in jobs.items():
        try:
            parts[name] = fetch()
        except FinanceError as exc:
            errors[name] = exc.effective_code
            parts[name] = None
    if len(errors) == 4:
        raise InsufficientDataError(f"No valuation inputs for {symbol}")
    return bridge(symbol, **parts, errors=errors)
