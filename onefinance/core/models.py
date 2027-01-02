"""Pydantic data models for all financial data types.

All models are frozen (immutable) and forbid extra fields so that
provider schema drift fails loudly at validation time rather than
silently dropping data.

Every model carries ``source`` (which provider answered) and
``fetched_at`` (UTC timestamp when the provider adapter normalised the
response) for full audit trail.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Base model & common annotated types
# ---------------------------------------------------------------------------


class FinanceModel(BaseModel):
    """Shared config for all finance data models."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
    )


# Optional leading ^ covers index symbols (^VIX, ^SOX) — without it a caret
# quote crashed at model construction after the provider had already answered.
Symbol = Annotated[str, Field(min_length=1, max_length=20, pattern=r"^\^?[A-Z0-9.\-=]+$")]
Currency = Annotated[str, Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")]


# ---------------------------------------------------------------------------
# Price / Quote
# ---------------------------------------------------------------------------


type SplitEvent = tuple[date, float]


class PriceBar(FinanceModel):
    """Single OHLCV bar for a trading day (or intraday interval)."""

    symbol: Symbol
    date: date
    timestamp: datetime | None = Field(default=None, description="Exact time for intraday bars")
    model_config = ConfigDict(allow_inf_nan=False)
    # None means event coverage or adjustment basis is unavailable. Zero means no split.
    split_ratio: Annotated[float, Field(ge=0)] | None = None
    split_adjusted: bool | None = None
    cash_dividend: float | None = None  # Yahoo daily ex-session, split-adjusted per share
    # Raw chart metadata. Quotation units are case sensitive (GBp vs GBP).
    provider_symbol: str | None = None
    quote_unit: str | None = None
    exchange: str | None = None
    exchange_timezone: str | None = None
    adj_close_basis: Literal["split_dividend", "close_fallback", "inferred"] | None = None
    # Local events in a gap before this bar. Preserve the actual ex-date.
    splits_before: tuple[SplitEvent, ...] = Field(default=(), exclude=True)
    splits_after: tuple[SplitEvent, ...] = Field(default=(), exclude=True)
    open: Annotated[float, Field(ge=0)]
    high: Annotated[float, Field(ge=0)]
    low: Annotated[float, Field(ge=0)]
    close: Annotated[float, Field(ge=0)]
    adj_close: Annotated[float, Field(ge=0)]
    volume: Annotated[int, Field(ge=0)]
    source: str
    fetched_at: datetime


class Quote(FinanceModel):
    """Real-time (or near-realtime) quote snapshot."""

    symbol: Symbol
    timestamp: datetime
    price: Annotated[float, Field(ge=0)]
    bid: Annotated[float, Field(ge=0)] | None = None
    ask: Annotated[float, Field(ge=0)] | None = None
    volume: Annotated[int, Field(ge=0)]
    prev_close: Annotated[float, Field(ge=0)] | None = None
    change_pct: float | None = None
    nav: float | None = None
    market_cap: float | None = None
    market_cap_source: str | None = None
    market_cap_timestamp: datetime | None = None
    market_cap_fetched_at: datetime | None = None
    price_source: str | None = None
    source: str
    fetched_at: datetime
    # Session context. ``price`` is always the regular-session price; extended
    # session prints stay in their own fields so they never feed daily closes.
    quote_type: str | None = None  # provider label, e.g. EQUITY, ETF, FUTURE, INDEX
    market_state: str | None = None  # provider label, e.g. PRE, REGULAR, POST, CLOSED
    exchange_timezone: str | None = None
    data_delay_minutes: int | None = None
    pre_market_price: float | None = None
    pre_market_time: datetime | None = None
    post_market_price: float | None = None
    post_market_time: datetime | None = None
    ex_dividend_date: date | None = None  # Last or upcoming ex-date as reported.
    # Futures, as the provider reports them. Yahoo's continuous ``=F`` series
    # rolls to the next contract; its expiry and underlying contract can disagree
    # around a roll, so both are kept raw.
    contract_expiry: date | None = None
    underlying_contract: str | None = None

    @model_validator(mode="after")
    def _default_price_source(self) -> Self:
        if self.price_source is None and self.source:
            object.__setattr__(self, "price_source", self.source.split("+", 1)[0])
        return self


# ---------------------------------------------------------------------------
# Financial statements
# ---------------------------------------------------------------------------


class StatementCell(FinanceModel):
    """Zero-based location and original display basis in a prospectus table."""

    table: int
    row: int
    column: int
    headers: list[str]
    displayed: str
    unit_label: str
    multiplier: int


class StatementFact(FinanceModel):
    """Source evidence for a single reported observation."""

    unit: str
    cik: str | None = None
    cell: StatementCell | None = None
    source_field: str | None = None
    raw_value: float | None = None
    split_basis: str | None = None
    start: date | None = None
    end: date
    tag: str | None = None
    form: str | None = None
    filed: date | None = None
    accepted_at: datetime | None = None
    accession: str | None = None
    url: str | None = None


class StatementCitation(StatementFact):
    """Formula inputs refer to components or other fields on the same row."""

    formula: str | None = None
    inputs: tuple[str, ...] = ()
    components: dict[str, StatementFact] = Field(default_factory=dict)


class _FiscalRecord(FinanceModel):
    """Issuer identifiers stay null when a label is based only on calendar dates."""

    symbol: Symbol
    period: str
    period_basis: Literal["issuer", "calendar", "unknown"] = "unknown"
    fiscal_year: int | None = None
    fiscal_quarter: int | None = Field(default=None, ge=1, le=4)


class StatementCoverage(FinanceModel):
    """Per-metric LTM calculation or missing evidence."""

    method: str | None = None
    included_ends: list[date] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ProspectusCoverage(FinanceModel):
    """Latest interim filing and the evidence behind a missing or reconstructed quarter."""

    latest_cumulative_end: date
    cumulative_citation: StatementCitation
    gap_reason: str | None = None
    registration_number: str | None = None
    index_urls: list[str] = Field(default_factory=list)
    checked_drafts: list[str] = Field(default_factory=list)
    half_accession: str | None = None
    matched_annual_end: date | None = None
    excluded_fields: list[str] = Field(default_factory=list)
    conflicts: dict[str, list[StatementCitation]] = Field(default_factory=dict)


class _FinancialStatement(_FiscalRecord):
    prospectus_coverage: ProspectusCoverage | None = None
    ltm_coverage: dict[str, StatementCoverage] = Field(default_factory=dict)
    as_of: date | None = None
    vintages: dict[str, list[StatementCitation]] = Field(default_factory=dict)
    currency_confirmed: bool = False
    fiscal_date: date
    fiscal_start: date | None = None
    period_days: int | None = None
    period_kind: Literal["annual", "quarterly", "ytd", "ltm", "stub", "instant", "unknown"] = (
        "unknown"
    )
    filing_date: date | None = None
    accepted_at: datetime | None = None
    acceptance_time_raw: str | None = None


class IncomeStatement(_FinancialStatement):
    """Normalised income statement for a fiscal period."""

    revenue: float | None
    cost_of_revenue: float | None
    gross_profit: float | None
    operating_income: float | None
    net_income: float | None
    eps_basic: float | None
    eps_diluted: float | None
    currency: Currency
    source: str
    fetched_at: datetime
    # Extended fields (optional — not all providers supply these)
    # Values reported separately. EBIT and operating income can differ.
    pretax_income: float | None = None
    income_tax_expense: float | None = None
    interest_income: float | None = None
    interest_expense: float | None = None
    net_interest_income: float | None = None
    operating_expenses: float | None = None
    nonoperating_income: float | None = None
    other_nonoperating_income: float | None = None
    preferred_dividends: float | None = None
    ebit: float | None = None
    ebitda: float | None = None
    normalized_ebitda: float | None = None
    normalized_income: float | None = None
    unusual_items: float | None = None
    unusual_tax_effect: float | None = None
    intangible_amortization: float | None = None
    research_and_development: float | None = None
    sga_expenses: float | None = None
    # Parent-attributable earnings and period-weighted share counts.
    # Preferred dividends can make EPS use income available to common instead.
    net_income_attributable: float | None = None
    selling_and_marketing: float | None = None
    general_and_administrative: float | None = None
    net_nonoperating_interest: float | None = None
    consolidated_net_income: float | None = None
    net_income_common: float | None = None
    weighted_avg_shares_basic: float | None = None
    weighted_avg_shares_diluted: float | None = None
    # Supplemental share activity from the filing, potentially overlapping.
    shares_repurchased: float | None = None
    shares_repurchased_and_retired: float | None = None
    shares_new_issues: float | None = None
    shares_employee_purchase_plan: float | None = None
    shares_options_and_warrants_dilution: float | None = None
    shares_nonoption_awards_vested: float | None = None
    citations: dict[str, StatementCitation] = Field(default_factory=dict)


class BalanceSheet(_FinancialStatement):
    """Normalised balance sheet for a fiscal period."""

    total_assets: float | None
    total_liabilities: float | None
    total_equity: float | None
    cash_and_equivalents: float | None
    total_debt: float | None
    currency: Currency
    source: str
    fetched_at: datetime
    # Extended fields
    short_term_investments: float | None = None
    total_current_assets: float | None = None
    total_current_liabilities: float | None = None
    net_debt: float | None = None
    goodwill: float | None = None
    inventory: float | None = None
    # Broader totals overlap individual components. Preserve source scope.
    accounts_receivable: float | None = None
    accounts_payable: float | None = None
    shares_outstanding_end: float | None = None
    shares_issued_end: float | None = None
    operating_lease_rou_asset: float | None = None
    net_ppe: float | None = None
    gross_ppe: float | None = None
    intangible_assets: float | None = None
    finite_lived_intangibles: float | None = None
    current_deferred_revenue: float | None = None
    noncurrent_deferred_revenue: float | None = None
    deferred_revenue: float | None = None
    retained_earnings: float | None = None
    income_tax_payable: float | None = None
    net_deferred_tax_assets: float | None = None
    net_deferred_tax_liabilities: float | None = None
    net_receivables: float | None = None
    total_payables: float | None = None
    tax_assets: float | None = None
    tax_payables: float | None = None
    noncurrent_deferred_tax_liabilities: float | None = None
    noncurrent_deferred_tax_assets: float | None = None
    reported_ppe: float | None = None
    reported_deferred_revenue: float | None = None
    preferred_equity: float | None = None
    minority_interest: float | None = None
    consolidated_equity: float | None = None  # Including noncontrolling interests.
    cash_including_restricted: float | None = None
    restricted_cash: float | None = None
    current_debt: float | None = None  # Includes current maturities.
    short_term_borrowings: float | None = None
    commercial_paper: float | None = None
    long_term_debt: float | None = None  # Includes current maturities.
    current_maturities: float | None = None
    noncurrent_debt: float | None = None
    finance_lease_liability: float | None = None
    operating_lease_liability: float | None = None
    # Debt breakdowns issuers tag instead of a combined total. The
    # lease-inclusive total is not pure debt; keep its scope in the name.
    other_short_term_borrowings: float | None = None
    long_term_debt_and_leases_incl_current: float | None = None
    shares_preferred_outstanding: float | None = None
    citations: dict[str, StatementCitation] = Field(default_factory=dict)


class CashFlow(_FinancialStatement):
    """Normalised cash-flow statement for a fiscal period."""

    operating_cash_flow: float | None
    capital_expenditure: float | None
    free_cash_flow: float | None
    dividends_paid: float | None
    cash_interest_paid_excluding_capitalized: float | None = None
    currency: Currency
    source: str
    fetched_at: datetime
    # Extended fields
    # Productive assets can include both PP&E and intangible acquisitions.
    productive_asset_purchases: float | None = None
    cash_after_productive_asset_purchases: float | None = None
    depreciation_and_amortization: float | None = None
    # Separate D&A parts when no combined tag is filed (e.g. MSFT).
    depreciation: float | None = None
    intangible_amortization: float | None = None
    change_in_working_capital: float | None = None
    stock_based_compensation: float | None = None
    # Reported XBRL signs. An increase in an asset reduces operating cash.
    depreciation_amortization_accretion: float | None = None
    deferred_tax_adjustment: float | None = None
    investment_gain_loss: float | None = None
    increase_in_accounts_and_other_receivables: float | None = None
    increase_in_retail_inventory: float | None = None
    increase_in_accrued_liabilities: float | None = None
    increase_in_accrued_taxes: float | None = None
    increase_in_accrued_income_taxes: float | None = None
    increase_in_contract_liability: float | None = None
    increase_in_other_current_assets: float | None = None
    increase_in_other_noncurrent_assets: float | None = None
    increase_in_other_current_liabilities: float | None = None
    increase_in_other_noncurrent_liabilities: float | None = None
    deferred_tax_expense: float | None = None
    other_noncash_income: float | None = None
    increase_in_receivables: float | None = None
    increase_in_other_receivables: float | None = None
    increase_in_inventory: float | None = None
    increase_in_other_operating_assets: float | None = None
    increase_in_payables: float | None = None
    increase_in_other_operating_liabilities: float | None = None
    common_stock_repurchased: float | None = None
    cash_beginning: float | None = None
    cash_ending: float | None = None
    investing_cash_flow: float | None = None
    financing_cash_flow: float | None = None
    fx_effect_on_cash: float | None = None
    # Signed cash movements. Net and gross lines may overlap.
    acquisitions_net: float | None = None
    business_purchases: float | None = None
    business_disposals: float | None = None
    investment_purchases: float | None = None
    investment_sales_and_maturities: float | None = None
    debt_issued: float | None = None
    debt_repaid: float | None = None
    net_debt_issuance: float | None = None
    net_short_term_debt_issuance: float | None = None
    net_long_term_debt_issuance: float | None = None
    net_commercial_paper_issuance: float | None = None
    net_debt_issuance_three_months_or_less: float | None = None
    common_stock_issued: float | None = None
    citations: dict[str, StatementCitation] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Company info
# ---------------------------------------------------------------------------


class CompanyInfo(FinanceModel):
    """Static / slow-changing company profile information."""

    provider_symbol: str | None = None
    cik: str | None = None
    isin: str | None = None
    is_adr: bool | None = None

    symbol: Symbol
    name: str
    exchange: str | None = None
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    market_cap: float | None = None
    beta: float | None = None
    shares_outstanding: int | None = None
    description: str | None = None
    website: str | None = None
    employees: int | None = None
    currency: Currency | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Ratios, earnings, insider trades
# ---------------------------------------------------------------------------


class FinancialRatios(FinanceModel):
    """Key financial ratios for a fiscal period.

    ``fiscal_date`` is the end of the fiscal period the fundamentals cover (for a
    TTM row, the latest reported quarter). It is None when the provider does not
    publish it; it is never the retrieval date. ``fetched_at`` is the snapshot
    time (UTC).
    """

    symbol: Symbol
    period: str
    fiscal_date: date | None = None
    source_fields: dict[str, str] = Field(default_factory=dict)
    raw_values: dict[str, float] = Field(default_factory=dict)
    pe_ratio: float | None = None
    pb_ratio: float | None = None
    ps_ratio: float | None = None
    debt_to_equity: float | None = None
    current_ratio: float | None = None
    return_on_equity: float | None = None
    return_on_assets: float | None = None
    gross_margin: float | None = None
    operating_margin: float | None = None
    net_margin: float | None = None
    dividend_yield: float | None = None
    # Extended fields (key metrics)
    enterprise_value_currency: Currency | None = None
    enterprise_value: float | None = None
    roic: float | None = None
    ev_to_ebitda: float | None = None
    ev_to_sales: float | None = None
    free_cash_flow_yield: float | None = None
    book_value_per_share: float | None = None
    revenue_per_share: float | None = None
    quick_ratio: float | None = None
    interest_coverage: float | None = None
    source: str
    fetched_at: datetime


class EarningsRecord(_FiscalRecord):
    """Earnings report — actual vs estimate for a fiscal period.

    ``fiscal_date`` is the end of the fiscal period when the provider publishes
    it. ``report_date`` is the announcement date when the provider publishes it.
    Either date is None when the provider does not say. A fiscal period end is
    never copied into ``report_date``.
    """

    fiscal_date: date | None = None
    report_date: date | None = None
    report_at: datetime | None = None  # Provider event timestamp with a known offset.
    eps_actual: float | None = None
    eps_estimate: float | None = None
    eps_surprise: float | None = None
    revenue_actual: float | None = None
    revenue_estimate: float | None = None
    source: str
    fetched_at: datetime


class ConsensusMetric(FinanceModel):
    """Dispersion is the high minus low in source units.

    ``reported_stddev`` is a standard deviation the source itself published.
    It is never derived from the range, and the range is never derived from
    it; either may be present without the other.
    """

    mean: float | None = None
    median: float | None = None
    low: float | None = None
    high: float | None = None
    contributors: int | None = None
    dispersion: float | None = None
    reported_stddev: float | None = None
    issue: str | None = None


class ForwardEstimates(FinanceModel):
    """Forward-looking analyst estimates for future periods."""

    symbol: Symbol
    period: str  # e.g., "+1y", "2025-FY"
    fiscal_date: date | None = None
    frequency: Literal["annual", "quarterly"] | None = None
    prior_eps_means: dict[str, float] = Field(default_factory=dict)
    consensus: dict[str, ConsensusMetric] = Field(default_factory=dict)
    horizon: str | None = None  # Provider-relative period, e.g. 0q or +1y.
    eps_basis: str | None = None  # Reported methodology, never inferred from actuals.
    estimate_as_of: datetime | None = None  # Provider vintage, distinct from fetched_at.
    eps_currency: str | None = None
    revenue_currency: str | None = None
    eps_estimate: float | None = None
    revenue_estimate: float | None = None
    revenue_growth: float | None = None  # e.g., 0.15 for 15%
    source: str
    fetched_at: datetime


class InsiderTrade(FinanceModel):
    """SEC Form 4 insider trade filing."""

    symbol: Symbol
    filing_date: date
    trade_date: date | None = None
    insider_name: str
    insider_title: str | None = None
    trade_type: str  # "buy", "sell", "exercise"
    shares: Annotated[float, Field(ge=0)]
    price_per_share: Annotated[float, Field(ge=0)] | None = None
    total_value: float | None = None
    shares_owned_after: float | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# DCF Valuation
# ---------------------------------------------------------------------------


class DCFValuation(FinanceModel):
    """Discounted cash flow valuation estimate."""

    symbol: Symbol
    dcf: float
    stock_price: float
    dcf_date: date
    source: str
    fetched_at: datetime

    @property
    def upside_pct(self) -> float | None:
        """Percentage upside from current price to DCF value."""
        if self.stock_price > 0:
            return round((self.dcf / self.stock_price - 1) * 100, 1)
        return None


# ---------------------------------------------------------------------------
# Alternative & Institutional Data
# ---------------------------------------------------------------------------


class NewsTopic(FinanceModel):
    name: str
    relevance: float | None = None


class TickerSentiment(FinanceModel):
    symbol: str
    label: str | None = None
    score: float | None = None
    relevance: float | None = None
    reasoning: str | None = None


class NewsArticle(FinanceModel):
    """A financial news article. Market-wide queries have no requested symbol."""

    symbol: Symbol | None
    article_id: str | None = None
    revision: str | None = None
    issuer_tag: Literal["matched", "missing", "other", "market"] | None = None
    provider_id: str | None = None
    related_symbols: list[str] = Field(default_factory=list)
    topics: list[NewsTopic] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    category: str | None = None
    event_type: str | None = None
    overall_sentiment_label: str | None = None
    overall_sentiment_score: float | None = None
    ticker_sentiment: list[TickerSentiment] = Field(default_factory=list)
    impact: float | None = None
    impact_unit: str | None = None
    title: str
    publisher: str
    link: str
    published_at: datetime | None
    listed_at: datetime | None = None
    via_search: bool = False
    summary: str | None = None
    source: str
    fetched_at: datetime


class NewsWindow(FinanceModel):
    since: datetime
    until: datetime
    raw_rows: int
    parsed_rows: int
    rejected_tags: int = 0
    earliest: datetime | None
    latest: datetime | None
    issues: list[str]
    error_code: str | None = None


class NewsArchive(FinanceModel):
    """Cache the evidence with its articles, including empty forced responses."""

    source: str
    fetched_at: datetime
    articles: list[NewsArticle]
    windows: list[NewsWindow]
    unresolved_until: datetime | None = None
    boundary_duplicates: int = 0
    revisions: dict[str, list[str]] = Field(default_factory=dict)


class CorporateAction(FinanceModel):
    """Dividend payment or stock split event."""

    symbol: Symbol
    date: date
    action_type: str  # e.g., "dividend" or "split"
    amount: float | None = None  # Dividend amount
    split_ratio: float | None = None  # e.g., 4.0 for a 4-for-1 split
    source: str
    fetched_at: datetime


class InstitutionalHolder(FinanceModel):
    """Institutional ownership record (e.g., from 13F filings)."""

    symbol: Symbol
    holder_name: str
    shares: int
    value: float | None = None
    change: int | None = None
    change_pct: float | None = None
    source: str
    fetched_at: datetime


class AnalystData(FinanceModel):
    """Analyst ratings and price targets."""

    symbol: Symbol
    target_high: float | None = None
    target_low: float | None = None
    target_mean: float | None = None
    target_median: float | None = None
    # Reported aggregate analyst count for targets; distinct from rating_* counts.
    # Never proves individual coverage or target freshness.
    target_analyst_count: Annotated[int, Field(ge=0)] | None = None
    # Reference quote published alongside the targets, not their vintage.
    reference_unit: str | None = None
    reference_price: float | None = None
    reference_at: datetime | None = None
    target_error: str | None = None
    rating_error: str | None = None
    rating_buy: int | None = None
    rating_hold: int | None = None
    rating_sell: int | None = None
    rating_strong_buy: int | None = None
    rating_strong_sell: int | None = None
    source: str
    fetched_at: datetime


class RatingChange(FinanceModel):
    """One analyst rating action (upgrade, downgrade, initiation, ...)."""

    symbol: Symbol
    # Per-target metadata set only when explicitly published by the provider.
    target_published_date: date | None = None
    date: date
    graded_at: datetime | None = None  # Rating action timestamp (UTC), not target publication.
    firm: str
    to_grade: str | None = None
    from_grade: str | None = None
    action: str | None = None  # provider wording: up, down, main, init, reit, ...
    price_target_action: str | None = None  # Raises, Lowers, Maintains, Announces, Adjusts, ...
    price_target: float | None = None
    prior_price_target: float | None = None
    price_target_unit: str | None = None
    price_target_split_basis: Literal["as_reported", "split_adjusted"] | None = None
    in_consensus: bool | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


class GreekModel(FinanceModel):
    model: str = "Black-Scholes-Merton"
    exercise_style: str = "European approximation"
    assumptions: str = (
        "Caller-supplied continuous annual rates. No early exercise or discrete dividends."
    )
    risk_free_rate: float
    dividend_yield: float
    valued_at: datetime
    expires_at: datetime
    years: float
    day_count: str = "ACT/365"
    spot: float | None
    spot_time: datetime | None
    spot_source: str | None
    spot_fetched_at: datetime | None
    error: str | None
    units: dict[str, str] = {
        "delta": "price per spot unit",
        "gamma": "delta per spot unit",
        "theta": "price per calendar day",
        "vega": "price per volatility point",
        "rho": "price per percentage point of rate",
    }


class OptionContract(FinanceModel):
    """A single options contract (call or put).

    Greek fields (``delta`` … ``rho``) and ``smv_vol`` are optional. Providers
    that return chains without greeks leave them ``None``. ``smv_vol`` is a
    smoothed market-volatility input when supplied by a data source.
    """

    contract_symbol: str
    strike: float
    last_price: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: int | None = None
    open_interest: int | None = None
    implied_volatility: float | None = None
    in_the_money: bool | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    rho: float | None = None
    smv_vol: float | None = None
    modeled_greeks: list[str] = []
    greek_exclusion: str | None = None
    # Observation times. Yahoo has only the last trade; Massive also times the quote.
    last_trade_time: datetime | None = None
    quote_time: datetime | None = None
    multiplier: int | None = None  # shares per contract (adjusted deliverables differ)
    # From :func:`option_quote_quality`: two_sided, one_sided, zero or crossed.
    quote_quality: str | None = None
    mid: float | None = None  # set only for a valid two-sided market


def option_quote_quality(bid: float | None, ask: float | None) -> tuple[str, float | None]:
    """Classify a contract's bid/ask and return the midpoint when it is meaningful.

    A midpoint of a zero, one-sided or crossed market is not a price, so it is None.
    """
    if not bid and not ask:
        return "zero", None
    if not bid or not ask:
        return "one_sided", None
    if bid > ask:
        return "crossed", None
    return "two_sided", round((bid + ask) / 2, 4)


class OptionChain(FinanceModel):
    """The complete option chain for a specific expiration date."""

    symbol: Symbol
    expiration_date: date
    calls: list[OptionContract]
    puts: list[OptionContract]
    source: str
    fetched_at: datetime
    greek_model: GreekModel | None = None

    def wire(self) -> dict[str, object]:
        if self.greek_model:
            return self.model_dump(mode="json")
        raw = {"__all__": {"modeled_greeks", "greek_exclusion"}}
        return self.model_dump(
            mode="json", exclude={"greek_model": True, "calls": raw, "puts": raw}
        )


# ---------------------------------------------------------------------------
# Earnings Calendar
# ---------------------------------------------------------------------------


class EarningsCalendarEntry(FinanceModel):
    """Scheduled or recent earnings report for a single company."""

    symbol: Symbol
    report_date: date
    year: int | None = None
    quarter: int | None = None
    eps_estimate: float | None = None
    eps_actual: float | None = None
    revenue_estimate: float | None = None
    revenue_actual: float | None = None
    time_of_day: str | None = None  # "bmo", "amc", "dmh", or None
    # True when report_date is the provider's estimate, False when the company
    # confirmed it, None when the provider does not say.
    date_is_estimate: bool | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Economic (Macro) Calendar
# ---------------------------------------------------------------------------


def _signed_diff(left: float | None, right: float | None) -> float | None:
    """Return ``left - right`` without binary float noise, or ``None`` if unavailable."""
    if left is None or right is None:
        return None
    diff = float(Decimal(str(left)) - Decimal(str(right)))
    if not math.isfinite(diff):
        return None
    return 0.0 if diff == 0.0 else diff


def _combine_scheduled_at(event_date: date, event_time: str, timezone: str) -> datetime | None:
    """Combine a date, HH:MM clock time and verified timezone into an aware datetime."""
    try:
        parsed_time = time.fromisoformat(event_time)
        tz = UTC if timezone == "UTC" else ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError, KeyError):
        return None
    return datetime.combine(event_date, parsed_time, tz)


