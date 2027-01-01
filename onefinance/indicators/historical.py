"""Annual EDGAR inputs available at each settled scan date."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from math import prod
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance.core.errors import FinanceError
from onefinance.core.models import BalanceSheet, CorporateAction, IncomeStatement, PriceBar
from onefinance.core.quality import statement_quality
from onefinance.core.units import Statement, unit_matches
from onefinance.providers.edgar import reuse_statement_documents

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Row = dict[str, Any]

_FORMULAS = {
    "net_margin": "parent_net_income / revenue",
    "return_on_equity": "parent_net_income / average_parent_equity",
    "debt_to_equity": "total_debt / ending_parent_equity",
    "pe_ratio": "cutoff_close / diluted_eps",
}


def historical_rows(
    client: OneFinanceClient,
    symbol: str,
    dates: list[date],
    bars: list[PriceBar],
    fields: set[str],
    no_cache: bool,
) -> dict[date, Row]:
    prices = {b.date: b for b in bars}
    actions: list[CorporateAction] = []
    action_error = None
    if "pe_ratio" in fields:
        try:
            actions = client.get_corporate_actions(symbol, provider="yfinance", no_cache=no_cache)
        except FinanceError as exc:
            action_error = exc.effective_code
    with reuse_statement_documents():
        return {
            end: _snapshot(
                client, symbol, end, prices.get(end), actions, action_error, fields, no_cache
            )
            for end in dates
        }


def _snapshot(
    client: OneFinanceClient,
    symbol: str,
    end: date,
    bar: PriceBar | None,
    actions: list[CorporateAction],
    action_error: str | None,
    fields: set[str],
    no_cache: bool,
) -> Row:
    errors = {}
    cutoff = datetime.combine(end, time(16), ZoneInfo("America/New_York"))

    def fetch(kind: str) -> list[Statement]:
        try:
            rows = client.get_financials(
                symbol, kind, "annual", as_of=end, provider="edgar", no_cache=no_cache
            )
        except FinanceError as exc:
            errors[kind] = exc.effective_code
            return []
        return [
            r
            for r in rows
            if r.source == "edgar"
            and r.symbol == symbol
            and r.as_of == end
            and r.fiscal_date <= end
            and r.currency_confirmed
            and r.currency == "USD"
        ]

    income = (
        next(
            (
                r
                for r in fetch("income")
                if isinstance(r, IncomeStatement) and r.period_kind == "annual"
            ),
            None,
        )
        if fields - {"debt_to_equity"}
        else None
    )
    sheets = (
        {
            r.fiscal_date: r
            for r in fetch("balance")
            if isinstance(r, BalanceSheet) and r.period_kind == "instant"
        }
        if fields & {"return_on_equity", "debt_to_equity"}
        else {}
    )
    fiscal = income.fiscal_date if income else max(sheets, default=None)
    sheet = sheets.get(fiscal) if fiscal else None
    evidence: Row = {}
    values: Row = {k: None for k in sorted(fields)}
    exclusions: dict[str, str] = {}

    def fact(row: Statement | None, key: str, alias: str | None = None) -> float | None:
        if not row:
            return None
        ref = row.citations.get(key)
        value = getattr(row, key, None)
        if (
            not ref
            or value is None
            or ref.end != row.fiscal_date
            or not unit_matches(key, ref.unit, row.currency)
        ):
            return None
        if ref.accepted_at:
            if ref.accepted_at.tzinfo is None or ref.accepted_at > cutoff:
                return None
        elif not ref.filed or ref.filed >= end:
            return None
        if key == "total_equity" and ref.source_field != "StockholdersEquity":
            return None
        if key == "eps_diluted" and not ref.split_basis:
            return None
        evidence[alias or key] = dict(
            value=value,
            **ref.model_dump(
                mode="json",
                include={
                    "source_field",
                    "start",
                    "end",
                    "filed",
                    "accepted_at",
                    "accession",
                    "unit",
                    "split_basis",
                },
            ),
        )
        return float(value)

    if fields & {"net_margin", "return_on_equity"}:
        profit = fact(income, "net_income_attributable")
        if "net_margin" in fields:
            revenue = fact(income, "revenue")
            if profit is not None and revenue and revenue > 0:
                values["net_margin"] = profit / revenue
        if "return_on_equity" in fields and income and income.fiscal_start:
            opening = sheets.get(income.fiscal_start - timedelta(days=1))
            a = fact(opening, "total_equity", "opening_equity")
            b = fact(sheet, "total_equity")
            if profit is not None and a and b and min(a, b) > 0:
                values["return_on_equity"] = 2 * profit / (a + b)
    if "debt_to_equity" in fields and sheet:
        debt = fact(sheet, "total_debt")
        equity = fact(sheet, "total_equity")
        if sheet.total_debt is None:
            for candidate in statement_quality([sheet])["derived_candidates"]:
                if candidate["field"] == "total_debt" and all(
                    fact(sheet, k) is not None for k in candidate["inputs"]
                ):
                    debt = candidate["value"]
                    evidence["debt_formula"] = candidate["formula"]
                    break
        if debt is not None and debt >= 0 and equity and equity > 0:
            values["debt_to_equity"] = debt / equity
    if "pe_ratio" in fields:
        eps = fact(income, "eps_diluted")
        if action_error:
            errors["actions"] = action_error
        if not bar or bar.close <= 0:
            exclusions["pe_ratio"] = "missing_cutoff_close"
        elif not eps or eps <= 0:
            exclusions["pe_ratio"] = "missing_or_nonpositive_eps"
        elif (
            not actions
            or bar.split_adjusted is None
            or not income
            or any(a.symbol != symbol or a.source != "yfinance" for a in actions)
        ):
            exclusions["pe_ratio"] = "unknown_split_coverage"
        else:
            # Undo only mechanical post-cutoff price rescalings. Never reject a
            # historical stock just because it subsequently split.
            observed = bar.fetched_at.astimezone(cutoff.tzinfo).date()
            splits = [
                a
                for a in actions
                if a.action_type == "split"
                and income.fiscal_date < a.date
                and a.date <= (observed if bar.split_adjusted else end)
            ]
            if any(a.date <= end or not a.split_ratio or a.split_ratio <= 0 for a in splits):
                exclusions["pe_ratio"] = "split_basis_uncertain"
            else:
                factor = prod(a.split_ratio for a in splits if a.split_ratio)
                evidence["close"] = dict(
                    value=bar.close,
                    date=end.isoformat(),
                    source=bar.source,
                    split_adjusted=bar.split_adjusted,
                    post_cutoff_split_factor=factor,
                    cutoff_close=bar.close * factor,
                    split_source="yfinance",
                )
                values["pe_ratio"] = bar.close * factor / eps
    for k, v in values.items():
        if v is None:
            exclusions.setdefault(k, "missing_or_incompatible_filing_inputs")
    return dict(
        source="edgar",
        period="annual",
        as_of=end.isoformat(),
        fetched_at=min((r.fetched_at.isoformat() for r in (income, sheet) if r), default=None),
        fiscal_date=fiscal.isoformat() if fiscal else None,
        values=values,
        inputs=evidence,
        exclusions=exclusions,
        errors=errors,
        metadata=dict(
            metrics={
                k: dict(
                    basis="latest_available_FY",
                    formula=_FORMULAS[k],
                    unit="fraction" if k in {"net_margin", "return_on_equity"} else "multiple",
                )
                for k in values
            }
        ),
    )
