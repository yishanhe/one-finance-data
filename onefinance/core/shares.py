"""Annual dilution from dated EDGAR observations and separate split evidence."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    BalanceSheet,
    CorporateAction,
    FinanceModel,
    IncomeStatement,
    StatementCitation,
)
from onefinance.core.units import unit_matches

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class SharePeriod(FinanceModel):
    fiscal_start: date | None
    fiscal_date: date
    fiscal_year: int | None
    shares_outstanding_end: float | None
    shares_issued_end: float | None
    weighted_avg_shares_basic: float | None
    weighted_avg_shares_diluted: float | None
    incremental_diluted_shares: float | None
    dilution_pct: float | None
    share_activity: dict[str, float]
    splits: list[CorporateAction]
    net_income_common: float | None
    eps_basic: float | None
    eps_diluted: float | None
    eps_using_common: dict[str, float]
    warnings: list[str]
    citations: dict[str, StatementCitation]


class ShareBridge(FinanceModel):
    symbol: str
    periods: list[SharePeriod]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = self.errors or any(p.warnings for p in self.periods)
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def share_period(
    fy: IncomeStatement, sheet: BalanceSheet | None, actions: list[CorporateAction]
) -> SharePeriod:
    warnings = []
    refs = {
        k: v
        for k, v in fy.citations.items()
        if k.startswith(("weighted_avg_shares_", "eps_", "shares_")) or k == "net_income_common"
    }
    if sheet and sheet.fiscal_date == fy.fiscal_date and sheet.symbol == fy.symbol:
        refs.update({k: v for k, v in sheet.citations.items() if k.startswith("shares_")})
    else:
        sheet = None

    def compatible(*keys: str) -> bool:
        if any(
            k not in refs
            or not unit_matches(k, refs[k].unit, fy.currency)
            or refs[k].end != fy.fiscal_date
            for k in keys
        ):
            return False
        accessions = {refs[k].accession for k in keys}
        return (
            len(accessions) == 1
            and None not in accessions
            and all(
                refs[k].split_basis == refs[k].accession for k in keys if k != "net_income_common"
            )
        )

    basic, diluted = fy.weighted_avg_shares_basic, fy.weighted_avg_shares_diluted
    delta = pct = None
    if (
        basic is None
        or diluted is None
        or basic <= 0
        or diluted < basic
        or not compatible("weighted_avg_shares_basic", "weighted_avg_shares_diluted")
    ):
        warnings.append("incompatible_weighted_shares")
    else:
        delta = diluted - basic
        pct = 100 * delta / basic
    checks = {}
    for kind, shares, eps in (("basic", basic, fy.eps_basic), ("diluted", diluted, fy.eps_diluted)):
        if (
            not shares
            or shares <= 0
            or fy.net_income_common is None
            or eps is None
            or not fy.currency_confirmed
            or not compatible("net_income_common", f"eps_{kind}", f"weighted_avg_shares_{kind}")
        ):
            warnings.append(f"{kind}_eps_check_unavailable")
            continue
        checks[kind] = fy.net_income_common / shares
        if abs(checks[kind] - eps) > 0.005 + 1e-9:
            warnings.append(f"possible_{kind}_numerator_adjustment_or_rounding")
    if not sheet or sheet.shares_outstanding_end is None:
        warnings.append("missing_ending_shares")
    if not fy.fiscal_start:
        warnings.append("unknown_split_window")
    splits = [
        a
        for a in actions
        if a.symbol == fy.symbol
        and a.action_type == "split"
        and fy.fiscal_start
        and fy.fiscal_start <= a.date <= fy.fiscal_date
    ]
    if splits:
        warnings.append("split_in_period")
    activity = {
        k: float(getattr(fy, k))
        for k in fy.citations
        if k.startswith("shares_")
        and getattr(fy, k, None) is not None
        and unit_matches(k, refs[k].unit, fy.currency)
    }
    if any(not compatible(k, "weighted_avg_shares_basic") for k in activity):
        warnings.append("share_activity_split_basis_unconfirmed")
    if (
        sheet
        and sheet.shares_outstanding_end is not None
        and not compatible("shares_outstanding_end", "weighted_avg_shares_basic")
    ):
        warnings.append("ending_share_split_basis_unconfirmed")
    if not activity:
        warnings.append("missing_share_activity")
    return SharePeriod(
        fiscal_start=fy.fiscal_start,
        fiscal_date=fy.fiscal_date,
        fiscal_year=fy.fiscal_year,
        shares_outstanding_end=sheet.shares_outstanding_end if sheet else None,
        shares_issued_end=sheet.shares_issued_end if sheet else None,
        weighted_avg_shares_basic=basic,
        weighted_avg_shares_diluted=diluted,
        incremental_diluted_shares=delta,
        dilution_pct=pct,
        share_activity=activity,
        splits=splits,
        net_income_common=fy.net_income_common,
        eps_basic=fy.eps_basic,
        eps_diluted=fy.eps_diluted,
        eps_using_common=checks,
        warnings=warnings,
        citations=refs,
    )


def build_shares(client: OneFinanceClient, symbol: str, limit: int, no_cache: bool) -> ShareBridge:
    symbol = normalize_symbol(symbol)
    if not 1 <= limit <= 20:
        raise InvalidArgumentError("Choose 1–20 annual periods.")
    income = [
        r
        for r in client.get_financials(
            symbol, "income", "annual", provider="edgar", no_cache=no_cache
        )
        if isinstance(r, IncomeStatement) and r.period_kind == "annual"
    ][:limit]
    if not income:
        raise InsufficientDataError("No regular annual income statements.")
    errors = {}
    try:
        sheets = {
            r.fiscal_date: r
            for r in client.get_financials(
                symbol, "balance", "annual", provider="edgar", no_cache=no_cache
            )
            if isinstance(r, BalanceSheet)
        }
    except FinanceError as exc:
        sheets = {}
        errors["balance"] = exc.effective_code
    try:
        actions = client.get_corporate_actions(symbol, no_cache=no_cache)
        if not actions:
            errors["actions"] = "NO_COVERAGE"
    except FinanceError as exc:
        actions = []
        errors["actions"] = exc.effective_code
    inputs: list[Any] = [
        *income,
        *(sheets[r.fiscal_date] for r in income if r.fiscal_date in sheets),
        *actions,
    ]
    return ShareBridge(
        symbol=symbol,
        periods=[share_period(row, sheets.get(row.fiscal_date), actions) for row in income],
        errors=errors,
        sources=sorted({r.source for r in inputs}),
        fetched_at=min(r.fetched_at for r in inputs),
    )