class EconomicEvent(FinanceModel):
    """A scheduled macroeconomic data release or central bank event."""

    event: str
    event_date: date
    event_time: str | None = None  # HH:MM when known; check timezone and timezone_basis
    timezone: str | None = None  # IANA or "UTC" only when verified; else None
    timezone_basis: Literal["adapter_utc", "provider", "unknown", "date_only"] = "unknown"
    scheduled_at: AwareDatetime | None = None  # Aware timestamp only when timezone is verified
    country: str | None = None  # ISO 3166-1 alpha-2 (e.g. "US", "EU")
    currency: str | None = None  # currency affected (e.g. "USD")
    unit: str | None = None  # provider unit (e.g. "%", "K", "B"), or None when unknown
    unit_basis: Literal["provider", "unknown"] = "unknown"
    estimate: float | None = None
    actual: float | None = None
    previous: float | None = None
    previous_original: float | None = None
    previous_revised: float | None = None
    prior_basis: Literal["revised", "original", "provider_unspecified", "missing"] = "missing"
    # True when provider evidence shows a revised prior, False when original
    # and revised are both reported equal (zero revision), None when unreported
    # or unknown.
    previous_is_revised: bool | None = None
    prior_revision_status: Literal["revised", "unchanged", "unreported", "unknown"] = "unknown"
    prior_revision: float | None = None  # signed previous_revised - previous_original
    actual_minus_estimate: float | None = None  # signed actual - estimate in reported unit
    actual_minus_prior: float | None = None  # signed actual - previous (see prior_basis)
    reference_period: str | None = None
    impact: str | None = None  # "high", "medium", "low", or None
    source: str
    fetched_at: datetime

    @model_validator(mode="after")
    def _populate_macro_fields(self) -> Self:
        def _set(name: str, value: object) -> None:
            object.__setattr__(self, name, value)

        for field in ("event_time", "timezone", "country", "currency", "unit", "reference_period"):
            if getattr(self, field) == "":
                _set(field, None)
        for field in ("estimate", "actual", "previous", "previous_original", "previous_revised"):
            value = getattr(self, field)
            if value is not None and not math.isfinite(value):
                _set(field, None)

        _set("unit_basis", "provider" if self.unit is not None else "unknown")

        tz = self.timezone
        if self.event_time is None:
            tz, tz_basis, scheduled = None, "date_only", None
        elif self.source == "yfinance" and (
            tz == "UTC" or not {"timezone", "timezone_basis"}.intersection(self.model_fields_set)
        ):
            # The Yahoo adapter converts each aware event timestamp to UTC.
            tz, tz_basis = "UTC", "adapter_utc"
            scheduled = _combine_scheduled_at(self.event_date, self.event_time, tz)
        elif tz:
            tz_basis = "provider"
            scheduled = _combine_scheduled_at(self.event_date, self.event_time, tz)
        else:
            tz_basis, scheduled = "unknown", None
        _set("timezone", tz)
        _set("timezone_basis", tz_basis)
        _set("scheduled_at", scheduled)

        orig, rev = self.previous_original, self.previous_revised
        prev = self.previous
        if prev is None and rev is not None:
            prev = rev
        if prev is None:
            prior_basis = "missing"
        elif prev == rev:
            prior_basis = "revised"
        elif prev == orig:
            prior_basis = "original"
        else:
            prior_basis = "provider_unspecified"
        prior_revision = _signed_diff(rev, orig)
        if prior_revision is not None:
            is_revised: bool | None = prior_revision != 0.0
            rev_status: Literal["revised", "unchanged", "unreported", "unknown"] = (
                "revised" if is_revised else "unchanged"
            )
        elif rev is not None:
            is_revised, rev_status = True, "revised"
        else:
            is_revised = None
            rev_status = "unreported" if orig is not None and prev is not None else "unknown"

        _set("previous", prev)
        _set("prior_basis", prior_basis)
        _set("previous_is_revised", is_revised)
        _set("prior_revision_status", rev_status)
        _set("prior_revision", prior_revision)
        _set("actual_minus_estimate", _signed_diff(self.actual, self.estimate))
        _set("actual_minus_prior", _signed_diff(self.actual, prev))
        return self


