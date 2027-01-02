"""Precedent transactions: deal EV, premium and LTM multiples (R096).

Each caller-supplied deal (terms may come from the R095 public deal
events extraction) is joined with an unaffected price, a premium and
announcement-date LTM metrics. Every component keeps its basis,
source and date: equity value is a stated aggregate, or offer price
times a stated shares-outstanding basis, or null — never a silent
estimate. Assumed net debt is caller-stated or read from the target
balance sheet filed before announcement. LTM revenue/EBITDA/EPS are
point-in-time (EDGAR facts filed by the day before announcement, by
ticker or by CIK for delisted targets); EBITDA falls back to
operating income plus depreciation & amortisation with the formula
stated, EPS to the sum of four discrete quarters. Private targets
list their missing terms explicitly. Summary statistics cover
complete rows only, with n disclosed, and the deal set carries a
sampling-bias disclosure: a caller-supplied set is partial by
construction, never a census.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.comps import _percentile
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import BalanceSheet, CashFlow, FinanceModel, IncomeStatement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type DealStatus = Literal["announced", "closed", "terminated", "unknown"]


class DealInput(FinanceModel):
    target_name: Label
    target_symbol: str | None = None
    target_cik: str | None = None  # CIK########## for delisted targets
    buyer_name: str | None = None
    buyer_symbol: str | None = None
    announcement_date: date
    status: DealStatus = "unknown"
    target_public: bool | None = None  # default: public iff a symbol is given
    currency: str = "USD"
    cash_per_share: float | None = None
    exchange_ratio: float | None = None
    offer_price_per_share: float | None = None  # as stated by the caller source
    aggregate_equity_value: float | None = None  # as stated, never derived here
    shares_outstanding: float | None = None  # stated basis for offer x shares
    assumed_net_debt: float | None = None  # caller-stated assumed net debt
    unaffected_price: float | None = None  # caller-stated, e.g. delisted target
    vwap_price: float | None = None  # caller-stated pre-announcement VWAP
    ltm_revenue: float | None = None
    ltm_ebitda: float | None = None
    ltm_eps_diluted: float | None = None
    source: str | None = None  # where the caller terms come from
    terms_as_of: date | None = None


class SelectionInput(FinanceModel):
    criteria: str | None = None  # caller-declared selection criteria
    universe: str | None = None  # caller-declared universe the set was drawn from
    partial: bool = True  # a caller set is partial unless declared a census


class PrecedentInputs(FinanceModel):
    deals: list[DealInput] = Field(min_length=1, max_length=50)
    selection: SelectionInput = Field(default_factory=SelectionInput)
    unaffected_lookback_sessions: int = Field(default=1, ge=1, le=20)
    vwap_sessions: int = Field(default=30, ge=5, le=60)
    include_provider: bool = True


class Component(FinanceModel):
    value: float | None
    basis: str  # how the value was obtained, or why it is null
    source: str | None = None
    as_of: date | None = None


class DealRow(FinanceModel):
    target_name: str
    target_symbol: str | None
    buyer_name: str | None
    buyer_symbol: str | None
    announcement_date: date
    status: DealStatus
    target_public: bool
    currency: str
    offer_price_per_share: Component
    equity_value: Component
    assumed_net_debt: Component
    enterprise_value: Component
    unaffected_price: Component
    unaffected_date: date | None
    premium_pct: float | None
    vwap_price: Component
    vwap_sessions_used: int | None
    premium_vwap_pct: float | None
    ltm_revenue: Component
    ltm_ebitda: Component
    ltm_eps_diluted: Component
    ltm_period_end: date | None
    ev_to_sales: float | None
    ev_to_ebitda: float | None
    price_to_earnings: float | None
    complete: bool
    missing_private_terms: list[str]
    missing_reasons: list[str]
    errors: dict[str, str]


class MetricStats(FinanceModel):
    metric: str
    n: int
    included: list[str]
    excluded: dict[str, str]
    min: float | None
    p25: float | None
    median: float | None
    p75: float | None
    max: float | None


class SamplingBias(FinanceModel):
    selection_criteria: str | None
    universe: str | None
    partial_set: bool
    deals_total: int
    by_status: dict[str, int]
    public_targets: int
    private_targets: int
    complete_rows: int
    announcement_span: list[date] | None
    warnings: list[str]


class Coverage(FinanceModel):
    deals_supplied: int
    deals_complete: int
    provider_calls: int
    unaffected_rule: str
    ltm_rule: str
    notes: list[str]


class PrecedentTransactions(FinanceModel):
    status: Status
    deals: list[DealRow]
    summary: dict[str, MetricStats]
    sampling_bias: SamplingBias
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted(
                {
                    c.source
                    for row in self.deals
                    for c in (
                        row.offer_price_per_share,
                        row.equity_value,
                        row.assumed_net_debt,
                        row.unaffected_price,
                        row.ltm_revenue,
                    )
                    if c.source
                }
            ),
            rows=len(self.deals),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _null(basis: str) -> Component:
    return Component(value=None, basis=basis)


def _ratio(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return num / den


class _Fetcher:
    """Provider calls for one deal, errors captured per component."""

    def __init__(self, client: OneFinanceClient, include: bool, no_cache: bool) -> None:
        self.client = client
        self.include = include
        self.no_cache = no_cache
        self.calls = 0
        self.fetched_at: datetime | None = None

    def _stamp(self, when: datetime | None) -> None:
        if when and (self.fetched_at is None or when > self.fetched_at):
            self.fetched_at = when

    def bars_before(self, symbol: str, announcement: date) -> list[Any]:
        self.calls += 1
        bars = self.client.get_price_history(
            symbol,
            announcement - timedelta(days=140),
            announcement - timedelta(days=1),
            no_cache=self.no_cache,
        )
        for bar in bars:
            self._stamp(bar.fetched_at)
        return sorted((b for b in bars if b.date < announcement), key=lambda b: b.date)

    def statements(
        self, ident: str, statement: str, period: str, as_of: date
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        self.calls += 1
        rows = self.client.get_financials(
            ident, statement, period, as_of=as_of, no_cache=self.no_cache
        )
        for row in rows:
            self._stamp(row.fetched_at)
        return rows


def _offer_price(deal: DealInput, fetch: _Fetcher, errors: dict[str, str]) -> Component:
    if deal.offer_price_per_share is not None:
        return Component(
            value=deal.offer_price_per_share,
            basis="caller-stated offer price per share",
            source=deal.source or "caller",
            as_of=deal.terms_as_of or deal.announcement_date,
        )
    cash = deal.cash_per_share or 0.0
    if deal.exchange_ratio is None:
        if deal.cash_per_share is not None:
            return Component(
                value=cash,
                basis="cash consideration per share",
                source=deal.source or "caller",
                as_of=deal.terms_as_of or deal.announcement_date,
            )
        return _null("no cash per share, exchange ratio or stated offer price supplied")
    if not deal.buyer_symbol:
        return _null("exchange ratio supplied without a buyer symbol to value it")
    if not fetch.include:
        return _null("buyer price not fetched (include_provider is false)")
    try:
        bars = fetch.bars_before(normalize_symbol(deal.buyer_symbol), deal.announcement_date)
    except FinanceError as exc:
        errors["buyer_price"] = exc.effective_code
        return _null("buyer pre-announcement close unavailable")
    if not bars:
        return _null("no buyer session before the announcement date")
    bar = bars[-1]
    return Component(
        value=cash + deal.exchange_ratio * bar.close,
        basis=(
            f"cash {cash} + exchange ratio {deal.exchange_ratio} x buyer close "
            f"{bar.close} on {bar.date} (last session before announcement)"
        ),
        source=bar.source,
        as_of=bar.date,
    )


def _unaffected(
    deal: DealInput,
    fetch: _Fetcher,
    lookback: int,
    vwap_sessions: int,
    errors: dict[str, str],
) -> tuple[Component, date | None, Component, int | None]:
    unaffected = vwap = None
    unaffected_date = None
    sessions_used = None
    if deal.target_symbol and fetch.include:
        try:
            bars = fetch.bars_before(normalize_symbol(deal.target_symbol), deal.announcement_date)
        except FinanceError as exc:
            errors["target_price"] = exc.effective_code
            bars = []
        if len(bars) >= lookback:
            bar = bars[-lookback]
            unaffected = Component(
                value=bar.close,
                basis=(
                    f"close {lookback} session(s) before announcement; "
                    "announcement-date session excluded"
                ),
                source=bar.source,
                as_of=bar.date,
            )
            unaffected_date = bar.date
        window = [b for b in bars[-vwap_sessions:] if b.volume > 0]
        if window:
            total_volume = sum(b.volume for b in window)
            vwap = Component(
                value=sum(b.close * b.volume for b in window) / total_volume,
                basis=(
                    f"close-weighted VWAP proxy over {len(window)} sessions "
                    "before announcement (intraday VWAP not served)"
                ),
                source=window[-1].source,
                as_of=window[-1].date,
            )
            sessions_used = len(window)
    if unaffected is None and deal.unaffected_price is not None:
        unaffected = Component(
            value=deal.unaffected_price,
            basis="caller-stated unaffected price",
            source=deal.source or "caller",
            as_of=deal.terms_as_of,
        )
    if vwap is None and deal.vwap_price is not None:
        vwap = Component(
            value=deal.vwap_price,
            basis="caller-stated pre-announcement VWAP",
            source=deal.source or "caller",
            as_of=deal.terms_as_of,
        )
    if unaffected is None:
        unaffected = _null(
            "no target price history before announcement (delisted or "
            "private target) and no caller-stated unaffected price"
        )
    if vwap is None:
        vwap = _null("no pre-announcement price/volume window and no caller-stated VWAP")
    return unaffected, unaffected_date, vwap, sessions_used


def _ltm(
    deal: DealInput, fetch: _Fetcher, errors: dict[str, str]
) -> tuple[Component, Component, Component, date | None, BalanceSheet | None]:
    """Point-in-time LTM metrics plus the pre-announcement balance sheet."""
    revenue = ebitda = eps = None
    period_end: date | None = None
    balance: BalanceSheet | None = None
    ident = deal.target_cik or deal.target_symbol
    as_of = deal.announcement_date - timedelta(days=1)
    if ident and fetch.include:
        income: IncomeStatement | None = None
        try:
            rows = fetch.statements(ident, "income", "ltm", as_of)
            income = next((r for r in rows if isinstance(r, IncomeStatement)), None)
        except FinanceError as exc:
            errors["ltm_income"] = exc.effective_code
        if income is not None:
            period_end = income.fiscal_date
            if income.revenue is not None:
                cov = income.ltm_coverage.get("revenue")
                method = cov.method if cov else None
                revenue = Component(
                    value=income.revenue,
                    basis=f"LTM filed by {as_of} ({method or 'ltm'})",
                    source=income.source,
                    as_of=income.fiscal_date,
                )
            if income.ebitda is not None:
                ebitda = Component(
                    value=income.ebitda,
                    basis=f"LTM EBITDA as filed by {as_of}",
                    source=income.source,
                    as_of=income.fiscal_date,
                )
            else:
                ebitda = _ebitda_from_parts(fetch, ident, as_of, income, errors)
        if revenue is None or ebitda is None:
            annual = _annual_fallback(fetch, ident, as_of, errors)
            if annual is not None:
                a_rev, a_ebitda, a_eps, a_end = annual
                if revenue is None and a_rev is not None:
                    revenue, period_end = a_rev, a_end
                if ebitda is None:
                    ebitda = a_ebitda
                if eps is None:
                    eps = a_eps
        if eps is None:
            eps = _eps_ltm(fetch, ident, as_of, period_end, errors)
        try:
            rows = fetch.statements(ident, "balance", "ltm", as_of)
            balance = next((r for r in rows if isinstance(r, BalanceSheet)), None)
        except FinanceError as exc:
            errors["balance_sheet"] = exc.effective_code
    caller = deal.source or "caller"
    if revenue is None and deal.ltm_revenue is not None:
        revenue = Component(
            value=deal.ltm_revenue,
            basis="caller-stated LTM revenue",
            source=caller,
            as_of=deal.terms_as_of,
        )
    if ebitda is None and deal.ltm_ebitda is not None:
        ebitda = Component(
            value=deal.ltm_ebitda,
            basis="caller-stated LTM EBITDA",
            source=caller,
            as_of=deal.terms_as_of,
        )
    if eps is None and deal.ltm_eps_diluted is not None:
        eps = Component(
            value=deal.ltm_eps_diluted,
            basis="caller-stated LTM diluted EPS",
            source=caller,
            as_of=deal.terms_as_of,
        )
    return (
        revenue or _null("no LTM revenue filed before announcement and none caller-stated"),
        ebitda or _null("no LTM EBITDA filed or derivable before announcement"),
        eps or _null("no four discrete quarters of diluted EPS filed before announcement"),
        period_end,
        balance,
    )


def _annual_fallback(
    fetch: _Fetcher, ident: str, as_of: date, errors: dict[str, str]
) -> tuple[Component | None, Component | None, Component | None, date | None] | None:
    """Latest annual filed before announcement when LTM is unavailable.

    Basis is stated on every component: an annual period is not LTM,
    and the two must never be silently mixed across deals.
    """
    try:
        rows = fetch.statements(ident, "income", "annual", as_of)
    except FinanceError as exc:
        errors["annual_income"] = exc.effective_code
        return None
    income = next((r for r in rows if isinstance(r, IncomeStatement)), None)
    if income is None:
        return None
    basis = f"latest annual filed by {as_of}; LTM unavailable"
    revenue = (
        Component(value=income.revenue, basis=basis, source=income.source, as_of=income.fiscal_date)
        if income.revenue is not None
        else None
    )
    ebitda = None
    if income.ebitda is not None:
        ebitda = Component(
            value=income.ebitda, basis=basis, source=income.source, as_of=income.fiscal_date
        )
    else:
        ebitda = _ebitda_from_parts(fetch, ident, as_of, income, errors, "annual")
        if ebitda is not None:
            ebitda = ebitda.model_copy(update={"basis": ebitda.basis + f" ({basis})"})
    eps = (
        Component(
            value=income.eps_diluted, basis=basis, source=income.source, as_of=income.fiscal_date
        )
        if income.eps_diluted is not None
        else None
    )
    return revenue, ebitda, eps, income.fiscal_date


def _ebitda_from_parts(
    fetch: _Fetcher,
    ident: str,
    as_of: date,
    income: IncomeStatement,
    errors: dict[str, str],
    period: str = "ltm",
) -> Component | None:
    try:
        rows = fetch.statements(ident, "cashflow", period, as_of)
    except FinanceError as exc:
        errors["ltm_cashflow"] = exc.effective_code
        return None
    cash = next((r for r in rows if isinstance(r, CashFlow)), None)
    if cash is None or cash.fiscal_date != income.fiscal_date:
        return None
    dna = cash.depreciation_and_amortization
    if dna is None and cash.depreciation is not None and cash.intangible_amortization is not None:
        dna = cash.depreciation + cash.intangible_amortization
    if dna is None:
        return None
    if income.operating_income is not None:
        return Component(
            value=income.operating_income + dna,
            basis=(
                f"operating income {income.operating_income} + depreciation & "
                f"amortisation {dna}, {period} filed by {as_of}"
            ),
            source=income.source,
            as_of=income.fiscal_date,
        )
    if income.pretax_income is not None and income.interest_expense is not None:
        return Component(
            value=income.pretax_income + income.interest_expense + dna,
            basis=(
                f"pretax income {income.pretax_income} + interest expense "
                f"{income.interest_expense} + depreciation & amortisation {dna} "
                f"(operating income untagged; other nonoperating items not "
                f"separated), {period} filed by {as_of}"
            ),
            source=income.source,
            as_of=income.fiscal_date,
        )
    return None


def _eps_ltm(
    fetch: _Fetcher,
    ident: str,
    as_of: date,
    period_end: date | None,
    errors: dict[str, str],
) -> Component | None:
    try:
        rows = fetch.statements(ident, "income", "discrete", as_of)
    except FinanceError as exc:
        errors["eps_quarters"] = exc.effective_code
        return None
    quarters = sorted(
        (
            r
            for r in rows
            if isinstance(r, IncomeStatement)
            and r.eps_diluted is not None
            and (period_end is None or r.fiscal_date <= period_end)
        ),
        key=lambda r: r.fiscal_date,
    )
    if len(quarters) < 4:
        return None
    last4 = quarters[-4:]
    gaps = [(b.fiscal_date - a.fiscal_date).days for a, b in zip(last4, last4[1:])]
    if any(not 60 <= gap <= 120 for gap in gaps):
        return None
    return Component(
        value=sum(r.eps_diluted or 0.0 for r in last4),
        basis=(
            "sum of four discrete quarters of diluted EPS ending "
            f"{last4[-1].fiscal_date}, filed by {as_of} "
            "(share-count changes make this an approximation)"
        ),
        source=last4[-1].source,
        as_of=last4[-1].fiscal_date,
    )


def _net_debt(deal: DealInput, balance: BalanceSheet | None) -> Component:
    if deal.assumed_net_debt is not None:
        return Component(
            value=deal.assumed_net_debt,
            basis="caller-stated assumed net debt",
            source=deal.source or "caller",
            as_of=deal.terms_as_of or deal.announcement_date,
        )
    if balance is None:
        return _null("no caller-stated assumed net debt and no pre-announcement balance sheet")
    if balance.net_debt is not None:
        return Component(
            value=balance.net_debt,
            basis="net debt as filed on the latest balance sheet before announcement",
            source=balance.source,
            as_of=balance.fiscal_date,
        )
    if (
        balance.total_debt is None
        and balance.long_term_debt is not None
        and balance.cash_and_equivalents is not None
    ):
        return Component(
            value=balance.long_term_debt - balance.cash_and_equivalents,
            basis=(
                f"long-term debt incl. current maturities {balance.long_term_debt} "
                f"- cash {balance.cash_and_equivalents} (no combined total debt "
                "tagged), latest balance sheet before announcement"
            ),
            source=balance.source,
            as_of=balance.fiscal_date,
        )
    if (
        balance.total_debt is None
        and balance.long_term_debt_and_leases_incl_current is not None
        and balance.cash_and_equivalents is not None
    ):
        return Component(
            value=balance.long_term_debt_and_leases_incl_current - balance.cash_and_equivalents,
            basis=(
                "long-term debt and leases incl. current "
                f"{balance.long_term_debt_and_leases_incl_current} (lease-inclusive; "
                f"no pure total debt tagged) - cash {balance.cash_and_equivalents}, "
                "latest balance sheet before announcement"
            ),
            source=balance.source,
            as_of=balance.fiscal_date,
        )
    if balance.total_debt is None or balance.cash_and_equivalents is None:
        return _null("balance sheet lacks total debt or cash; net debt not derived")
    cash = balance.cash_and_equivalents + (balance.short_term_investments or 0.0)
    return Component(
        value=balance.total_debt - cash,
        basis=(
            f"total debt {balance.total_debt} - cash and equivalents "
            f"{balance.cash_and_equivalents}"
            + (
                f" - short-term investments {balance.short_term_investments}"
                if balance.short_term_investments
                else ""
            )
            + ", latest balance sheet before announcement"
        ),
        source=balance.source,
        as_of=balance.fiscal_date,
    )


def _equity_value(deal: DealInput, offer: Component, balance: BalanceSheet | None) -> Component:
    if deal.aggregate_equity_value is not None:
        return Component(
            value=deal.aggregate_equity_value,
            basis="aggregate equity value as stated",
            source=deal.source or "caller",
            as_of=deal.terms_as_of or deal.announcement_date,
        )
    shares = deal.shares_outstanding
    shares_basis = "caller-stated shares outstanding"
    shares_as_of = deal.terms_as_of
    shares_source = deal.source or "caller"
    if shares is None and balance is not None and balance.shares_outstanding_end is not None:
        shares = balance.shares_outstanding_end
        shares_basis = "shares outstanding at the latest filed balance-sheet date"
        shares_as_of = balance.fiscal_date
        shares_source = balance.source
    if shares is None and balance is not None and balance.shares_issued_end is not None:
        shares = balance.shares_issued_end
        shares_basis = (
            "shares issued at the latest filed balance-sheet date "
            "(includes treasury shares; outstanding not tagged)"
        )
        shares_as_of = balance.fiscal_date
        shares_source = balance.source
    if offer.value is None or shares is None:
        return _null(
            "no stated aggregate equity value, and offer price x shares "
            "needs both an offer price and a stated shares basis"
        )
    return Component(
        value=offer.value * shares,
        basis=f"offer price {offer.value} x {shares} ({shares_basis})",
        source=shares_source,
        as_of=shares_as_of,
    )


def _deal_row(deal: DealInput, fetch: _Fetcher, lookback: int, vwap_sessions: int) -> DealRow:
    errors: dict[str, str] = {}
    public = deal.target_public if deal.target_public is not None else bool(deal.target_symbol)
    offer = _offer_price(deal, fetch, errors)
    unaffected, unaffected_date, vwap, sessions_used = _unaffected(
        deal, fetch, lookback, vwap_sessions, errors
    )
    revenue, ebitda, eps, period_end, balance = _ltm(deal, fetch, errors)
    equity = _equity_value(deal, offer, balance)
    net_debt = _net_debt(deal, balance)
    if equity.value is not None and net_debt.value is not None:
        ev = Component(
            value=equity.value + net_debt.value,
            basis="equity value + assumed net debt (components above)",
            source=equity.source,
            as_of=equity.as_of,
        )
    else:
        ev = _null("equity value or assumed net debt missing; EV not derived")
    premium = (
        (offer.value / unaffected.value - 1) * 100
        if offer.value is not None and unaffected.value
        else None
    )
    premium_vwap = (
        (offer.value / vwap.value - 1) * 100 if offer.value is not None and vwap.value else None
    )
    ev_sales = _ratio(ev.value, revenue.value)
    ev_ebitda = _ratio(ev.value, ebitda.value)
    pe = _ratio(offer.value, eps.value)
    complete = all(v is not None for v in (ev.value, premium, ev_sales, ev_ebitda))
    missing_private: list[str] = []
    if not public:
        for name, comp in (
            ("offer_price_per_share", offer),
            ("aggregate_equity_value", equity),
            ("assumed_net_debt", net_debt),
            ("unaffected_price", unaffected),
            ("ltm_revenue", revenue),
            ("ltm_ebitda", ebitda),
            ("ltm_eps_diluted", eps),
        ):
            if comp.value is None:
                missing_private.append(name)
    reasons = [
        f"{name}_missing"
        for name, comp in (
            ("offer_price", offer),
            ("equity_value", equity),
            ("assumed_net_debt", net_debt),
            ("enterprise_value", ev),
            ("unaffected_price", unaffected),
            ("ltm_revenue", revenue),
            ("ltm_ebitda", ebitda),
            ("ltm_eps", eps),
        )
        if comp.value is None
    ]
    return DealRow(
        target_name=deal.target_name,
        target_symbol=deal.target_symbol,
        buyer_name=deal.buyer_name,
        buyer_symbol=deal.buyer_symbol,
        announcement_date=deal.announcement_date,
        status=deal.status,
        target_public=public,
        currency=deal.currency,
        offer_price_per_share=offer,
        equity_value=equity,
        assumed_net_debt=net_debt,
        enterprise_value=ev,
        unaffected_price=unaffected,
        unaffected_date=unaffected_date,
        premium_pct=premium,
        vwap_price=vwap,
        vwap_sessions_used=sessions_used,
        premium_vwap_pct=premium_vwap,
        ltm_revenue=revenue,
        ltm_ebitda=ebitda,
        ltm_eps_diluted=eps,
        ltm_period_end=period_end,
        ev_to_sales=ev_sales,
        ev_to_ebitda=ev_ebitda,
        price_to_earnings=pe,
        complete=complete,
        missing_private_terms=missing_private,
        missing_reasons=reasons,
        errors=errors,
    )


_METRICS = ("premium_pct", "premium_vwap_pct", "ev_to_sales", "ev_to_ebitda", "price_to_earnings")


def _summary(rows: list[DealRow]) -> dict[str, MetricStats]:
    result: dict[str, MetricStats] = {}
    for metric in _METRICS:
        included: dict[str, float] = {}
        excluded: dict[str, str] = {}
        for row in rows:
            label = f"{row.target_name} ({row.announcement_date})"
            value = getattr(row, metric)
            if not row.complete:
                excluded[label] = "incomplete_row"
            elif value is None:
                excluded[label] = "missing_metric"
            else:
                included[label] = value
        values = sorted(included.values())
        result[metric] = MetricStats(
            metric=metric,
            n=len(values),
            included=list(included),
            excluded=excluded,
            min=_percentile(values, 0),
            p25=_percentile(values, 0.25),
            median=_percentile(values, 0.5),
            p75=_percentile(values, 0.75),
            max=_percentile(values, 1),
        )
    return result


def _sampling_bias(parsed: PrecedentInputs, rows: list[DealRow]) -> SamplingBias:
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[row.status] = by_status.get(row.status, 0) + 1
    public = sum(1 for r in rows if r.target_public)
    complete = sum(1 for r in rows if r.complete)
    warnings: list[str] = []
    if parsed.selection.partial:
        warnings.append(
            "partial deal set: caller-supplied deals are not a census of "
            "the universe; multiples describe this set only"
        )
    if not parsed.selection.criteria:
        warnings.append(
            "selection criteria not declared by the caller; how deals entered the set is unknown"
        )
    if not parsed.selection.universe:
        warnings.append("universe not declared; coverage of eligible deals is unknown")
    if by_status.get("terminated", 0) == 0:
        warnings.append(
            "no terminated/withdrawn deals in the set; survivorship bias "
            "is likely if failed deals were omitted"
        )
    if by_status.get("unknown", 0):
        warnings.append(
            f"{by_status['unknown']} deal(s) have unknown status; closed "
            "vs announced mix cannot be verified"
        )
    if complete < len(rows):
        warnings.append(
            f"summary statistics use {complete} of {len(rows)} deals "
            "(complete rows only); incomplete rows may differ systematically"
        )
    if any(r.missing_private_terms for r in rows):
        warnings.append(
            "private-target terms are missing for some deals; private "
            "multiples are underrepresented in the summary"
        )
    dates = sorted(r.announcement_date for r in rows)
    return SamplingBias(
        selection_criteria=parsed.selection.criteria,
        universe=parsed.selection.universe,
        partial_set=parsed.selection.partial,
        deals_total=len(rows),
        by_status=by_status,
        public_targets=public,
        private_targets=len(rows) - public,
        complete_rows=complete,
        announcement_span=[dates[0], dates[-1]] if dates else None,
        warnings=warnings,
    )


def build_precedent_transactions(
    client: OneFinanceClient,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> PrecedentTransactions:
    try:
        parsed = PrecedentInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    fetch = _Fetcher(client, parsed.include_provider, no_cache)
    rows = [
        _deal_row(deal, fetch, parsed.unaffected_lookback_sessions, parsed.vwap_sessions)
        for deal in parsed.deals
    ]
    complete = sum(1 for r in rows if r.complete)
    errors = {f"{row.target_name}:{key}": code for row in rows for key, code in row.errors.items()}
    status: Status = (
        "ok"
        if complete == len(rows) and not errors
        else "partial"
        if any(r.enterprise_value.value is not None or r.premium_pct is not None for r in rows)
        else "unavailable"
    )
    return PrecedentTransactions(
        status=status,
        deals=rows,
        summary=_summary(rows),
        sampling_bias=_sampling_bias(parsed, rows),
        coverage=Coverage(
            deals_supplied=len(rows),
            deals_complete=complete,
            provider_calls=fetch.calls,
            unaffected_rule=(
                f"close {parsed.unaffected_lookback_sessions} session(s) before "
                "the announcement date; the announcement-date session is "
                "always excluded so an intraday leak or announcement-day "
                "move cannot enter the unaffected price"
            ),
            ltm_rule=(
                "EDGAR facts filed by the day before announcement "
                "(point-in-time); later restatements are not used"
            ),
            notes=(
                [] if parsed.include_provider else ["include_provider is false; caller terms only"]
            ),
        ),
        limitations=[
            "equity value is a stated aggregate or offer price times a "
            "stated shares basis; otherwise null, never estimated",
            "assumed net debt from the latest pre-announcement balance "
            "sheet may differ from debt actually assumed at close; "
            "bank/financial targets make EV and EV multiples "
            "economically weak even when computable",
            "unaffected and VWAP prices are closes as served "
            "(split-adjusted by providers); a later split can distort "
            "the premium against the nominal offer price",
            "summary statistics cover complete rows only with n "
            "disclosed; the set is caller-supplied and partial unless "
            "declared a census — see sampling_bias warnings",
        ],
        errors=errors,
        fetched_at=fetch.fetched_at,
    )
