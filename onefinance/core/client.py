"""OneFinanceClient — the public API.

Presents a single uniform interface across providers with transparent
caching and config-driven tier-walking via the ``ProviderRouter``.

See design doc §5 (architecture) and §11 (public API).
"""

from __future__ import annotations

import contextvars
import logging
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

if TYPE_CHECKING:
    from concurrent.futures import Future

    from onefinance.core.accounting_events import AccountingEvents
    from onefinance.core.action_history import ActionHistory
    from onefinance.core.adjustments import AdjustmentBridge
    from onefinance.core.analyst_sentiment import AnalystSentimentChanges
    from onefinance.core.article_detail import ArticleDetail
    from onefinance.core.bands import ValuationBands
    from onefinance.core.bond import BondRelativeValue
    from onefinance.core.bond_futures_basis import BondFuturesBasisReport
    from onefinance.core.bond_portfolio import FixedIncomePortfolio
    from onefinance.core.brief import MorningBrief
    from onefinance.core.buyer_candidates import BuyerCandidates
    from onefinance.core.catalysts import CatalystCalendar
    from onefinance.core.comps import PeerComparison
    from onefinance.core.consensus_sources import ConsensusSources
    from onefinance.core.credit_cost import CreditDebtCost
    from onefinance.core.curve import TreasuryCurve
    from onefinance.core.dcf_model import DiscountedCashFlow
    from onefinance.core.deal_events import PublicDealEvents
    from onefinance.core.drivers import DriverHistory
    from onefinance.core.event_expectations import EventExpectationsReport
    from onefinance.core.exhibits import ExhibitPage
    from onefinance.core.filing_diff import FilingDiff
    from onefinance.core.filing_tables import FilingTables
    from onefinance.core.fund_lookthrough import LookthroughReport
    from onefinance.core.funding_history import FundingHistoryReport
    from onefinance.core.futures import FuturesReport
    from onefinance.core.fx_carry import FxCarryReport
    from onefinance.core.guidance import GuidanceHistory
    from onefinance.core.identity import IdentityCheck
    from onefinance.core.insider_activity import InsiderActivity
    from onefinance.core.lbo_scenarios import LboScenarios
    from onefinance.core.macro_series import MacroSearchResult, MacroSeries, RawObservation
    from onefinance.core.merger_analysis import MergerAnalysis
    from onefinance.core.model_diff import ModelDiff
    from onefinance.core.ntm import NextTwelveMonths
    from onefinance.core.ownership_changes import OwnershipChanges
    from onefinance.core.peer_readthrough import PeerReadThrough
    from onefinance.core.performance import Performance
    from onefinance.core.portfolio import PortfolioReport
    from onefinance.core.portfolio_allocation import AllocationReport
    from onefinance.core.precedent_transactions import PrecedentTransactions
    from onefinance.core.preview import EarningsPreview
    from onefinance.core.private_benchmark import PrivateBenchmark
    from onefinance.core.proxy_governance import ProxyGovernance
    from onefinance.core.reactions import ReactionStudy
    from onefinance.core.reconciliations import IssuerBridge
    from onefinance.core.release_guidance import ReleaseGuidance
    from onefinance.core.research import ResearchBatch
    from onefinance.core.review import EarningsReview
    from onefinance.core.revisions import Revisions
    from onefinance.core.risk import RiskReport
    from onefinance.core.scenarios import Scenarios
    from onefinance.core.sector_valuation import SectorValuation
    from onefinance.core.series import PriceReference, PriceSeries
    from onefinance.core.shares import ShareBridge
    from onefinance.core.short_positioning import ShortPositioning
    from onefinance.core.snapshot import TickerSnapshot
    from onefinance.core.social import SocialReport
    from onefinance.core.sotp import SumOfParts
    from onefinance.core.special_situations import SpecialSituations
    from onefinance.core.statement_check import StatementCheck
    from onefinance.core.swap_curve import SwapCurveReport
    from onefinance.core.theme_exposure import ThemeExposure
    from onefinance.core.transcript import TranscriptEvidence
    from onefinance.core.trends import TrendHistory
    from onefinance.core.unit_economics import UnitEconomics
    from onefinance.core.valuation import EnterpriseValue
    from onefinance.core.volatility import Volatility
    from onefinance.core.wacc import CostOfCapital
    from onefinance.indicators.core import TechnicalIndicators
    from onefinance.indicators.series_history import IndicatorHistory
    from onefinance.options.core import GEXSnapshot, MaxPainResult
    from onefinance.options.strategy import OptionStrategy
    from onefinance.options.surface import VolatilitySurface

from onefinance.audit._capture import CacheActivity, capture_cache_activity, merge_activity
from onefinance.audit._recorder import AuditContext, AuditRecorder
from onefinance.audit.log import AuditLog
from onefinance.audit.models import AuditStats
from onefinance.cache.keys import make_key
from onefinance.cache.manager import (
    CacheManager,
    default_ttl,
    missing_sessions,
    price_bar_is_settled,
    ttl_for_option_chain,
    ttl_for_price_bars,
    ttl_for_price_history,
    ttl_for_quote,
)
from onefinance.core._augmentation import missing_fields
from onefinance.core._cached_dispatch import CachedDispatcher
from onefinance.core._symbols import normalize_symbol
from onefinance.core.config import OneFinanceConfig, load_config
from onefinance.core.errors import (
    FinanceError,
    InsufficientDataError,
    InvalidArgumentError,
    NotSupportedError,
    ProviderError,
)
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
    NewsArchive,
    NewsArticle,
    OptionChain,
    OptionsAnalytics,
    PeerCompany,
    PriceBar,
    Quote,
    RatingChange,
    ScreenerResult,
    SecFiling,
    SecFilingSection,
    SecSubmissionsResult,
    SectorInfo,
    ShortInterest,
    SplitCalendarEntry,
    SymbolMatch,
    TreasuryRate,
)
from onefinance.core.news import NewsPage
from onefinance.core.quality import usable_ratios, usable_statement
from onefinance.core.router import ProviderRouter
from onefinance.core.units import foreign_filing
from onefinance.options.core import IVRankResult
from onefinance.providers.base import BaseProvider, QuoteBatch

logger = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")
B = TypeVar("B")

# Only bound in the two snapshot jobs that consume the overview quote.
_snapshot_quote: contextvars.ContextVar[tuple[OneFinanceClient, str, Future[Quote]] | None] = (
    contextvars.ContextVar("snapshot_quote", default=None)
)

# Always fetch this many news articles and cache the full set; callers slice to their limit.
# Prevents limit=10 and limit=20 from producing separate cache keys for identical data.
_NEWS_FETCH_MAX = 50
# Same idea for symbol search.
_SEARCH_FETCH_MAX = 25


def _require_rows[Row](
    result: list[Row], *, forced: bool, provider: BaseProvider, what: str
) -> list[Row]:
    """Raise on an empty list so the router tries the next provider.

    Coverage differs by provider, so one provider's empty answer must not be
    cached over another's data. A forced provider returns its answer as is.
    """
    if not forced and not result:
        raise ProviderError(
            code="DATA_NOT_FOUND",
            message=f"No {what} via {provider.name}",
            provider=provider.name,
            retry_safe=True,
        )
    return result


@dataclass(frozen=True, slots=True)
class _DateKeyedCacheKeys:
    cache_key: str
    lkg_key: str


def _date_keyed_cache_keys(data_type: str, **params: Any) -> _DateKeyedCacheKeys:
    """Build today's cache key plus the date-free last-known-good key."""
    return _DateKeyedCacheKeys(
        cache_key=make_key(data_type, **params, date=date.today()),
        lkg_key=make_key(data_type, **params),
    )