class TreasuryRate(FinanceModel):
    """US Treasury yield-curve observation for one date."""

    date: date
    month_1: float | None = None
    month_1_5: float | None = None
    month_2: float | None = None
    month_3: float | None = None
    month_4: float | None = None
    month_6: float | None = None
    year_1: float | None = None
    year_2: float | None = None
    year_3: float | None = None
    year_5: float | None = None
    year_7: float | None = None
    year_10: float | None = None
    year_20: float | None = None
    year_30: float | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Peer Companies
# ---------------------------------------------------------------------------


class PeerCompany(FinanceModel):
    """A company identified as a peer or competitor."""

    symbol: Symbol
    name: str | None = None
    price: float | None = None
    market_cap: int | None = None
    source: str
    fetched_at: datetime


class SymbolMatch(FinanceModel):
    """A security that matches a free-text symbol search.

    ``symbol`` is a plain string, not :data:`Symbol`: search results include
    futures and currency pairs (``SAAPL=F``, ``EURUSD=X``) that the strict
    equity pattern rejects.
    """

    symbol: str = Field(min_length=1, max_length=32)
    name: str | None = None
    exchange: str | None = None
    asset_type: str | None = None
    source: str
    fetched_at: datetime


class FundHolding(FinanceModel):
    """One position in an ETF or mutual fund portfolio."""

    fund_symbol: Symbol
    symbol: str | None = None
    name: str | None = None
    weight_pct: float | None = None  # percent of net assets, e.g. 7.2 == 7.2%
    source: str
    fetched_at: datetime


