"""Financial field semantics shared by adapters, caches and CLI output."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from onefinance.core.models import BalanceSheet, CashFlow, FinancialRatios, IncomeStatement
from onefinance.core.units import Statement as Statement
from onefinance.core.units import unit_matches

_CORE: dict[type[Statement], tuple[str, ...]] = {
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


_RATIO_META = {
    "symbol",
    "period",
    "fiscal_date",
    "enterprise_value_currency",
    "source_fields",
    "raw_values",
    "source",
    "fetched_at",
}
_RATIO_VALUES = tuple(f for f in FinancialRatios.model_fields if f not in _RATIO_META)


def usable_ratios(row: FinancialRatios) -> bool:
    """A ratios row with no value at all (e.g. an ETF) is not data."""
    return any(getattr(row, field) is not None for field in _RATIO_VALUES)


# Reported totals may differ from revenue - cost of revenue by rounding only.
_GROSS_PROFIT_TOLERANCE = 0.005


def _derivation(
    row: IncomeStatement, field: str, value: float, formula: str, inputs: list[str]
) -> dict[str, Any]:
    return {
        "fiscal_date": row.fiscal_date.isoformat(),
        "period": row.period,
        "field": field,
        "value": value,
        "formula": formula,
        "inputs": inputs,
        "currency": row.currency,
        "scale": "units",
        # Providers report cost of revenue as a positive expense.
        "sign_convention": "cost_of_revenue positive expense",
        "source": row.source,
    }


def _gross_profit_checks(
    row: IncomeStatement,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return a derived candidate and a conflict issue for one income row.

    A candidate is only offered on a comparable basis: same row (same period,
    currency and source), revenue present and cost of revenue positive. The
    reported fields are never changed.
    """
    revenue, cost, gross = row.revenue, row.cost_of_revenue, row.gross_profit
    if revenue is None or revenue <= 0:
        return None, None
    if gross is None and cost is not None and cost > 0:
        candidate = _derivation(
            row,
            "gross_profit",
            revenue - cost,
            "revenue - cost_of_revenue",
            ["revenue", "cost_of_revenue"],
        )
        return candidate, None
    if cost is None and gross is not None and 0 <= gross < revenue:
        candidate = _derivation(
            row,
            "cost_of_revenue",
            revenue - gross,
            "revenue - gross_profit",
            ["revenue", "gross_profit"],
        )
        return candidate, None
    if cost is not None and gross is not None:
        if abs(revenue - cost - gross) > _GROSS_PROFIT_TOLERANCE * revenue:
            conflict = {
                "fiscal_date": row.fiscal_date.isoformat(),
                "code": "conflict",
                "fields": ["revenue", "cost_of_revenue", "gross_profit"],
                "detail": "reported gross_profit != revenue - cost_of_revenue",
                "reported": gross,
                "expected": revenue - cost,
                "difference": gross - (revenue - cost),
                "tolerance": _GROSS_PROFIT_TOLERANCE * revenue,
            }
            return None, conflict
    return None, None


def _compare(
    row: Statement,
    issues: list[dict[str, Any]],
    field: str,
    expected: float,
    *inputs: str,
    rounding: float = 0.0,
) -> None:
    """Report discrepancies without replacing reported values or imputing missing ones."""
    reported = getattr(row, field)
    if reported is None:
        return
    tolerance = max(rounding, 0.005 * max(abs(expected), abs(reported)))
    if abs(reported - expected) > tolerance:
        issues.append(
            dict(
                fiscal_date=row.fiscal_date.isoformat(),
                code="conflict",
                fields=[field, *inputs],
                reported=reported,
                expected=expected,
                difference=reported - expected,
                tolerance=tolerance,
            )
        )


def _cash_checks(row: CashFlow, issues: list[dict[str, Any]]) -> None:
    ocf, capex = row.operating_cash_flow, row.capital_expenditure
    if ocf is None:
        return
    if capex is not None:
        _compare(
            row,
            issues,
            "free_cash_flow",
            ocf - capex,
            "operating_cash_flow",
            "capital_expenditure",
        )
    if (
        row.cash_beginning is not None
        and row.investing_cash_flow is not None
        and row.financing_cash_flow is not None
        and row.fx_effect_on_cash is not None
    ):
        _compare(
            row,
            issues,
            "cash_ending",
            row.cash_beginning
            + ocf
            + row.investing_cash_flow
            + row.financing_cash_flow
            + row.fx_effect_on_cash,
            "cash_beginning",
            "operating_cash_flow",
            "investing_cash_flow",
            "financing_cash_flow",
            "fx_effect_on_cash",
        )


