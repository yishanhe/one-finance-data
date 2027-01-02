"""Abstract base class for all financial data providers.

Each provider implements the endpoints it supports and leaves the rest
as the default ``NotSupportedError``-raising stubs.  Capability is
discoverable at runtime via ``provider.supports("ratios")``.

See design doc §9 for the full interface contract.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Any, ClassVar

from onefinance.core.errors import FinanceError, NotSupportedError
from onefinance.core.macro_series import RawObservation
from onefinance.core.models import (
    AnalystData,
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    CorporateAction,
    DCFValuation,
    EarningsCalendarEntry,
    EarningsRecord,
    EconomicEvent,
    FinancialRatios,
    ForwardEstimates,
    FundHolding,
    FundSectorWeight,
    IncomeStatement,
    InsiderTrade,
    InstitutionalHolder,
    IpoCalendarEntry,
    MarketSentiment,
    MarketStatus,
    NewsArticle,
    OptionChain,
    PeerCompany,
    PriceBar,
    Quote,
    RatingChange,
    ScreenerResult,
    SecFiling,
    SecFilingDocument,
    SectorInfo,
    ShortInterest,
    SplitCalendarEntry,
    SymbolMatch,
    TreasuryRate,
)

# Maps endpoint name → method name for capability discovery
_ENDPOINT_METHODS: dict[str, str] = {
    "price_history": "get_price_history",
    "quote": "get_quote",
    "quotes": "get_quotes",
    "financials": "get_financials",
    "info": "get_info",
    "infos": "get_infos",
    "ratios": "get_ratios",
    "earnings": "get_earnings",
    "insider_trades": "get_insider_trades",
    "dcf": "get_dcf",
    "news": "get_news",
    "corporate_actions": "get_corporate_actions",
    "institutional_holders": "get_institutional_holders",
    "analyst_data": "get_analyst_data",
    "options_expirations": "get_options_expirations",
    "option_chain": "get_option_chain",
    "forward_estimates": "get_forward_estimates",
    "screen_stocks": "screen_stocks",
    "sector_overview": "get_sector_overview",
    "earnings_calendar": "get_earnings_calendar",
    "economic_calendar": "get_economic_calendar",
    "treasury_rates": "get_treasury_rates",
    "macro_series": "get_macro_observations",
    "real_treasury_rates": "get_real_treasury_rates",
    "short_interest": "get_short_interest",
    "short_interest_history": "get_short_interest_history",
    "market_sentiment": "get_market_sentiment",
    "peers": "get_peers",
    "symbol_search": "search_symbols",
    "fund_holdings": "get_fund_holdings",
    "fund_sector_weights": "get_fund_sector_weights",
    "rating_changes": "get_rating_changes",
    "mutual_fund_holders": "get_mutual_fund_holders",
    "sec_filings": "get_sec_filings",
    "sec_filing_text": "get_sec_filing_text",
    "next_earnings": "get_next_earnings",
    "ipo_calendar": "get_ipo_calendar",
    "splits_calendar": "get_splits_calendar",
    "market_status": "get_market_status",
    "industry_overview": "get_industry_overview",
}


class QuoteBatch(list[Quote]):
    """Successful quotes plus symbol-specific errors from a concurrent fan-out."""

    def __init__(self, quotes: list[Quote], errors: dict[str, FinanceError]) -> None:
        super().__init__(quotes)
        self.errors = errors


class BaseProvider(ABC):
    """Abstract base for financial data provider adapters.

    Subclasses must set ``name`` and override the endpoint methods they
    support.  Default implementations raise ``NotSupportedError`` so the
    router can transparently skip unsupported endpoints.

    Subclasses must also implement ``is_rate_limited()`` and
    ``cooldown_for()`` so the router can handle quota exhaustion
    generically.
    """

    name: str

    #: Endpoint → result fields this provider is structurally unable to
    #: populate (the upstream API simply has no such field).  The router
    #: uses this to prefetch the augment filler *concurrently* with the
    #: primary call instead of paying a serial second request after it.
    #: Only declare fields that are missing on every response — transient
    #: gaps are handled by the normal (serial) augment path.
    KNOWN_MISSING_FIELDS: ClassVar[dict[str, frozenset[str]]] = {}

    # -------------------------------------------------------------------
    # Data endpoint defaults — override in subclass to add support
    # -------------------------------------------------------------------

    def get_price_history(
        self,
        symbol: str,
        start: date,
        end: date,
        interval: str = "1d",
    ) -> list[PriceBar]:
        """Fetch OHLCV bars for *symbol* between *start* and *end*."""
        raise NotSupportedError(self.name, "price_history")

    def get_quote(self, symbol: str) -> Quote:
        """Fetch current quote for *symbol*."""
        raise NotSupportedError(self.name, "quote")

    def get_quotes(self, symbols: list[str]) -> list[Quote]:
        """Fetch current quotes for a list of *symbols*.

        Providers that natively support batching should override this.
        The default implementation falls back to concurrent single requests.
        """
        import concurrent.futures

        # If it doesn't even support single quote, fail early.
        if not self.supports("quote"):
            raise NotSupportedError(self.name, "quotes")

        quotes_by_symbol: dict[str, Quote] = {}
        errors: dict[str, FinanceError] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(symbols), 10)) as executor:
            futures = {executor.submit(self.get_quote, symbol): symbol for symbol in symbols}
            for future, symbol in ((future, futures[future]) for future in futures):
                try:
                    quotes_by_symbol[symbol] = future.result()
                except FinanceError as exc:
                    errors[symbol] = exc
        if len(symbols) == 1 and errors:
            raise next(iter(errors.values()))
        return QuoteBatch(
            [quotes_by_symbol[symbol] for symbol in symbols if symbol in quotes_by_symbol], errors
        )

    def get_financials(
        self,
        symbol: str,
        statement: str,
        period: str,
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        """Fetch financial statements for *symbol*."""
        raise NotSupportedError(self.name, "financials")

    def get_info(self, symbol: str) -> CompanyInfo:
        """Fetch company profile information for *symbol*."""
        raise NotSupportedError(self.name, "info")

    def get_infos(self, symbols: list[str]) -> list[CompanyInfo]:
        """Fetch company profiles for a list of *symbols*.

        Providers that natively support profile batching should override this.
        The default implementation falls back to concurrent single requests.
        """
        import concurrent.futures

        if not self.supports("info"):
            raise NotSupportedError(self.name, "infos")

        infos = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(symbols), 10)) as executor:
            for info in executor.map(self.get_info, symbols):
                infos.append(info)
        return infos

    def get_ratios(
        self,
        symbol: str,
        period: str,
    ) -> list[FinancialRatios]:
        """Fetch financial ratios for *symbol*."""
        raise NotSupportedError(self.name, "ratios")

    def get_earnings(self, symbol: str) -> list[EarningsRecord]:
        """Fetch earnings records for *symbol*."""
        raise NotSupportedError(self.name, "earnings")

    def get_insider_trades(
        self,
        symbol: str,
        since: date | None = None,
    ) -> list[InsiderTrade]:
        """Fetch insider trades for *symbol*."""
        raise NotSupportedError(self.name, "insider_trades")

    def get_dcf(self, symbol: str) -> DCFValuation:
        """Fetch DCF valuation for *symbol*."""
        raise NotSupportedError(self.name, "dcf")

    def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
        """Fetch recent news articles for *symbol*."""
        raise NotSupportedError(self.name, "news")

    def query_news(
        self,
        symbol: str | None,
        limit: int,
        *,
        start: datetime | None = None,
        stop: datetime | None = None,
    ) -> list[NewsArticle]:
        """Request market-wide or historical news only when the feed supports it."""
        if symbol is None or start or stop:
            raise NotSupportedError(self.name, "news")
        return self.get_news(symbol, limit)

    def get_corporate_actions(self, symbol: str) -> list[CorporateAction]:
        """Fetch dividend and split history for *symbol*."""
        raise NotSupportedError(self.name, "corporate_actions")

    def get_institutional_holders(self, symbol: str) -> list[InstitutionalHolder]:
        """Fetch top institutional holders for *symbol*."""
        raise NotSupportedError(self.name, "institutional_holders")

    def get_analyst_data(self, symbol: str) -> AnalystData:
        """Fetch analyst price targets and ratings for *symbol*."""
        raise NotSupportedError(self.name, "analyst_data")

    def get_forward_estimates(self, symbol: str) -> list[ForwardEstimates]:
        """Fetch forward-looking consensus estimates for future periods."""
        raise NotSupportedError(self.name, "forward_estimates")

    def get_options_expirations(self, symbol: str) -> list[date]:
        """Fetch available option expiration dates for *symbol*."""
        raise NotSupportedError(self.name, "options_expirations")

    def get_option_chain(self, symbol: str, expiration: date) -> OptionChain:
        """Fetch the option chain for *symbol* and *expiration*."""
        raise NotSupportedError(self.name, "option_chain")

    def screen_stocks(self, query: str) -> list[ScreenerResult]:
        """Screen stocks based on a provider-specific query string."""
        raise NotSupportedError(self.name, "screen_stocks")

    def get_sector_overview(self, sector: str) -> SectorInfo:
        """Fetch overview for a specific sector."""
        raise NotSupportedError(self.name, "sector_overview")

    def get_earnings_calendar(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[EarningsCalendarEntry]:
        """Fetch scheduled earnings releases for a date range."""
        raise NotSupportedError(self.name, "earnings_calendar")

    def get_economic_calendar(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[EconomicEvent]:
        """Fetch macro economic events (CPI, FOMC, GDP, NFP…) for a date range."""
        raise NotSupportedError(self.name, "economic_calendar")

    def get_treasury_rates(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[TreasuryRate]:
        """Fetch US Treasury yield-curve observations for a date range."""
        raise NotSupportedError(self.name, "treasury_rates")

    def get_macro_observations(
        self,
        code: str,
        start: date,
        end: date,
        vintage_date: date | None = None,
    ) -> list[RawObservation]:
        """Fetch raw macro observations for a FRED series *code*."""
        raise NotSupportedError(self.name, "macro_series")

    def get_real_treasury_rates(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[TreasuryRate]:
        """Fetch daily Treasury inflation-protected par yields."""
        raise NotSupportedError(self.name, "real_treasury_rates")

    def get_short_interest(self, symbol: str) -> ShortInterest:
        """Fetch short interest data for *symbol*."""
        raise NotSupportedError(self.name, "short_interest")

    def get_short_interest_history(self, symbol: str) -> list[ShortInterest]:
        raise NotSupportedError(self.name, "short_interest_history")

    def get_market_sentiment(self) -> MarketSentiment:
        """Fetch market-wide put/call ratio data."""
        raise NotSupportedError(self.name, "market_sentiment")

    def get_peers(self, symbol: str) -> list[PeerCompany]:
        """Fetch peer/comparable companies for *symbol*."""
        raise NotSupportedError(self.name, "peers")

    def search_symbols(self, query: str, limit: int = 10) -> list[SymbolMatch]:
        """Find securities whose symbol or name matches *query*."""
        raise NotSupportedError(self.name, "symbol_search")

    def get_fund_holdings(self, symbol: str) -> list[FundHolding]:
        """Fetch the top portfolio positions of the ETF or fund *symbol*."""
        raise NotSupportedError(self.name, "fund_holdings")

    def get_fund_sector_weights(self, symbol: str) -> list[FundSectorWeight]:
        """Fetch the sector breakdown of the ETF or fund *symbol*."""
        raise NotSupportedError(self.name, "fund_sector_weights")

    def get_rating_changes(self, symbol: str) -> list[RatingChange]:
        """Fetch analyst upgrades, downgrades, and initiations for *symbol*."""
        raise NotSupportedError(self.name, "rating_changes")

    def get_mutual_fund_holders(self, symbol: str) -> list[InstitutionalHolder]:
        """Fetch the mutual funds that hold the most shares of *symbol*."""
        raise NotSupportedError(self.name, "mutual_fund_holders")

    def get_sec_filings(self, symbol: str) -> list[SecFiling]:
        """Fetch recent SEC filings by *symbol*, newest first."""
        raise NotSupportedError(self.name, "sec_filings")

    def get_next_earnings(self, symbol: str) -> EarningsCalendarEntry:
        """Fetch *symbol*'s next scheduled earnings report (today or later)."""
        raise NotSupportedError(self.name, "next_earnings")

    def get_sec_filing_text(self, filing: SecFiling) -> SecFilingDocument:
        """Fetch *filing*'s primary document and convert it to plain text."""
        raise NotSupportedError(self.name, "sec_filing_text")

    def get_ipo_calendar(self, start: date, end: date) -> list[IpoCalendarEntry]:
        """Fetch IPOs dated within ``[start, end]``."""
        raise NotSupportedError(self.name, "ipo_calendar")

    def get_splits_calendar(self, start: date, end: date) -> list[SplitCalendarEntry]:
        """Fetch stock splits dated within ``[start, end]``."""
        raise NotSupportedError(self.name, "splits_calendar")

    def get_market_status(self, market: str) -> MarketStatus:
        """Fetch whether *market* (e.g. ``"US"``) is open now."""
        raise NotSupportedError(self.name, "market_status")

    def get_industry_overview(self, industry: str) -> SectorInfo:
        """Fetch an overview of *industry* (e.g. ``"semiconductors"``)."""
        raise NotSupportedError(self.name, "industry_overview")

    # -------------------------------------------------------------------
    # Rate-limit handling — must be implemented by every provider
    # -------------------------------------------------------------------

    @abstractmethod
    def is_rate_limited(self, response: Any) -> bool:
        """Return ``True`` if *response* indicates a rate-limit hit."""

    @abstractmethod
    def cooldown_for(self, response: Any) -> float:
        """Seconds to wait before retrying this provider."""

    # -------------------------------------------------------------------
    # Capability discovery
    # -------------------------------------------------------------------

    def supports(self, endpoint: str) -> bool:
        """Return ``True`` if this provider overrides the given endpoint.

        Works by checking whether the method on this instance is
        different from the default stub on ``BaseProvider``.
        """
        method_name = _ENDPOINT_METHODS.get(endpoint)
        if method_name is None:
            return False
        if endpoint == "quotes":
            return self.supports("quote")
        if endpoint == "infos":
            return self.supports("info")

        # If the method on the subclass is the same object as on
        # BaseProvider, it hasn't been overridden.
        own_method = getattr(type(self), method_name, None)
        base_method = getattr(BaseProvider, method_name, None)
        return own_method is not base_method

    def supports_symbol(self, endpoint: str, symbol: str) -> bool:
        """Return ``False`` if this provider can never serve *symbol*.

        A static check (no API call). Override it in a provider that serves a
        fixed symbol set, so the router does not select it for other symbols.
        """
        return True

    @property
    def supported_endpoints(self) -> list[str]:
        """List of endpoint names this provider supports."""
        return [ep for ep in _ENDPOINT_METHODS if self.supports(ep)]