class FundSectorWeight(FinanceModel):
    """One sector slice of an ETF or fund portfolio, in percent."""

    fund_symbol: Symbol
    sector: str
    weight_pct: float | None = None  # percent of net assets
    source: str
    fetched_at: datetime


class SecFiling(FinanceModel):
    """One SEC filing (10-K, 10-Q, 8-K, Form 4, ...) by a company."""

    symbol: Symbol
    filing_date: date
    form_type: str
    accession: str | None = None
    cik: str | None = None
    items: list[str] = Field(default_factory=list)
    period_end: date | None = None
    accepted_at: datetime | None = None
    description: str | None = None
    url: str | None = None
    source: str
    fetched_at: datetime


UnsearchedReason = Literal[
    "request_cap",
    "archive_missing",
    "archive_fetch_failed",
    "archive_malformed",
    "archive_incomplete",
    "untrusted_archive_path",
    "unverified_cik",
    "manifest_missing",
    "archives_not_queried",
    "target_satisfied",
    "outside_accession_year",
]


class UnsearchedRange(FinanceModel):
    """Date interval (or undated archive set) not completely searched."""

    start: date | None = None
    end: date | None = None
    reason: UnsearchedReason
    archive_count: int = Field(default=0, ge=0)
    archives: list[str] = Field(default_factory=list)


