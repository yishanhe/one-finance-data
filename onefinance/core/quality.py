"""Financial field semantics shared by adapters, caches and CLI output."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from onefinance.core.models import BalanceSheet, CashFlow, FinancialRatios, IncomeStatement

type Statement = IncomeStatement | BalanceSheet | CashFlow

_CORE = {
    IncomeStatement: (
        "revenue",
        "cost_of_revenue",
        "gross_profit",
        "operating_income",
        "net_income",
        "eps_basic",
        "eps_diluted",
    ),
    BalanceSheet: (
        "total_assets",
        "total_liabilities",
        "total_equity",
        "cash_and_equivalents",
        "total_debt",
    ),
    CashFlow: ("operating_cash_flow", "capital_expenditure", "free_cash_flow", "dividends_paid"),
}


def usable_statement(row: Statement) -> bool:
    return any(getattr(row, field) is not None for field in _CORE[type(row)])


def statement_quality(rows: Sequence[Statement]) -> dict[str, Any]:
    missing: set[str] = set()
    issues: list[dict[str, Any]] = []
    for row in rows:
        absent = {key for key, value in row.model_dump().items() if value is None}
        missing.update(absent)
        if core := absent.intersection(_CORE[type(row)]):
            issues.append(
                {
                    "fiscal_date": row.fiscal_date.isoformat(),
                    "code": "missing",
                    "fields": sorted(core),
                }
            )
        if isinstance(row, IncomeStatement) and row.revenue == 0 and (row.gross_profit or 0) > 0:
            issues.append(
                {
                    "fiscal_date": row.fiscal_date.isoformat(),
                    "code": "inconsistent",
                    "fields": ["revenue", "gross_profit"],
                }
            )
    return {
        "data_quality": "partial" if issues or not rows else "complete",
        "missing_fields": sorted(missing),
        "quality_issues": issues,
    }


_FRACTIONS = {
    "return_on_equity",
    "return_on_assets",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "dividend_yield",
    "roic",
    "free_cash_flow_yield",
}
_PERCENT_POINTS = {"yfinance": {"dividend_yield", "debt_to_equity"}, "finnhub": _FRACTIONS}

# Ordered candidates. Keep the selected source field with the cached record.
_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "yfinance": {
        "pe_ratio": ("trailingPE",),
        "pb_ratio": ("priceToBook",),
        "ps_ratio": ("priceToSalesTrailing12Months",),
        "debt_to_equity": ("debtToEquity",),
        "current_ratio": ("currentRatio",),
        "return_on_equity": ("returnOnEquity",),
        "return_on_assets": ("returnOnAssets",),
        "gross_margin": ("grossMargins",),
        "operating_margin": ("operatingMargins",),
        "net_margin": ("profitMargins",),
        "dividend_yield": ("dividendYield",),
        "enterprise_value": ("enterpriseValue",),
        "ev_to_ebitda": ("enterpriseToEbitda",),
        "ev_to_sales": ("enterpriseToRevenue",),
        "book_value_per_share": ("bookValue",),
        "revenue_per_share": ("revenuePerShare",),
        "quick_ratio": ("quickRatio",),
    },
    "fmp": {
        "pe_ratio": ("priceEarningsRatio",),
        "pb_ratio": ("priceToBookRatio",),
        "ps_ratio": ("priceToSalesRatio",),
        "debt_to_equity": ("debtToEquityRatio", "debtEquityRatio"),
        "current_ratio": ("currentRatio",),
        "return_on_equity": ("returnOnEquity",),
        "return_on_assets": ("returnOnAssets",),
        "gross_margin": ("grossProfitMargin",),
        "operating_margin": ("operatingProfitMargin",),
        "net_margin": ("netProfitMargin",),
        "dividend_yield": ("dividendYield",),
        "quick_ratio": ("quickRatio",),
        "interest_coverage": ("interestCoverage",),
        "enterprise_value": ("enterpriseValue",),
        "roic": ("returnOnInvestedCapital",),
        "ev_to_ebitda": ("enterpriseValueOverEBITDA",),
        "ev_to_sales": ("evToSales",),
        "free_cash_flow_yield": ("freeCashFlowYield",),
        "book_value_per_share": ("bookValuePerShare",),
        "revenue_per_share": ("revenuePerShare",),
    },
    "finnhub": {
        "pe_ratio": ("peAnnual", "peTTM"),
        "pb_ratio": ("pbAnnual", "pbQuarterly"),
        "ps_ratio": ("psAnnual", "psTTM"),
        "debt_to_equity": ("totalDebt/totalEquityAnnual",),
        "current_ratio": ("currentRatioAnnual",),
        "return_on_equity": ("roeTTM",),
        "return_on_assets": ("roaRfy",),
        "gross_margin": ("grossMarginAnnual", "grossMarginTTM"),
        "operating_margin": ("operatingMarginAnnual", "operatingMarginTTM"),
        "net_margin": ("netProfitMarginAnnual", "netProfitMarginTTM"),
        "dividend_yield": ("dividendYieldIndicatedAnnual",),
        "quick_ratio": ("quickRatioAnnual",),
        "enterprise_value": ("enterpriseValue",),
        "roic": ("roicTTM",),
        "book_value_per_share": ("bookValuePerShareAnnual",),
        "revenue_per_share": ("revenuePerShareAnnual", "revenuePerShareTTM"),
        "free_cash_flow_yield": ("fcfYieldTTM",),
    },
    "alpha_vantage": {
        "pe_ratio": ("PERatio",),
        "pb_ratio": ("PriceToBookRatio",),
        "ps_ratio": ("PriceToSalesRatioTTM",),
        "return_on_equity": ("ReturnOnEquityTTM",),
        "return_on_assets": ("ReturnOnAssetsTTM",),
        "operating_margin": ("OperatingMarginTTM",),
        "net_margin": ("ProfitMargin",),
        "dividend_yield": ("DividendYield",),
        "book_value_per_share": ("BookValue",),
        "revenue_per_share": ("RevenuePerShareTTM",),
    },
}


def normalize_ratios(provider: str, raw: dict[str, Any]) -> dict[str, Any]:
    from onefinance.providers._utils import _safe_float

    fields: dict[str, str] = {}
    values: dict[str, Any] = {"source_fields": fields}
    for name, candidates in _FIELDS[provider].items():
        for key in candidates:
            value = _safe_float(raw.get(key))
            if value is not None:
                fields[name] = key
                values[name] = (
                    value / 100 if name in _PERCENT_POINTS.get(provider, set()) else value
                )
                break
    return values


def _basis(provider: str, key: str) -> str:
    if provider == "fmp":
        return "fiscal_period"
    if provider == "alpha_vantage":
        if key.endswith("TTM") or key in {"PERatio", "ProfitMargin"}:
            return "TTM"
        if key in {"BookValue", "PriceToBookRatio"}:
            return "snapshot"
        return "unknown"
    if key.endswith("TTM") or key in {"trailingPE", "priceToSalesTrailing12Months"}:
        return "TTM"
    if key.endswith(("Annual", "Rfy")):
        return "indicated_annual" if "Indicated" in key else "annual"
    if key.endswith("Quarterly"):
        return "quarterly"
    return "snapshot"


def ratio_metadata(rows: Sequence[FinancialRatios]) -> dict[str, Any]:
    # One provider per response. FMP periods and selected fields live on each row.
    metrics: dict[str, Any] = {}
    for row in rows:
        for name, key in row.source_fields.items():
            unit = "multiple"
            if name in _FRACTIONS:
                unit = "fraction"
            elif name.endswith("_per_share"):
                unit = "currency_per_share"
            elif name == "enterprise_value":
                unit = "millions" if row.source == "finnhub" else "currency"
            metrics[name] = {
                "unit": unit,
                "source_field": key,
                "basis": _basis(row.source, key),
                "includes_nonrecurring": "unknown",
            }
    return {"metrics": metrics}