def _balance_checks(
    row: BalanceSheet, derived: list[dict[str, Any]], issues: list[dict[str, Any]]
) -> None:
    """Only compare complete, non-overlapping parts. Keep reported totals intact."""

    def reconcile(field: str, *inputs: str) -> bool:
        values = [getattr(row, key) for key in inputs]
        if any(value is None for value in values):
            return False
        expected = sum(values)
        reported = getattr(row, field)
        if reported is None:
            derived.append(
                dict(
                    fiscal_date=row.fiscal_date.isoformat(),
                    period=row.period,
                    field=field,
                    value=expected,
                    formula=" + ".join(inputs),
                    inputs=list(inputs),
                    currency=row.currency,
                    scale="units",
                    source=row.source,
                )
            )
        else:
            _compare(row, issues, field, expected, *inputs)
        return True

    # Parent-only equity cannot be used to reconcile consolidated assets.
    if row.total_liabilities is not None and row.consolidated_equity is not None:
        _compare(
            row,
            issues,
            "total_assets",
            row.total_liabilities + row.consolidated_equity,
            "total_liabilities",
            "consolidated_equity",
        )
    reconcile("cash_including_restricted", "cash_and_equivalents", "restricted_cash")
    reconcile("long_term_debt", "current_maturities", "noncurrent_debt")
    if not reconcile("total_debt", "current_debt", "noncurrent_debt"):
        if not reconcile("total_debt", "short_term_borrowings", "long_term_debt"):
            reconcile(
                "total_debt", "short_term_borrowings", "current_maturities", "noncurrent_debt"
            )


def statement_quality(rows: Sequence[Statement]) -> dict[str, Any]:
    missing: set[str] = set()
    issues: list[dict[str, Any]] = []
    derived: list[dict[str, Any]] = []
    for row in rows:
        coverage = row.prospectus_coverage
        if coverage and coverage.gap_reason:
            issues.append(
                dict(
                    code=coverage.gap_reason, fiscal_date=coverage.latest_cumulative_end.isoformat()
                )
            )
        incompatible = sorted(
            key
            for key, ref in row.citations.items()
            if not unit_matches(key, ref.unit, row.currency)
        )
        if incompatible:
            issues.append(
                dict(
                    fiscal_date=row.fiscal_date.isoformat(),
                    code="unit_mismatch",
                    fields=incompatible,
                )
            )
        elif isinstance(row, IncomeStatement):
            candidate, conflict = _gross_profit_checks(row)
            if candidate:
                derived.append(candidate)
            if conflict:
                issues.append(conflict)
            if (
                row.net_income_common is not None
                and row.weighted_avg_shares_basic is not None
                and row.weighted_avg_shares_basic > 0
            ):
                _compare(
                    row,
                    issues,
                    "eps_basic",
                    row.net_income_common / row.weighted_avg_shares_basic,
                    "net_income_common",
                    "weighted_avg_shares_basic",
                    rounding=0.005,
                )
        elif isinstance(row, BalanceSheet):
            _balance_checks(row, derived, issues)
        else:
            _cash_checks(row, issues)
        absent = {
            key
            for key, value in row.model_dump(
                exclude={"as_of", "vintages", "citations", "prospectus_coverage"}
            ).items()
            if value is None
        }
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
        **({"as_of": rows[0].as_of.isoformat()} if rows and rows[0].as_of else {}),
        "statement_units": {
            "currency_scale": 1,
            "capital_expenditure": "positive_outlay",
            "productive_asset_purchases": "positive_outlay",
            "split_basis": "citations[FIELD].split_basis",
        },
        "data_quality": "partial" if issues or not rows else "complete",
        "missing_fields": sorted(missing),
        "quality_issues": issues,
        # Computed candidates, kept apart from the reported fields above.
        "derived_candidates": derived,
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
    originals: dict[str, float] = {}
    values: dict[str, Any] = {"source_fields": fields, "raw_values": originals}
    for name, candidates in _FIELDS[provider].items():
        for key in candidates:
            value = _safe_float(raw.get(key))
            if value is not None:
                fields[name] = key
                originals[name] = value
                if name in _PERCENT_POINTS.get(provider, set()):
                    value /= 100
                elif provider == "finnhub" and name == "enterprise_value":
                    value *= 1_000_000
                values[name] = value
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
                unit = "currency"
            metrics[name] = {
                "unit": unit,
                "source_field": key,
                "basis": _basis(row.source, key),
                "includes_nonrecurring": "unknown",
            }
            if name == "enterprise_value" and row.source == "finnhub":
                metrics[name]["source_unit"] = "millions"
            elif name in _PERCENT_POINTS.get(row.source, set()):
                metrics[name]["source_unit"] = "percentage_points"
    return {"metrics": metrics}