class SecSubmissionsCoverage(FinanceModel):
    """Coverage accounting for a recent-only or archive-backed submissions query."""

    cik: str
    cik_verified: bool
    scope: Literal["recent_only", "recent_and_archives"]
    recent_from: date | None = None
    recent_to: date | None = None
    searched_from: date | None = None
    searched_to: date | None = None
    manifest_earliest: date | None = None
    manifest_latest: date | None = None
    archives_total: int = 0
    archives_candidate: int = 0
    archives_fetched: int = 0
    archives_failed: int = 0
    max_archive_requests: int
    request_capped: bool = False
    duplicate_accessions: int = 0
    skipped_rows: int = 0
    request_satisfied: bool = True
    history_complete: bool = False
    gaps: list[str] = Field(default_factory=list)
    unsearched_ranges: list[UnsearchedRange] = Field(default_factory=list)


class SecSubmissionsResult(FinanceModel):
    """Deduplicated SEC filings and coverage evidence for a submissions query."""

    symbol: str
    cik: str
    filings: list[SecFiling]
    coverage: SecSubmissionsCoverage


class SecFilingDocument(FinanceModel):
    """Plain text of one SEC filing's primary document."""

    symbol: Symbol
    form_type: str
    filing_date: date
    url: str
    html: str | None = None
    text: str
    source: str
    fetched_at: datetime


