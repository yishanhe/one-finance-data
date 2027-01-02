"""Annual EDGAR inputs available at each settled scan date."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from math import prod
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance.core.errors import FinanceError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    CorporateAction,
    IncomeStatement,
    PriceBar,
)
from onefinance.core.quality import statement_quality
from onefinance.core.units import Statement, foreign_filing, unit_matches
from onefinance.providers.edgar import reuse_statement_documents

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Row = dict[str, Any]

_EV_FIELDS = {"ev_to_sales", "ev_to_ebitda"}
_CAP_FIELDS = {"pb_ratio", "price_to_sales", "fcf_yield"} | _EV_FIELDS
_PRICE_FIELDS = _CAP_FIELDS | {"pe_ratio"}

# Total-debt assemblies from dated balance facts, in preference order.
# Live check 2027-01-02 (MSFT/AAPL/KO/CAT/NVDA/PEP/COST/ADBE): none tags
# DebtLongtermAndShorttermCombinedAmount. Each formula names non-overlapping
# lines only; ShortTermBorrowings may include CommercialPaper, DebtCurrent
# and LongTermDebt include current maturities, and the lease-inclusive total
# is labeled as such instead of passing as pure debt. A formula applies only
# when every input is a dated, cited fact; an untagged line is unknown, so
# e.g. MSFT FY2026 (no CommercialPaper fact that year) has no debt total.
_DEBT_FORMULAS: list[tuple[str, tuple[tuple[str, int], ...], bool]] = [
    ("total_debt", (("total_debt", 1),), False),
    ("current_debt + noncurrent_debt", (("current_debt", 1), ("noncurrent_debt", 1)), False),
    (
        "short_term_borrowings + long_term_debt",
        (("short_term_borrowings", 1), ("long_term_debt", 1)),
        False,
    ),
    (
        "commercial_paper + other_short_term_borrowings + long_term_debt",
        (
            ("commercial_paper", 1),
            ("other_short_term_borrowings", 1),
            ("long_term_debt", 1),
        ),
        False,
    ),
    (
        "commercial_paper + long_term_debt",
        (("commercial_paper", 1), ("long_term_debt", 1)),
        False,
    ),
    (
        "other_short_term_borrowings + long_term_debt",
        (("other_short_term_borrowings", 1), ("long_term_debt", 1)),
        False,
    ),
    (
        "current_debt + long_term_debt - current_maturities",
        (("current_debt", 1), ("long_term_debt", 1), ("current_maturities", -1)),
        False,
    ),
    # CAT tags ShortTermBorrowings (including current maturities) and
    # LongTermDebtNoncurrent only; guarded below on current_maturities
    # being untagged so the current portion cannot be double-counted.
    (
        "short_term_borrowings + noncurrent_debt",
        (("short_term_borrowings", 1), ("noncurrent_debt", 1)),
        False,
    ),
    (
        "long_term_debt_and_leases_incl_current + commercial_paper + other_short_term_borrowings",
        (
            ("long_term_debt_and_leases_incl_current", 1),
            ("commercial_paper", 1),
            ("other_short_term_borrowings", 1),
        ),
        True,
    ),
    (
        "long_term_debt_and_leases_incl_current + commercial_paper",
        (("long_term_debt_and_leases_incl_current", 1), ("commercial_paper", 1)),
        True,
    ),
    (
        "long_term_debt_and_leases_incl_current + other_short_term_borrowings",
        (("long_term_debt_and_leases_incl_current", 1), ("other_short_term_borrowings", 1)),
        True,
    ),
    (
        "long_term_debt_and_leases_incl_current + short_term_borrowings",
        (("long_term_debt_and_leases_incl_current", 1), ("short_term_borrowings", 1)),
        True,
    ),
]

_FORMULAS = {
    "pb_ratio": "cutoff_close * ending_shares / parent_equity",
    "price_to_sales": "cutoff_close * ending_shares / revenue",
    "fcf_yield": "(operating_cash_flow - capex) / (cutoff_close * ending_shares)",
    "net_margin": "parent_net_income / revenue",
    "return_on_equity": "parent_net_income / average_parent_equity",
    "debt_to_equity": "total_debt / ending_parent_equity",
    "pe_ratio": "cutoff_close / diluted_eps",
    "ev_to_sales": "enterprise_value / revenue",
    "ev_to_ebitda": "enterprise_value / (operating_income + depreciation_and_amortization)",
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
    if fields & _PRICE_FIELDS:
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
        if fields & ({"return_on_equity", "debt_to_equity"} | _CAP_FIELDS)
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
        if key == "total_equity" and ref.source_field not in {
            "StockholdersEquity",
            "EquityAttributableToOwnersOfParent",
        }:
            return None
        if key in {"eps_diluted", "shares_outstanding_end"} and not ref.split_basis:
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
            if (
                profit is not None
                and a
                and b
                and min(a, b) > 0
                and opening
                and sheet
                and opening.currency == sheet.currency == income.currency
            ):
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
    if fields & _PRICE_FIELDS:
        eps = fact(income, "eps_diluted")
        if action_error:
            errors["actions"] = action_error
        close, reason = cutoff_close(
            symbol, end, bar, actions, income.fiscal_date if income else None, evidence
        )
        # The listed security can be an ADS even when the filing uses USD.
        if any(r and r.currency != "USD" for r in (income, sheet)):
            close, reason = None, "fx_conversion_required"
        elif any(r and foreign_filing(r) for r in (income, sheet)):
            close, reason = None, "listing_conversion_required"
        if close is None:
            exclusions.update({k: reason for k in fields & _PRICE_FIELDS})
        else:
            if "pe_ratio" in fields:
                if eps and eps > 0:
                    values["pe_ratio"] = close / eps
                else:
                    exclusions["pe_ratio"] = "missing_or_nonpositive_eps"
            shares = fact(sheet, "shares_outstanding_end") if fields & _CAP_FIELDS else None
            if fields & _EV_FIELDS and not (shares and shares > 0):
                evidence["enterprise_value"] = dict(
                    value=None, missing=["market_cap"], components={}
                )
                exclusions.update({k: "missing_ev_components" for k in fields & _EV_FIELDS})
            if shares and shares > 0:
                cap = shares * close
                for metric, row, key in (
                    ("pb_ratio", sheet, "total_equity"),
                    ("price_to_sales", income, "revenue"),
                ):
                    if metric in fields:
                        denominator = fact(row, key)
                        if denominator and denominator > 0:
                            values[metric] = cap / denominator
                flow = None
                if fields & {"fcf_yield", "ev_to_ebitda"} and income and income.fiscal_start:
                    flow = next(
                        (
                            r
                            for r in fetch("cashflow")
                            if isinstance(r, CashFlow)
                            and r.period_kind == "annual"
                            and r.fiscal_date == fiscal
                            and r.currency == income.currency
                            and r.fiscal_start == income.fiscal_start
                        ),
                        None,
                    )
                if "fcf_yield" in fields:
                    cfo = fact(flow, "operating_cash_flow")
                    capex = fact(flow, "capital_expenditure")
                    if cfo is not None and capex is not None and capex >= 0:
                        values["fcf_yield"] = (cfo - capex) / cap
                if fields & _EV_FIELDS:
                    _enterprise_value(
                        fields, values, exclusions, evidence, fact, sheet, income, flow, cap
                    )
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
                    unit="fraction"
                    if k in {"net_margin", "return_on_equity", "fcf_yield"}
                    else "multiple",
                )
                for k in values
            }
        ),
    )


def _enterprise_value(
    fields: set[str],
    values: Row,
    exclusions: dict[str, str],
    evidence: Row,
    fact: Any,
    sheet: BalanceSheet | None,
    income: IncomeStatement | None,
    flow: CashFlow | None,
    cap: float,
) -> None:
    """EV from dated facts only; every component must be supported.

    Debt uses the first applicable assembly in ``_DEBT_FORMULAS``.
    Preferred equity is the tagged amount (an explicit zero counts), or
    zero when preferred shares outstanding are tagged zero; untagged is
    unknown, never zero. Minority interest is the tagged amount, or zero
    when assets less liabilities and parent equity leave no room for it
    within the stated tolerance; a nonzero residual is disclosed, not
    booked as minority interest. Cash is cash and equivalents only,
    matching ``get_enterprise_value``; short-term investments stay in EV.
    """
    components: Row = {"market_cap": cap}
    missing: list[str] = []

    debt = None
    for name, terms, lease_inclusive in _DEBT_FORMULAS:
        if name == "short_term_borrowings + noncurrent_debt" and (
            fact(sheet, "current_maturities") is not None
        ):
            continue
        parts = [(key, sign, fact(sheet, key)) for key, sign in terms]
        if any(v is None or v < 0 for _, _, v in parts):
            continue
        total = sum(sign * v for _, sign, v in parts if v is not None)
        if total < 0:
            continue
        debt = total
        components["debt"] = debt
        components["debt_formula"] = name
        components["debt_includes_finance_leases"] = lease_inclusive
        break
    if debt is None:
        missing.append("debt")

    preferred = fact(sheet, "preferred_equity")
    if preferred is not None and preferred >= 0:
        components["preferred_equity"] = preferred
        components["preferred_basis"] = "tagged_amount"
    elif fact(sheet, "shares_preferred_outstanding") == 0:
        preferred = 0.0
        components["preferred_equity"] = preferred
        components["preferred_basis"] = "preferred_shares_outstanding_zero"
    else:
        preferred = None
        missing.append("preferred_equity")

    minority = fact(sheet, "minority_interest")
    if minority is not None:
        components["minority_interest"] = minority
        components["minority_basis"] = "tagged_amount"
    else:
        assets = fact(sheet, "total_assets")
        liabilities = fact(sheet, "total_liabilities")
        parent = fact(sheet, "total_equity")
        residual = (
            assets - liabilities - parent
            if assets is not None and liabilities is not None and parent is not None
            else None
        )
        tolerance = max(2_000_000.0, 0.0005 * assets) if assets else None
        components["minority_zero_test"] = dict(residual=residual, tolerance=tolerance)
        if residual is not None and tolerance is not None and abs(residual) <= tolerance:
            minority = 0.0
            components["minority_interest"] = minority
            components["minority_basis"] = "assets_less_liabilities_and_parent_equity"
        else:
            minority = None
            missing.append("minority_interest")

    cash = fact(sheet, "cash_and_equivalents")
    if cash is not None and cash >= 0:
        components["cash"] = cash
    else:
        cash = None
        missing.append("cash")

    ev = None
    if not missing and debt is not None and preferred is not None and minority is not None:
        ev = cap + debt + preferred + minority - (cash or 0.0)
    evidence["enterprise_value"] = dict(
        value=ev,
        formula="market_cap + debt + preferred_equity + minority_interest - cash",
        components=components,
        missing=missing,
    )
    if ev is None:
        exclusions.update({k: "missing_ev_components" for k in fields & _EV_FIELDS})
        return
    if "ev_to_sales" in fields:
        revenue = fact(income, "revenue")
        if revenue and revenue > 0:
            values["ev_to_sales"] = ev / revenue
            evidence["enterprise_value"]["revenue"] = revenue
        else:
            exclusions["ev_to_sales"] = "missing_or_nonpositive_revenue"
    if "ev_to_ebitda" in fields:
        operating = fact(income, "operating_income")
        combined = fact(flow, "depreciation_and_amortization")
        if combined is not None and combined >= 0:
            da, da_formula = combined, "depreciation_and_amortization"
        else:
            depreciation = fact(flow, "depreciation")
            amortization = fact(flow, "intangible_amortization")
            if (
                depreciation is not None
                and amortization is not None
                and depreciation >= 0
                and amortization >= 0
            ):
                da = depreciation + amortization
                da_formula = "depreciation + intangible_amortization"
            else:
                da, da_formula = None, None
        ebitda = operating + da if operating is not None and da is not None else None
        evidence["enterprise_value"]["ebitda"] = ebitda
        evidence["enterprise_value"]["ebitda_formula"] = (
            f"operating_income + {da_formula}" if da_formula else None
        )
        if ebitda and ebitda > 0:
            values["ev_to_ebitda"] = ev / ebitda
        else:
            exclusions["ev_to_ebitda"] = "missing_or_nonpositive_ebitda"


def cutoff_close(
    symbol: str,
    end: date,
    bar: PriceBar | None,
    actions: list[CorporateAction],
    basis: date | None,
    evidence: Row,
) -> tuple[float | None, str]:
    """Restore the nominal cutoff close while rejecting intervening splits."""
    if not bar or bar.date != end or bar.symbol != symbol or bar.close <= 0:
        return None, "missing_cutoff_close"
    if not basis:
        return None, "missing_denominator_period"
    if (
        not actions
        or bar.split_adjusted is None
        or any(a.symbol != symbol or a.source != "yfinance" for a in actions)
    ):
        return None, "unknown_split_coverage"
    observed = bar.fetched_at.astimezone(ZoneInfo("America/New_York")).date()
    splits = [
        a
        for a in actions
        if a.action_type == "split" and basis < a.date <= (observed if bar.split_adjusted else end)
    ]
    if any(a.date <= end or not a.split_ratio or a.split_ratio <= 0 for a in splits):
        return None, "split_basis_uncertain"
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
    return bar.close * factor, ""
