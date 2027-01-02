"""Sector-specific valuation for banks, REITs and software issuers.

One generic multiple does not fit these sectors, so each classification
gets its own measures and every other measure is returned explicitly as
``unsuitable`` with a reason instead of being forced onto the issuer:

- bank: price to tangible book, tangible book per share, ROE and return
  on tangible common equity. Enterprise value is unsuitable because debt
  is a bank's raw material, not a financing choice to add back.
- REIT: FFO, price to FFO, AFFO and NAV per share. Book value is
  depreciated historical cost, so price to tangible book is unsuitable.
- software: EV/sales, revenue growth, operating margin and their
  Rule-of-40-style sum. Tangible book excludes the intangible assets
  that carry software value.

Classification comes from the caller when supplied, else from the
profile sector/industry, and its source is always stated. Components a
provider does not report stay missing: they are listed in ``missing``
and the formula says they were not deducted, never silently zero.
FFO gains on sale, AFFO recurring capex and NAV asset values are not
reported by any configured provider (live check 2027-01-02: EDGAR and
Yahoo statements carry net income and total D&A only), so they arrive
as caller inputs with their source and definition preserved verbatim;
without them AFFO and NAV are ``unavailable``, not approximated from
total capex or book value.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    Currency,
    FinanceModel,
    IncomeStatement,
    Quote,
)
from onefinance.core.valuation import EnterpriseValue

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Classification = Literal["bank", "reit", "software", "other"]
type Status = Literal["ok", "partial", "unavailable", "unsuitable"]

CLASSIFICATIONS: tuple[str, ...] = ("bank", "reit", "software", "other")

# Metric name -> classification it belongs to, in report order.
_METRICS: dict[str, Classification] = {
    "price_to_tangible_book": "bank",
    "tangible_book_per_share": "bank",
    "return_on_equity": "bank",
    "return_on_tangible_common_equity": "bank",
    "ffo": "reit",
    "ffo_per_share": "reit",
    "price_to_ffo": "reit",
    "affo": "reit",
    "price_to_affo": "reit",
    "nav_per_share": "reit",
    "price_to_nav": "reit",
    "ev_to_sales": "software",
    "revenue_growth": "software",
    "operating_margin": "software",
    "rule_of_40": "software",
}

_UNSUITABLE: dict[str, str] = {
    "price_to_tangible_book": "tangible book is a bank measure; it excludes the "
    "intangible assets and depreciated-cost real estate other sectors are valued on",
    "tangible_book_per_share": "tangible book is a bank measure; it excludes the "
    "intangible assets and depreciated-cost real estate other sectors are valued on",
    "return_on_equity": "ROE against book equity is the bank return measure; "
    "leverage and buybacks make it non-comparable for this classification",
    "return_on_tangible_common_equity": "tangible common equity is a bank capital measure",
    "ffo": "FFO adds back real-estate depreciation; it is a REIT measure",
    "ffo_per_share": "FFO adds back real-estate depreciation; it is a REIT measure",
    "price_to_ffo": "price to FFO is a REIT measure",
    "affo": "AFFO deducts recurring real-estate capex; it is a REIT measure",
    "price_to_affo": "price to AFFO is a REIT measure",
    "nav_per_share": "NAV marks real-estate assets to market; it is a REIT measure",
    "price_to_nav": "price to NAV is a REIT measure",
    "ev_to_sales": "EV/sales is the software measure here; bank debt is raw "
    "material and REIT leverage is part of the equity claim, so EV is not "
    "added back for those classifications",
    "revenue_growth": "growth plus margin is the software framing in this report",
    "operating_margin": "growth plus margin is the software framing in this report",
    "rule_of_40": "the Rule-of-40 sum is a software framing",
}


class FfoAdjustments(FinanceModel):
    """Caller FFO adjustments no provider reports, definition verbatim."""

    gains_on_sale: Finite | None = None
    impairments: Finite | None = None
    as_of: AwareDatetime | None = None
    source: Label
    definition: Label


class AffoAdjustments(FinanceModel):
    """Caller recurring capex; total capex is never a substitute."""

    recurring_capex: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    straight_line_rent: Finite | None = None
    as_of: AwareDatetime | None = None
    source: Label
    definition: Label


class NavAssumptions(FinanceModel):
    """Caller NAV: market value of assets less liabilities and senior claims."""

    asset_value: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    other_assets: Finite | None = None
    liabilities: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    preferred_equity: Finite | None = None
    minority_interest: Finite | None = None
    shares: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    currency: Currency
    as_of: AwareDatetime
    source: Label
    definition: Label


class SectorValuationInputs(FinanceModel):
    ffo: FfoAdjustments | None = None
    affo: AffoAdjustments | None = None
    nav: NavAssumptions | None = None


class SectorMetric(FinanceModel):
    name: str
    status: Status
    value: float | None
    unit: str | None  # "x", "percent", "points" or a currency code.
    formula: str
    inputs: dict[str, float]
    missing: list[str]
    reason: str | None
    period: str | None
    source: str | None
    definition: str | None


class SectorValuation(FinanceModel):
    symbol: str
    classification: Classification
    classification_source: Literal["caller", "profile", "unknown"]
    profile_sector: str | None
    profile_industry: str | None
    currency: str | None
    price: float | None
    price_source: str | None
    market_cap: float | None
    market_cap_source: str | None
    shares: float | None
    shares_source: str | None
    balance_date: date | None
    balance_source: str | None
    metrics: list[SectorMetric]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        applicable = [m for m in self.metrics if m.status != "unsuitable"]
        return dict(
            sources=sorted({m.source for m in applicable if m.source}),
            classification=self.classification,
            classification_source=self.classification_source,
            data_quality="complete"
            if applicable and all(m.status == "ok" for m in applicable) and not self.errors
            else "partial",
        )


def classify(profile: CompanyInfo | None) -> Classification:
    """Map a profile sector/industry to a sector-valuation classification."""
    industry = (profile.industry or "").lower() if profile else ""
    sector = (profile.sector or "").lower() if profile else ""
    if "bank" in industry:
        return "bank"
    if "reit" in industry:
        return "reit"
    if "software" in industry:
        return "software"
    if sector == "real estate" and "real estate" in industry:
        # A real-estate operating company is not a REIT; FFO/NAV framing
        # stays unsuitable unless the caller classifies it as one.
        return "other"
    return "other"


def _metric(
    name: str,
    status: Status,
    value: float | None,
    unit: str | None,
    formula: str,
    *,
    inputs: dict[str, float] | None = None,
    missing: list[str] | None = None,
    reason: str | None = None,
    period: str | None = None,
    source: str | None = None,
    definition: str | None = None,
) -> SectorMetric:
    return SectorMetric(
        name=name,
        status=status,
        value=value,
        unit=unit,
        formula=formula,
        inputs=inputs or {},
        missing=missing or [],
        reason=reason,
        period=period,
        source=source,
        definition=definition,
    )


def _unsuitable(name: str, classification: Classification) -> SectorMetric:
    return _metric(
        name,
        "unsuitable",
        None,
        None,
        "not computed for this classification",
        reason=f"classified as {classification}: {_UNSUITABLE[name]}",
    )


def _tangible_common_equity(
    balance: BalanceSheet,
) -> tuple[float | None, dict[str, float], list[str]]:
    """Equity less preferred, goodwill and intangibles from one sheet.

    A component the sheet does not report is listed as missing and not
    deducted; it is never treated as zero.
    """
    if balance.total_equity is None:
        return None, {}, ["total_equity"]
    inputs: dict[str, float] = {"total_equity": balance.total_equity}
    missing: list[str] = []
    value = balance.total_equity
    for field in ("preferred_equity", "goodwill"):
        amount = getattr(balance, field)
        if amount is None:
            missing.append(field)
        else:
            inputs[field] = amount
            value -= amount
    if balance.intangible_assets is not None:
        inputs["intangible_assets"] = balance.intangible_assets
        value -= balance.intangible_assets
    elif balance.finite_lived_intangibles is not None:
        inputs["finite_lived_intangibles"] = balance.finite_lived_intangibles
        value -= balance.finite_lived_intangibles
        missing.append("intangible_assets_total")
    else:
        missing.append("intangible_assets")
    return value, inputs, missing


def _common_income(income: IncomeStatement) -> tuple[float | None, str | None]:
    if income.net_income_common is not None:
        return income.net_income_common, "net_income_common"
    if income.net_income_attributable is not None and income.preferred_dividends is not None:
        return (
            income.net_income_attributable - income.preferred_dividends,
            "net_income_attributable - preferred_dividends",
        )
    if income.net_income is not None:
        return income.net_income, "net_income"
    return None, None


def _period(row: IncomeStatement | CashFlow) -> str:
    basis = row.period_kind if row.period_kind in ("ltm", "annual") else row.period
    return f"{basis} ending {row.fiscal_date.isoformat()}"


def _equity_at(
    rows: list[BalanceSheet], when: date, *, tangible: bool
) -> tuple[float | None, list[str]]:
    """Equity (or tangible common equity) on the sheet dated *when*."""
    for row in rows:
        if row.fiscal_date == when:
            if tangible:
                value, _, missing = _tangible_common_equity(row)
                return value, missing
            return row.total_equity, [] if row.total_equity is not None else ["total_equity"]
    return None, ["balance_sheet_at_period_end"]


def _average_equity(
    rows: list[BalanceSheet], end: date, *, tangible: bool
) -> tuple[float | None, str, list[str]]:
    """Average of period-end and prior-year equity, else ending only."""
    ending, missing = _equity_at(rows, end, tangible=tangible)
    if ending is None:
        # Fall back to the latest sheet on or before the period end.
        dated = [r for r in rows if r.fiscal_date <= end]
        if dated:
            ending, missing = _equity_at(
                dated, max(r.fiscal_date for r in dated), tangible=tangible
            )
            missing = [*missing, "balance_sheet_at_period_end"]
    if ending is None:
        return None, "unavailable", missing
    prior_dates = [r.fiscal_date for r in rows if 350 <= (end - r.fiscal_date).days <= 380]
    if prior_dates:
        prior, prior_missing = _equity_at(rows, max(prior_dates), tangible=tangible)
        if prior is not None:
            return (ending + prior) / 2, "average", sorted({*missing, *prior_missing})
    return ending, "ending", [*missing, "prior_year_equity"]


class _Bundle:
    """Loaded inputs for one report; a failed part stays None with its error."""

    def __init__(self) -> None:
        self.profile: CompanyInfo | None = None
        self.quote: Quote | None = None
        self.balance_rows: list[BalanceSheet] = []
        self.balance_annual: list[BalanceSheet] = []
        self.income_ltm: IncomeStatement | None = None
        self.income_annual: list[IncomeStatement] = []
        self.cashflow_ltm: CashFlow | None = None
        self.cashflow_annual: list[CashFlow] = []
        self.ev: EnterpriseValue | None = None
        self.errors: dict[str, str] = {}
        self.fetched: list[datetime] = []

    @property
    def balance(self) -> BalanceSheet | None:
        return self.balance_rows[0] if self.balance_rows else None

    def income(self) -> IncomeStatement | None:
        if self.income_ltm is not None and (
            self.income_ltm.revenue is not None or self.income_ltm.net_income is not None
        ):
            return self.income_ltm
        return self.income_annual[0] if self.income_annual else self.income_ltm

    def cashflow(self, income: IncomeStatement | None) -> CashFlow | None:
        """Cash flow on the same basis as the chosen income row when possible."""
        if income is not None and income.period_kind == "ltm" and self.cashflow_ltm is not None:
            return self.cashflow_ltm
        if self.cashflow_annual:
            return self.cashflow_annual[0]
        return self.cashflow_ltm


def _load_balance(client: OneFinanceClient, symbol: str, no_cache: bool, bundle: _Bundle) -> None:
    """Keep the single quarterly sheet with the most valuation components.

    Components are never spliced across providers or dates; the chosen
    sheet's source and date are reported and its gaps stay missing.
    """
    candidates: list[list[BalanceSheet]] = []
    providers: list[str | None] = [None]
    if "yfinance" in client.providers.candidates("financials"):
        providers.append("yfinance")
    for provider in providers:
        try:
            rows = client.get_financials(
                symbol, "balance", "quarterly", provider=provider, no_cache=no_cache
            )
        except FinanceError as exc:
            bundle.errors[f"balance:{provider or 'routed'}"] = exc.effective_code
            continue
        sheets = [r for r in rows if isinstance(r, BalanceSheet)]
        if sheets:
            candidates.append(sheets)

    def score(rows: list[BalanceSheet]) -> tuple[int, date]:
        row = rows[0]
        present = sum(
            getattr(row, field) is not None
            for field in (
                "total_equity",
                "goodwill",
                "preferred_equity",
                "minority_interest",
                "shares_outstanding_end",
                "total_debt",
                "cash_and_equivalents",
            )
        ) + (row.intangible_assets is not None or row.finite_lived_intangibles is not None)
        return present, row.fiscal_date

    if candidates:
        bundle.balance_rows = max(candidates, key=score)
        bundle.fetched.append(bundle.balance_rows[0].fetched_at)
    try:
        rows = client.get_financials(symbol, "balance", "annual", no_cache=no_cache)
        bundle.balance_annual = [r for r in rows if isinstance(r, BalanceSheet)]
    except FinanceError as exc:
        bundle.errors["balance_annual"] = exc.effective_code


def _load_flows(
    client: OneFinanceClient, symbol: str, no_cache: bool, bundle: _Bundle, *, cashflow: bool
) -> None:
    jobs: list[tuple[str, str, str]] = [
        ("income_ltm", "income", "ltm"),
        ("income_annual", "income", "annual"),
    ]
    if cashflow:
        jobs += [("cashflow_ltm", "cashflow", "ltm"), ("cashflow_annual", "cashflow", "annual")]
    for name, statement, period in jobs:
        try:
            rows = client.get_financials(symbol, statement, period, no_cache=no_cache)
        except FinanceError as exc:
            bundle.errors[name] = exc.effective_code
            continue
        if not rows:
            continue
        bundle.fetched.append(rows[0].fetched_at)
        if name == "income_ltm" and isinstance(rows[0], IncomeStatement):
            bundle.income_ltm = rows[0]
        elif name == "income_annual":
            bundle.income_annual = [r for r in rows if isinstance(r, IncomeStatement)]
        elif name == "cashflow_ltm" and isinstance(rows[0], CashFlow):
            bundle.cashflow_ltm = rows[0]
        elif name == "cashflow_annual":
            bundle.cashflow_annual = [r for r in rows if isinstance(r, CashFlow)]


def _bank_metrics(
    bundle: _Bundle, market_cap: float | None, shares: float | None, currency: str | None
) -> dict[str, SectorMetric]:
    out: dict[str, SectorMetric] = {}
    balance = bundle.balance
    income = bundle.income()
    tbv: float | None = None
    tbv_missing: list[str] = ["balance_sheet"]
    tbv_inputs: dict[str, float] = {}
    if balance is not None:
        tbv, tbv_inputs, tbv_missing = _tangible_common_equity(balance)
        if currency and balance.currency != currency:
            tbv, tbv_missing = None, ["currency_match"]
    formula = (
        "total_equity - preferred_equity - goodwill - intangible_assets; "
        "components not reported are listed in missing and not deducted"
    )
    period = f"balance {balance.fiscal_date.isoformat()}" if balance else None
    source = balance.source if balance else None
    if tbv is None:
        for name in ("price_to_tangible_book", "tangible_book_per_share"):
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                formula,
                inputs=tbv_inputs,
                missing=tbv_missing,
                reason="tangible common equity cannot be built from the reported sheet",
                period=period,
                source=source,
            )
    else:
        status: Status = "partial" if tbv_missing else "ok"
        if shares:
            out["tangible_book_per_share"] = _metric(
                "tangible_book_per_share",
                status,
                tbv / shares,
                currency,
                f"({formula}) / shares",
                inputs={**tbv_inputs, "tangible_common_equity": tbv, "shares": shares},
                missing=tbv_missing,
                period=period,
                source=source,
            )
        else:
            out["tangible_book_per_share"] = _metric(
                "tangible_book_per_share",
                "unavailable",
                None,
                None,
                formula,
                inputs={**tbv_inputs, "tangible_common_equity": tbv},
                missing=[*tbv_missing, "shares"],
                reason="no share count from the balance sheet, profile or market cap",
                period=period,
                source=source,
            )
        if market_cap is not None and tbv > 0:
            out["price_to_tangible_book"] = _metric(
                "price_to_tangible_book",
                status,
                market_cap / tbv,
                "x",
                f"market_cap / ({formula})",
                inputs={**tbv_inputs, "tangible_common_equity": tbv, "market_cap": market_cap},
                missing=tbv_missing,
                period=period,
                source=source,
            )
        else:
            out["price_to_tangible_book"] = _metric(
                "price_to_tangible_book",
                "unavailable",
                None,
                None,
                formula,
                inputs={**tbv_inputs, "tangible_common_equity": tbv},
                missing=[*tbv_missing, *(["market_cap"] if market_cap is None else [])],
                reason="non-positive tangible common equity" if tbv <= 0 else "no market cap",
                period=period,
                source=source,
            )
    # ROE and ROTCE share the income row; only the denominator differs.
    rows = (
        bundle.balance_annual
        if income is not None and income.period_kind == "annual"
        else bundle.balance_rows
    )
    if not rows:
        rows = bundle.balance_rows or bundle.balance_annual
    for name, tangible in (
        ("return_on_equity", False),
        ("return_on_tangible_common_equity", True),
    ):
        denom_label = "tangible common equity" if tangible else "total_equity"
        base_formula = f"net income to common / {denom_label}"
        if income is None:
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                base_formula,
                missing=["income_statement"],
                reason="no income statement available",
            )
            continue
        earnings, earnings_label = _common_income(income)
        if earnings is None or earnings_label is None:
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                base_formula,
                missing=["net_income"],
                reason="income statement reports no net income",
                period=_period(income),
                source=income.source,
            )
            continue
        average, basis, missing = _average_equity(rows, income.fiscal_date, tangible=tangible)
        if average is None or average <= 0:
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                base_formula,
                inputs={"net_income_common": earnings},
                missing=missing,
                reason="non-positive or unknown equity denominator",
                period=_period(income),
                source=income.source,
            )
            continue
        out[name] = _metric(
            name,
            "partial" if missing or earnings_label == "net_income" else "ok",
            earnings / average * 100,
            "percent",
            f"{earnings_label} / {basis} {denom_label} * 100",
            inputs={
                "net_income_common": earnings,
                f"{basis}_{denom_label.replace(' ', '_')}": average,
            },
            missing=missing,
            period=_period(income),
            source=income.source,
        )
    return out


def _depreciation(cashflow: CashFlow | None) -> tuple[float | None, dict[str, float]]:
    """Reported D&A: combined tag, or depreciation plus intangible amortization."""
    if cashflow is None:
        return None, {}
    if cashflow.depreciation_and_amortization is not None:
        return cashflow.depreciation_and_amortization, {
            "depreciation_and_amortization": cashflow.depreciation_and_amortization
        }
    if cashflow.depreciation is not None and cashflow.intangible_amortization is not None:
        return cashflow.depreciation + cashflow.intangible_amortization, {
            "depreciation": cashflow.depreciation,
            "intangible_amortization": cashflow.intangible_amortization,
        }
    return None, {}


def _reit_metrics(
    bundle: _Bundle,
    inputs: SectorValuationInputs,
    market_cap: float | None,
    price: float | None,
    shares: float | None,
    currency: str | None,
) -> dict[str, SectorMetric]:
    out: dict[str, SectorMetric] = {}
    # Prefer an LTM pair, but fall back to the annual pair when the LTM
    # cash flow does not report D&A (live 2027-01-02: AMT tags quarterly
    # intangible amortization only, annual depreciation plus amortization).
    pairs: list[tuple[IncomeStatement | None, CashFlow | None]] = [
        (bundle.income_ltm, bundle.cashflow_ltm),
        (
            bundle.income_annual[0] if bundle.income_annual else None,
            bundle.cashflow_annual[0] if bundle.cashflow_annual else None,
        ),
    ]
    income, cashflow = pairs[0]
    for candidate_income, candidate_cashflow in pairs:
        if candidate_income is None:
            continue
        earnings, _ = _common_income(candidate_income)
        if earnings is not None and _depreciation(candidate_cashflow)[0] is not None:
            income, cashflow = candidate_income, candidate_cashflow
            break
        if income is None or _common_income(income)[0] is None:
            income, cashflow = candidate_income, candidate_cashflow
    ffo: float | None = None
    ffo_missing: list[str] = []
    ffo_inputs: dict[str, float] = {}
    ffo_formula = (
        "net income to common + depreciation_and_amortization as reported "
        "(not real-estate-only) - gains_on_sale + impairments; adjustments "
        "not supplied are listed in missing and not applied"
    )
    period = _period(income) if income else None
    source = income.source if income else None
    definition = inputs.ffo.definition if inputs.ffo else None
    if income is None:
        ffo_missing = ["income_statement"]
    else:
        earnings, earnings_label = _common_income(income)
        if earnings is None:
            ffo_missing.append("net_income")
        else:
            ffo_inputs["net_income_common"] = earnings
            if earnings_label == "net_income":
                ffo_missing.append("net_income_common")
        da, da_inputs = _depreciation(cashflow)
        ffo_inputs.update(da_inputs)
        if da is None:
            ffo_missing.append("depreciation_and_amortization")
        if earnings is not None and da is not None:
            ffo = earnings + da
            if inputs.ffo is not None and inputs.ffo.gains_on_sale is not None:
                ffo -= inputs.ffo.gains_on_sale
                ffo_inputs["gains_on_sale"] = inputs.ffo.gains_on_sale
            else:
                ffo_missing.append("gains_on_sale")
            if inputs.ffo is not None and inputs.ffo.impairments is not None:
                ffo += inputs.ffo.impairments
                ffo_inputs["impairments"] = inputs.ffo.impairments
            else:
                ffo_missing.append("impairments")
            if cashflow is not None and cashflow.fiscal_date != income.fiscal_date:
                ffo_missing.append("aligned_cashflow_period")
    if ffo is None:
        for name in ("ffo", "ffo_per_share", "price_to_ffo"):
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                ffo_formula,
                inputs=ffo_inputs,
                missing=ffo_missing,
                reason="FFO components are not all reported",
                period=period,
                source=source,
                definition=definition,
            )
    else:
        status: Status = "partial" if ffo_missing else "ok"
        out["ffo"] = _metric(
            "ffo",
            status,
            ffo,
            currency,
            ffo_formula,
            inputs=ffo_inputs,
            missing=ffo_missing,
            period=period,
            source=source,
            definition=definition,
        )
        if shares:
            out["ffo_per_share"] = _metric(
                "ffo_per_share",
                status,
                ffo / shares,
                currency,
                "ffo / shares",
                inputs={**ffo_inputs, "ffo": ffo, "shares": shares},
                missing=ffo_missing,
                period=period,
                source=source,
                definition=definition,
            )
        else:
            out["ffo_per_share"] = _metric(
                "ffo_per_share",
                "unavailable",
                None,
                None,
                "ffo / shares",
                inputs={**ffo_inputs, "ffo": ffo},
                missing=[*ffo_missing, "shares"],
                reason="no share count from the balance sheet, profile or market cap",
                period=period,
                source=source,
                definition=definition,
            )
        if market_cap is not None and ffo > 0:
            out["price_to_ffo"] = _metric(
                "price_to_ffo",
                status,
                market_cap / ffo,
                "x",
                "market_cap / ffo",
                inputs={**ffo_inputs, "ffo": ffo, "market_cap": market_cap},
                missing=ffo_missing,
                period=period,
                source=source,
                definition=definition,
            )
        else:
            out["price_to_ffo"] = _metric(
                "price_to_ffo",
                "unavailable",
                None,
                None,
                "market_cap / ffo",
                inputs={**ffo_inputs, "ffo": ffo},
                missing=[*ffo_missing, *(["market_cap"] if market_cap is None else [])],
                reason="non-positive FFO" if ffo <= 0 else "no market cap",
                period=period,
                source=source,
                definition=definition,
            )
    # AFFO needs caller recurring capex; total capex is not a substitute.
    affo_formula = "ffo - recurring_capex - straight_line_rent (caller-supplied)"
    if inputs.affo is None:
        total_capex = cashflow.capital_expenditure if cashflow else None
        for name in ("affo", "price_to_affo"):
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                affo_formula,
                inputs={"capital_expenditure_total": total_capex}
                if total_capex is not None
                else {},
                missing=["recurring_capex"],
                reason="recurring capex is not reported by any provider; total "
                "capital_expenditure includes growth capex and is not a substitute",
                period=period,
                source=source,
            )
    elif ffo is None:
        for name in ("affo", "price_to_affo"):
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                affo_formula,
                missing=ffo_missing,
                reason="FFO is unavailable",
                period=period,
                source=inputs.affo.source,
                definition=inputs.affo.definition,
            )
    else:
        affo = ffo - inputs.affo.recurring_capex
        affo_inputs = {**ffo_inputs, "ffo": ffo, "recurring_capex": inputs.affo.recurring_capex}
        affo_missing = list(ffo_missing)
        if inputs.affo.straight_line_rent is not None:
            affo -= inputs.affo.straight_line_rent
            affo_inputs["straight_line_rent"] = inputs.affo.straight_line_rent
        else:
            affo_missing.append("straight_line_rent")
        status = "partial" if affo_missing else "ok"
        out["affo"] = _metric(
            "affo",
            status,
            affo,
            currency,
            affo_formula,
            inputs=affo_inputs,
            missing=affo_missing,
            period=period,
            source=inputs.affo.source,
            definition=inputs.affo.definition,
        )
        if market_cap is not None and affo > 0:
            out["price_to_affo"] = _metric(
                "price_to_affo",
                status,
                market_cap / affo,
                "x",
                "market_cap / affo",
                inputs={**affo_inputs, "affo": affo, "market_cap": market_cap},
                missing=affo_missing,
                period=period,
                source=inputs.affo.source,
                definition=inputs.affo.definition,
            )
        else:
            out["price_to_affo"] = _metric(
                "price_to_affo",
                "unavailable",
                None,
                None,
                "market_cap / affo",
                inputs={**affo_inputs, "affo": affo},
                missing=[*affo_missing, *(["market_cap"] if market_cap is None else [])],
                reason="non-positive AFFO" if affo <= 0 else "no market cap",
                period=period,
                source=inputs.affo.source,
                definition=inputs.affo.definition,
            )
    # NAV needs caller asset values; book value is not NAV.
    nav_formula = (
        "(asset_value + other_assets - liabilities - preferred_equity "
        "- minority_interest) / shares; claims not supplied are listed in "
        "missing and not deducted"
    )
    if inputs.nav is None:
        for name in ("nav_per_share", "price_to_nav"):
            out[name] = _metric(
                name,
                "unavailable",
                None,
                None,
                nav_formula,
                missing=["nav_asset_value"],
                reason="no caller NAV assumptions; depreciated book value is not NAV",
            )
    else:
        nav = inputs.nav
        nav_shares = nav.shares or shares
        nav_inputs: dict[str, float] = {
            "asset_value": nav.asset_value,
            "liabilities": nav.liabilities,
        }
        nav_missing: list[str] = []
        total = nav.asset_value - nav.liabilities
        for field in ("other_assets", "preferred_equity", "minority_interest"):
            amount = getattr(nav, field)
            if amount is None:
                nav_missing.append(field)
            else:
                nav_inputs[field] = amount
                total += amount if field == "other_assets" else -amount
        nav_period = f"caller assumptions as of {nav.as_of.isoformat()}"
        if currency and nav.currency != currency:
            for name in ("nav_per_share", "price_to_nav"):
                out[name] = _metric(
                    name,
                    "unavailable",
                    None,
                    None,
                    nav_formula,
                    inputs=nav_inputs,
                    missing=["currency_match"],
                    reason=f"NAV currency {nav.currency} does not match {currency}",
                    period=nav_period,
                    source=nav.source,
                    definition=nav.definition,
                )
        elif not nav_shares:
            for name in ("nav_per_share", "price_to_nav"):
                out[name] = _metric(
                    name,
                    "unavailable",
                    None,
                    None,
                    nav_formula,
                    inputs={**nav_inputs, "nav_total": total},
                    missing=[*nav_missing, "shares"],
                    reason="no share count from the caller, balance sheet, profile or market cap",
                    period=nav_period,
                    source=nav.source,
                    definition=nav.definition,
                )
        else:
            per_share = total / nav_shares
            status = "partial" if nav_missing else "ok"
            out["nav_per_share"] = _metric(
                "nav_per_share",
                status,
                per_share,
                nav.currency,
                nav_formula,
                inputs={**nav_inputs, "nav_total": total, "shares": nav_shares},
                missing=nav_missing,
                period=nav_period,
                source=nav.source,
                definition=nav.definition,
            )
            if price is not None and per_share > 0:
                out["price_to_nav"] = _metric(
                    "price_to_nav",
                    status,
                    price / per_share,
                    "x",
                    "price / nav_per_share",
                    inputs={
                        **nav_inputs,
                        "nav_total": total,
                        "shares": nav_shares,
                        "nav_per_share": per_share,
                        "price": price,
                        "premium_pct": (price / per_share - 1) * 100,
                    },
                    missing=nav_missing,
                    period=nav_period,
                    source=nav.source,
                    definition=nav.definition,
                )
            else:
                out["price_to_nav"] = _metric(
                    "price_to_nav",
                    "unavailable",
                    None,
                    None,
                    "price / nav_per_share",
                    inputs={**nav_inputs, "nav_total": total, "nav_per_share": per_share},
                    missing=[*nav_missing, *(["price"] if price is None else [])],
                    reason="non-positive NAV per share" if per_share <= 0 else "no price",
                    period=nav_period,
                    source=nav.source,
                    definition=nav.definition,
                )
    return out


def _software_metrics(bundle: _Bundle, currency: str | None) -> dict[str, SectorMetric]:
    out: dict[str, SectorMetric] = {}
    income = bundle.income()
    period = _period(income) if income else None
    source = income.source if income else None
    revenue = income.revenue if income else None
    # EV/sales reuses the enterprise-value bridge, degrading explicitly:
    # full EV, then equity plus net debt, then the vendor snapshot.
    ev_value: float | None = None
    ev_label = ""
    ev_missing: list[str] = []
    ev = bundle.ev
    if ev is not None:
        if ev.enterprise_value is not None:
            ev_value, ev_label = ev.enterprise_value, "enterprise_value"
        elif ev.equity_plus_net_debt is not None:
            ev_value, ev_label = ev.equity_plus_net_debt, "equity_plus_net_debt"
            ev_missing = [m for m in ev.missing if m in ("preferred_equity", "minority_interest")]
        elif ev.vendor_ev is not None:
            ev_value, ev_label = ev.vendor_ev, "vendor_ev"
            ev_missing = ["ev_definition"]
    formula = "enterprise value / revenue"
    if ev is not None and currency and ev.currency and ev.currency != currency:
        out["ev_to_sales"] = _metric(
            "ev_to_sales",
            "unavailable",
            None,
            None,
            formula,
            missing=["currency_match"],
            reason=f"EV currency {ev.currency} does not match {currency}",
            period=period,
            source=source,
        )
    elif ev_value is None or revenue is None or revenue <= 0:
        missing = list(ev_missing)
        if ev_value is None:
            missing.append("enterprise_value")
        if revenue is None:
            missing.append("revenue")
        out["ev_to_sales"] = _metric(
            "ev_to_sales",
            "unavailable",
            None,
            None,
            formula,
            inputs={"revenue": revenue} if revenue is not None else {},
            missing=missing,
            reason="enterprise value or positive revenue is unavailable"
            + (f"; EV exclusions: {', '.join(ev.exclusions)}" if ev and ev.exclusions else ""),
            period=period,
            source=source,
        )
    else:
        out["ev_to_sales"] = _metric(
            "ev_to_sales",
            "partial" if ev_missing else "ok",
            ev_value / revenue,
            "x",
            f"{ev_label} / revenue",
            inputs={ev_label: ev_value, "revenue": revenue},
            missing=ev_missing,
            period=period,
            source=ev.vendor_source if ev_label == "vendor_ev" and ev else source,
        )
    # Growth from the annual pair; margin from the chosen flow row.
    growth: float | None = None
    growth_inputs: dict[str, float] = {}
    growth_period: str | None = None
    annual = [r for r in bundle.income_annual if r.revenue is not None]
    if len(annual) >= 2 and annual[0].revenue and annual[1].revenue and annual[1].revenue > 0:
        growth = (annual[0].revenue / annual[1].revenue - 1) * 100
        growth_inputs = {
            "revenue_latest_annual": annual[0].revenue,
            "revenue_prior_annual": annual[1].revenue,
        }
        growth_period = (
            f"annual ending {annual[0].fiscal_date.isoformat()} vs "
            f"{annual[1].fiscal_date.isoformat()}"
        )
    out["revenue_growth"] = _metric(
        "revenue_growth",
        "ok" if growth is not None else "unavailable",
        growth,
        "percent" if growth is not None else None,
        "(latest annual revenue / prior annual revenue - 1) * 100",
        inputs=growth_inputs,
        missing=[] if growth is not None else ["prior_annual_revenue"],
        reason=None if growth is not None else "two annual revenue rows are required",
        period=growth_period,
        source=annual[0].source if annual else source,
    )
    margin: float | None = None
    if (
        income is not None
        and revenue is not None
        and revenue > 0
        and income.operating_income is not None
    ):
        margin = income.operating_income / revenue * 100
    out["operating_margin"] = _metric(
        "operating_margin",
        "ok" if margin is not None else "unavailable",
        margin,
        "percent" if margin is not None else None,
        "operating_income / revenue * 100",
        inputs=(
            {"operating_income": income.operating_income, "revenue": revenue}
            if margin is not None
            and income is not None
            and income.operating_income is not None
            and revenue is not None
            else {}
        ),
        missing=[] if margin is not None else ["operating_income_or_revenue"],
        reason=None if margin is not None else "operating income or positive revenue missing",
        period=period,
        source=source,
    )
    if growth is not None and margin is not None:
        same_period = (
            income is not None
            and annual
            and income.fiscal_date == annual[0].fiscal_date
            and income.period_kind == "annual"
        )
        out["rule_of_40"] = _metric(
            "rule_of_40",
            "ok" if same_period else "partial",
            growth + margin,
            "points",
            "revenue_growth_pct + operating_margin_pct (Rule-of-40-style sum; "
            "growth is annual, margin follows the income period shown)",
            inputs={"revenue_growth_pct": growth, "operating_margin_pct": margin},
            missing=[] if same_period else ["aligned_growth_and_margin_periods"],
            period=f"growth {growth_period}; margin {period}",
            source=source,
        )
    else:
        out["rule_of_40"] = _metric(
            "rule_of_40",
            "unavailable",
            None,
            None,
            "revenue_growth_pct + operating_margin_pct",
            missing=[
                name
                for name, value in (("revenue_growth", growth), ("operating_margin", margin))
                if value is None
            ],
            reason="both growth and margin are required",
            period=period,
            source=source,
        )
    return out


def build_sector_valuation(
    client: OneFinanceClient,
    symbol: str,
    *,
    classification: str | None = None,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> SectorValuation:
    symbol = normalize_symbol(symbol)
    if classification is not None and classification not in CLASSIFICATIONS:
        raise InvalidArgumentError(f"classification must be one of {list(CLASSIFICATIONS)}")
    try:
        caller = (
            TypeAdapter(SectorValuationInputs).validate_python(inputs)
            if inputs is not None
            else SectorValuationInputs()
        )
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    bundle = _Bundle()
    try:
        bundle.profile = client.get_info(symbol, no_cache=no_cache)
        bundle.fetched.append(bundle.profile.fetched_at)
    except FinanceError as exc:
        bundle.errors["profile"] = exc.effective_code
    try:
        bundle.quote = client.get_quote(symbol, no_cache=no_cache, enrich=False)
        bundle.fetched.append(bundle.quote.fetched_at)
    except FinanceError as exc:
        bundle.errors["quote"] = exc.effective_code

    if classification is not None:
        resolved: Classification = classification  # type: ignore[assignment]
        classification_source: Literal["caller", "profile", "unknown"] = "caller"
    elif bundle.profile is not None and (bundle.profile.sector or bundle.profile.industry):
        resolved = classify(bundle.profile)
        classification_source = "profile"
    else:
        resolved = "other"
        classification_source = "unknown"

    if resolved in ("bank", "reit"):
        _load_balance(client, symbol, no_cache, bundle)
    if resolved in ("bank", "reit", "software"):
        _load_flows(client, symbol, no_cache, bundle, cashflow=resolved == "reit")
    if resolved == "software":
        try:
            bundle.ev = client.get_enterprise_value(symbol, no_cache=no_cache)
            if bundle.ev.fetched_at is not None:
                bundle.fetched.append(bundle.ev.fetched_at)
        except FinanceError as exc:
            bundle.errors["enterprise_value"] = exc.effective_code

    profile, quote, balance = bundle.profile, bundle.quote, bundle.balance
    currency = profile.currency if profile else None
    price = quote.price if quote else None
    price_source = quote.price_source if quote else None
    market_cap: float | None = None
    market_cap_source: str | None = None
    if quote is not None and quote.market_cap is not None:
        market_cap = quote.market_cap
        market_cap_source = quote.market_cap_source or quote.source
    elif profile is not None and profile.market_cap is not None:
        market_cap, market_cap_source = profile.market_cap, profile.source
    shares: float | None = None
    shares_source: str | None = None
    if balance is not None and balance.shares_outstanding_end:
        shares, shares_source = balance.shares_outstanding_end, balance.source
    elif profile is not None and profile.shares_outstanding:
        shares, shares_source = float(profile.shares_outstanding), profile.source
    elif market_cap and price:
        shares, shares_source = market_cap / price, "implied_from_market_cap"
    if market_cap is None and price and shares:
        market_cap, market_cap_source = price * shares, "implied_from_price_and_shares"

    if resolved == "bank":
        applicable = _bank_metrics(bundle, market_cap, shares, currency)
    elif resolved == "reit":
        applicable = _reit_metrics(bundle, caller, market_cap, price, shares, currency)
    elif resolved == "software":
        applicable = _software_metrics(bundle, currency)
    else:
        applicable = {}
    metrics = [
        applicable[name] if name in applicable else _unsuitable(name, resolved) for name in _METRICS
    ]
    if classification_source == "unknown" and not bundle.errors:
        raise InsufficientDataError(f"No profile to classify {symbol}")
    return SectorValuation(
        symbol=symbol,
        classification=resolved,
        classification_source=classification_source,
        profile_sector=profile.sector if profile else None,
        profile_industry=profile.industry if profile else None,
        currency=currency,
        price=price,
        price_source=price_source,
        market_cap=market_cap,
        market_cap_source=market_cap_source,
        shares=shares,
        shares_source=shares_source,
        balance_date=balance.fiscal_date if balance else None,
        balance_source=balance.source if balance else None,
        metrics=metrics,
        errors=bundle.errors,
        fetched_at=min(bundle.fetched, default=None),
    )