class SecFullTextHit(FinanceModel):
    """One EDGAR full-text search hit (relevance-ordered, bounded)."""

    id: str | None
    accession: str | None
    ciks: list[str]
    display_names: list[str]
    form: str | None
    file_date: str | None
    period_ending: str | None
    file_type: str | None


class SecFullTextResult(FinanceModel):
    """Bounded EDGAR full-text search result with its total hit count."""

    total: int | None
    total_relation: str | None
    hits: list[SecFullTextHit]


class SecFilingSection(FinanceModel):
    """One section (or a page of it) of an SEC filing, as plain text.

    ``text`` holds ``[offset, offset + len(text))`` of the section;
    ``next_offset`` is ``None`` when this page reaches the end.
    """

    symbol: Symbol
    form_type: str
    filing_date: date
    accession: str | None = None
    cik: str | None = None
    availability: Literal["available", "incorporated_by_reference"] = "available"
    section: str
    title: str
    text: str
    offset: int
    total_chars: int
    next_offset: int | None = None
    url: str
    source: str
    fetched_at: datetime


class IpoCalendarEntry(FinanceModel):
    """A scheduled, priced, or withdrawn initial public offering."""

    company: str
    ipo_date: date
    symbol: str | None = None  # often unassigned before pricing
    exchange: str | None = None
    price_low: float | None = None
    price_high: float | None = None
    price: float | None = None
    shares: int | None = None
    status: str | None = None  # provider wording: expected, priced, withdrawn, ...
    source: str
    fetched_at: datetime