class OneFinanceClient:
    """Unified financial data client with transparent caching.

    Supports two construction modes:

    1.  **Explicit providers** — pass a list of ``BaseProvider`` instances
        and optionally a config for tier tables / cooldowns.
    2.  **Config-only** — pass a YAML config path; providers are
        instantiated from config (future: auto-discovery).

    Parameters
    ----------
    providers:
        One or more provider instances.  When combined with *config*,
        the router uses the config's tier tables to order them.
    config:
        Path to a YAML config file, or a pre-built ``OneFinanceConfig``.
        When ``None``, sensible defaults are used.
    cache_dir:
        Directory for the diskcache store.  Overrides config.
    cache_size_limit_gb:
        Max cache size in GB (LRU eviction when exceeded).
    """

    def __init__(
        self,
        providers: list[BaseProvider] | BaseProvider | None = None,
        *,
        config: str | Path | OneFinanceConfig | None = None,
        cache_dir: str | Path | None = None,
        cache_size_limit_gb: float | None = None,
        audit: bool = True,
        audit_log_path: str | Path | None = None,
        audit_retention_days: int = 30,
        fallback_order: list[str] | None = None,
    ) -> None:
        # Load config
        if isinstance(config, OneFinanceConfig):
            self._config = config
        else:
            self._config = load_config(config)

        # Per-call override trumps config fallback_order.
        if fallback_order is not None:
            self._config.fallback_order = fallback_order

        # Normalise providers to a dict keyed by name
        if providers is None:
            providers = _providers_from_config(self._config)
        elif isinstance(providers, BaseProvider):
            providers = [providers]
        self._provider_list: list[BaseProvider] = providers
        self._provider_map: dict[str, BaseProvider] = {p.name: p for p in providers}

        self._audit = AuditLog(
            audit_log_path,
            retention_days=audit_retention_days,
            enabled=audit,
        )
        self._audit_recorder = AuditRecorder(self._audit)

        # ProviderRouter and CacheManager
        cache_dir_path = Path(cache_dir) if cache_dir else Path(self._config.cache.dir).expanduser()
        cache_gb = (
            cache_size_limit_gb
            if cache_size_limit_gb is not None
            else self._config.cache.size_limit_gb
        )
        self._cache = CacheManager(
            cache_dir=cache_dir_path,
            size_limit_gb=cache_gb,
        )

        self._router = ProviderRouter(
            self._provider_map,
            self._config,
            audit_log=self._audit,
            cache=self._cache,
        )

        self._cached_dispatcher = CachedDispatcher(
            cache=self._cache,
            router=self._router,
            audit=self._audit_recorder,
            stale=self._config.stale,
            ttl_overrides=self._config.cache.ttl_overrides,
        )

    def close(self) -> None:
        """Release resources (closes cache and audit log)."""
        self._cache.close()
        self._audit.close()

    # -------------------------------------------------------------------
    # Audit log access
    # -------------------------------------------------------------------

    @property
    def audit_log(self) -> AuditLog:
        """Access the audit log for querying and inspection."""
        return self._audit

    def audit_stats(self, *, since: datetime | None = None) -> AuditStats:
        """Return aggregate audit statistics.

        Parameters
        ----------
        since:
            Start of the stats period.  Defaults to 24 hours ago.
        """
        return self._audit.stats(since=since)

    # -------------------------------------------------------------------
    # Provider health
    # -------------------------------------------------------------------

    def check_providers(
        self,
        *,
        ping: bool = False,
        ping_symbol: str = "AAPL",
        ping_timeout_s: float = 5.0,
        only: str | None = None,
    ) -> dict[str, Any]:
        """Run config + optional API health checks across providers.

        Returns a structured report (see :mod:`onefinance.core.health`).
        Always succeeds — every failure is encoded in the report rather
        than raised.
        """
        from onefinance.core.health import check_providers_health

        try:
            plan_gated = self._cache.list_global_negatives()
        except Exception:
            plan_gated = []

        report = check_providers_health(
            self._config,
            self._provider_map,
            ping=ping,
            ping_symbol=ping_symbol,
            ping_timeout_s=ping_timeout_s,
            only=only,
            plan_gated=plan_gated,
        )
        report["endpoint_availability"] = {
            endpoint: self._router.endpoint_availability(endpoint)
            for endpoint in sorted(self._config.tiers)
        }
        report["budget"] = self.provider_budget()
        return report

    def provider_budget(self) -> dict[str, Any]:
        """Calls used today (UTC) and in the last minute per configured provider,
        against the configured free-tier limits. See :mod:`onefinance.core.budget`.
        """
        from onefinance.core.budget import provider_budget

        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        entries = self._audit.query(since=day_start, limit=sys.maxsize)
        return provider_budget(
            self._config,
            self._provider_map,
            entries,
            now=now,
            audit_enabled=self._audit.enabled,
        )

    def doctor(self, *, config_path: str | None = None) -> dict[str, Any]:
        """Run the config doctor — checks for common setup issues and suggests fixes.

        Returns a structured report with severity-tagged findings.  Always
        succeeds — every issue is encoded in the report rather than raised.
        """
        from onefinance.core.doctor import run_doctor

        return run_doctor(
            self._config,
            self._provider_map,
            config_path=config_path,
        )

    def __enter__(self) -> OneFinanceClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -------------------------------------------------------------------
    # Public accessors
    # -------------------------------------------------------------------

    @property
    def cache(self) -> CacheManager:
        """Access the cache manager for stats and invalidation."""
        return self._cache

    @property
    def config(self) -> OneFinanceConfig:
        """Access the resolved client configuration."""
        return self._config

    @property
    def providers(self) -> ProviderRouter:
        """Access the provider router for state inspection."""
        return self._router

    def batch(
        self,
        func: Callable[..., R],
        symbols: Sequence[str],
        *args: Any,
        max_workers: int = 8,
        **kwargs: Any,
    ) -> dict[str, R]:
        """Execute *func(symbol, *args, **kwargs)* concurrently across symbols.

        Parameters
        ----------
        func:
            Client method to call for each symbol (e.g. ``client.get_quote``).
        symbols:
            List of ticker symbols.
        *args:
            Positional arguments forwarded to *func* after symbol.
        max_workers:
            Maximum thread pool concurrency.
        **kwargs:
            Keyword arguments forwarded to *func*.

        Returns
        -------
        dict[str, R]
            Mapping of symbol to the returned result.
        """
        import concurrent.futures

        if not symbols:
            return {}

        results: dict[str, R] = {}
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(max_workers, len(symbols))
        ) as executor:
            futures = {
                executor.submit(_in_context(func), sym, *args, **kwargs): sym for sym in symbols
            }
            for future in concurrent.futures.as_completed(futures):
                sym = futures[future]
                results[sym] = future.result()
        return results

    # -------------------------------------------------------------------
    # Type A — historical, no freshness argument
    # -------------------------------------------------------------------

    def get_price_history(
        self,
        symbol: str,
        start: date | str,
        end: date | str | None = None,
        interval: str = "1d",
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[PriceBar]:
        """Fetch OHLCV bars for *symbol* between *start* and *end*.

        Type A endpoint — TTL is auto-derived from the date range.
        """
        start_d = _parse_date(start)
        end_d = _parse_date(end) if end else date.today()

        if start_d > end_d:
            raise InvalidArgumentError(f"start ({start_d}) must be <= end ({end_d})")

        sym = normalize_symbol(symbol)
        splits = self._cache.price_splits(sym) if interval == "1d" else {}
        scope = self._cache.price_scope(interval, splits, provider)

        def key_for(scope: str) -> str:
            return make_key("price_history", symbol=sym, start=start_d, end=end_d, interval=scope)

        cache_key = key_for(scope)
        effective_ttl = ttl if ttl is not None else ttl_for_price_history(start_d, end_d)

        # Range subsumption (serve subranges from a cached superset) is only
        # safe for daily bars, which are settled and complete. Intraday
        # providers cap responses to the most recent N bars, so a cached
        # "wide" range may be missing older bars — slicing it would silently
        # return an incomplete answer. Restrict to interval == "1d".
        subsumable = interval == "1d"
        secondary_get = (
            (lambda: self._cache.find_covering_price_range(sym, scope, start_d, end_d))
            if subsumable
            else None
        )

        def record_range(bars: list[PriceBar]) -> None:
            nonlocal splits
            # Register the first result containing a new split under the new
            # basis. Older exact keys, memo entries and range indexes are unreachable.
            if any(b.split_ratio not in (None, 0, 1) for b in bars):
                splits = self._cache.price_splits(sym, bars)
            new_scope = self._cache.price_scope(interval, splits, provider)
            key = key_for(new_scope)
            if key != cache_key:
                self._cache.set(
                    key,
                    bars,
                    ttl=ttl_for_price_bars(start_d, end_d, bars, effective_ttl),
                    tag="price_history",
                )
            self._cache.record_price_range(sym, new_scope, start_d, end_d, key)

        # Resolve a partial overlap only after exact and covering cache lookups
        # miss, inside the dispatcher's per-key lock. This prevents an older
        # overlap from triggering a provider call when the exact assembled
        # range is already cached, and coalesces concurrent rolling windows.
        miss_resolver: Callable[[AuditContext], list[PriceBar] | None] | None = None
        if subsumable:

            def resolve_overlap(context: AuditContext) -> list[PriceBar] | None:
                return self._try_extend_price_history(
                    symbol=sym,
                    start=start_d,
                    end=end_d,
                    interval=interval,
                    scope=scope,
                    splits=splits,
                    ttl=effective_ttl,
                    provider_name=provider,
                    cache_key=cache_key,
                    audit_context=context,
                )

            miss_resolver = resolve_overlap

        bars: list[PriceBar] = self._cached_fetch(
            cache_key=cache_key,
            endpoint="price_history",
            ttl=effective_ttl,
            no_cache=no_cache,
            provider_name=provider,
            symbol=sym,
            fetch_fn=lambda p: [
                bar
                for bar in p.get_price_history(sym, start_d, end_d, interval)
                if start_d <= bar.date <= end_d
            ],
            secondary_get=secondary_get,
            miss_resolver=miss_resolver,
            on_store=record_range if subsumable else None,
            result_ttl=(lambda result, seconds: ttl_for_price_bars(start_d, end_d, result, seconds))
            if subsumable
            else None,
        )
        # Enforce [start, end] boundary regardless of provider or cache source.
        # Prevents out-of-range bars from causing date misalignment across symbols.
        result = [b for b in bars if start_d <= b.date <= end_d]
        if interval == "1d" and provider is None:
            result = self._fill_session_gaps(sym, result, no_cache=no_cache)
        if splits and result:
            pending = sorted((d, r) for d, r in splits.items() if start_d <= d <= end_d)
            for i, bar in enumerate(result):
                if not pending:
                    break
                prior = []
                while pending and pending[0][0] < bar.date:
                    prior.append(pending.pop(0))
                ratio = bar.split_ratio
                if pending and pending[0][0] == bar.date:
                    _, ratio = pending.pop(0)
                if prior or ratio != bar.split_ratio:
                    result[i] = bar.model_copy(
                        update={"split_ratio": ratio, "splits_before": tuple(prior)}
                    )
            if pending:
                result[-1] = result[-1].model_copy(update={"splits_after": tuple(pending)})
        return result

    def get_price_series(
        self,
        symbol: str,
        start: date | str,
        end: date | str | None = None,
        *,
        adjusted: bool = False,
        adjusted_ohlc: bool = False,
        strict: bool = False,
        cross_check: bool = False,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        interval: str = "1d",
        before: str | datetime | None = None,
        limit: int | None = None,
        membership: dict[str, Any] | None = None,
    ) -> PriceSeries:
        """Daily or paged intraday bars with quality annotations.

        For interval="15m" or "1h", limit counts scheduled regular-session bars.
        Pass metadata["next_before"] as before for the previous page.
        Supply membership with dated exchange codes to audit the historical listing.
        See records()[i]["listing_status"] and metadata["listing_history"].

        Uses ``get_price_history`` (same cache and providers). The result keeps the
        split basis, missing sessions and staleness: ``records()`` for rows,
        ``onefinance.pandas.series_to_df`` for a DataFrame, ``metadata`` for series facts.
        ``adjusted=True`` puts ``adj_close`` in ``close``. ``cross_check=True`` also
        fetches the window from a second provider (``get_reference_price_history``)
        and compares the closes. adjusted_ohlc rescales all four prices in records().
        strict requires one complete, verified USD history, defaulting to yfinance.
        """
        from onefinance.core.membership import Membership
        from onefinance.core.price_listing import check_listings
        from onefinance.core.series import build_price_series, require_comparable

        roster = Membership.parse(membership) if membership is not None else None
        sym = normalize_symbol(symbol)
        if interval != "1d":
            from onefinance.core.intraday import intraday_series, market_date, plan_window

            if adjusted or adjusted_ohlc or strict or cross_check:
                raise InvalidArgumentError(
                    "Adjustment, strict and cross-check require daily prices."
                )
            try:
                first = _parse_date(start)
                last = _parse_date(end) if end is not None else market_date()
            except ValueError as exc:
                raise InvalidArgumentError("Use ISO dates for intraday start and end.") from exc
            window = plan_window(sym, first, last, interval, provider, before, limit)
            page = intraday_series(self, sym, first, last, window, ttl=ttl, no_cache=no_cache)
            return check_listings(page, roster) if roster else page
        if before is not None or limit is not None:
            raise InvalidArgumentError("before and limit require 15m or 1h prices.")
        start_d = _parse_date(start)
        end_d = _parse_date(end)
        if strict and provider is None:
            provider = "yfinance"
        bars = self.get_price_history(
            sym, start_d, end_d, no_cache=no_cache, provider=provider, ttl=ttl
        )
        reference = (
            self.get_reference_price_history(
                sym, start_d, end_d, exclude={b.source for b in bars}, no_cache=no_cache
            )
            if cross_check and bars
            else None
        )
        series = build_price_series(
            sym,
            bars,
            start_d,
            end_d,
            adjusted=adjusted,
            adjusted_ohlc=adjusted_ohlc,
            reference=reference,
        )
        if roster:
            series = check_listings(series, roster)
        if strict:
            require_comparable(series, provider or "yfinance")
        return series

    def get_reference_price_history(
        self,
        symbol: str,
        start: date | str,
        end: date | str | None = None,
        *,
        exclude: set[str],
        no_cache: bool = False,
        max_providers: int = 2,
    ) -> PriceReference:
        """Daily bars for the same window from a provider not in *exclude*.

        Tries up to *max_providers* configured price-history providers in tier
        order. Each result is cached under its own provider-specific key, so it
        never mixes with the shared price-history cache. Failures are returned in
        ``PriceReference.failures``, never raised.
        """
        from onefinance.core.series import PriceReference

        start_d = _parse_date(start)
        end_d = _parse_date(end)
        sym = normalize_symbol(symbol)
        failures: list[dict[str, str]] = []
        candidates = [n for n in self._router.candidates("price_history") if n not in exclude]
        for name in candidates[:max_providers]:
            key = make_key("price_reference", provider=name, symbol=sym, start=start_d, end=end_d)
            try:
                bars = self._cached_fetch(
                    cache_key=key,
                    endpoint="price_history",
                    ttl=ttl_for_price_history(start_d, end_d),
                    no_cache=no_cache,
                    provider_name=name,
                    symbol=sym,
                    fetch_fn=lambda p: p.get_price_history(sym, start_d, end_d, "1d"),
                    result_ttl=lambda bars, ttl: ttl_for_price_bars(start_d, end_d, bars, ttl),
                )
            except FinanceError as exc:
                failures.append({"provider": name, "error": exc.effective_code})
                continue
            if bars:
                return PriceReference(source=name, bars=bars, failures=failures)
            failures.append({"provider": name, "error": "DATA_NOT_FOUND"})
        return PriceReference(source=None, failures=failures)

    def _fill_session_gaps(
        self, symbol: str, bars: list[PriceBar], *, no_cache: bool
    ) -> list[PriceBar]:
        """Fill interior NYSE sessions that *bars* lack with another provider's bars.

        Yahoo has dropped a full session for every symbol (2026-12-22) while
        other feeds had it. A filled bar keeps its own ``source``. Its
        ``adj_close`` uses the adjustment factor of the bars on both sides; when
        they differ (a dividend ex-date at or after the gap) the gap stays, so
        an adjusted series never gets a wrong factor.
        """
        gaps = missing_sessions(bars)
        if not gaps:
            return bars
        reference = self.get_reference_price_history(
            symbol, gaps[0], gaps[-1], exclude={b.source for b in bars}, no_cache=no_cache
        )
        from onefinance.core.series import price_conflict

        by_date = {b.date: b for b in reference.bars}
        result = list(bars)
        for day in gaps:
            fill = by_date.get(day)
            if fill is None or fill.close <= 0:
                continue
            i = next(j for j, b in enumerate(result) if b.date > day)
            before, after = result[i - 1], result[i]
            if price_conflict(before, fill) or price_conflict(after, fill):
                continue
            factor = before.adj_close / before.close
            if abs(after.adj_close / after.close - factor) > 1e-6 * factor:
                continue
            result.insert(
                i,
                fill.model_copy(
                    update={"adj_close": fill.close * factor, "adj_close_basis": "inferred"}
                ),
            )
        filled = len(result) - len(bars)
        if filled:
            logger.info(
                "Filled %d missing sessions for %s from %s", filled, symbol, reference.source
            )
        return result

    def _try_extend_price_history(
        self,
        *,
        symbol: str,
        start: date,
        end: date,
        interval: str,
        scope: str,
        splits: dict[date, float],
        ttl: int,
        provider_name: str | None,
        cache_key: str,
        audit_context: AuditContext,
    ) -> list[PriceBar] | None:
        """Extend an existing daily price range by fetching only the missing tail."""
        delta = self._cache.find_extendable_price_range(symbol, scope, start, end)
        if delta is None:
            return None

        # The assembled range keeps the cached start, which can be earlier than
        # the requested start. A later, wider request then reuses this entry.
        cached_bars, cached_end, cached_key, cached_start = delta
        tail_start = cached_end + timedelta(days=1)
        try:
            new_bars: list[PriceBar] = self._router.dispatch(
                "price_history",
                lambda p: [
                    bar
                    for bar in p.get_price_history(symbol, tail_start, end, interval)
                    if tail_start <= bar.date <= end
                ],
                provider_name=provider_name,
                context=audit_context,
            )
            # A split can retroactively change every cached price before it.
            if any(b.split_ratio not in (None, 0, 1) for b in new_bars):
                splits.update(self._cache.price_splits(symbol, new_bars))
                return None
            existing_dates = {b.date for b in cached_bars}
            merged = list(cached_bars) + [b for b in new_bars if b.date not in existing_dates]
            merged.sort(key=lambda b: b.date)
            ttl = ttl_for_price_bars(start, end, merged, ttl)
            self._cache.extend_price_range(
                symbol,
                scope,
                original_start=cached_start,
                original_end=cached_end,
                new_end=end,
                original_key=cached_key,
                all_bars=merged,
                ttl=ttl,
                destination_key=cache_key,
            )
            self._audit_recorder.record_cache_decision(
                context=audit_context, reason="range_extension"
            )
            self._audit_recorder.record_cache_store(context=audit_context, ttl=ttl)
            logger.debug(
                "Delta-fetch %s: +%d bars (had %d, total %d)",
                symbol,
                len(new_bars),
                len(cached_bars),
                len(merged),
            )
            return [b for b in merged if start <= b.date <= end]
        except Exception:
            logger.debug("Delta-fetch failed for %s, falling through to full fetch", symbol)
            return None

    def get_info(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> CompanyInfo:
        """Fetch company profile for *symbol*.

        Type A endpoint — cached for 30 days by default.
        """
        return _single(
            self._cached_symbol_fetch(
                symbol,
                endpoint="info",
                ttl=ttl,
                no_cache=no_cache,
                provider=provider,
                fetch_fn=lambda p, sym: p.get_info(sym),
            )
        )

    def get_infos(
        self,
        symbols: list[str],
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[CompanyInfo | FinanceError]:
        """Fetch company profiles for multiple *symbols*.

        Caching is handled on a per-symbol basis to maximize hit rates.
        """
        if not symbols:
            return []

        normalized = [normalize_symbol(s) for s in symbols]
        effective_ttl = ttl if ttl is not None else self._default_ttl("info")

        return self._cached_batch_fetch(
            symbols=normalized,
            endpoint="infos",
            data_type="info",
            ttl=effective_ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p, missing: p.get_infos(missing),
        )

    def get_identity(self, symbols: list[str], *, no_cache: bool = False) -> IdentityCheck:
        """Review listing and issuer conflicts before a multi-symbol analysis."""
        from onefinance.core.identity import identity_check

        return identity_check(self, symbols, no_cache)

    def get_adjustments(
        self,
        symbol: str,
        *,
        limit: int = 3,
        period: str | None = None,
        disclosures: list[dict[str, Any]] | dict[str, Any] | None = None,
        no_cache: bool = False,
        release: str | None = None,
        exhibit: str | None = None,
        with_guidance: bool = False,
        interval: str | None = None,
    ) -> AdjustmentBridge:
        """Compare vendor data with optional issuer EPS, EBIT and EBITDA disclosures.
        Set release to latest or an 8-K accession for quarterly results. Use
        with_guidance to check the same exhibit for management ranges."""
        from onefinance.core.adjustments import build_adjustments

        return build_adjustments(
            self,
            symbol,
            limit,
            no_cache,
            disclosures,
            period,
            release=release,
            exhibit=exhibit,
            with_guidance=with_guidance,
            interval=interval,
        )

    def get_trends(
        self,
        symbol: str,
        *,
        limit: int = 3,
        no_cache: bool = False,
        quality: bool = False,
        allocation: bool = False,
        debt_notes: bool = False,
    ) -> TrendHistory:
        """Measure growth and profitability. Set quality for earnings bridges or allocation
        for distributions, reinvestment, financing flows and changes in outstanding shares.
        Set debt_notes to check incomplete debt and lease overlap in the cited annual filings.
        Cross-filing quarterly comparisons use EDGAR vintages and Yahoo split history.
        """
        from onefinance.core.trends import build_trends

        return build_trends(self, symbol, limit, no_cache, quality, allocation, debt_notes)

    def get_wacc(
        self,
        symbol: str,
        *,
        equity_premium: float,
        benchmark: str = "SPY",
        market_debt: float | None = None,
        no_cache: bool = False,
    ) -> CostOfCapital:
        """Estimate USD WACC with a supplied equity premium fraction and 252-session beta."""
        from onefinance.core.wacc import build_wacc

        return build_wacc(
            self,
            symbol,
            equity_premium=equity_premium,
            benchmark=benchmark,
            market_debt=market_debt,
            no_cache=no_cache,
        )

    def get_dcf_model(
        self,
        symbol: str,
        *,
        base_fcf: float,
        growth: list[float],
        wacc: float,
        terminal_growth: float,
        net_debt: float,
        shares: float,
        price: float,
        compare: bool = False,
        no_cache: bool = False,
    ) -> DiscountedCashFlow:
        """Discount annual FCF, vary rates and solve for price-implied growth. Use fractions."""
        from onefinance.core.dcf_model import build_dcf_model

        return build_dcf_model(
            self,
            symbol,
            base_fcf=base_fcf,
            growth=growth,
            wacc=wacc,
            terminal_growth=terminal_growth,
            net_debt=net_debt,
            shares=shares,
            price=price,
            compare=compare,
            no_cache=no_cache,
        )

    def get_risk_scenarios(self, *, inputs: dict[str, Any], no_cache: bool = False) -> RiskReport:
        """Compute read-only linear portfolio stress from caller inputs.

        Supply currency, positions [{id, sensitivities}] and shocks [{name, changes}].
        Keys are equity_pct, rates_bp, fx_pct and volatility_pp. Sensitivities
        are signed P&L per +1 unit. Use explicit zero for no exposure.
        Missing exposure to a nonzero shock makes total pnl null.
        With USD you can supply trade alone or with a portfolio. Provide symbol,
        side (long or short), as_of, capital, risk_budget, entries [{price, fraction}],
        stop, targets [{price, rationale, horizon_sessions}], slippage_bps and gap_price.
        Optional partial_shares gives one count per entry. Set through for daily
        ambiguity checks. ATR uses only bars through as_of. No orders are placed."""
        from onefinance.core.risk import build_risk

        return build_risk(self, inputs, no_cache)

    def get_portfolio_performance(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> PortfolioReport:
        """Explain portfolio return, drift, benchmark attribution and risk in USD.

        Supply currency USD, start and end sessions, rebalance (none, monthly or
        quarterly) and holdings [{symbol, weight, group}]. Weights are fractions
        and equal 1 with cash_weight. Optional: benchmark, annual_cash_rate,
        initial_value with flows [{date, amount}] for money-weighted returns and
        benchmark_groups [{group, symbol, weight}] for allocation and selection.
        Unpriced holdings stay in excluded and leave portfolio returns null."""
        from onefinance.core.portfolio import build_portfolio

        return build_portfolio(self, inputs, no_cache)

    def get_fund_lookthrough(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> LookthroughReport:
        """Fund look-through: overlap, issuer and sector concentration.

        Supply funds [{symbol, weight_pct}] (omit every weight_pct for
        equal weights), optional direct_holdings [{symbol, weight_pct,
        issuer, sector}], as_of, stale_after_days (default 45) and
        top_n. Provider constituents are the largest positions only
        (Yahoo top 10, undated, so stale is null; FMP holdings need a
        paid plan). Caller constituents [{symbol, weight_pct, issuer,
        sector}] with constituents_as_of/source replace the provider
        list and are marked origin caller. Partial holdings are never
        renormalized: each fund reports observed and residual
        (100 - observed) weight, overlap min basis is a lower bound,
        and normalized figures are labeled normalized to observed.
        Issuer concentration aggregates look-through weights plus
        direct holdings; sector weights prefer the fund-level provider
        or caller breakdown, else derive from constituent sectors with
        unknown-sector weight explicit."""

        from onefinance.core.fund_lookthrough import build_lookthrough

        return build_lookthrough(self, inputs, no_cache)

    def get_futures_reference(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> FuturesReport:
        """Futures contract reference, roll identity and settlement basis.

        Supply contracts [{symbol, spot_symbol, spot_multiplier, spec, roll,
        adjusted_deliverables}]. Spec terms (multiplier, tick_size,
        settlement cash/physical, currency, exchange, last_trade_date,
        deliverable, adjustment_factor) are caller-supplied and sourced;
        unsupplied fields stay null in unknown_fields -- no exchange
        specification is inferred. Provider quote facts (price, timestamp,
        delay, expiry, current underlying contract) are kept raw and an
        expiry conflict with the caller is flagged. A continuous =F series
        is identified by roll switch_rule and adjustment_method (none,
        backward, forward, ratio or unknown); series with different or
        unknown roll logic are incompatible and splice_allowed is false.
        Optional series [{label, symbol, switch_rule, adjustment_method}]
        checks histories beyond the quoted contracts. Basis is futures
        minus spot_multiplier times spot, only when quote timestamps align
        within max_basis_skew_seconds (default 900); otherwise null with
        both timestamps and delays disclosed."""
        from onefinance.core.futures import build_futures

        return build_futures(self, inputs, no_cache)

    def get_portfolio_allocation(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> AllocationReport:
        """Compare current weights with optimized allocation scenarios.

        Supply currency USD, start and end sessions and holdings
        [{symbol, weight, min_weight, max_weight}]; weights plus
        cash_weight equal 1 and cash is held fixed earning risk_free_rate.
        Long-only minimum-variance, risk-parity (equal risk contribution)
        and maximum-Sharpe allocations are estimated from the same
        adjusted daily return history under the floors and caps.
        covariance is sample (default) or shrinkage toward the diagonal
        with the stated intensity; expected_returns are historical means
        (default) or caller annual figures for every holding. Both are
        in-sample estimates, disclosed as such. holdout_fraction
        (default 0.25) reserves the latest returns: scenarios are
        estimated on the earlier part and realized holdout performance
        is reported separately from the estimates. Each scenario shows
        weights, risk contributions, estimated return/volatility/Sharpe
        and one-way turnover versus current; frontier_points sweeps
        risk aversion for efficient-frontier points. Infeasible floors
        or caps return feasible=false with the conflicting totals and
        no scenarios, never a relaxed solution. Not a recommendation."""
        from onefinance.core.portfolio_allocation import build_allocation

        return build_allocation(self, inputs, no_cache)

    def get_scenarios(
        self,
        symbol: str,
        *,
        cases: dict[str, dict[str, float]],
        metric: str = "pe_ratio",
        peers: list[str] | None = None,
        no_cache: bool = False,
    ) -> Scenarios:
        """Bridge bear, base and bull prices using total earnings, shares and multiples."""
        from onefinance.core.scenarios import build_scenarios

        return build_scenarios(
            self, symbol, cases=cases, metric=metric, peers=peers, no_cache=no_cache
        )

    def get_bands(
        self,
        symbol: str,
        *,
        metric: str = "pe_ratio",
        months: int = 60,
        vintages: list[dict[str, Any]] | None = None,
        no_cache: bool = False,
    ) -> ValuationBands:
        """Compare monthly valuation samples using then-public facts or dated NTM EPS."""
        from onefinance.core.bands import build_bands

        return build_bands(
            self, symbol, metric=metric, months=months, vintages=vintages, no_cache=no_cache
        )

    def get_ntm(
        self,
        symbol: str,
        *,
        provider: str | None = None,
        last_reported: str | None = None,
        estimates: list[dict[str, Any]] | None = None,
        no_cache: bool = False,
    ) -> NextTwelveMonths:
        """Sum four unreported quarters per metric and keep FY1 and FY2 separate."""
        from onefinance.core.ntm import build_ntm

        return build_ntm(
            self,
            symbol,
            provider=provider,
            last_reported=last_reported,
            estimates=estimates,
            no_cache=no_cache,
        )

    def get_revisions(
        self,
        symbol: str,
        *,
        provider: str | None = None,
        estimates: list[dict[str, Any]] | None = None,
        history: list[dict[str, Any]] | None = None,
        release_at: str | None = None,
        no_cache: bool = False,
    ) -> Revisions:
        """Compare dated consensus for the same fiscal period over 7, 30 and 90 days."""
        from onefinance.core.revisions import build_revisions

        return build_revisions(
            self,
            symbol,
            provider=provider,
            estimates=estimates,
            history=history,
            release_at=release_at,
            no_cache=no_cache,
        )

    def get_earnings_preview(
        self, symbol: str, *, peers: list[str] | None = None, no_cache: bool = False
    ) -> EarningsPreview:
        """Preview the report date, consensus, eight quarters, peer prints and ATM risk.

        The straddle expires after the reaction session and includes non-event time.
        Inspect bid_move_pct, ask_move_pct, warnings and skipped_expiries."""
        from onefinance.core.preview import build_preview

        return build_preview(self, symbol, peers=peers, no_cache=no_cache)

    def get_earnings_review(
        self, symbol: str, *, inputs: dict[str, Any] | None = None, no_cache: bool = False
    ) -> EarningsReview:
        """Compare results to cited pre-release consensus, guidance and model inputs."""
        from onefinance.core.review import build_review

        return build_review(self, symbol, inputs=inputs, no_cache=no_cache)

    def get_reactions(
        self, symbol: str, *, benchmark: str = "SPY", limit: int = 8, no_cache: bool = False
    ) -> ReactionStudy:
        """Measure earnings gaps and 1, 5 and 20-session returns against a benchmark."""
        from onefinance.core.reactions import build_reactions

        return build_reactions(self, symbol, benchmark=benchmark, limit=limit, no_cache=no_cache)

    def get_model_diff(
        self,
        symbol: str,
        *,
        baseline: dict[str, Any],
        current: dict[str, Any],
        no_cache: bool = False,
    ) -> ModelDiff:
        """Trace model revisions, new actuals, margins and valuation to cited cells."""
        from onefinance.core.model_diff import build_model_diff

        return build_model_diff(self, symbol, baseline=baseline, current=current, no_cache=no_cache)

    def get_guidance(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
        release: str | None = None,
        exhibit: str | None = None,
        interval: str | None = None,
    ) -> GuidanceHistory:
        """Extract cited guidance ranges, revisions, consensus gaps and residual quarters.
        Supply inputs or set release to latest or an 8-K accession.
        Only supply interval for a verified fiscal label and dates."""
        from onefinance.core.guidance import build_guidance

        return build_guidance(
            self,
            symbol,
            inputs=inputs,
            no_cache=no_cache,
            release=release,
            exhibit=exhibit,
            interval=interval,
        )

    def get_exhibits(
        self,
        symbol: str,
        *,
        accession: str | None = None,
        item: str | None = None,
        exhibit: str | None = None,
        offset: int = 0,
        max_chars: int = 4000,
        no_cache: bool = False,
    ) -> ExhibitPage:
        """Index 8-K attachments and page through a primary item or named exhibit."""
        from onefinance.core.exhibits import build_exhibits

        return build_exhibits(
            self,
            symbol,
            accession=accession,
            item=item,
            exhibit=exhibit,
            offset=offset,
            max_chars=max_chars,
            no_cache=no_cache,
        )

    def get_reconciliations(
        self,
        symbol: str,
        *,
        accession: str | None = None,
        exhibit: str = "EX-99.1",
        period: str = "quarterly",
        no_cache: bool = False,
    ) -> IssuerBridge:
        """Verify basic EPS, diluted EPS, net income, EBIT and EBITDA bridges by column."""
        from onefinance.core.reconciliations import build_reconciliations

        return build_reconciliations(
            self, symbol, accession=accession, exhibit=exhibit, period=period, no_cache=no_cache
        )

    def get_release_guidance(
        self,
        symbol: str,
        *,
        accession: str | None = None,
        exhibit: str = "EX-99.1",
        interval: str | None = None,
        no_cache: bool = False,
    ) -> ReleaseGuidance:
        """Locate 8-K guidance in prose and tables. For multiple verified
        intervals, use comma-separated LABEL=START/END values.
        """
        from onefinance.core.release_guidance import build_release_guidance

        return build_release_guidance(
            self, symbol, accession=accession, exhibit=exhibit, interval=interval, no_cache=no_cache
        )

    def get_filing_diff(
        self,
        symbol: str,
        *,
        form: str = "10-K",
        section: str = "risk_factors",
        before: str | None = None,
        after: str | None = None,
        offset: int = 0,
        limit: int = 20,
        no_cache: bool = False,
        before_cik: str | None = None,
    ) -> FilingDiff:
        """Compare passages in two 10-K or 10-Q filing sections."""
        from onefinance.core.filing_diff import build_filing_diff

        return build_filing_diff(
            self,
            symbol,
            form=form,
            section=section,
            before=before,
            before_cik=before_cik,
            after=after,
            offset=offset,
            limit=limit,
            no_cache=no_cache,
        )

    def get_filing_tables(
        self,
        symbol: str,
        *,
        form: str = "10-K",
        accession: str | None = None,
        filings: int = 1,
        query: str | None = None,
        scope: str = "tables",
        table: int | None = None,
        offset: int = 0,
        limit: int = 30,
        no_cache: bool = False,
        shock_bps: float | None = None,
    ) -> FilingTables:
        """Search SEC tables, text, segments, operating metrics or debt with citations."""
        from onefinance.core.filing_tables import build_filing_tables

        return build_filing_tables(
            self,
            symbol,
            form=form,
            accession=accession,
            filings=filings,
            query=query,
            scope=scope,
            table=table,
            offset=offset,
            limit=limit,
            no_cache=no_cache,
            shock_bps=shock_bps,
        )

    def get_drivers(self, symbol: str, *, limit: int = 5, no_cache: bool = False) -> DriverHistory:
        """Inspect annual EBIT, tax, reinvestment and unlevered free cash flow."""
        from onefinance.core.drivers import build_drivers

        return build_drivers(self, symbol, limit, no_cache)

    def get_share_bridge(
        self, symbol: str, *, limit: int = 3, no_cache: bool = False
    ) -> ShareBridge:
        """Compare EDGAR annual ending and weighted shares with issuance and split evidence."""
        from onefinance.core.shares import build_shares

        return build_shares(self, symbol, limit, no_cache)

    def get_statement_check(
        self,
        symbol: str,
        statement: str = "income",
        period: str = "annual",
        *,
        primary: str = "edgar",
        secondary: str | None = None,
        limit: int = 2,
        tolerance_pct: float = 0.5,
        no_cache: bool = False,
    ) -> StatementCheck:
        """Compare exact fiscal ends or verified EDGAR and Yahoo calendar links."""
        from onefinance.core.statement_check import statement_check

        return statement_check(
            self,
            symbol,
            statement,
            period,
            primary=primary,
            secondary=secondary,
            limit=limit,
            tolerance_pct=tolerance_pct,
            no_cache=no_cache,
        )

    def get_financials(
        self,
        symbol: str,
        statement: str = "income",
        period: str = "annual",
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        as_of: date | str | None = None,
        vintages: bool = False,
        prospectus: bool = False,
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        """Fetch financial statements for *symbol*.

        Use ltm for trailing flows or ending balances with per-field coverage.
        Use ytd or discrete for cumulative or single-quarter EDGAR flows.
        Set as_of to select EDGAR facts available by a completed session.
        vintages retains all eligible reported versions per field. Both
        options restrict the provider to EDGAR. Use prospectus for the latest
        eligible S-1, S-1/A or 424B4 alongside EDGAR periodic reports.
        For discrete Q3 inspect prospectus_coverage for draft checks and gaps.

        Type A endpoint — cached for 7 days by default.
        """

        from onefinance.core._statement_query import statement_query
        from onefinance.providers.edgar import SecEdgarProvider

        params = statement_query(statement, period, provider, as_of, vintages, prospectus)
        provider = params["provider"]

        def fetch_statements(
            p: BaseProvider, sym: str
        ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
            if as_of is not None or vintages or prospectus:
                if not isinstance(p, SecEdgarProvider):
                    raise InvalidArgumentError("Statement history requires SEC EDGAR.")
                from onefinance.core.prospectus import parse_prospectus, prospectus_document
                from onefinance.core.prospectus_quarters import review_quarter

                session = params.get("as_of")
                supplement = None
                coverage = None
                if prospectus:
                    filing, doc = prospectus_document(self, sym, session, no_cache)
                    supplement = parse_prospectus(filing, doc, statement, session)
                    if period == "discrete":
                        bridge, coverage = review_quarter(
                            self, filing, supplement, statement, no_cache, vintages
                        )
                        if bridge:
                            supplement.append(bridge)
                rows = p.get_financials(
                    sym,
                    statement,
                    period,
                    as_of=session,
                    vintages=vintages,
                    prospectus_rows=supplement,
                )
                if coverage and rows and rows[0].fiscal_date < coverage.latest_cumulative_end:
                    rows[0] = rows[0].model_copy(update={"prospectus_coverage": coverage})
            else:
                rows = p.get_financials(sym, statement, period)
                # SEC company facts can lag foreign issuers by years. Keep them
                # out of default routing so they never hide a newer statement.
                if params["provider"] is None and any(foreign_filing(row) for row in rows):
                    raise ProviderError(
                        "DATA_NOT_FOUND",
                        f"Foreign SEC filings for {sym} require provider='edgar'.",
                        provider=p.name,
                    )
            # Keep the latest window's diagnostics when every LTM metric has gaps.
            if not any(usable_statement(row) or row.ltm_coverage for row in rows):
                raise ProviderError(
                    "DATA_NOT_FOUND", f"No usable {statement} statements for {sym}", provider=p.name
                )
            return rows

        return self._cached_date_symbol_fetch(
            symbol,
            # No periodic XBRL data is common before the first 10-Q. Its
            # negative provider cache must not prevent an HTML statement lookup.
            endpoint="prospectus_financials" if prospectus else "financials",
            data_type="financials",
            key_params=params,
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=fetch_statements,
        )

    def get_insider_activity(
        self,
        symbol: str,
        *,
        since: date | str | None = None,
        until: date | str | None = None,
        as_of: date | str | None = None,
        codes: str | None = None,
        filings: int = 10,
        offset: int = 0,
        limit: int = 30,
        max_archives: int = 8,
        no_cache: bool = False,
    ) -> InsiderActivity:
        """Review EDGAR Form 4 XML, paging SEC archives under a stable as_of cutoff.

        Filter transaction dates separately from filing availability. Check
        coverage.unsearched_ranges, unresolved_amendments and the ownership
        snapshot revision status before using net_usd."""
        from onefinance.core.insider_activity import build_activity

        return build_activity(
            self,
            symbol,
            since,
            until,
            as_of,
            codes,
            filings,
            offset,
            limit,
            no_cache,
            max_archives,
        )

    def get_insider_trades(
        self,
        symbol: str,
        since: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InsiderTrade]:
        """Fetch insider trades for *symbol*.

        Type A endpoint — cached for 1 day by default.
        """
        since_d = _parse_date(since) if since else None
        sym = normalize_symbol(symbol)
        cache_key = make_key("insider_trades", symbol=sym, since=since_d)

        # If caller requests a since-filtered view, try slicing a cached full result
        # (since=None key) before hitting the provider.
        secondary_get = None
        if since_d is not None:
            null_key = make_key("insider_trades", symbol=sym)

            def secondary_get() -> list[Any] | None:
                return _slice_insider_trades(self._cache.get(null_key), since_d)

        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="insider_trades",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            symbol=sym,
            fetch_fn=lambda p: p.get_insider_trades(sym, since_d),
            secondary_get=secondary_get,
        )

    # -------------------------------------------------------------------
    # Type B — always current
    # -------------------------------------------------------------------

    def _compatible_quote(self, sym: str, enrich: bool) -> Quote | None:
        other_type = "quote_unenriched" if enrich else "quote"
        cached = self._cache.get(make_key(other_type, symbol=sym))
        if not isinstance(cached, Quote):
            return None
        if enrich and self._config.augment.enabled:
            fields = self._config.augment.fields.get("quote", [])
            if missing_fields(cached, fields):
                return None
        return cached

    def get_quote(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        enrich: bool = True,
    ) -> Quote:
        """Fetch current quote for *symbol*.

        Type B endpoint — market-aware TTL: 30s open, 2 min closed, 30 min weekend.

        Set ``enrich=False`` to return the primary provider's fresh quote without
        null-fill enrichment (currently volume for Finnhub).  Lightweight and
        enriched results use separate cache keys. Compatible entries can be
        reused while their original TTL remains valid: enriched quotes satisfy
        lightweight requests; lightweight quotes satisfy enriched requests only
        when no configured enrichment trigger field is missing.
        """
        effective_ttl = ttl if ttl is not None else ttl_for_quote()
        sym = normalize_symbol(symbol)
        data_type = "quote" if enrich else "quote_unenriched"
        return _single(
            self._cached_fetch(
                cache_key=make_key(data_type, symbol=sym),
                endpoint="quote",
                ttl=effective_ttl,
                no_cache=no_cache,
                provider_name=provider,
                symbol=sym,
                augment=enrich,
                fetch_fn=lambda p: _fetch_validated_quote(p, sym),
                secondary_get=lambda: self._compatible_quote(sym, enrich),
                secondary_reason="compatible_quote",
            )
        )

    def _reference_quote(
        self, symbol: str, *, no_cache: bool, provider: str | None = None
    ) -> Quote:
        shared = _snapshot_quote.get()
        if shared is not None and provider is None:
            client, ticker, future = shared
            if client is self and ticker == normalize_symbol(symbol):
                return future.result()
        return self.get_quote(symbol, no_cache=no_cache, provider=provider)

    def get_quotes(
        self,
        symbols: list[str],
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        enrich: bool = False,
    ) -> list[Quote | FinanceError]:
        """Fetch current quotes for multiple *symbols*.

        Uses native batching when the provider supports it, falling back to
        concurrent requests internally. Caching is handled on a per-symbol
        basis to maximize hit rates. Batch results are not enriched: they share
        the lightweight single-quote cache, and may reuse enriched cache entries
        without overwriting them. With ``enrich=True``, use the single-quote
        route per unique symbol, including its enrichment budget and cache.
        """
        if not symbols:
            return []

        effective_ttl = ttl if ttl is not None else ttl_for_quote()
        normalized = [normalize_symbol(s) for s in symbols]

        if enrich:

            def fetch(symbol: str) -> tuple[Quote | FinanceError, CacheActivity]:
                with capture_cache_activity() as activity:
                    try:
                        return self.get_quote(
                            symbol,
                            no_cache=no_cache,
                            provider=provider,
                            ttl=effective_ttl,
                            enrich=True,
                        ), activity
                    except FinanceError as exc:
                        return exc, activity

            unique = list(dict.fromkeys(normalized))
            results = self.batch(fetch, unique)
            for sym in unique:
                merge_activity(sym, results[sym][1])
            return [results[symbol][0] for symbol in normalized]

        return self._cached_batch_fetch(
            symbols=normalized,
            endpoint="quotes",
            data_type="quote_unenriched",
            fallback_data_type="quote",
            ttl=effective_ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p, missing: _drop_invalid_quotes(p.get_quotes(missing)),
        )

    # -------------------------------------------------------------------
    # Type C — caller decides via fresh=
    # -------------------------------------------------------------------

    def get_ratios(
        self,
        symbol: str,
        period: str = "annual",
        *,
        fresh: bool = False,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FinancialRatios]:
        """Fetch financial ratios for *symbol*.

        Type C endpoint — ``fresh=True`` uses short TTL and
        premium-first provider order.
        """
        return self._cached_date_symbol_fetch(
            symbol,
            endpoint="ratios",
            key_params={"period": period, "provider": provider},
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fresh=fresh,
            # Providers answer an ETF with no rows (FMP) or an all-null row; let
            # the next provider serve it.
            fetch_fn=lambda p, sym: _require_rows(
                [row for row in p.get_ratios(sym, period) if usable_ratios(row)],
                forced=provider is not None,
                provider=p,
                what=f"ratios for {sym}",
            ),
        )

    def get_earnings(
        self,
        symbol: str,
        *,
        fresh: bool = False,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EarningsRecord]:
        """Fetch earnings records for *symbol*.

        Type C endpoint — ``fresh=True`` uses short TTL.
        ``report_date`` is the announcement date when the provider publishes it.
        """
        return self._cached_date_symbol_fetch(
            symbol,
            endpoint="earnings",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fresh=fresh,
            # A forced empty response must never replace routed data or its stale copy.
            key_params={"provider": provider, "timing": 1},
            fetch_fn=lambda p, sym: _require_rows(
                [
                    row
                    for row in p.get_earnings(sym)
                    if row.report_date is not None
                    or any(
                        value is not None
                        for value in (
                            row.eps_actual,
                            row.eps_estimate,
                            row.eps_surprise,
                            row.revenue_actual,
                            row.revenue_estimate,
                        )
                    )
                ],
                forced=provider is not None,
                provider=p,
                what=f"earnings for {sym}",
            ),
        )

    # -------------------------------------------------------------------
    # DCF Valuation — Type A
    # -------------------------------------------------------------------

    def get_dcf(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> DCFValuation:
        """Fetch DCF valuation for *symbol*.

        Type A endpoint — cached for 7 days by default.
        """
        return _single(
            self._cached_symbol_fetch(
                symbol,
                endpoint="dcf",
                ttl=ttl,
                no_cache=no_cache,
                provider=provider,
                fetch_fn=lambda p, sym: p.get_dcf(sym),
            )
        )

    # -------------------------------------------------------------------
    # Derived — technical indicators computed from price_history
    # -------------------------------------------------------------------

    def get_rank(
        self,
        symbols: list[str],
        *,
        benchmark: str = "SPY",
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Rank tickers by weighted relative strength and show 21-session rank changes."""
        from onefinance.indicators.universe import scan_universe

        result = scan_universe(
            self,
            "rank",
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("rank", result["data"])
            result["metadata"]["explain"] = True
        return result

    def get_breadth(
        self,
        symbols: list[str],
        *,
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Measure participation, advances, declines and weekly stages in a ticker list."""
        from onefinance.indicators.universe import scan_universe

        result = scan_universe(
            self,
            "breadth",
            symbols,
            benchmark=None,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("breadth", result["data"])
            result["metadata"]["explain"] = True
        return result

    def get_rotation(
        self,
        symbols: list[str] | None = None,
        *,
        benchmark: str = "SPY",
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Compare leadership across sector ETFs (default) or a supplied list."""
        from onefinance.indicators.universe import scan_universe

        result = scan_universe(
            self,
            "rotation",
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("rotation", result["data"])
            result["metadata"]["explain"] = True
        return result

    def get_regime(
        self,
        symbols: list[str] | None = None,
        *,
        benchmark: str = "SPY",
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Combine benchmark FTD, breadth and rotation. Omit symbols for 11 sector ETFs."""
        from onefinance.indicators.universe import scan_universe

        result = scan_universe(
            self,
            "regime",
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("regime", result["data"])
            result["metadata"]["explain"] = True
        return result

    def get_market_top(
        self,
        symbols: list[str] | None = None,
        *,
        benchmark: str = "SPY",
        cohort_label: str | None = None,
        thresholds: dict[str, Any] | None = None,
        history_lags: list[int] | None = None,
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> dict[str, Any]:
        """Market-top evidence components before any composite.

        Omit symbols for the versioned 11 sector-ETF cohort
        (sector-etfs-v1); a supplied list is labeled caller-supplied
        unless cohort_label names it. Components: benchmark distance
        from its 252-session high and new-high confirmation, breadth
        (% above MA50/MA200, advances/declines, 252-session new
        highs/lows), leadership (63-session excess returns and
        rotation phases), failed 20-session breakouts in the last 21
        sessions, and distribution-day counts in the ftd/regime
        definition. Thresholds default to market-top-thresholds-v1;
        caller overrides are labeled. The composite is an
        equal-weighted mean of component flag rates, reported only
        when every component is evaluable and the cohort fetched
        completely; otherwise it is null with a reason. It counts
        evidence and never asserts a top. history_lags (default
        21,63) replay point-in-time snapshots by truncating every
        history, so no later bar enters a snapshot.
        """
        from onefinance.indicators.market_top import build_market_top

        return build_market_top(
            self,
            symbols,
            benchmark=benchmark,
            cohort_label=cohort_label,
            thresholds=thresholds,
            history_lags=history_lags,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )

    def get_matrix(
        self,
        symbols: list[str],
        *,
        benchmark: str = "SPY",
        max_workers: int = 2,
        min_interval_ms: int = 0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        strict: bool = False,
    ) -> dict[str, Any]:
        """Compare pairwise close ratios and momentum. Include the benchmark once.
        strict requires a shared USD split-adjusted feed for the whole window."""
        from onefinance.indicators.universe import scan_universe

        return scan_universe(
            self,
            "matrix",
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            strict=strict,
        )

    def get_profile(
        self,
        symbol: str,
        *,
        window: int = 60,
        bins: int = 24,
        value_area: float = 70,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> dict[str, Any]:
        """Estimate volume by price from daily ranges. Value area is in percent."""
        from onefinance.core.series import daily_prices
        from onefinance.indicators.price_views import profile

        if not 1 <= window <= 1260 or not 2 <= bins <= 200 or not 0 < value_area <= 100:
            raise InvalidArgumentError(
                "Use 1–1260 sessions, 2–200 bins and value area above 0 through 100."
            )
        series = daily_prices(self, symbol, as_of, provider, no_cache, window * 2 + 14)
        if len(series.bars) < window:
            raise InsufficientDataError("Not enough sessions for the requested window.")
        data = profile(series.bars[-window:], bins, value_area)
        return dict(data=data, metadata=series.metadata)

    def get_frames(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Compare trends, breakouts and VCP on completed days, weeks and months."""
        from onefinance.core.series import daily_prices
        from onefinance.indicators.price_views import frames

        series = daily_prices(self, symbol, as_of, provider, no_cache, 1900)
        data = frames(series.bars)
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("frames", data)
            return dict(data=data, metadata={**series.metadata, "explain": True})
        return dict(data=data, metadata=series.metadata)

    def get_scan(
        self,
        symbols: list[str] | None = None,
        *,
        as_of: str | None = None,
        benchmark: str = "SPY",
        stage: int | None = None,
        rs_min: float | None = None,
        trend_template: bool = False,
        patterns: str | None = None,
        max_pivot_distance: float | None = None,
        min_rvol: float | None = None,
        exclude_earnings_days: int | None = None,
        sort: str = "rs-percentile",
        max_workers: int = 2,
        min_interval_ms: int = 0,
        replay: int | None = None,
        holding_days: int | None = None,
        cost_bps: float = 0,
        max_pe: float | None = None,
        min_roe_pct: float | None = None,
        min_net_margin_pct: float | None = None,
        max_debt_equity: float | None = None,
        max_pb: float | None = None,
        min_roic_pct: float | None = None,
        min_revenue_growth_pct: float | None = None,
        min_dividend_yield_pct: float | None = None,
        min_short_float_pct: float | None = None,
        diff: int | None = None,
        matched_only: bool = False,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
        membership: dict[str, Any] | None = None,
        earnings_versions: list[dict[str, Any]] | None = None,
        oos_start: str | None = None,
    ) -> dict[str, Any]:
        """Screen a ticker list by stage, RS percentile, trend and any comma-separated patterns.

        Rank before filtering. Pivot distance is absolute percent. RVOL uses 20 prior sessions.
        Compare with the close 1–252 sessions earlier.
        P/B also works at historical cutoffs. Live scans add FY ROIC, revenue growth,
        dividend yield and short interest as a percent of float.
        Historical ratios use annual EDGAR facts available at each cutoff.
        For replay, omit symbols to use membership with source, coverage_start, coverage_end
        and intervals (issuer_id, symbol, effective_from, known_from, optional effective_to,
        known_to and exit_reason). Dates refer to US closes.
        Optional settlement on a delisting or rename supplies source, known_from,
        settled_on, currency (USD), cash_per_share and, for stock, successor,
        successor_exchange and conversion_ratio. Inspect cohort listing_changes.
        Replay uses nonoverlapping equal-weight next-session close returns, cash
        dividends, and cost_bps on rebalance trades, weight drift and liquidation.
        Use replay.diagnostics for net excess return, exposure, turnover, drawdowns
        and bias flags. oos_start (YYYY-MM-DD) reports later signals separately and
        excludes intervals that cross it.
        Supply earnings_versions from a saved catalyst calendar with exclude_earnings_days
        to use only schedules observed by each 16:00 Eastern cutoff.
        Sort by rs-percentile, symbol or rvol. Earnings exclusion uses the next
        live date, or recorded report dates for --as-of, --diff and --replay.
        """
        from onefinance.indicators.screen import screen

        result = screen(
            self,
            symbols,
            as_of=as_of,
            benchmark=benchmark,
            stage=stage,
            rs_min=rs_min,
            trend_template=trend_template,
            patterns=patterns,
            max_pivot_distance=max_pivot_distance,
            min_rvol=min_rvol,
            exclude_earnings_days=exclude_earnings_days,
            sort=sort,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            membership=membership,
            earnings_versions=earnings_versions,
            replay=replay,
            holding_days=holding_days,
            cost_bps=cost_bps,
            oos_start=oos_start,
            max_pe=max_pe,
            min_roe_pct=min_roe_pct,
            min_net_margin_pct=min_net_margin_pct,
            max_debt_equity=max_debt_equity,
            max_pb=max_pb,
            min_roic_pct=min_roic_pct,
            min_revenue_growth_pct=min_revenue_growth_pct,
            min_dividend_yield_pct=min_dividend_yield_pct,
            min_short_float_pct=min_short_float_pct,
            diff=diff,
            matched_only=matched_only,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )
        if explain:
            result["metadata"]["explain"] = True
        return result

    def get_ftd(
        self,
        symbol: str = "^GSPC",
        *,
        gain_pct: float = 1.25,
        first_day: int = 4,
        last_day: int = 10,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Follow-through and distribution events on a completed index or ETF session."""
        from onefinance.indicators.scanner import analyze

        data, metadata = analyze(
            self,
            "ftd",
            symbol,
            as_of,
            provider,
            no_cache,
            gain_pct=gain_pct,
            first=first_day,
            last=last_day,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("ftd", data)
            metadata = {**metadata, "explain": True}
        return dict(data=data, metadata=metadata)

    def get_structure(
        self,
        symbol: str,
        *,
        benchmark: str = "SPY",
        pivot_width: int = 3,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Price, volume, relative strength, swings and gaps through the last completed session."""
        from onefinance.indicators.scanner import analyze

        data, metadata = analyze(
            self,
            "structure",
            symbol,
            as_of,
            provider,
            no_cache,
            benchmark=benchmark,
            width=pivot_width,
        )
        if explain:
            from onefinance.cli.explain import add_view_explanations

            add_view_explanations("structure", data)
            metadata = {**metadata, "explain": True}
        return dict(data=data, metadata=metadata)

    def get_vcp(
        self,
        symbol: str,
        *,
        benchmark: str = "SPY",
        pivot_width: int = 3,
        pivot_basis: str = "last",
        min_contractions: int = 2,
        max_final_depth_pct: float = 10.0,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Volatility contractions and pivot evidence. Use last or range as pivot_basis."""
        from onefinance.indicators.scanner import analyze

        data, metadata = analyze(
            self,
            "vcp",
            symbol,
            as_of,
            provider,
            no_cache,
            benchmark=benchmark,
            width=pivot_width,
            pivot_basis=pivot_basis,
            minimum=min_contractions,
            max_depth=max_final_depth_pct,
        )
        if explain:
            from onefinance.cli.explain import add_vcp_explanation

            add_vcp_explanation(data)
            metadata = {**metadata, "explain": True}
        return dict(data=data, metadata=metadata)

    def get_stage(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        benchmark: str = "SPY",
        history: bool = False,
        stage: int | None = None,
        maturity: str | None = None,
        within: int | None = None,
        from_stage: int | None = None,
        to_stage: int | None = None,
        transition: str | None = None,
        with_vcp: bool = False,
        vcp_state: str | None = None,
        transition_vcp_state: str | None = None,
        stats: bool = False,
        no_cache: bool = False,
        explain: bool = False,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Weekly stage analysis for one ticker, with CLI data and metadata.

        Filters or stats return data.results keyed by symbol and data.errors.
        The default snapshot returns the stage directly in data.
        """
        from onefinance.indicators.stage import scan_stages

        data, metadata = scan_stages(
            self,
            [symbol],
            as_of=as_of,
            benchmark=benchmark,
            history=history,
            stage=stage,
            maturity=maturity,
            within=within,
            from_stage=from_stage,
            to_stage=to_stage,
            transition=transition,
            with_vcp=with_vcp,
            vcp_state=vcp_state,
            transition_vcp_state=transition_vcp_state,
            stats=stats,
            no_cache=no_cache,
            provider=provider,
        )
        if explain:
            from onefinance.cli.explain import add_stage_explanations

            add_stage_explanations(data)
            metadata = {**metadata, "explain": True}
        return dict(data=data, metadata=metadata)

    def get_patterns(
        self,
        symbol: str,
        *,
        include: str | None = None,
        category: str | None = None,
        timeframe: str = "daily",
        within: int = 1,
        matched_only: bool = False,
        require_all: bool = False,
        min_matches: int | None = None,
        lifecycle: bool = False,
        stats: bool = False,
        by_stage: bool = False,
        target_pct: float | None = None,
        stage: int | None = None,
        as_of: str | None = None,
        benchmark: str = "SPY",
        level: float | None = None,
        anchor: str | None = None,
        earnings_session: str | None = None,
        report_date: str | None = None,
        pivot_width: int = 3,
        pivot_basis: str = "last",
        min_contractions: int = 2,
        max_final_depth_pct: float = 10,
        no_cache: bool = False,
        explain: bool = False,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Return pattern data and metadata for one ticker. Dates are ISO inputs.

        Use comma-separated include names or a category. Timeframe both selects
        confluence. Lifecycle and stats require a replay window of at least two bars.
        """
        from onefinance.indicators.scanner import analyze

        data, metadata = analyze(
            self,
            "patterns",
            symbol,
            as_of,
            provider,
            no_cache,
            include=include,
            category=category,
            timeframe=timeframe,
            within=within,
            matched_only=matched_only,
            require_all=require_all,
            min_matches=min_matches,
            lifecycle=lifecycle,
            stats=stats,
            by_stage=by_stage,
            target_pct=target_pct,
            stage=stage,
            benchmark=benchmark,
            level=level,
            anchor=anchor,
            earnings_session=earnings_session,
            report_date=report_date,
            width=pivot_width,
            pivot_basis=pivot_basis,
            minimum=min_contractions,
            max_depth=max_final_depth_pct,
        )
        if explain:
            from onefinance.cli.explain import add_explanations

            add_explanations(data)
            metadata = {**metadata, "explain": True}
        return dict(data=data, metadata=metadata)

    def get_indicator_series(
        self,
        symbol: str,
        series: str,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        window: int | None = None,
        cross: str | None = None,
        macd: str = "12,26,9",
        histogram_multiplier: int = 2,
        signal_smoothing: str = "ema",
        seed: str = "first",
        ddof: int = 0,
        vwma_price: str = "close",
        atr_lookback: int = 60,
        pivot_width: int = 3,
        provider: str | None = None,
        no_cache: bool = False,
        ttl: int | None = None,
    ) -> IndicatorHistory:
        """Dated daily indicators, extrema, crossings and confirmed divergence.

        Use a comma-separated series such as ema10,ema50,macd,rsi14,atr5.
        The window limits output only. No live quote is requested.
        """
        from onefinance.indicators.series import select
        from onefinance.indicators.series_calendar import indicator_dates
        from onefinance.indicators.series_history import history

        sym = normalize_symbol(symbol)
        selection = select(
            series,
            cross,
            dict(
                window=window,
                macd=macd,
                histogram_multiplier=histogram_multiplier,
                signal_smoothing=signal_smoothing,
                seed=seed,
                ddof=ddof,
                vwma_price=vwma_price,
                atr_lookback=atr_lookback,
                pivot_width=pivot_width,
            ),
        )
        start_d, end_d = indicator_dates(sym, start, end)
        raw = self.get_price_history(
            sym, start_d, end_d, provider=provider, no_cache=no_cache, ttl=ttl
        )
        return history(sym, raw, start_d, end_d, selection)

    def get_indicators(
        self,
        symbol: str,
        start: date | str | None = None,
        end: date | str | None = None,
        interval: str = "1d",
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        with_quote: bool = True,
    ) -> TechnicalIndicators:
        """Compute a technical-indicator snapshot for *symbol*.

        Bars are fetched via ``get_price_history`` (so caching is shared
        with the ``price`` endpoint).  When *start* is omitted, defaults
        to the last 180 days, which is enough to populate MA60, MACD(26),
        and stable Wilder smoothing for RSI/ATR.

        Values are always computed from completed daily bars (see the
        ``TechnicalIndicators`` freshness contract). With ``with_quote=True``
        (default) the current quote is fetched — cheap, 30s-cached — and
        passed as the reference price, populating the live-classified
        ``support_levels_current``/``resistance_levels_current`` fields and
        the ``indicator_stale`` flag. Quote failure degrades gracefully to
        the bar-close-only view rather than failing the whole call.

        Raises
        ------
        ValueError
            If there are no completed bars.
        """
        from onefinance.indicators.core import compute_indicators

        end_d = _parse_date(end) if end else date.today()
        start_d = _parse_date(start) if start else end_d - timedelta(days=180)

        bars = self.get_price_history(
            symbol,
            start=start_d,
            end=end_d,
            interval=interval,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

        reference_price: float | None = None
        if interval == "1d":
            settled = [bar for bar in bars if price_bar_is_settled(bar)]
            if settled and len(settled) != len(bars):
                # A forming ex-date bar can be the only evidence of a split.
                events = self._cache.price_splits(normalize_symbol(symbol), persist=False)
                trailing = tuple(
                    sorted((d, r) for d, r in events.items() if settled[-1].date < d <= end_d)
                )
                settled[-1] = settled[-1].model_copy(update={"splits_after": trailing})
            bars = settled
        reference_time: datetime | None = None
        reference_source: str | None = None
        if not bars:
            raise InsufficientDataError("Need at least 1 bar, got 0")
        if with_quote:
            try:
                q = self._reference_quote(symbol, no_cache=no_cache)
                reference_source = q.price_source
                reference_price = q.price
                reference_time = q.timestamp or q.fetched_at
            except FinanceError:
                logger.debug(
                    "Quote unavailable for %s — indicators served without live reference",
                    symbol,
                    exc_info=True,
                )

        return compute_indicators(
            bars,
            reference_price=reference_price,
            reference_time=reference_time,
            reference_source=reference_source,
        )

    # -------------------------------------------------------------------
    # Alternative Data Endpoints — Type A
    # -------------------------------------------------------------------

    def get_news(
        self,
        symbol: str | None = None,
        limit: int = 20,
        *,
        since: str | None = None,
        until: str | None = None,
        keyword: str | None = None,
        history: bool = False,
        cursor: str | None = None,
        article_id: str | None = None,
        evidence: dict[str, Any] | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> NewsPage:
        """Search market or ticker news. Pass next_cursor with identical filters.

        Dates and offset-aware timestamps are inclusive. Use history=True with
        both bounds for up to eight provider queries. Inspect page.archive
        for gaps and limits. No feed guarantees completeness. Use article_id
        without cursor for page.article_evidence. Optional caller evidence
        must match the observed link and revision.
        """
        from onefinance.core.news import NewsQuery, ordered_feed

        query = NewsQuery.parse(
            symbol, since, until, keyword, history, provider, limit, cursor, article_id, evidence
        )
        sym = query.symbol

        def fetch_news(current_provider: BaseProvider) -> list[NewsArticle] | NewsArchive:
            if history:
                from onefinance.core.news_archive import fetch_archive

                archive = fetch_archive(current_provider, query)
                _require_rows(
                    archive.articles,
                    forced=provider is not None,
                    provider=current_provider,
                    what=f"news articles for {sym or 'the market'}",
                )
                return archive
            if sym is None:
                rows = current_provider.query_news(None, _NEWS_FETCH_MAX)
            else:
                rows = current_provider.get_news(sym, limit=_NEWS_FETCH_MAX)
            return ordered_feed(
                _require_rows(
                    rows,
                    forced=provider is not None,
                    provider=current_provider,
                    what=f"news articles for {sym or 'the market'}",
                )
            )

        def remember_source(result: list[NewsArticle] | NewsArchive) -> None:
            rows = result.articles if isinstance(result, NewsArchive) else result
            # A forced retry can recover from the same source's earlier routed answer.
            stale = self._config.stale
            seconds = stale.ttl_for("news")
            if rows and stale.enabled and seconds and all(r.source == rows[0].source for r in rows):
                self._cache.set_last_known_good(
                    query.key(rows[0].source), result, seconds, tag="news"
                )

        articles: list[NewsArticle] | NewsArchive = self._cached_fetch(
            cache_key=query.key(provider),
            # Recent-only sources must not be negative-cached for the ticker
            # when an archive lookup is unsupported.
            symbol=f"{sym or ''}:history" if history else sym,
            endpoint="news",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=fetch_news,
            on_store=remember_source if provider is None else None,
        )
        return NewsPage(articles, query)

    def get_action_history(
        self,
        symbol: str,
        start: str,
        end: str | None = None,
        *,
        previous: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ActionHistory:
        """Dated US split and cash dividend history using Yahoo daily sessions.

        Use YYYY-MM-DD dates. End defaults to the last completed session.
        Dividends are USD per split-adjusted share. Ratios are new shares per old.
        Check split_coverage and dividend_coverage separately. Supply a prior
        data object with the same start to compare overlapping sessions."""
        from onefinance.core.action_history import build_action_history

        return build_action_history(self, symbol, start, end, previous, no_cache)

    def get_corporate_actions(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[CorporateAction]:
        """Fetch dividend and split history for *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="corporate_actions",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_corporate_actions(sym),
        )

    def get_institutional_holders(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InstitutionalHolder]:
        """Fetch institutional holders for *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="institutional_holders",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_institutional_holders(sym),
        )

    def get_analyst_data(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> AnalystData:
        """Fetch analyst price targets and ratings for *symbol*."""
        return _single(
            self._cached_symbol_fetch(
                symbol,
                endpoint="analyst_data",
                ttl=ttl,
                no_cache=no_cache,
                provider=provider,
                fetch_fn=lambda p, sym: p.get_analyst_data(sym),
            )
        )

    def get_peers(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[PeerCompany]:
        """Fetch peer/comparable companies for *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="peers",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_peers(sym),
        )

    def get_mutual_fund_holders(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InstitutionalHolder]:
        """Fetch the mutual funds that hold the most shares of *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="mutual_fund_holders",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_mutual_fund_holders(sym),
        )

    def get_sec_filings(
        self,
        symbol: str,
        *,
        form: str | None = None,
        limit: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SecFiling]:
        """Fetch SEC filings by *symbol*, newest first.

        *form* accepts comma-separated types, e.g. ``"10-K,10-Q"`` (case ignored).
        The full list is cached, so filters do not cost another provider call.
        """
        from onefinance.core.filing_history import form_types

        wanted = form_types(form) if form is not None else None
        sym = normalize_symbol(symbol)
        if sym.startswith("CIK") and len(sym) == 13 and sym[3:].isdigit():
            if not int(sym[3:]) or provider not in (None, "edgar"):
                raise InvalidArgumentError("A nonzero CIK requires EDGAR.")
            provider = "edgar"
        filings: list[SecFiling] = self._cached_fetch(
            cache_key=make_key("sec_filings", symbol=sym, provider=provider, items=True),
            symbol=sym,
            endpoint="sec_filings",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: _require_rows(
                p.get_sec_filings(sym),
                forced=provider is not None,
                provider=p,
                what=f"SEC filings for {sym}",
            ),
        )
        result = sorted(filings, key=lambda f: f.filing_date, reverse=True)
        if wanted:
            result = [f for f in result if f.form_type.upper() in wanted]
        return result if limit is None else result[:limit]

    def get_sec_filing_history(
        self,
        symbol: str,
        *,
        form: str | None = None,
        since: str | date | None = None,
        until: str | date | None = None,
        accession: str | None = None,
        limit: int | None = None,
        max_archives: int = 8,
        no_cache: bool = False,
        ttl: int | None = None,
    ) -> SecSubmissionsResult:
        """Search SEC filings beyond the recent window, with coverage evidence.

        The default list holds about the latest 1,000 filings. This reads the dated
        SEC archives that overlap *since* and *until*, contain *accession* or are
        needed to fill *limit*. At most *max_archives* (0–50) archive files are
        read. Check coverage.request_satisfied, gaps and unsearched_ranges."""
        from onefinance.core.filing_history import form_types
        from onefinance.providers.edgar import SecEdgarProvider
        from onefinance.providers.edgar_submissions import validate_submissions_query

        try:
            first = date.fromisoformat(since) if isinstance(since, str) else since
            last = date.fromisoformat(until) if isinstance(until, str) else until
        except ValueError as exc:
            raise InvalidArgumentError("Use ISO dates for since and until.") from exc
        forms = form_types(form) if form is not None else None
        query = validate_submissions_query(
            forms=forms,
            since=first,
            until=last,
            accession=accession,
            min_matches=limit,
            max_archive_requests=max_archives,
        )
        sym = normalize_symbol(symbol)
        # Without a bound, the caller wants the whole history up to the request cap.
        everything = not any((first, last, accession, limit))
        result: SecSubmissionsResult = self._cached_fetch(
            cache_key=make_key(
                "sec_submissions",
                symbol=sym,
                forms=",".join(sorted(query.forms)) if query.forms else None,
                since=first,
                until=last,
                accession=query.accession,
                limit=limit,
                max_archives=max_archives,
            ),
            symbol=sym,
            endpoint="sec_filings",
            ttl=ttl,
            no_cache=no_cache,
            provider_name="edgar",
            fetch_fn=lambda p: cast(SecEdgarProvider, p).get_sec_submissions(
                sym,
                forms=forms,
                since=first,
                until=last,
                accession=accession,
                min_matches=limit,
                include_archives=True if everything else None,
                max_archive_requests=max_archives,
            ),
            # Retry a failed archive soon instead of keeping the gap for hours.
            result_ttl=lambda r, seconds: (
                min(seconds, _FAILED_ARCHIVE_TTL_S) if r.coverage.archives_failed else seconds
            ),
        )
        if limit is None:
            return result
        return result.model_copy(update={"filings": result.filings[:limit]})

    def _with_archived(
        self,
        filings: list[SecFiling],
        symbol: str,
        form: str | None,
        accession: str | None,
        no_cache: bool,
    ) -> list[SecFiling]:
        """Add *accession* from the SEC archives when recent *filings* do not have it."""
        if accession is None or _pick_filing(filings, accession)[0]:
            return filings
        from onefinance.providers.edgar_submissions import MAX_ARCHIVE_REQUESTS_LIMIT

        # The accession year bounds this search. A busy filer has about 12 files a year.
        found = self.get_sec_filing_history(
            symbol,
            form=form,
            accession=accession,
            max_archives=MAX_ARCHIVE_REQUESTS_LIMIT,
            no_cache=no_cache,
        )
        if not found.filings and not found.coverage.request_satisfied:
            raise InsufficientDataError(
                f"Accession {accession} is not in the SEC files read for {symbol}. "
                f"Unread files: {', '.join(found.coverage.gaps)}."
            )
        return [*filings, *found.filings]

    def get_comps(
        self,
        symbol: str,
        peers: list[str] | None = None,
        *,
        benchmark: str = "SPY",
        max_workers: int = 4,
        request_budget: int = 64,
        manifest: bool = False,
        no_cache: bool = False,
        include_research: bool = False,
    ) -> PeerComparison:
        """Compare a target with supplied peers or up to eight suggested peers."""
        from onefinance.core.comps import build_comps

        return build_comps(
            self,
            symbol,
            peers,
            benchmark,
            max_workers,
            request_budget,
            no_cache,
            manifest,
            include_research,
        )

    def get_research(
        self,
        symbols: list[str],
        *,
        benchmark: str = "SPY",
        max_workers: int = 4,
        request_budget: int = 64,
        no_cache: bool = False,
    ) -> ResearchBatch:
        """Bounded research calls with one shared benchmark and per-part coverage."""
        from onefinance.core.research import Budget, run_research

        return run_research(self, symbols, benchmark, max_workers, Budget(request_budget), no_cache)

    def get_enterprise_value(self, symbol: str, *, no_cache: bool = False) -> EnterpriseValue:
        """Reconcile current equity and the latest balance sheet with a vendor EV."""
        from onefinance.core.valuation import build_ev

        return build_ev(self, symbol, no_cache)

    def get_sector_valuation(
        self,
        symbol: str,
        *,
        classification: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> SectorValuation:
        """Bank P/TBV and ROE, REIT FFO/AFFO/NAV, software EV/sales framing.

        Classification is caller-supplied (bank, reit, software, other) or
        read from the profile sector/industry, with its source stated.
        Metrics for other classifications return status unsuitable with a
        reason. Caller inputs may carry ffo adjustments (gains_on_sale,
        impairments), affo recurring_capex and nav asset assumptions, each
        with source and definition preserved; without them AFFO and NAV
        are unavailable rather than approximated.
        """
        from onefinance.core.sector_valuation import build_sector_valuation

        return build_sector_valuation(
            self, symbol, classification=classification, inputs=inputs, no_cache=no_cache
        )

    def get_sum_of_parts(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> SumOfParts:
        """Sum-of-the-parts from filed annual business-segment results.

        Caller inputs carry per-segment assumptions (member, method
        ev_to_sales/ev_to_operating_income/ev_to_ebitda/fixed_value,
        multiple or value, ownership_pct, peers, source, definition),
        an optional corporate treatment (capitalize or fixed_value),
        net_debt and other_assets overrides, and period_end. Segments
        without an assumption are null with a reason and the total is
        partial. Corporate expense and net debt are deducted once;
        eliminations are reconciled and disclosed, not deducted again.
        """
        from onefinance.core.sotp import build_sotp

        return build_sotp(self, symbol, inputs=inputs, no_cache=no_cache)

    def get_transcript_evidence(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        query: str | None = None,
        speaker: str | None = None,
        section: str | None = None,
        no_cache: bool = False,
    ) -> TranscriptEvidence:
        """Index a caller-authorized transcript and judge prior promises.

        Inputs require source, license and exactly one of text or rows
        (speaker, speaker_title, section, timestamp/start_seconds, text);
        no transcript is fetched. Turns separate prepared remarks from
        Q&A with speaker, verbatim timestamp (null when unstated) and
        character spans into the supplied text. Caller promises cite a
        quote or span; explicit guidance-like sentences are also
        extracted with their span. Verdicts (met/missed/unresolved) need
        a caller outcome, or provider earnings actuals when
        use_provider_outcomes is set, with matching unit and comparator.
        query searches the full document; speaker/section filter segments.
        """
        from onefinance.core.transcript import build_transcript

        return build_transcript(
            self,
            symbol,
            inputs=inputs,
            query=query,
            speaker=speaker,
            section=section,
            no_cache=no_cache,
        )

    def get_analyst_sentiment_changes(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> AnalystSentimentChanges:
        """Track analyst coverage, rating and target changes by firm.

        Provider rating-change rows merge with caller history rows
        (firm, date, rating, target, action/coverage, unit, source,
        definition). Initiations and drops are claimed only on explicit
        actions, caller markers or a declared complete history window;
        otherwise first rows are first_observed and silent firms go
        stale, disclosed as a data gap. Snapshots carry target
        distribution and computed dispersion of active firms, reported
        aggregates stay separate, and coverage change decomposes into
        entries, exits and revisions by continuing firms.
        """
        from onefinance.core.analyst_sentiment import build_analyst_sentiment

        return build_analyst_sentiment(
            self, symbol, inputs=inputs, provider=provider, no_cache=no_cache
        )

    def get_peer_read_through(
        self,
        symbol: str,
        peers: list[str] | None = None,
        *,
        driver: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> PeerReadThrough:
        """Disclosed peer evidence on one caller-defined driver.

        The caller names the target, peers and driver (name, definition
        and keywords preserved verbatim). Earnings actuals, latest 8-K
        guidance, filed segment results, filed operating metrics,
        caller-authorized transcripts and caller evidence rows are
        gathered per company with citations, ordered by release order,
        with segment-revenue exposure when a caller mapping matches a
        filed segment. The comparison table groups only one metric,
        unit and definition; unlike definitions never merge. No
        read-through conclusion is computed: inference is left to the
        agent.
        """
        from onefinance.core.peer_readthrough import build_peer_read_through

        return build_peer_read_through(
            self, symbol, peers, driver=driver, inputs=inputs, no_cache=no_cache
        )

    def get_unit_economics(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> UnitEconomics:
        """CAC payback and LTV sensitivities from disclosed/caller inputs.

        Disclosed gross margin and sales-and-marketing spend come from
        the latest annual income statement; filed retention/ARR
        evidence is shown as displayed. Cohorts, churn/retention,
        ARPU, CAC, customer counts and concentration are
        caller-supplied with source, definition and unit preserved.
        Payback and LTV use monthly gross profit per customer with
        geometric churn or a cohort retention curve, an explicit
        discount rate and churn/margin plus CAC/ARPU sensitivity
        grids. Blended results are never labeled cohort, a truncated
        curve stays partial, and concentration is flagged without
        adjusting LTV.
        """
        from onefinance.core.unit_economics import build_unit_economics

        return build_unit_economics(self, symbol, inputs=inputs, no_cache=no_cache)

    def get_proxy_governance(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        accession: str | None = None,
        max_archives: int = 8,
        no_cache: bool = False,
    ) -> ProxyGovernance:
        """Governance evidence from the latest DEF 14A proxy statement.

        Leadership (CEO/Chair separation, lead independent director,
        named executives), director tenure and age, board independence
        in the proxy's own wording, pay-versus-performance and incentive
        mix with clawback/hedging policies, insider and 5% beneficial
        ownership stakes, and related-party disclosures are extracted
        with accession, filing date and span citations. Fields the
        proxy does not state verifiably stay null with a reason.
        Caller supplements in inputs stay separate from filed evidence.
        """
        from onefinance.core.proxy_governance import build_proxy_governance

        return build_proxy_governance(
            self,
            symbol,
            inputs=inputs,
            accession=accession,
            max_archives=max_archives,
            no_cache=no_cache,
        )

    def get_ownership_changes(
        self,
        symbol: str | None = None,
        *,
        manager_cik: str | None = None,
        cusip: str | None = None,
        quarters: int = 2,
        limit: int = 50,
        offset: int = 0,
        max_filings: int = 16,
        beneficial_limit: int = 8,
        max_archives: int = 8,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> OwnershipChanges:
        """13F positions/changes and 13D/13G timelines from EDGAR.

        With manager_cik, the manager's latest 13F quarters are parsed
        (amendments resolved, holding dates distinct from filing
        dates) with concentration and entry/exit/share changes versus
        the prior quarter. With symbol, the issuer's bounded
        Schedule 13D/13G timeline is returned. With cusip and no
        manager, one bounded full-text search samples 13F managers
        holding that CUSIP; coverage discloses the sample. Caller
        position/beneficial rows in inputs stay labeled caller.
        """
        from onefinance.core.ownership_changes import build_ownership_changes

        return build_ownership_changes(
            self,
            symbol,
            manager_cik=manager_cik,
            cusip=cusip,
            quarters=quarters,
            limit=limit,
            offset=offset,
            max_filings=max_filings,
            beneficial_limit=beneficial_limit,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_short_positioning(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        limit: int = 25,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ShortPositioning:
        """Settlement-dated short-interest trend with availability lag.

        Nasdaq's public table (Nasdaq-listed, ~25 settlements) leads,
        Yahoo's current/prior snapshot is the fallback; caller rows,
        float rows and borrow fees in inputs stay labeled caller.
        Publication dates are the FINRA Rule 4560 scheduled estimate
        (7th session after settlement) unless a caller row states one;
        as_of excludes rows not yet published by that date. Borrow
        fees have no provider source and stay null, listed separately
        when caller-supplied.
        """
        from onefinance.core.short_positioning import build_short_positioning

        try:
            as_of_date = date.fromisoformat(as_of) if as_of else None
        except ValueError as exc:
            raise InvalidArgumentError("Use an ISO date for as_of.") from exc
        return build_short_positioning(
            self,
            symbol,
            as_of=as_of_date,
            limit=limit,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_accounting_events(
        self,
        symbol: str,
        *,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
        max_documents: int = 12,
        max_archives: int = 8,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> AccountingEvents:
        """Accounting/governance event index from EDGAR, evidence only.

        Auditor switches (8-K 4.01), nonreliance (4.02), management
        transitions (5.02), amendments, material-weakness wording in
        10-K/10-Q and related-party disclosure-state flips in
        10-K/DEF 14A. Each event cites accession, item, filing vs
        event date and a verbatim excerpt span; conclusion stays
        null and severity is only the filing's own term. Bounded by
        max_documents/max_archives with coverage disclosed; caller
        supplements stay separate.
        """
        from onefinance.core.accounting_events import build_accounting_events

        try:
            since_date = date.fromisoformat(since) if since else None
            until_date = date.fromisoformat(until) if until else None
        except ValueError as exc:
            raise InvalidArgumentError("Use ISO dates for since and until.") from exc
        return build_accounting_events(
            self,
            symbol,
            since=since_date,
            until=until_date,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_theme_exposure(
        self,
        symbol: str,
        *,
        form: str = "10-K",
        filings: int = 1,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ThemeExposure:
        """Market size and theme exposure, documented dollars vs mentions.

        Caller-sourced market size/growth (source, source date,
        definition, geography, unit preserved; conflicting sources
        disclosed side by side, never merged) linked to filed segment
        and geography revenue and customer concentration. Only
        documented dollars yield an exposure percent or an implied
        share of market, and the implied share needs year, geography,
        definition comparability and unit to align, else it is
        partial with reasons. Text mentions carry excerpts and no
        amount or percent. Customers/suppliers/competitors are
        caller-supplied, checked for a filing mention, never inferred.
        """
        from onefinance.core.theme_exposure import build_theme_exposure

        return build_theme_exposure(
            self, symbol, form=form, filings=filings, inputs=inputs, no_cache=no_cache
        )

    def get_special_situations(
        self,
        symbol: str,
        *,
        since: str | None = None,
        until: str | None = None,
        as_of: str | None = None,
        limit: int = 50,
        offset: int = 0,
        max_documents: int = 12,
        max_archives: int = 8,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> SpecialSituations:
        """Special situations calendar with terms or labeled estimates.

        Spin-offs (10-12B/8-K distribution ratio, record, distribution
        and ex dates), lockup expiries (S-1/424B4 terms, shares
        locked; derived expiry is a labeled estimate, percent of
        float stays null unless caller-stated), shareholder votes
        (DEF 14A meeting date and proposals), investor days and
        conferences, regulatory decisions (PDUFA) and restructurings
        (8-K Item 2.05 charges). Every date carries actual terms or
        an estimate_basis; caller events with a bare date are
        rejected. announced_date stays separate from event_date and
        as_of excludes events announced later. Separate from the
        31-day watchlist catalyst calendar, same confirmation
        vocabulary.
        """
        from onefinance.core.special_situations import build_special_situations

        try:
            since_date = date.fromisoformat(since) if since else None
            until_date = date.fromisoformat(until) if until else None
            as_of_date = date.fromisoformat(as_of) if as_of else None
        except ValueError as exc:
            raise InvalidArgumentError("Use ISO dates for since, until and as_of.") from exc
        return build_special_situations(
            self,
            symbol,
            since=since_date,
            until=until_date,
            as_of=as_of_date,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_credit_debt_cost(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        since: str | None = None,
        buckets: str | None = None,
        history_days: int = 365,
        max_documents: int = 12,
        max_archives: int = 8,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> CreditDebtCost:
        """Credit and debt cost: market vs accounting, kept separate.

        Market cost is ICE BofA index OAS/effective yields from FRED
        for the requested buckets (default IG,HY,BBB,BB; any of
        AAA,AA,A,BBB,IG,BB,B,CCC,HY) — index proxies with ICE
        attribution, explicitly not issuer yields, so
        issuer_market_yield_pct stays null unless caller bond trades
        in inputs.bond_trades carry a yield. Caller trades keep trade
        date, maturity, coupon, price and yield; spreads are computed
        only against a same-tenor Treasury yield with gaps disclosed.
        Accounting cost is interest expense over average filed debt
        per annual period, debt basis and period stated. Ratings keep
        agency/scale/outlook as worded in bounded EDGAR documents
        plus caller inputs.ratings preserved separately; agencies are
        never merged. as_of is point-in-time.
        """
        from onefinance.core.credit_cost import DEFAULT_BUCKETS, build_credit_debt_cost

        try:
            as_of_date = date.fromisoformat(as_of) if as_of else None
            since_date = date.fromisoformat(since) if since else None
        except ValueError as exc:
            raise InvalidArgumentError("Use ISO dates for as_of and since.") from exc
        parsed_buckets = (
            tuple(part.strip().upper() for part in buckets.split(",") if part.strip())
            if buckets
            else DEFAULT_BUCKETS
        )
        return build_credit_debt_cost(
            self,
            symbol,
            as_of=as_of_date,
            since=since_date,
            buckets=parsed_buckets,
            history_days=history_days,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_public_deal_events(
        self,
        symbol: str,
        *,
        since: str | None = None,
        until: str | None = None,
        as_of: str | None = None,
        limit: int = 100,
        offset: int = 0,
        max_documents: int = 16,
        max_archives: int = 8,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> PublicDealEvents:
        """Public deal events timeline from cited EDGAR filings.

        Announcement (8-K 1.01), closing (2.01), termination (1.02),
        amendments, DEFM14A proxies, SC TO tender offers and 425
        communications, grouped by counterparty into deals with a
        chronological step timeline. Buyer/target roles, consideration
        structure (cash per share, exchange ratio, mix, collar),
        conditions (regulatory/shareholder/financing) and termination
        fee/outside date are extracted only as stated, each step cited
        by accession and excerpt; unextracted fields are null with
        missing_reasons. Total deal value is never computed from
        per-share terms. Status follows the latest decisive filing;
        caller supplements stay separate. Bounded by max_documents
        and max_archives (R132) with coverage disclosed.
        """
        from onefinance.core.deal_events import build_public_deal_events

        try:
            since_date = date.fromisoformat(since) if since else None
            until_date = date.fromisoformat(until) if until else None
            as_of_date = date.fromisoformat(as_of) if as_of else None
        except ValueError as exc:
            raise InvalidArgumentError("Use ISO dates for since, until and as_of.") from exc
        return build_public_deal_events(
            self,
            symbol,
            since=since_date,
            until=until_date,
            as_of=as_of_date,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    def get_precedent_transactions(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> PrecedentTransactions:
        """Precedent transactions: deal EV, premium, LTM multiples.

        ``inputs.deals`` carries caller deal terms (target/buyer,
        announcement date, status, cash per share / exchange ratio /
        stated offer price, stated aggregate equity value or shares
        basis, assumed net debt, caller LTM metrics; terms may come
        from get_public_deal_events). Each deal joins an unaffected
        price (close N sessions before announcement, announcement
        session excluded), premium vs unaffected and vs a
        close-weighted VWAP proxy, and point-in-time LTM
        revenue/EBITDA/EPS filed before announcement (by ticker, or
        target_cik for delisted targets). Equity value and EV keep
        component basis/source/date and are null when a component is
        missing, never estimated. Private targets list
        missing_private_terms. Summary median/quartiles cover
        complete rows only with n disclosed; sampling_bias reports
        selection criteria, partial-set, survivorship and
        closed-vs-announced warnings.
        """
        from onefinance.core.precedent_transactions import (
            build_precedent_transactions,
        )

        return build_precedent_transactions(self, inputs=inputs, no_cache=no_cache)

    def get_buyer_candidates(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> BuyerCandidates:
        """Buyer candidates: disclosed peers and adjacent companies.

        ``inputs.candidates`` declares disclosed peers (filing peer
        group / comps set) and adjacent companies, with optional
        segment-overlap evidence and caller-verified prior
        acquisitions; provider-suggested peers join when served.
        Each candidate is scored separately on sector fit
        (sector/industry taxonomy), balance-sheet capacity (cash
        plus leverage headroom at ``max_leverage`` x EBITDA against
        a stated deal-size assumption) and verified prior
        acquisitions (caller records plus the candidate's cited
        deal filings). Missing components are null, never zero —
        no acquisition record found is unverified, not none. The
        composite renormalises caller weights over present
        components with completeness disclosed, reasons and missing
        factors per candidate. It never concludes a candidate
        should or will acquire the target.
        """
        from onefinance.core.buyer_candidates import build_buyer_candidates

        return build_buyer_candidates(self, symbol, inputs=inputs, no_cache=no_cache)

    def get_merger_analysis(
        self,
        buyer_symbol: str,
        target_symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> MergerAnalysis:
        """Merger analysis: alignment, sources & uses, accretion.

        Buyer/target earnings align on a stated basis (LTM filed by
        default, annual, or caller NTM/overrides) with fiscal period
        ends compared; a gap over 45 days is partial, never silently
        aligned. Caller premium or offer price, cash/stock/debt mix,
        debt rate, fees, refinanced/assumed debt, tax rate and
        synergies with phase-in drive a balanced sources & uses
        table, pro forma EPS accretion/dilution vs buyer standalone,
        break-even run-rate synergies for EPS neutrality, and
        premium x synergy / mix sensitivities. Missing inputs stay
        null (debt interest is never zero-filled). Assumptions are
        stated; no deal recommendation is made. Set
        ``inputs.illustrative`` when terms are not agreed terms.
        """
        from onefinance.core.merger_analysis import build_merger_analysis

        return build_merger_analysis(
            self, buyer_symbol, target_symbol, inputs=inputs, no_cache=no_cache
        )

    def get_lbo_scenarios(
        self,
        symbol: str | None = None,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> LboScenarios:
        """Leveraged buyout scenarios: tranches, sweeps, exit returns.

        Caller entry EV (or entry multiple x EBITDA), debt
        tranches (amount or leverage x EBITDA, cash rate, PIK,
        mandatory amortisation, maturity), cash-flow assumptions
        (EBITDA growth, revenue/margin/capex/WC/tax build, or a
        caller levered-FCF series), cash sweep, fees, rollover /
        management equity and exit year/multiple drive a
        year-by-year debt schedule (interest coverage, DSCR,
        leverage), exit equity waterfall, sponsor IRR/MOIC,
        entry x exit and growth x exit sensitivities, and
        reconciliation (sources=uses, debt/cash roll-forward).
        Negative cash or an unpayable maturity is infeasible and
        partial, never floored. ``symbol`` optionally supplies
        LTM EBITDA. No investment conclusion.
        """
        from onefinance.core.lbo_scenarios import build_lbo_scenarios

        return build_lbo_scenarios(self, symbol, inputs=inputs, no_cache=no_cache)

    def get_private_benchmark(
        self,
        peers: list[str] | None = None,
        *,
        inputs: dict[str, Any] | None = None,
        benchmark: str = "SPY",
        max_workers: int = 4,
        request_budget: int = 64,
        no_cache: bool = False,
    ) -> PrivateBenchmark:
        """Benchmark a private company against public peers.

        Caller inputs carry the private statements (period, unit,
        currency, accounting basis and source preserved), operating
        KPIs, budget, covenant terms, declared accounting
        differences and an optional valuation. Same-basis growth,
        margins, cash conversion, leverage and coverage are mapped
        to peer median/quartiles with n stated; EV multiples need a
        caller valuation with an as-of date. Accounting differences
        are flagged, budget variance needs an exactly matched
        period, covenant headroom follows waiver/step-up semantics,
        and missing inputs are listed, never zero-filled. Private
        data is not sent to providers or cached in the shared layer;
        only peer symbols are fetched. No investment conclusion.
        """
        from onefinance.core.private_benchmark import build_private_benchmark

        return build_private_benchmark(
            self,
            peers,
            inputs=inputs,
            benchmark=benchmark,
            max_workers=max_workers,
            request_budget=request_budget,
            no_cache=no_cache,
        )

    def get_article_detail(
        self,
        feed: str,
        article_id: str,
        *,
        symbol: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ArticleDetail:
        """Resolve a feed-native article ID to detail evidence.

        No current provider offers a licensed article-detail
        endpoint (Massive/Finnhub/Alpha Vantage/FMP/Nasdaq/Yahoo
        news are list/summary feeds), so a provider feed returns
        metadata only, flagged revisions_unavailable_from_publisher
        with license terms unavailable. Caller inputs may instead
        supply an authorized licensed feed (feed_id, source and
        license required, rows with revision/version, published/
        updated timestamps, publisher and body), resolved strictly
        within that feed; cross-feed IDs and R123 article IDs are
        rejected, and R123 caller extracts stay separate.
        """
        from onefinance.core.article_detail import build_article_detail

        return build_article_detail(
            self, feed, article_id, symbol=symbol, inputs=inputs, no_cache=no_cache
        )

    def get_snapshot(
        self,
        symbol: str,
        *,
        include_options: bool = True,
        as_of: str | None = None,
        claims: list[dict[str, Any]] | None = None,
        prospectus: bool = False,
        sections: str | None = None,
        no_cache: bool = False,
        thesis: dict[str, Any] | None = None,
    ) -> TickerSnapshot:
        """One-call overview of *symbol*: quote, company, indicators, ratios, analyst
        consensus, short interest, next earnings, and an options summary (GEX and
        max pain). Parts run concurrently through the normal cached endpoints; a
        failed part is ``None`` with its error in ``errors``.
        For sections, use all or comma-separated financials, valuation,
        consensus, ownership, earnings and catalysts. Inspect research section
        age_seconds and errors. Target gaps use a verified closing price.
        With as_of, return close and EDGAR evidence only. Set prospectus to
        include cited IPO statements and separate YTD flows. Claims are objects
        with symbol, evidence_id, value and optional prior_id for percent change.
        Pass thesis with symbol, session and rules (name, metric, basis, currency,
        direction at_least or at_most, target, invalidate). On a later as_of
        pass the saved data.thesis to compare with the original observations.
        """
        from onefinance.core.snapshot import build_snapshot

        return build_snapshot(
            self,
            normalize_symbol(symbol),
            include_options=include_options,
            as_of=as_of,
            prospectus=prospectus,
            sections=sections,
            claims=claims,
            thesis=thesis,
            no_cache=no_cache,
        )

    def get_sec_filing_section(
        self,
        symbol: str,
        section: str = "risk_factors",
        *,
        form: str = "10-K",
        accession: str | None = None,
        offset: int = 0,
        max_chars: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> SecFilingSection:
        """Return one section of an SEC filing as plain text, optionally one page of it.

        Uses the newest *form* filing, or the one whose accession number is
        *accession* (dashes optional). Sections: 10-K ``business``,
        ``risk_factors``, ``legal_proceedings``, ``mda``, ``market_risk``;
        10-Q ``mda``, ``market_risk``, ``risk_factors``, ``legal_proceedings``;
        both forms ``financial_statements``, any form ``full`` (the whole document).
        The document text is cached for a year, because a filed document never changes.

        Pass *max_chars* to page through a long section: the result holds
        ``text[offset:offset + max_chars]`` (cut at a line break when one is
        near) and ``next_offset`` for the next call.

        Raises ``InvalidArgumentError`` for an unknown section, form, or
        accession, and ``InsufficientDataError`` when the document has no
        standard heading for the section (use ``section="full"``).
        """
        from onefinance.core.exhibits import document as load_document
        from onefinance.providers._filing_text import FULL, SECTIONS, extract_section

        wanted_form = form.strip().upper()
        if "," in wanted_form:
            raise InvalidArgumentError("Select a single form for filing-section.")
        if section != FULL and section not in SECTIONS.get(wanted_form, {}):
            allowed = sorted(SECTIONS.get(wanted_form, {})) + [FULL]
            raise InvalidArgumentError(
                f"Unknown section '{section}' for form {wanted_form}. Allowed: {', '.join(allowed)}"
            )
        if offset < 0 or (max_chars is not None and max_chars < 1):
            raise InvalidArgumentError("offset must be >= 0 and max_chars must be >= 1")

        sym = normalize_symbol(symbol)
        filings = self.get_sec_filings(sym, form=wanted_form, no_cache=no_cache, provider=provider)
        if provider in (None, "edgar"):
            filings = self._with_archived(filings, sym, wanted_form, accession, no_cache)
        filing, accession_no = _pick_filing(filings, accession)
        if filing is None or filing.url is None:
            target = f"accession {accession}" if accession else f"{wanted_form} filing"
            raise InvalidArgumentError(f"No {target} with a document found for {sym}")

        url = filing.url
        document = load_document(self, filing, url, no_cache, provider=provider, ttl=ttl)
        incorporated = False

        if section == FULL:
            title, body = f"{wanted_form} full text", document.text
        else:
            item, phrase = SECTIONS[wanted_form][section]
            found = extract_section(document.text, item, phrase)
            if found is None:
                raise InsufficientDataError(
                    f"No standard '{section}' heading found in {sym}'s {wanted_form} "
                    f"filed {filing.filing_date}. Use section='full' to read the whole document."
                )
            title, body = found.title, found.text
            incorporated = found.incorporated

        text, next_offset = _text_page(body, offset, max_chars)
        return SecFilingSection(
            symbol=sym,
            form_type=filing.form_type,
            filing_date=filing.filing_date,
            accession=accession_no,
            cik=filing.cik,
            availability="incorporated_by_reference" if incorporated else "available",
            section=section,
            title=title,
            text=text,
            offset=offset,
            total_chars=len(body),
            next_offset=next_offset,
            url=url,
            source=document.source,
            fetched_at=document.fetched_at,
        )

    def get_rating_changes(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[RatingChange]:
        """Fetch analyst upgrades, downgrades, and initiations for *symbol*, newest first."""
        changes: list[RatingChange] = self._cached_symbol_fetch(
            symbol,
            endpoint="rating_changes",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: _require_rows(
                p.get_rating_changes(sym),
                forced=provider is not None,
                provider=p,
                what=f"rating changes for {sym}",
            ),
        )
        return sorted(changes, key=lambda c: c.date, reverse=True)

    def get_fund_holdings(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FundHolding]:
        """Fetch the top portfolio positions of the ETF or fund *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="fund_holdings",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_fund_holdings(sym),
        )

    def get_fund_sector_weights(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FundSectorWeight]:
        """Fetch the sector breakdown of the ETF or fund *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="fund_sector_weights",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_fund_sector_weights(sym),
        )

    def search_symbols(
        self,
        query: str,
        limit: int = 10,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SymbolMatch]:
        """Find securities whose ticker or name matches *query*, best match first."""
        normalized = query.strip().lower()
        if not normalized:
            raise InvalidArgumentError("search query must not be empty")

        matches: list[SymbolMatch] = self._cached_fetch(
            cache_key=make_key("symbol_search", query=normalized),
            endpoint="symbol_search",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: _require_rows(
                p.search_symbols(normalized, limit=_SEARCH_FETCH_MAX),
                forced=provider is not None,
                provider=p,
                what=f"symbols matching {normalized!r}",
            ),
            # Scope negative caching to this query, as for screen_stocks.
            symbol=normalized,
        )
        return matches[:limit]

    def get_options_expirations(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[date]:
        """Fetch available option expiration dates for *symbol*."""
        return self._cached_symbol_fetch(
            symbol,
            endpoint="options_expirations",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_options_expirations(sym),
        )

    def get_option_chain(
        self,
        symbol: str,
        expiration: date,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        model_greeks: bool = False,
        risk_free_rate: float | None = None,
        dividend_yield: float | None = None,
    ) -> OptionChain:
        """Option chain with optional European model estimates for missing Greeks.

        Set model_greeks with risk_free_rate and dividend_yield as continuous
        annual fractions. Read greek_model, modeled_greeks and greek_exclusion.
        Existing provider Greeks are preserved."""
        from onefinance._clock import get_clock
        from onefinance.options.greeks import model_chain, model_inputs

        rates = model_inputs(model_greeks, risk_free_rate, dividend_yield)
        sym = normalize_symbol(symbol)
        cache_key = make_key("option_chain", symbol=sym, expiration=expiration)
        effective_ttl = ttl if ttl is not None else ttl_for_option_chain()

        chain = self._cached_fetch(
            cache_key=cache_key,
            endpoint="option_chain",
            ttl=effective_ttl,
            no_cache=no_cache,
            provider_name=provider,
            symbol=sym,
            fetch_fn=lambda p: p.get_option_chain(sym, expiration),
        )
        if rates is None:
            return chain
        if chain.symbol != sym or chain.expiration_date != expiration:
            raise InsufficientDataError("Underlying or expiry mismatch.")
        try:
            quote = self.get_quote(sym, no_cache=no_cache)
        except FinanceError as exc:
            return model_chain(chain, None, get_clock().now(), rates, exc.effective_code)
        return model_chain(chain, quote, get_clock().now(), rates)

    def get_option_strategy(
        self,
        symbol: str,
        *,
        legs: list[dict[str, Any]],
        model_greeks: bool = False,
        risk_free_rate: float | None = None,
        dividend_yield: float | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> OptionStrategy:
        """Price 2 to 24 signed option legs on one underlying. No orders are placed.

        Each leg needs expiration (YYYY-MM-DD), kind (call or put), strike and
        integer quantity (positive long, negative short). Net bid and ask are
        position totals. Check issues, quote_skew_seconds and payoff_by_expiry.
        Set model_greeks with continuous annual risk_free_rate and dividend_yield
        fractions to fill missing Greeks using the European approximation."""
        from onefinance.options.strategy import build_strategy

        return build_strategy(
            self, symbol, legs, model_greeks, risk_free_rate, dividend_yield, no_cache, provider
        )

    def get_options_analytics(
        self,
        symbol: str,
        max_expirations: int = 6,
        *,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> OptionsAnalytics:
        """Aggregate put/call ratio and open interest across option expirations.

        Fetches the nearest *max_expirations* option chains concurrently and
        aggregates puts and calls volume and open interest.  Relies on the
        per-chain cache (5-min TTL) rather than caching the derived result.
        """
        from onefinance.options.chains import fetch_chains
        from onefinance.options.core import assess_oi_reliability

        sym = normalize_symbol(symbol)
        expirations = self.get_options_expirations(sym, no_cache=no_cache, provider=provider)
        selected = sorted(expirations)[:max_expirations]
        chains, failed_expirations = fetch_chains(self, sym, selected, no_cache, provider)

        total_call_vol = sum(c.volume or 0 for ch in chains for c in ch.calls)
        total_put_vol = sum(c.volume or 0 for ch in chains for c in ch.puts)
        total_call_oi = sum(c.open_interest or 0 for ch in chains for c in ch.calls)
        total_put_oi = sum(c.open_interest or 0 for ch in chains for c in ch.puts)

        # Providers (notably yfinance) intermittently zero out OI while volume
        # stays huge; a pcr_oi computed from a handful of surviving contracts
        # looks normal but is garbage. Null it out and warn instead.
        oi_reliable, oi_warning = assess_oi_reliability(chains)

        pcr_volume = round(total_put_vol / total_call_vol, 4) if total_call_vol > 0 else None
        pcr_oi = (
            round(total_put_oi / total_call_oi, 4) if total_call_oi > 0 and oi_reliable else None
        )

        source = chains[0].source if chains else "unknown"
        coverage_warning = (
            f"Used {len(chains)} of {len(selected)} requested expirations; "
            f"{len(failed_expirations)} chain fetches failed."
            if failed_expirations
            else None
        )

        return OptionsAnalytics(
            symbol=sym,
            pcr_volume=pcr_volume,
            pcr_oi=pcr_oi,
            total_put_volume=total_put_vol,
            total_call_volume=total_call_vol,
            total_put_oi=total_put_oi,
            total_call_oi=total_call_oi,
            oi_reliable=oi_reliable,
            oi_warning=oi_warning,
            expirations_requested=len(selected),
            expirations_used=len(chains),
            expirations_failed=sorted(failed_expirations),
            coverage_warning=coverage_warning,
            source=source,
            fetched_at=datetime.now(UTC),
        )

    def get_volatility_surface(
        self,
        symbol: str,
        *,
        max_expirations: int = 8,
        expirations: list[date] | None = None,
        risk_free_rate: float = 0.04,
        dividend_yield: float = 0.0,
        max_spread_pct: float = 50.0,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> VolatilitySurface:
        """ATM term structure and 25-delta risk reversal/butterfly per expiry.

        ATM IV reuses the quoted ATM pair (nearest standard strike to
        spot within 2%, both legs two-sided, spread at most 20%); the
        point is the call/put IV mean. 25-delta wings interpolate IV
        linearly in absolute delta between bracketing valid contracts
        (bid>0, ask>=bid, spread at most max_spread_pct of mid, IV in
        (0, 500%], standard multiplier, quote_time not stale when
        known) and never extrapolate: an unavailable wing is null
        with a reason and the observed delta range. Delta is the
        provider's when present, otherwise European Black-Scholes
        from contract IV with the stated continuous risk_free_rate
        and dividend_yield assumptions. Risk reversal is
        IV(25d call) - IV(25d put); butterfly is their mean minus
        ATM, in volatility points. Constant-maturity 30/60/90-day
        ATM IV uses linear total variance between bracketing
        expiries. Default expiry selection takes the first expiry
        on/after each tenor rung (0/7/14/30/60/90/180/365 days for
        eight slots) so daily expiries cannot crowd out the long
        end. Quote timestamps, unknown quote times, stale
        exclusions and spot age are disclosed.
        """
        from onefinance.options.surface import build_surface

        return build_surface(
            self,
            symbol,
            max_expirations=max_expirations,
            expirations=expirations,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            max_spread_pct=max_spread_pct,
            no_cache=no_cache,
            provider=provider,
        )

    def get_gex(
        self,
        symbol: str,
        max_expirations: int = 6,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        allow_black_scholes_gamma: bool = True,
        risk_free_rate: float | None = None,
    ) -> GEXSnapshot:
        """Compute dealer gamma-exposure (GEX) profile for *symbol*.

        Derived analytics — like ``get_indicators``, computed on the fly from
        already-cached (or freshly-fetched) option chains rather than cached
        itself.

        Providers without greeks (yfinance) still carry per-contract implied
        volatility, so by default missing gamma is backfilled with a
        Black-Scholes estimate (``options.core.synthesize_missing_gamma``)
        before aggregating — this is what makes GEX usable without a
        greeks-capable provider like Massive. Set
        ``allow_black_scholes_gamma=False`` to require real provider gamma
        instead (raises ``ValueError`` if none of the fetched chains carry
        it). ``GEXSnapshot.gamma_source`` reports which path was used.
        """
        import concurrent.futures

        from onefinance.options.core import compute_gex, synthesize_missing_gamma

        sym = normalize_symbol(symbol)
        expirations = self.get_options_expirations(sym, no_cache=no_cache, provider=provider)
        selected = sorted(expirations)[:max_expirations]

        quote = self._reference_quote(sym, no_cache=no_cache, provider=provider)

        chains: list[OptionChain] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(selected), 6)) as executor:
            futures = {
                executor.submit(
                    _in_context(self.get_option_chain),
                    sym,
                    exp,
                    no_cache=no_cache,
                    provider=provider,
                ): exp
                for exp in selected
            }
            for future in concurrent.futures.as_completed(futures):
                try:
                    chains.append(future.result())
                except Exception:
                    pass

        gamma_source: Literal["provider", "black_scholes", "mixed"] = "provider"
        if allow_black_scholes_gamma and chains:
            had_provider_gamma = any(
                c.gamma is not None for ch in chains for c in (*ch.calls, *ch.puts)
            )
            rf_kwargs = {} if risk_free_rate is None else {"risk_free_rate": risk_free_rate}
            today = datetime.now(UTC).date()
            synthesized_any = False
            new_chains = []
            for ch in chains:
                new_ch, filled = synthesize_missing_gamma(ch, quote.price, as_of=today, **rf_kwargs)
                new_chains.append(new_ch)
                synthesized_any = synthesized_any or filled
            chains = new_chains
            if synthesized_any:
                gamma_source = "mixed" if had_provider_gamma else "black_scholes"

        source = chains[0].source if chains else quote.source
        return compute_gex(
            chains,
            quote.price,
            sym,
            fetched_at=datetime.now(UTC),
            source=source,
            gamma_source=gamma_source,
            risk_free_rate=risk_free_rate,
        )

    def get_max_pain(
        self,
        symbol: str,
        expiration: date,
        *,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> MaxPainResult:
        """Compute the max-pain strike for *symbol* at *expiration*.

        Derived analytics — computed from a single ``get_option_chain`` call,
        not cached separately.
        """
        from onefinance.options.core import compute_max_pain

        sym = normalize_symbol(symbol)
        chain = self.get_option_chain(sym, expiration, no_cache=no_cache, provider=provider)
        return compute_max_pain(chain, fetched_at=datetime.now(UTC), source=chain.source)

    def get_performance(
        self,
        symbols: list[str],
        *,
        benchmark: str = "SPY",
        sessions: int = 252,
        beta_window: int | None = None,
        risk_free_rate: float = 0.0,
        confidence: float = 0.95,
        as_of: str | None = None,
        rolling: bool = False,
        no_cache: bool = False,
    ) -> Performance:
        """Compare up to 25 US securities on the benchmark's shared daily returns.

        Uses complete Yahoo split and dividend adjusted USD histories. Supply
        20–1260 sessions, effective annual risk_free_rate and one-day loss
        confidence as fractions. Beta window defaults to 60 or the sample size
        if shorter. Set rolling for all windows. Inspect excluded before use."""
        from onefinance.core.performance import build_performance

        return build_performance(
            self,
            symbols,
            benchmark=benchmark,
            sessions=sessions,
            beta_window=beta_window,
            risk_free_rate=risk_free_rate,
            confidence=confidence,
            as_of=as_of,
            rolling=rolling,
            no_cache=no_cache,
        )

    def get_volatility(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        adjusted: bool = False,
        implied: bool = False,
        no_cache: bool = False,
    ) -> Volatility:
        """Annualized 20/60/90-session realized volatility in percent for a US listing.

        Uses settled Yahoo closes and log returns. Set adjusted for dividend adjustment.
        Check missing_sessions and issues before using a window.
        Set implied for live ATM IV minus realized volatility in points.
        Uses bracketing expirations without extrapolation. Omit as_of."""
        from onefinance.core.volatility import build_volatility

        return build_volatility(self, symbol, as_of, adjusted, no_cache, implied)

    def get_iv_rank(
        self,
        symbol: str,
        *,
        expiration: date | None = None,
        lookback_days: int = 252,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> IVRankResult:
        """Compute IV rank for *symbol*'s at-the-money implied volatility.

        Derived analytics like ``get_gex``/``get_max_pain``, but not purely
        point-in-time: no provider here supplies a historical IV series, so
        each call also records today's ATM IV observation (deduped by
        calendar day) into a persistent per-symbol cache history (see
        ``CacheManager.record_iv_observation``), and ranks today's reading
        against that accumulated history. ``iv_rank``/``iv_percentile`` stay
        ``None`` until enough distinct days have been observed — see
        ``IVRankResult.insufficient_history``.

        Defaults to the nearest expiration when *expiration* is omitted.
        """
        from onefinance.options.core import compute_atm_iv, compute_iv_rank

        sym = normalize_symbol(symbol)
        if expiration is None:
            expirations = self.get_options_expirations(sym, no_cache=no_cache, provider=provider)
            if not expirations:
                raise InsufficientDataError(
                    f"No option expirations available for {sym} — cannot compute IV rank."
                )
            expiration = min(expirations)

        chain = self.get_option_chain(sym, expiration, no_cache=no_cache, provider=provider)
        quote = self.get_quote(sym, no_cache=no_cache, provider=provider)

        atm_iv = compute_atm_iv(chain, quote.price)
        if atm_iv is None:
            raise InsufficientDataError(
                f"No implied-volatility data in the {expiration} chain for {sym} — "
                "cannot compute IV rank."
            )

        today = date.today()
        self._cache.record_iv_observation(sym, today, atm_iv)
        history = self._cache.get_iv_history(sym, lookback_days)

        return compute_iv_rank(
            symbol=sym,
            expiration=expiration,
            atm_iv=atm_iv,
            history=history,
            lookback_days=lookback_days,
            source=chain.source,
            fetched_at=datetime.now(UTC),
        )

    def get_short_interest(
        self,
        symbol: str,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> ShortInterest:
        """Fetch short interest and days-to-cover for *symbol*."""
        return _single(
            self._cached_symbol_fetch(
                symbol,
                endpoint="short_interest",
                ttl=ttl,
                no_cache=no_cache,
                provider=provider,
                fetch_fn=lambda p, sym: p.get_short_interest(sym),
            )
        )

    def get_social_discussion(self, symbol: str, *, inputs: dict[str, Any]) -> SocialReport:
        """Count tagged posts by UTC date in a supplied since/until window.

        Each post needs source, post_id, symbol and offset-aware published_at.
        Optional tone labels require a method. No provider requests or caching.
        """
        from onefinance.core.social import build_social

        return build_social(symbol, inputs)

    def get_consensus_sources(
        self,
        symbol: str,
        *,
        inputs: list[dict[str, Any]] | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> ConsensusSources:
        """Dated consensus per source, incl. caller DPS/margin/segment rows.

        Provider rows keep their definition and unit when stated. Caller
        rows require fiscal_date, frequency, metric, as_of, source,
        definition and unit; contributor rows carry contributor and value.
        Reported standard deviation, computed standard deviation and range
        width stay separate, and missing categories are disclosed.
        """
        from onefinance.core.consensus_sources import build_consensus_sources

        return build_consensus_sources(
            self, symbol, inputs=inputs, provider=provider, no_cache=no_cache
        )

    def get_market_sentiment(
        self,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> MarketSentiment:
        """Fetch market-wide put/call ratio data."""
        cache_key = make_key("market_sentiment")

        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="market_sentiment",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_market_sentiment(),
        )

    def screen_stocks(
        self,
        query: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[ScreenerResult]:
        """Screen stocks based on a provider-specific query string."""
        normalized = query.strip().lower()
        cache_key = make_key("screen_stocks", query=normalized)

        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="screen_stocks",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.screen_stocks(query),
            # Scope negative caching to this query: a provider that can't
            # express one filter must not be benched for every other query.
            symbol=normalized,
        )

    def get_sector_comparison(
        self,
        sector: str,
        membership: dict[str, Any],
        years: list[int],
        known_at: str,
        *,
        industry: str | None = None,
        metric: str = "revenue",
        offset: int = 0,
        limit: int = 25,
        no_cache: bool = False,
    ) -> dict[str, Any]:
        """Rank one annual EDGAR line by fiscal-end year in a dated sector or industry.

        Supply membership with source, coverage_start, coverage_end and intervals
        (issuer_id, symbol, sector, effective_from, known_from, optional industry, cik
        and effective_to/known_to/exit_reason). Pin known_at to the same YYYY-MM-DD on
        every page. Revenue shares describe covered peers only. Inspect missing rows.
        Foreign filers need dated FX or listing evidence in membership.conversions.
        """
        from onefinance.core.sector import compare_sector

        return compare_sector(
            self,
            sector,
            membership,
            years,
            known_at,
            industry=industry,
            metric=metric,
            offset=offset,
            limit=limit,
            no_cache=no_cache,
        )

    def get_sector_overview(
        self,
        sector: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> SectorInfo:
        """Fetch overview for a specific sector."""
        key = sector.strip().lower()
        cache_key = make_key("sector_overview", sector=key)

        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="sector_overview",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_sector_overview(sector),
            # Scope negative caching to this sector, as for macro series
            # codes: one unsupported sector must not bench the rest.
            symbol=key,
        )

    def get_ipo_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[IpoCalendarEntry]:
        """Fetch IPOs dated in ``[start, end]`` (default: the next 7 days)."""
        start_d = _parse_date(start) if start else date.today()
        end_d = _parse_date(end) if end else date.today() + timedelta(days=7)
        return self._cached_calendar_fetch(
            start=start_d,
            end=end_d,
            endpoint="ipo_calendar",
            date_field="ipo_date",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p: p.get_ipo_calendar(start_d, end_d),
        )

    def get_splits_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        symbol: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SplitCalendarEntry]:
        """Fetch stock splits dated in ``[start, end]`` (default: the next 7 days)."""
        start_d = _parse_date(start) if start else date.today()
        end_d = _parse_date(end) if end else date.today() + timedelta(days=7)
        results: list[SplitCalendarEntry] = self._cached_calendar_fetch(
            start=start_d,
            end=end_d,
            endpoint="splits_calendar",
            date_field="split_date",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p: p.get_splits_calendar(start_d, end_d),
        )
        if symbol is not None:
            sym = normalize_symbol(symbol)
            results = [r for r in results if r.symbol == sym]
        return results

    def get_market_status(
        self,
        market: str = "US",
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> MarketStatus:
        """Fetch whether *market* (default ``"US"``) is open now. Cached 60 seconds."""
        key = market.strip().upper()
        if not key:
            raise InvalidArgumentError("market must not be empty")
        return self._cached_fetch(
            cache_key=make_key("market_status", market=key),
            endpoint="market_status",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_market_status(key),
            symbol=key,
        )

    def get_industry_overview(
        self,
        industry: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> SectorInfo:
        """Fetch an overview of *industry* (e.g. ``"semiconductors"``)."""
        key = industry.strip().lower().replace(" ", "-")
        return self._cached_fetch(
            cache_key=make_key("industry_overview", industry=key),
            endpoint="industry_overview",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_industry_overview(key),
            symbol=key,
        )

    def get_morning_brief(
        self,
        symbols: list[str] | None = None,
        *,
        views: str | None = None,
        benchmark: str = "SPY",
        sector: str | None = None,
        limit: int = 10,
        no_cache: bool = False,
    ) -> MorningBrief:
        """US market brief with optional watchlist (1–25 symbols). Check coverage per view.

        Comma-separated views: indices, sectors, volatility, rates, macro, quotes, breadth,
        gainers, losers, most_active, news, ratings, filings, earnings, performance,
        credit, fx, commodities, crypto. Rankings cover watchlist regular prints only.
        For performance supply a sector ETF. Limit bounds overnight headlines.
        """
        from onefinance.core.brief import build_brief

        return build_brief(self, symbols, views, benchmark, sector, limit, no_cache)

    def get_catalyst_calendar(
        self,
        symbols: list[str],
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        country: str | None = None,
        previous: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> CatalystCalendar:
        """Combine earnings, splits and ex-dates for 1–25 tickers with market IPOs and macro.

        Use up to 31 inclusive days. Inspect past, today, upcoming, withdrawn and
        coverage. Pass the earlier data object as previous to compare observations.
        Country filters macro only. Missing events can reflect incomplete coverage.
        Keep earnings_versions via previous for as-known screening with get_scan.
        """
        from onefinance.core.catalysts import build_calendar

        return build_calendar(self, symbols, start, end, country, previous, no_cache)

    def get_earnings_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        symbol: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EarningsCalendarEntry]:
        """Fetch scheduled earnings releases for a date range.

        Type A endpoint — cached for 4 hours by default.

        Parameters
        ----------
        start:
            Start of the date range (inclusive).  Defaults to today.
        end:
            End of the date range (inclusive).  Defaults to today + 7 days.
        symbol:
            Optional ticker filter applied after fetching.
        """
        start_d = _parse_date(start) if start else date.today()
        end_d = _parse_date(end) if end else date.today() + timedelta(days=7)

        sym_upper = normalize_symbol(symbol) if symbol is not None else None
        results: list[EarningsCalendarEntry] = self._cached_calendar_fetch(
            start=start_d,
            end=end_d,
            endpoint="earnings_calendar",
            date_field="report_date",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p: p.get_earnings_calendar(start_d, end_d),
        )

        if sym_upper is not None:
            results = [e for e in results if e.symbol == sym_upper]

        return results

    def get_next_earnings(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> EarningsCalendarEntry:
        """Fetch *symbol*'s next scheduled earnings report (today or later).

        One per-symbol request (yfinance ``Ticker.calendar``, then Finnhub),
        not a scan of the market-wide calendar. Cached 12 hours. Symbols with
        no announced report date (ETFs, funds, new listings) raise
        ``AllProvidersFailedError`` with the effective code ``DATA_NOT_FOUND``.
        """
        return self._cached_symbol_fetch(
            symbol,
            endpoint="next_earnings",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p, sym: p.get_next_earnings(sym),
        )

    def get_economic_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        country: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EconomicEvent]:
        """Fetch macro economic events for a date range.

        Cached for four hours by default. Signed actual_minus_estimate and
        actual_minus_prior use the provider's unit. Check prior_basis and
        prior_revision_status before interpreting changes. Only verified
        timestamps populate scheduled_at. Missing inputs give None.

        Parameters
        ----------
        start:
            Start of range (inclusive). Defaults to today.
        end:
            End of range (inclusive). Defaults to today + 7 days.
        country:
            Optional ISO 3166-1 alpha-2 filter applied after fetching (e.g. "US").
        """
        start_d = _parse_date(start) if start else date.today()
        end_d = _parse_date(end) if end else date.today() + timedelta(days=7)

        results: list[EconomicEvent] = self._cached_calendar_fetch(
            start=start_d,
            end=end_d,
            endpoint="economic_calendar",
            date_field="event_date",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            fetch_fn=lambda p: p.get_economic_calendar(start_d, end_d),
        )

        if country:
            country_upper = country.upper()
            results = [e for e in results if (e.country or "").upper() == country_upper]

        return results

    def get_bond_relative_value(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> BondRelativeValue:
        """Bond cash flows, prices, duration, spread and rate shocks.

        Caller terms (identifier, coupon, frequency, maturity,
        day count, call schedule, source preserved) or an explicitly
        constructed Treasury par reference bond at tenor_years.
        Identifier resolution is format/check-digit only; no bond
        reference data is looked up or invented. Clean/dirty prices
        solve both ways, accrued follows the stated day count
        (30/360, ACT/ACT, ACT/360, ACT/365), duration/convexity/DV01
        and key-rate DV01 are computed from the cash flows, the
        benchmark spread is a G-spread against the interpolated
        Treasury par curve (source and date stated), and parallel
        and key-rate shocks are full repricings. Callable bonds get
        yield-to-call/worst; OAS is not computed without a volatility
        model. Caller terms are not sent to providers or cached in
        the shared layer. No investment conclusion.
        """
        from onefinance.core.bond import build_bond_relative_value

        return build_bond_relative_value(self, inputs, no_cache=no_cache)

    def get_fixed_income_portfolio(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FixedIncomePortfolio:
        """Aggregate a caller fixed-income portfolio.

        Holdings carry bond terms plus par amount, market value or
        weight; each is priced by the bond engine. The report gives
        the annual and quarterly cash-flow ladder, credit mix by
        rating bucket, sector and maturity bucket, key-rate DV01
        exposure, market-value-weighted duration, convexity, yield
        and spread, differences against a caller benchmark portfolio
        or a labelled Treasury par-bond proxy, and stress P&L by
        full repricing under parallel, key-rate and spread-widening
        scenarios. Coverage is stated by portfolio weight: unpriced
        holdings are listed with reasons and priced weights sum to
        the coverage percentage, never renormalised to 100. Caller
        holdings are not sent to providers or cached in the shared
        layer. No investment conclusion.
        """
        from onefinance.core.bond_portfolio import build_fixed_income_portfolio

        return build_fixed_income_portfolio(self, inputs, no_cache=no_cache)

    def get_swap_curve(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> SwapCurveReport:
        """Swap par/forward curve, spreads, carry, roll and DV01.

        No free live USD swap curve is connected: FRED's ICE swap
        rates (DSWP2/5/10/30) ended 2016-10-28 for licensing, so the
        par curve is caller-supplied with source, date and licensing
        preserved (supplements labelled by origin), or explicitly
        that discontinued FRED/ICE history, never shown as current.
        Discount factors bootstrap from par rates single-curve,
        log-linear between pillars, never extrapolated. Forward par
        swaps, swap spreads vs the Treasury par curve (only when
        dates match), receive-fixed carry under a stated floating
        assumption (caller rate or date-matched overnight SOFR),
        roll-down under an unchanged-curve assumption, and annuity
        DV01 are computed under explicit fixed/floating conventions.
        Caller points are not sent to providers or cached in the
        shared layer. No investment conclusion.
        """
        from onefinance.core.swap_curve import build_swap_curve

        return build_swap_curve(self, inputs, no_cache=no_cache)

    def get_bond_futures_basis(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> BondFuturesBasisReport:
        """Bond futures basis, cheapest-to-deliver and implied repo.

        The delivery basket is caller-supplied (bond terms priced
        by the bond engine, conversion factors with source
        preserved, never invented; a labelled 6%-yield formula
        approximation only when explicitly selected, not the
        official CME factor). The futures price is caller-supplied
        or a fetched delayed continuous quote (e.g. ZN=F) with
        timestamp and underlying contract stated. Gross basis per
        100 face always computes from clean price, futures price
        and factor; net basis and implied repo only with a sourced
        repo rate (carry is coupon income to delivery minus
        ACT/360 financing), otherwise null with the reason and
        cheapest-to-deliver is a provisional lowest-gross ranking.
        Caller history gives basis history and CTD switches with
        factors held constant; the delivery option is disclosed,
        not modelled. Caller data is not sent to providers or
        cached in the shared layer. No investment conclusion.
        """
        from onefinance.core.bond_futures_basis import build_bond_futures_basis

        return build_bond_futures_basis(self, inputs, no_cache=no_cache)

    def get_fx_carry(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FxCarryReport:
        """FX carry: spot, forward points, rate differential, hedged/unhedged.

        inputs.pair (e.g. USDJPY, EUR/USD) and tenor_days select the
        carry. Official reference spot is the Federal Reserve H.10
        noon buying fixing via FRED DEX series (fixing date and
        coverage stated, publication date null — the keyless CSV
        gives none); the Yahoo market close is reported separately
        and never averaged with the fixing. Cross pairs derive from
        the two USD fixing legs. Forward points/rate are
        caller-supplied with source, or the forward is CIP-implied
        from the FRED short-rate differential and labelled implied,
        never a market forward; a caller forward also gives the CIP
        deviation. Short rates are tenor-bucketed FRED series
        (overnight/policy or 3-month) with code/date preserved and
        discontinued series rejected. Unhedged carry (long base,
        funded in quote) is the rate differential plus a separate
        spot-scenario table; hedged carry locks the forward
        premium/discount. Option vol is caller-only; carry-to-vol
        otherwise uses realized fixing volatility, labelled.
        Convention is explicit (spot = quote per base, pip size
        stated) and an inverted caller spot is rejected. Unknowns
        stay null. No investment conclusion.
        """
        from onefinance.core.fx_carry import build_fx_carry

        return build_fx_carry(self, inputs, no_cache=no_cache)

    def get_event_expectations(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> EventExpectationsReport:
        """Event-contract expectations enriching the catalyst calendar.

        inputs.contracts are caller-authorized event-contract rows
        only — no prediction-market feed is connected or scraped —
        each with required source and license, verbatim resolution
        terms, observation time, bid/ask/last and liquidity (null
        when unsupplied). Implied odds are labelled market-implied,
        not true probabilities; vig/overround and normalized
        probabilities compute only for caller-declared mutually
        exclusive group_id sets. Quotes observed after the as_of
        cutoff are excluded and counted with prices withheld, so
        current quotes never backfill a past cutoff; stale quotes
        are flagged. Contracts match the R066 catalyst calendar
        (fetched via inputs.symbols or a caller calendar object)
        only on the same event date plus symbol or event-name token
        overlap; ambiguous/unmatched rows are listed with reasons.
        No investment conclusion.
        """
        from onefinance.core.event_expectations import build_event_expectations

        return build_event_expectations(self, inputs, no_cache=no_cache)

    def get_funding_history(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FundingHistoryReport:
        """Funding and investor history from authorized round rows.

        inputs.rounds are caller-authorized round-level rows only —
        no funding database is connected or scraped — each with
        required source and license, recipient (with role and parent
        links), date/type, amount/currency, valuation with stated
        pre/post-money basis, investors with verbatim roles, and
        funding terms preserved verbatim; unknowns stay null.
        Duplicate rows merge by caller dedup_key or
        recipient+date+round_type, with conflicting amounts,
        valuations, roles or terms listed side by side and the
        merged value null, never averaged. Cumulative raised sums
        complete non-conflicting amounts per currency; investor
        history spans recipients. Coverage gaps (declared universe
        vs supplied, missing amount/valuation/investors/terms) are
        reported explicitly. Optional inputs.form_d_ciks lists EDGAR
        Form D/D/A exemption notices separately — not rounds,
        amounts not parsed. No investment conclusion.
        """
        from onefinance.core.funding_history import build_funding_history

        return build_funding_history(self, inputs, no_cache=no_cache)

    def get_treasury_curve(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        provider: str | None = None,
        no_cache: bool = False,
        real: bool = False,
    ) -> TreasuryCurve:
        """Latest nominal yields (%) and 10Y minus 2Y and 3M slopes (bp).

        Changes use the prior observation, 7 and 30 calendar days and the
        full range. Inspect baseline dates and missing maturities. The default
        window starts 45 days before end. Shape refers to the two slopes.
        Set real=True to join daily par real yields by date and tenor.
        """
        from onefinance.core.curve import curve_window, summarize_curve, with_inflation

        if real and provider not in (None, "treasury"):
            raise InvalidArgumentError(
                "The real yield feed requires Treasury. Omit provider or use treasury."
            )
        first, last = curve_window(start, end)
        rates = self.get_treasury_rates(first, last, no_cache=no_cache, provider=provider)
        curve = summarize_curve(rates, first, last)
        if not real:
            return curve
        try:
            tips: list[TreasuryRate] = self._cached_fetch(
                cache_key=make_key("real_treasury_rates", start=first, end=last),
                endpoint="real_treasury_rates",
                no_cache=no_cache,
                provider_name=provider,
                fetch_fn=lambda p: p.get_real_treasury_rates(first, last),
            )
        except FinanceError as exc:
            return with_inflation(curve, rates, [], exc.effective_code)
        return with_inflation(curve, rates, tips, None)

    def get_treasury_rates(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[TreasuryRate]:
        """Fetch US Treasury yield-curve observations for a date range.

        Type A endpoint — cached for 7 days by default.
        """
        start_d = _parse_date(start) if start else date.today() - timedelta(days=30)
        end_d = _parse_date(end) if end else date.today()

        cache_key = make_key("treasury_rates", start=start_d, end=end_d)

        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="treasury_rates",
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_treasury_rates(start_d, end_d),
        )

    def search_macro_series(self, query: str, limit: int = 10) -> MacroSearchResult:
        """Search the macro catalog by name, alias, key or code.

        Matches are listed with their basis and ambiguous is set when
        more than one series plausibly fits; nothing is auto-picked.
        ISM survey data is listed as unavailable for licensing."""

        from onefinance.core.macro_series import search_catalog

        return search_catalog(query, limit=limit)

    def get_macro_series(
        self,
        code: str,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        transform: str = "level",
        vintage_date: date | str | None = None,
        as_of: date | str | None = None,
        limit: int = 120,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> MacroSeries:
        """Macro time series observations from FRED/ALFRED, keyless.

        Code is a catalog code (CPIAUCSL, PAYEMS, GDPC1, FEDFUNDS, ...),
        a unique alias, or any FRED code fetched directly with metadata
        unknown. Search with search_macro_series; ambiguous names are
        rejected with candidates, never auto-picked. Observations page
        by end date, newest first: pass next_page_end as end for the
        next older page. transform is level, mom_pct, yoy_pct,
        mom_change, yoy_change or annualized_mom_pct, applied once
        from the published level with its formula shown; percent
        transforms of a percent rate are rejected. vintage_date (or
        as_of) reads ALFRED values as known on that date for
        point-in-time work; known_from is that vintage date, while the
        current vintage leaves known_from null. Unit, frequency,
        seasonal adjustment and per-series licensing ride along;
        missing values are null with distinct states, never zero."""

        from onefinance.core.macro_series import build_macro_series

        vintage = vintage_date or as_of
        return build_macro_series(
            self,
            code,
            start=_parse_date(start) if start else None,
            end=_parse_date(end) if end else None,
            transform=transform,
            vintage_date=_parse_date(vintage) if vintage else None,
            limit=limit,
            no_cache=no_cache,
            provider=provider,
        )

    def _fetch_macro_raw(
        self,
        code: str,
        start: date,
        end: date,
        *,
        vintage_date: date | None,
        no_cache: bool,
        provider: str | None,
    ) -> list[RawObservation]:
        cache_key = make_key("macro_series", code=code, start=start, end=end, vintage=vintage_date)
        return self._cached_fetch(
            cache_key=cache_key,
            endpoint="macro_series",
            ttl=None,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=lambda p: p.get_macro_observations(code, start, end, vintage_date),
            # Scope negative caching to this series code: an unknown or
            # withdrawn code (FRED 404 -> NotSupportedError) must not bench
            # every other series under a symbol=None key.
            symbol=code,
        )

    def get_forward_estimates(
        self,
        symbol: str,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> list[ForwardEstimates]:
        """Fetch consensus forward-looking estimates for *symbol*."""
        return self._cached_date_symbol_fetch(
            symbol,
            data_type="estimates",
            endpoint="forward_estimates",
            ttl=ttl,
            no_cache=no_cache,
            provider=provider,
            key_params={"provider": provider, "breadth": 2},
            fetch_fn=lambda p, sym: _require_rows(
                [
                    row
                    for row in p.get_forward_estimates(sym)
                    if row.eps_estimate is not None
                    or row.revenue_estimate is not None
                    or row.revenue_growth is not None
                    or any(
                        m.mean is not None or m.median is not None for m in row.consensus.values()
                    )
                ],
                forced=provider is not None,
                provider=p,
                what=f"estimates for {sym}",
            ),
        )

    # -------------------------------------------------------------------
    # Internal: TTL resolution
    # -------------------------------------------------------------------

    def _cached_symbol_fetch(
        self,
        symbol: str,
        *,
        endpoint: str,
        fetch_fn: Callable[[BaseProvider, str], R],
        ttl: int | None,
        no_cache: bool,
        provider: str | None,
    ) -> R:
        """Run the common provider-agnostic cache path for a symbol endpoint."""
        normalized = normalize_symbol(symbol)
        return self._cached_fetch(
            cache_key=make_key(endpoint, symbol=normalized),
            endpoint=endpoint,
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            symbol=normalized,
            fetch_fn=lambda current_provider: fetch_fn(current_provider, normalized),
        )

    def _cached_date_symbol_fetch(
        self,
        symbol: str,
        *,
        endpoint: str,
        fetch_fn: Callable[[BaseProvider, str], R],
        ttl: int | None,
        no_cache: bool,
        provider: str | None,
        fresh: bool = False,
        data_type: str | None = None,
        key_params: dict[str, Any] | None = None,
    ) -> R:
        """Fetch a daily-keyed symbol result with a date-free stale key."""
        normalized = normalize_symbol(symbol)
        keys = _date_keyed_cache_keys(
            data_type or endpoint,
            symbol=normalized,
            **(key_params or {}),
        )
        return self._cached_fetch(
            cache_key=keys.cache_key,
            endpoint=endpoint,
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fresh=fresh,
            symbol=normalized,
            fetch_fn=lambda current_provider: fetch_fn(current_provider, normalized),
            lkg_key=keys.lkg_key,
        )

    def _cached_calendar_fetch(
        self,
        *,
        start: date,
        end: date,
        endpoint: str,
        date_field: str,
        fetch_fn: Callable[[BaseProvider], R],
        ttl: int | None,
        no_cache: bool,
        provider: str | None,
    ) -> R:
        """Fetch a calendar range with covering-range cache reuse."""
        cache_key = make_key(endpoint, start=start, end=end)
        return self._cached_fetch(
            cache_key=cache_key,
            endpoint=endpoint,
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider,
            fetch_fn=fetch_fn,
            secondary_get=lambda: cast(
                R | None,
                self._cache.find_covering_calendar_range(endpoint, start, end, date_field),
            ),
            # An empty answer can be a provider glitch (Yahoo has returned no rows
            # for long ranges). Keep it briefly, and never let it stand in for the
            # narrower ranges it would otherwise "cover".
            on_store=lambda result: (
                self._cache.record_calendar_range(endpoint, start, end, cache_key)
                if _has_rows(result)
                else None
            ),
            result_ttl=lambda result, ttl: (
                ttl if _has_rows(result) else min(ttl, _EMPTY_CALENDAR_TTL_S)
            ),
        )

    def _default_ttl(self, endpoint: str, *, fresh: bool = False) -> int:
        """Resolve the effective TTL for *endpoint* using config overrides."""
        return default_ttl(
            endpoint,
            fresh=fresh,
            overrides=self._config.cache.ttl_overrides,
        )

    # -------------------------------------------------------------------
    # Internal: cache → router dispatch
    # -------------------------------------------------------------------

    def _cached_fetch(
        self,
        *,
        cache_key: str,
        endpoint: str,
        ttl: int | None = None,
        no_cache: bool,
        provider_name: str | None,
        fetch_fn: Callable[[BaseProvider], T],
        augment: bool | None = None,
        fresh: bool = False,
        symbol: str | None = None,
        secondary_get: Callable[[], T | None] | None = None,
        secondary_reason: str = "range_reuse",
        miss_resolver: Callable[[AuditContext], T | None] | None = None,
        on_store: Callable[[T], None] | None = None,
        result_ttl: Callable[[T, int], int] | None = None,
        lkg_key: str | None = None,
    ) -> T:
        """Check cache, then dispatch via the provider router.

        The router handles tier walking, cooldown management, and
        fallback logic.

        ``secondary_get`` is an optional fallback lookup tried on an exact
        cache miss (e.g. serving a sub-range from a cached superset). When
        it returns a value, that value is used without a provider call.
        ``on_store`` runs after a fresh result is cached, letting callers
        register auxiliary indexes (e.g. the price-range index).

        ``lkg_key`` is the key under which the long-lived last-known-good
        copy is stored/read for stale-on-error. It defaults to
        ``cache_key``, but date-keyed endpoints (whose ``cache_key`` rolls
        over daily) must pass a *date-free* stable key so the LKG copy
        survives across calendar days — otherwise the stale fallback could
        only ever hit within the same day the copy was written.
        """
        return self._cached_dispatcher.fetch(
            cache_key=cache_key,
            endpoint=endpoint,
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider_name,
            fetch_fn=fetch_fn,
            augment=augment,
            fresh=fresh,
            symbol=symbol,
            secondary_get=secondary_get,
            secondary_reason=secondary_reason,
            miss_resolver=miss_resolver,
            on_store=on_store,
            result_ttl=result_ttl,
            lkg_key=lkg_key,
        )

    def _cached_batch_fetch(
        self,
        *,
        symbols: list[str],
        endpoint: str,
        data_type: str,
        fallback_data_type: str | None = None,
        ttl: int,
        no_cache: bool,
        provider_name: str | None,
        fetch_fn: Callable[[BaseProvider, list[str]], list[B]],
    ) -> list[B | FinanceError]:
        """Check cache per symbol, dispatch misses as a batch, cache responses per symbol.

        Returns results in the exact order requested. If the batch fetch fails,
        returns the exception in place of the results for the missing symbols.
        """
        return self._cached_dispatcher.fetch_batch(
            symbols=symbols,
            endpoint=endpoint,
            data_type=data_type,
            fallback_data_type=fallback_data_type,
            ttl=ttl,
            no_cache=no_cache,
            provider_name=provider_name,
            fetch_fn=fetch_fn,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fetch_validated_quote(provider: BaseProvider, symbol: str) -> Quote:
    """Fetch a quote and reject a garbage ``price == 0`` result.

    Some providers return HTTP 200 with a zero price for symbols they don't
    genuinely carry (e.g. certain volatility indices on Finnhub's free tier)
    instead of a clean error. Raising ``NotSupportedError`` here reuses the
    router's existing per-symbol negative-cache and tier-fallback machinery —
    the next provider in the tier gets a chance, and this (provider, symbol)
    pair is skipped without an HTTP call for 24h, rather than the client
    silently returning `price: 0` as if it were a real quote.
    """
    q = provider.get_quote(symbol)
    if q.price <= 0:
        raise NotSupportedError(provider.name, "quote")
    return q


def _drop_invalid_quotes(quotes: list[Quote]) -> list[Quote]:
    """Filter zero-price quotes out of a batch result before it's cached.

    A dropped symbol falls through ``_cached_batch_fetch``'s existing
    short-batch handling and comes back as a ``BATCH_RESULT_MISSING`` error
    for that symbol, rather than silently caching a garbage ``price: 0``
    quote for the batch's 30s-ish TTL.
    """
    valid = [q for q in quotes if q.price > 0]
    return QuoteBatch(valid, quotes.errors) if isinstance(quotes, QuoteBatch) else valid


def _single[T](result: T | list[T]) -> T:
    """Coerce a provider result to a single model.

    Endpoints that logically return one model still receive a list from
    providers that only implement a list-returning shape; unwrap the first
    element in that case, otherwise pass the model through unchanged.
    """
    if isinstance(result, list):
        if not result:
            raise FinanceError(
                "EMPTY_PROVIDER_RESULT",
                "Provider returned an empty result for a single-model endpoint",
            )
        return result[0]
    return result


def _slice_insider_trades(cached: Any, since: date) -> list[Any] | None:
    """Filter a cached full insider-trades list to trades on or after *since*.

    Returns None if nothing is cached (caller must fetch), or an empty list
    if cached but no trades match — both are valid and distinct outcomes.
    """
    if not isinstance(cached, list):
        return None
    return [t for t in cached if (t.trade_date or t.filing_date) >= since]


def _parse_date(value: date | str | None) -> date:
    """Coerce a string or date to a ``date`` object."""
    if value is None:
        return date.today()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _providers_from_config(config: OneFinanceConfig) -> list[BaseProvider]:
    """Instantiate all providers whose credentials are available.

    Delegates to :func:`onefinance.providers._factory.build_all`. The
    ``providers`` subpackage import triggers spec registration as a side
    effect, so the registry is always populated before the first call.
    """
    import onefinance.providers  # noqa: F401  — populate registry
    from onefinance.providers._factory import build_all

    return build_all(config)


def _accession_from_url(url: str | None) -> str | None:
    """Accession number (``0000320193-26-000026``) from an SEC archive URL."""
    if not url:
        return None
    match = re.search(r"/Archives/edgar/data/\d+/(\d{10})(\d{2})(\d{6})/", url)
    return "-".join(match.groups()) if match else None


def _pick_filing(
    filings: list[SecFiling], accession: str | None
) -> tuple[SecFiling | None, str | None]:
    """Newest filing, or the one with *accession* (dashes optional)."""
    if accession is None:
        newest = filings[0] if filings else None
        return newest, _accession_from_url(newest.url if newest else None)
    wanted = accession.replace("-", "").strip()
    for filing in filings:
        found = _accession_from_url(filing.url)
        if found is not None and found.replace("-", "") == wanted:
            return filing, found
    return None, None


def _text_page(text: str, offset: int, max_chars: int | None) -> tuple[str, int | None]:
    """Slice ``text[offset:]`` to at most *max_chars*, ending at a line break when close."""
    if max_chars is None or offset + max_chars >= len(text):
        return text[offset:], None
    end = offset + max_chars
    newline = text.rfind("\n", offset, end)
    if newline > offset + max_chars * 0.8:
        end = newline + 1
    return text[offset:end], end


_EMPTY_CALENDAR_TTL_S = 15 * 60
_FAILED_ARCHIVE_TTL_S = 60


def _has_rows(result: object) -> bool:
    return not isinstance(result, list) or bool(result)


def _in_context[T](func: Callable[..., T]) -> Callable[..., T]:
    """Bind *func* to a copy of the caller's context for one worker-thread task.

    Call it once per submitted task: one context cannot run in two threads.

    Request-scoped observers (cache-activity capture for envelope metadata)
    live in context variables, which thread pools do not carry over.
    """
    context = contextvars.copy_context()
    return lambda *args, **kwargs: context.run(func, *args, **kwargs)