class SplitCalendarEntry(FinanceModel):
    """A scheduled stock split."""

    symbol: Symbol
    split_date: date
    split_ratio: float  # new shares per old share: 4.0 = 4-for-1, 0.5 = 1-for-2
    company: str | None = None
    source: str
    fetched_at: datetime


class MarketStatus(FinanceModel):
    """Whether an exchange's regular session is open now."""

    market: str
    is_open: bool
    session: str | None = None  # pre-market, regular, post-market, closed, ...
    holiday: str | None = None
    open_time: datetime | None = None
    close_time: datetime | None = None
    timezone: str | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Market Screeners & Sector Overviews
# ---------------------------------------------------------------------------


class ScreenerResult(FinanceModel):
    """A single equity returned by a stock screener query."""

    symbol: Symbol
    company_name: str | None = None
    market_cap: float | None = None
    sector: str | None = None
    industry: str | None = None
    price: float | None = None
    volume: int | None = None
    source: str
    fetched_at: datetime


class SectorInfo(FinanceModel):
    """Overview of a market sector or industry."""

    name: str
    market_weight: float | None = None
    ytd_return: float | None = None
    top_companies: list[str] | None = None
    source: str
    fetched_at: datetime


# ---------------------------------------------------------------------------
# Sentiment & Short Interest
# ---------------------------------------------------------------------------


class OptionsAnalytics(FinanceModel):
    """Aggregated put/call metrics across option expirations for a symbol.

    ``oi_reliable`` flags whether open-interest totals passed a plausibility
    check (see ``options.core.assess_oi_reliability``); when ``False``,
    ``pcr_oi`` is forced to ``None`` and ``oi_warning`` explains why —
    consumers should fall back to volume/premium-flow analysis instead of
    OI-based structure (walls, max pain, GEX).
    """

    symbol: str
    pcr_volume: float | None = None
    pcr_oi: float | None = None
    total_put_volume: int = 0
    total_call_volume: int = 0
    total_put_oi: int = 0
    total_call_oi: int = 0
    oi_reliable: bool = True
    oi_warning: str | None = None
    expirations_requested: int = 0
    expirations_used: int = 0
    expirations_failed: list[date] = Field(default_factory=list)
    coverage_warning: str | None = None
    source: str
    fetched_at: datetime


class ShortInterest(FinanceModel):
    """Short interest data for a symbol."""

    symbol: str
    short_interest: int | None = None
    short_float_pct: float | None = None
    days_to_cover: float | None = None
    avg_daily_volume: int | None = None
    settlement_date: date | None = None
    source: str
    fetched_at: datetime


class MarketSentiment(FinanceModel):
    """Market-wide put/call ratio data."""

    pcr_equity: float | None = None
    pcr_index: float | None = None
    pcr_total: float | None = None
    as_of_date: date | None = None
    source: str
    fetched_at: datetime
