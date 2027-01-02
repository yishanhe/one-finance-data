"""AsyncOneFinanceClient — async wrapper around OneFinanceClient."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from onefinance.core.client import OneFinanceClient
from onefinance.core.config import OneFinanceConfig
from onefinance.core.errors import FinanceError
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
from onefinance.providers.base import BaseProvider

if TYPE_CHECKING:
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
    from onefinance.core.macro_series import MacroSearchResult, MacroSeries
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
    from onefinance.options.core import GEXSnapshot, IVRankResult, MaxPainResult
    from onefinance.options.strategy import OptionStrategy
    from onefinance.options.surface import VolatilitySurface

R = TypeVar("R")


class AsyncOneFinanceClient:
    """Async wrapper around ``OneFinanceClient`` using ``asyncio.to_thread``.

    Provides async context management and ``async def`` methods for all endpoint
    operations, making it easy to integrate into async web servers and agents.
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
        sync_client: OneFinanceClient | None = None,
    ) -> None:
        if sync_client is not None:
            self._client = sync_client
        else:
            self._client = OneFinanceClient(
                providers=providers,
                config=config,
                cache_dir=cache_dir,
                cache_size_limit_gb=cache_size_limit_gb,
                audit=audit,
                audit_log_path=audit_log_path,
                audit_retention_days=audit_retention_days,
                fallback_order=fallback_order,
            )

    @property
    def sync_client(self) -> OneFinanceClient:
        """Access the underlying synchronous ``OneFinanceClient``."""
        return self._client

    async def __aenter__(self) -> AsyncOneFinanceClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        """Close underlying client resources."""
        await asyncio.to_thread(self._client.close)

    # -------------------------------------------------------------------
    # Endpoints
    # -------------------------------------------------------------------

    async def get_price_history(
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
        return await asyncio.to_thread(
            self._client.get_price_history,
            symbol,
            start,
            end,
            interval,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_price_series(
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
        return await asyncio.to_thread(
            self._client.get_price_series,
            symbol,
            start,
            end,
            interval=interval,
            before=before,
            limit=limit,
            membership=membership,
            adjusted=adjusted,
            adjusted_ohlc=adjusted_ohlc,
            strict=strict,
            cross_check=cross_check,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_reference_price_history(
        self,
        symbol: str,
        start: date | str,
        end: date | str | None = None,
        *,
        exclude: set[str],
        no_cache: bool = False,
        max_providers: int = 2,
    ) -> PriceReference:
        return await asyncio.to_thread(
            self._client.get_reference_price_history,
            symbol,
            start,
            end,
            exclude=exclude,
            no_cache=no_cache,
            max_providers=max_providers,
        )

    async def get_quote(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        enrich: bool = True,
    ) -> Quote:
        return await asyncio.to_thread(
            self._client.get_quote,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            enrich=enrich,
        )

    async def get_quotes(
        self,
        symbols: list[str],
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
        enrich: bool = False,
    ) -> list[Quote | FinanceError]:
        return await asyncio.to_thread(
            self._client.get_quotes,
            symbols,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            enrich=enrich,
        )

    async def get_info(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> CompanyInfo:
        return await asyncio.to_thread(
            self._client.get_info,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_infos(
        self,
        symbols: list[str],
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[CompanyInfo | FinanceError]:
        return await asyncio.to_thread(
            self._client.get_infos,
            symbols,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_identity(self, symbols: list[str], *, no_cache: bool = False) -> IdentityCheck:
        return await asyncio.to_thread(self._client.get_identity, symbols, no_cache=no_cache)

    async def get_adjustments(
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
        return await asyncio.to_thread(
            self._client.get_adjustments,
            symbol,
            limit=limit,
            period=period,
            disclosures=disclosures,
            no_cache=no_cache,
            release=release,
            exhibit=exhibit,
            with_guidance=with_guidance,
            interval=interval,
        )

    async def get_trends(
        self,
        symbol: str,
        *,
        limit: int = 3,
        no_cache: bool = False,
        quality: bool = False,
        allocation: bool = False,
        debt_notes: bool = False,
    ) -> TrendHistory:
        return await asyncio.to_thread(
            self._client.get_trends,
            symbol,
            limit=limit,
            no_cache=no_cache,
            quality=quality,
            allocation=allocation,
            debt_notes=debt_notes,
        )

    async def get_wacc(
        self,
        symbol: str,
        *,
        equity_premium: float,
        benchmark: str = "SPY",
        market_debt: float | None = None,
        no_cache: bool = False,
    ) -> CostOfCapital:
        """Estimate USD WACC with a supplied equity premium fraction and 252-session beta."""
        return await asyncio.to_thread(
            self._client.get_wacc,
            symbol,
            equity_premium=equity_premium,
            benchmark=benchmark,
            market_debt=market_debt,
            no_cache=no_cache,
        )

    async def get_dcf_model(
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
        return await asyncio.to_thread(
            self._client.get_dcf_model,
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

    async def get_risk_scenarios(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> RiskReport:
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
        return await asyncio.to_thread(
            self._client.get_risk_scenarios, inputs=inputs, no_cache=no_cache
        )

    async def get_portfolio_performance(
        self, *, inputs: dict[str, Any], no_cache: bool = False
    ) -> PortfolioReport:
        """Explain portfolio return, drift, benchmark attribution and risk in USD.

        Supply currency USD, start and end sessions, rebalance (none, monthly or
        quarterly) and holdings [{symbol, weight, group}]. Weights are fractions
        and equal 1 with cash_weight. Optional: benchmark, annual_cash_rate,
        initial_value with flows [{date, amount}] for money-weighted returns and
        benchmark_groups [{group, symbol, weight}] for allocation and selection.
        Unpriced holdings stay in excluded and leave portfolio returns null."""
        return await asyncio.to_thread(
            self._client.get_portfolio_performance, inputs=inputs, no_cache=no_cache
        )

    async def get_fund_lookthrough(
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

        return await asyncio.to_thread(
            self._client.get_fund_lookthrough, inputs=inputs, no_cache=no_cache
        )

    async def get_futures_reference(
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
        return await asyncio.to_thread(
            self._client.get_futures_reference, inputs=inputs, no_cache=no_cache
        )

    async def get_portfolio_allocation(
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
        return await asyncio.to_thread(
            self._client.get_portfolio_allocation, inputs=inputs, no_cache=no_cache
        )

    async def get_scenarios(
        self,
        symbol: str,
        *,
        cases: dict[str, dict[str, float]],
        metric: str = "pe_ratio",
        peers: list[str] | None = None,
        no_cache: bool = False,
    ) -> Scenarios:
        """Bridge bear, base and bull prices using total earnings, shares and multiples."""
        return await asyncio.to_thread(
            self._client.get_scenarios,
            symbol,
            cases=cases,
            metric=metric,
            peers=peers,
            no_cache=no_cache,
        )

    async def get_bands(
        self,
        symbol: str,
        *,
        metric: str = "pe_ratio",
        months: int = 60,
        vintages: list[dict[str, Any]] | None = None,
        no_cache: bool = False,
    ) -> ValuationBands:
        """Compare monthly valuation samples using then-public facts or dated NTM EPS."""
        return await asyncio.to_thread(
            self._client.get_bands,
            symbol,
            metric=metric,
            months=months,
            vintages=vintages,
            no_cache=no_cache,
        )

    async def get_ntm(
        self,
        symbol: str,
        *,
        provider: str | None = None,
        last_reported: str | None = None,
        estimates: list[dict[str, Any]] | None = None,
        no_cache: bool = False,
    ) -> NextTwelveMonths:
        """Sum four unreported quarters per metric and keep FY1 and FY2 separate."""
        return await asyncio.to_thread(
            self._client.get_ntm,
            symbol,
            provider=provider,
            last_reported=last_reported,
            estimates=estimates,
            no_cache=no_cache,
        )

    async def get_revisions(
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
        return await asyncio.to_thread(
            self._client.get_revisions,
            symbol,
            provider=provider,
            estimates=estimates,
            history=history,
            release_at=release_at,
            no_cache=no_cache,
        )

    async def get_earnings_preview(
        self, symbol: str, *, peers: list[str] | None = None, no_cache: bool = False
    ) -> EarningsPreview:
        """Preview the report date, consensus, eight quarters, peer prints and ATM risk.

        The straddle expires after the reaction session and includes non-event time.
        Inspect bid_move_pct, ask_move_pct, warnings and skipped_expiries."""
        return await asyncio.to_thread(
            self._client.get_earnings_preview, symbol, peers=peers, no_cache=no_cache
        )

    async def get_earnings_review(
        self, symbol: str, *, inputs: dict[str, Any] | None = None, no_cache: bool = False
    ) -> EarningsReview:
        """Compare results to cited pre-release consensus, guidance and model inputs."""
        return await asyncio.to_thread(
            self._client.get_earnings_review, symbol, inputs=inputs, no_cache=no_cache
        )

    async def get_reactions(
        self, symbol: str, *, benchmark: str = "SPY", limit: int = 8, no_cache: bool = False
    ) -> ReactionStudy:
        """Measure earnings gaps and 1, 5 and 20-session returns against a benchmark."""
        return await asyncio.to_thread(
            self._client.get_reactions, symbol, benchmark=benchmark, limit=limit, no_cache=no_cache
        )

    async def get_model_diff(
        self,
        symbol: str,
        *,
        baseline: dict[str, Any],
        current: dict[str, Any],
        no_cache: bool = False,
    ) -> ModelDiff:
        """Trace model revisions, new actuals, margins and valuation to cited cells."""
        return await asyncio.to_thread(
            self._client.get_model_diff,
            symbol,
            baseline=baseline,
            current=current,
            no_cache=no_cache,
        )

    async def get_guidance(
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
        return await asyncio.to_thread(
            self._client.get_guidance,
            symbol,
            inputs=inputs,
            no_cache=no_cache,
            release=release,
            exhibit=exhibit,
            interval=interval,
        )

    async def get_exhibits(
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
        return await asyncio.to_thread(
            self._client.get_exhibits,
            symbol,
            accession=accession,
            item=item,
            exhibit=exhibit,
            offset=offset,
            max_chars=max_chars,
            no_cache=no_cache,
        )

    async def get_reconciliations(
        self,
        symbol: str,
        *,
        accession: str | None = None,
        exhibit: str = "EX-99.1",
        period: str = "quarterly",
        no_cache: bool = False,
    ) -> IssuerBridge:
        """Verify basic EPS, diluted EPS, net income, EBIT and EBITDA bridges by column."""
        return await asyncio.to_thread(
            self._client.get_reconciliations,
            symbol,
            accession=accession,
            exhibit=exhibit,
            period=period,
            no_cache=no_cache,
        )

    async def get_release_guidance(
        self,
        symbol: str,
        *,
        accession: str | None = None,
        exhibit: str = "EX-99.1",
        interval: str | None = None,
        no_cache: bool = False,
    ) -> ReleaseGuidance:
        """Locate cited management guidance ranges in 8-K exhibits."""
        return await asyncio.to_thread(
            self._client.get_release_guidance,
            symbol,
            accession=accession,
            exhibit=exhibit,
            interval=interval,
            no_cache=no_cache,
        )

    async def get_filing_diff(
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
        return await asyncio.to_thread(
            self._client.get_filing_diff,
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

    async def get_filing_tables(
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
        return await asyncio.to_thread(
            self._client.get_filing_tables,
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

    async def get_drivers(
        self, symbol: str, *, limit: int = 5, no_cache: bool = False
    ) -> DriverHistory:
        return await asyncio.to_thread(
            self._client.get_drivers, symbol, limit=limit, no_cache=no_cache
        )

    async def get_share_bridge(
        self, symbol: str, *, limit: int = 3, no_cache: bool = False
    ) -> ShareBridge:
        return await asyncio.to_thread(
            self._client.get_share_bridge, symbol, limit=limit, no_cache=no_cache
        )

    async def get_statement_check(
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
        return await asyncio.to_thread(
            self._client.get_statement_check,
            symbol,
            statement,
            period,
            primary=primary,
            secondary=secondary,
            limit=limit,
            tolerance_pct=tolerance_pct,
            no_cache=no_cache,
        )

    async def get_financials(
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
        return await asyncio.to_thread(
            self._client.get_financials,
            symbol,
            statement,
            period,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            as_of=as_of,
            vintages=vintages,
            prospectus=prospectus,
        )

    async def get_ratios(
        self,
        symbol: str,
        period: str = "annual",
        *,
        fresh: bool = False,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FinancialRatios]:
        return await asyncio.to_thread(
            self._client.get_ratios,
            symbol,
            period,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            fresh=fresh,
        )

    async def get_earnings(
        self,
        symbol: str,
        *,
        fresh: bool = False,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EarningsRecord]:
        return await asyncio.to_thread(
            self._client.get_earnings,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            fresh=fresh,
        )

    async def get_insider_activity(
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
        return await asyncio.to_thread(
            self._client.get_insider_activity,
            symbol,
            since=since,
            until=until,
            as_of=as_of,
            codes=codes,
            filings=filings,
            offset=offset,
            limit=limit,
            max_archives=max_archives,
            no_cache=no_cache,
        )

    async def get_insider_trades(
        self,
        symbol: str,
        since: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InsiderTrade]:
        return await asyncio.to_thread(
            self._client.get_insider_trades,
            symbol,
            since=since,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_dcf(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> DCFValuation:
        return await asyncio.to_thread(
            self._client.get_dcf,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_news(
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
        return await asyncio.to_thread(
            self._client.get_news,
            symbol,
            limit=limit,
            since=since,
            until=until,
            keyword=keyword,
            history=history,
            cursor=cursor,
            article_id=article_id,
            evidence=evidence,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_action_history(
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
        return await asyncio.to_thread(
            self._client.get_action_history,
            symbol,
            start,
            end,
            previous=previous,
            no_cache=no_cache,
        )

    async def get_corporate_actions(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[CorporateAction]:
        return await asyncio.to_thread(
            self._client.get_corporate_actions,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_institutional_holders(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InstitutionalHolder]:
        return await asyncio.to_thread(
            self._client.get_institutional_holders,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_analyst_data(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> AnalystData:
        return await asyncio.to_thread(
            self._client.get_analyst_data,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_mutual_fund_holders(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[InstitutionalHolder]:
        return await asyncio.to_thread(
            self._client.get_mutual_fund_holders,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_sec_filings(
        self,
        symbol: str,
        *,
        form: str | None = None,
        limit: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SecFiling]:
        return await asyncio.to_thread(
            self._client.get_sec_filings,
            symbol,
            form=form,
            limit=limit,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_sec_filing_history(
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
        return await asyncio.to_thread(
            self._client.get_sec_filing_history,
            symbol,
            form=form,
            since=since,
            until=until,
            accession=accession,
            limit=limit,
            max_archives=max_archives,
            no_cache=no_cache,
            ttl=ttl,
        )

    async def get_comps(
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
        return await asyncio.to_thread(
            self._client.get_comps,
            symbol,
            peers,
            benchmark=benchmark,
            max_workers=max_workers,
            request_budget=request_budget,
            manifest=manifest,
            no_cache=no_cache,
            include_research=include_research,
        )

    async def get_research(
        self,
        symbols: list[str],
        *,
        benchmark: str = "SPY",
        max_workers: int = 4,
        request_budget: int = 64,
        no_cache: bool = False,
    ) -> ResearchBatch:
        return await asyncio.to_thread(
            self._client.get_research,
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            request_budget=request_budget,
            no_cache=no_cache,
        )

    async def get_enterprise_value(self, symbol: str, *, no_cache: bool = False) -> EnterpriseValue:
        return await asyncio.to_thread(self._client.get_enterprise_value, symbol, no_cache=no_cache)

    async def get_sector_valuation(
        self,
        symbol: str,
        *,
        classification: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> SectorValuation:
        """Bank P/TBV and ROE, REIT FFO/AFFO/NAV, software EV/sales framing."""
        return await asyncio.to_thread(
            self._client.get_sector_valuation,
            symbol,
            classification=classification,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_sum_of_parts(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> SumOfParts:
        """Sum-of-the-parts from filed annual business-segment results."""
        return await asyncio.to_thread(
            self._client.get_sum_of_parts, symbol, inputs=inputs, no_cache=no_cache
        )

    async def get_transcript_evidence(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        query: str | None = None,
        speaker: str | None = None,
        section: str | None = None,
        no_cache: bool = False,
    ) -> TranscriptEvidence:
        """Index a caller-authorized transcript and judge prior promises."""
        return await asyncio.to_thread(
            self._client.get_transcript_evidence,
            symbol,
            inputs=inputs,
            query=query,
            speaker=speaker,
            section=section,
            no_cache=no_cache,
        )

    async def get_analyst_sentiment_changes(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> AnalystSentimentChanges:
        """Track analyst coverage, rating and target changes by firm."""
        return await asyncio.to_thread(
            self._client.get_analyst_sentiment_changes,
            symbol,
            inputs=inputs,
            provider=provider,
            no_cache=no_cache,
        )

    async def get_peer_read_through(
        self,
        symbol: str,
        peers: list[str] | None = None,
        *,
        driver: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> PeerReadThrough:
        """Disclosed peer evidence on one caller-defined driver."""
        return await asyncio.to_thread(
            self._client.get_peer_read_through,
            symbol,
            peers,
            driver=driver,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_unit_economics(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> UnitEconomics:
        """CAC payback and LTV sensitivities from disclosed/caller inputs."""
        return await asyncio.to_thread(
            self._client.get_unit_economics, symbol, inputs=inputs, no_cache=no_cache
        )

    async def get_proxy_governance(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        accession: str | None = None,
        max_archives: int = 8,
        no_cache: bool = False,
    ) -> ProxyGovernance:
        """Governance evidence from the latest DEF 14A proxy statement."""
        return await asyncio.to_thread(
            self._client.get_proxy_governance,
            symbol,
            inputs=inputs,
            accession=accession,
            max_archives=max_archives,
            no_cache=no_cache,
        )

    async def get_ownership_changes(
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
        """13F positions/changes and 13D/13G timelines from EDGAR."""
        return await asyncio.to_thread(
            self._client.get_ownership_changes,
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

    async def get_short_positioning(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        limit: int = 25,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ShortPositioning:
        """Settlement-dated short-interest trend with availability lag."""
        return await asyncio.to_thread(
            self._client.get_short_positioning,
            symbol,
            as_of=as_of,
            limit=limit,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_accounting_events(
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
        """Accounting/governance event index from EDGAR, evidence only."""
        return await asyncio.to_thread(
            self._client.get_accounting_events,
            symbol,
            since=since,
            until=until,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_theme_exposure(
        self,
        symbol: str,
        *,
        form: str = "10-K",
        filings: int = 1,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ThemeExposure:
        """Market size and theme exposure, documented dollars vs mentions."""
        return await asyncio.to_thread(
            self._client.get_theme_exposure,
            symbol,
            form=form,
            filings=filings,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_special_situations(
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
        """Special situations calendar with terms or labeled estimates."""
        return await asyncio.to_thread(
            self._client.get_special_situations,
            symbol,
            since=since,
            until=until,
            as_of=as_of,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_credit_debt_cost(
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
        """Credit and debt cost: market vs accounting, kept separate."""
        return await asyncio.to_thread(
            self._client.get_credit_debt_cost,
            symbol,
            as_of=as_of,
            since=since,
            buckets=buckets,
            history_days=history_days,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_public_deal_events(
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
        """Public deal events timeline from cited EDGAR filings."""
        return await asyncio.to_thread(
            self._client.get_public_deal_events,
            symbol,
            since=since,
            until=until,
            as_of=as_of,
            limit=limit,
            offset=offset,
            max_documents=max_documents,
            max_archives=max_archives,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_precedent_transactions(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> PrecedentTransactions:
        """Precedent transactions: deal EV, premium, LTM multiples."""
        return await asyncio.to_thread(
            self._client.get_precedent_transactions,
            inputs,
            no_cache=no_cache,
        )

    async def get_buyer_candidates(
        self,
        symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> BuyerCandidates:
        """Buyer candidates: disclosed peers and adjacent companies."""
        return await asyncio.to_thread(
            self._client.get_buyer_candidates,
            symbol,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_merger_analysis(
        self,
        buyer_symbol: str,
        target_symbol: str,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> MergerAnalysis:
        """Merger analysis: alignment, sources & uses, accretion."""
        return await asyncio.to_thread(
            self._client.get_merger_analysis,
            buyer_symbol,
            target_symbol,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_lbo_scenarios(
        self,
        symbol: str | None = None,
        *,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> LboScenarios:
        """Leveraged buyout scenarios: tranches, sweeps, exit returns."""
        return await asyncio.to_thread(
            self._client.get_lbo_scenarios,
            symbol,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_private_benchmark(
        self,
        peers: list[str] | None = None,
        *,
        inputs: dict[str, Any] | None = None,
        benchmark: str = "SPY",
        max_workers: int = 4,
        request_budget: int = 64,
        no_cache: bool = False,
    ) -> PrivateBenchmark:
        """Benchmark a private company against public peers."""
        return await asyncio.to_thread(
            self._client.get_private_benchmark,
            peers,
            inputs=inputs,
            benchmark=benchmark,
            max_workers=max_workers,
            request_budget=request_budget,
            no_cache=no_cache,
        )

    async def get_article_detail(
        self,
        feed: str,
        article_id: str,
        *,
        symbol: str | None = None,
        inputs: dict[str, Any] | None = None,
        no_cache: bool = False,
    ) -> ArticleDetail:
        """Resolve a feed-native article ID to detail evidence."""
        return await asyncio.to_thread(
            self._client.get_article_detail,
            feed,
            article_id,
            symbol=symbol,
            inputs=inputs,
            no_cache=no_cache,
        )

    async def get_snapshot(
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
        return await asyncio.to_thread(
            self._client.get_snapshot,
            symbol,
            include_options=include_options,
            as_of=as_of,
            prospectus=prospectus,
            sections=sections,
            claims=claims,
            thesis=thesis,
            no_cache=no_cache,
        )

    async def get_sec_filing_section(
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
        return await asyncio.to_thread(
            self._client.get_sec_filing_section,
            symbol,
            section,
            form=form,
            accession=accession,
            offset=offset,
            max_chars=max_chars,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_ipo_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[IpoCalendarEntry]:
        return await asyncio.to_thread(
            self._client.get_ipo_calendar,
            start,
            end,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_splits_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        symbol: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SplitCalendarEntry]:
        return await asyncio.to_thread(
            self._client.get_splits_calendar,
            start,
            end,
            symbol=symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_market_status(
        self,
        market: str = "US",
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> MarketStatus:
        return await asyncio.to_thread(
            self._client.get_market_status,
            market,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_industry_overview(
        self,
        industry: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> SectorInfo:
        return await asyncio.to_thread(
            self._client.get_industry_overview,
            industry,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_rating_changes(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[RatingChange]:
        return await asyncio.to_thread(
            self._client.get_rating_changes,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_fund_holdings(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FundHolding]:
        return await asyncio.to_thread(
            self._client.get_fund_holdings,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_fund_sector_weights(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[FundSectorWeight]:
        return await asyncio.to_thread(
            self._client.get_fund_sector_weights,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def search_symbols(
        self,
        query: str,
        limit: int = 10,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[SymbolMatch]:
        return await asyncio.to_thread(
            self._client.search_symbols,
            query,
            limit,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_peers(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[PeerCompany]:
        return await asyncio.to_thread(
            self._client.get_peers,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_options_expirations(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[date]:
        return await asyncio.to_thread(
            self._client.get_options_expirations,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_option_chain(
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
        return await asyncio.to_thread(
            self._client.get_option_chain,
            symbol,
            expiration,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            model_greeks=model_greeks,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
        )

    async def get_option_strategy(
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
        return await asyncio.to_thread(
            self._client.get_option_strategy,
            symbol,
            legs=legs,
            model_greeks=model_greeks,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_options_analytics(
        self,
        symbol: str,
        max_expirations: int = 6,
        *,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> OptionsAnalytics:
        return await asyncio.to_thread(
            self._client.get_options_analytics,
            symbol,
            max_expirations=max_expirations,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_volatility_surface(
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
        """ATM term structure and 25-delta wings. See sync client."""
        return await asyncio.to_thread(
            self._client.get_volatility_surface,
            symbol,
            max_expirations=max_expirations,
            expirations=expirations,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            max_spread_pct=max_spread_pct,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_gex(
        self,
        symbol: str,
        max_expirations: int = 6,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        allow_black_scholes_gamma: bool = True,
        risk_free_rate: float | None = None,
    ) -> GEXSnapshot:
        return await asyncio.to_thread(
            self._client.get_gex,
            symbol,
            max_expirations=max_expirations,
            no_cache=no_cache,
            provider=provider,
            allow_black_scholes_gamma=allow_black_scholes_gamma,
            risk_free_rate=risk_free_rate,
        )

    async def get_max_pain(
        self,
        symbol: str,
        expiration: date,
        *,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> MaxPainResult:
        return await asyncio.to_thread(
            self._client.get_max_pain,
            symbol,
            expiration,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_performance(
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
        return await asyncio.to_thread(
            self._client.get_performance,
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

    async def get_volatility(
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
        return await asyncio.to_thread(
            self._client.get_volatility,
            symbol,
            as_of=as_of,
            adjusted=adjusted,
            implied=implied,
            no_cache=no_cache,
        )

    async def get_iv_rank(
        self,
        symbol: str,
        *,
        expiration: date | None = None,
        lookback_days: int = 252,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> IVRankResult:
        return await asyncio.to_thread(
            self._client.get_iv_rank,
            symbol,
            expiration=expiration,
            lookback_days=lookback_days,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_sector_comparison(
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
        """
        return await asyncio.to_thread(
            self._client.get_sector_comparison,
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

    async def get_sector_overview(
        self,
        sector: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> SectorInfo:
        return await asyncio.to_thread(
            self._client.get_sector_overview,
            sector,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_morning_brief(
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
        return await asyncio.to_thread(
            self._client.get_morning_brief,
            symbols,
            views=views,
            benchmark=benchmark,
            sector=sector,
            limit=limit,
            no_cache=no_cache,
        )

    async def get_catalyst_calendar(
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
        return await asyncio.to_thread(
            self._client.get_catalyst_calendar,
            symbols,
            start,
            end,
            country=country,
            previous=previous,
            no_cache=no_cache,
        )

    async def get_earnings_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        symbol: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EarningsCalendarEntry]:
        return await asyncio.to_thread(
            self._client.get_earnings_calendar,
            symbol=symbol,
            start=start,
            end=end,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_next_earnings(
        self,
        symbol: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> EarningsCalendarEntry:
        return await asyncio.to_thread(
            self._client.get_next_earnings,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_economic_calendar(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        country: str | None = None,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[EconomicEvent]:
        """Fetch macro releases with signed surprises, prior basis and timezone provenance."""
        return await asyncio.to_thread(
            self._client.get_economic_calendar,
            start=start,
            end=end,
            country=country,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_bond_relative_value(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> BondRelativeValue:
        """Bond cash flows, prices, duration, spread and rate shocks."""
        return await asyncio.to_thread(
            self._client.get_bond_relative_value, inputs, no_cache=no_cache
        )

    async def get_fixed_income_portfolio(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FixedIncomePortfolio:
        """Aggregate a caller fixed-income portfolio."""
        return await asyncio.to_thread(
            self._client.get_fixed_income_portfolio, inputs, no_cache=no_cache
        )

    async def get_swap_curve(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> SwapCurveReport:
        """Swap par/forward curve, spreads, carry, roll and DV01."""
        return await asyncio.to_thread(self._client.get_swap_curve, inputs, no_cache=no_cache)

    async def get_bond_futures_basis(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> BondFuturesBasisReport:
        """Bond futures basis, cheapest-to-deliver and implied repo."""
        return await asyncio.to_thread(
            self._client.get_bond_futures_basis, inputs, no_cache=no_cache
        )

    async def get_fx_carry(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FxCarryReport:
        """FX carry with official fixing vs market close, CIP forward, hedged/unhedged."""
        return await asyncio.to_thread(self._client.get_fx_carry, inputs, no_cache=no_cache)

    async def get_event_expectations(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> EventExpectationsReport:
        """Event-contract expectations enriching the catalyst calendar (caller rows only)."""
        return await asyncio.to_thread(
            self._client.get_event_expectations, inputs, no_cache=no_cache
        )

    async def get_funding_history(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        no_cache: bool = False,
    ) -> FundingHistoryReport:
        """Funding/investor history from caller-authorized round rows (R100)."""
        return await asyncio.to_thread(self._client.get_funding_history, inputs, no_cache=no_cache)

    async def get_treasury_curve(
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
        return await asyncio.to_thread(
            self._client.get_treasury_curve,
            start,
            end,
            provider=provider,
            no_cache=no_cache,
            real=real,
        )

    async def get_treasury_rates(
        self,
        start: date | str | None = None,
        end: date | str | None = None,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[TreasuryRate]:
        return await asyncio.to_thread(
            self._client.get_treasury_rates,
            start=start,
            end=end,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def search_macro_series(self, query: str, limit: int = 10) -> MacroSearchResult:
        """Search the macro catalog by name, alias, key or code.

        Matches are listed with their basis and ambiguous is set when
        more than one series plausibly fits; nothing is auto-picked.
        ISM survey data is listed as unavailable for licensing."""

        return await asyncio.to_thread(self._client.search_macro_series, query, limit=limit)

    async def get_macro_series(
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

        return await asyncio.to_thread(
            self._client.get_macro_series,
            code,
            start=start,
            end=end,
            transform=transform,
            vintage_date=vintage_date,
            as_of=as_of,
            limit=limit,
            no_cache=no_cache,
            provider=provider,
        )

    async def get_forward_estimates(
        self,
        symbol: str,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> list[ForwardEstimates]:
        return await asyncio.to_thread(
            self._client.get_forward_estimates,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_short_interest(
        self,
        symbol: str,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> ShortInterest:
        return await asyncio.to_thread(
            self._client.get_short_interest,
            symbol,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_social_discussion(self, symbol: str, *, inputs: dict[str, Any]) -> SocialReport:
        return await asyncio.to_thread(self._client.get_social_discussion, symbol, inputs=inputs)

    async def get_consensus_sources(
        self,
        symbol: str,
        *,
        inputs: list[dict[str, Any]] | None = None,
        provider: str | None = None,
        no_cache: bool = False,
    ) -> ConsensusSources:
        """Dated consensus per source, incl. caller DPS/margin/segment rows."""
        return await asyncio.to_thread(
            self._client.get_consensus_sources,
            symbol,
            inputs=inputs,
            provider=provider,
            no_cache=no_cache,
        )

    async def get_market_sentiment(
        self,
        *,
        ttl: int | None = None,
        no_cache: bool = False,
        provider: str | None = None,
    ) -> MarketSentiment:
        return await asyncio.to_thread(
            self._client.get_market_sentiment,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def screen_stocks(
        self,
        query: str,
        *,
        no_cache: bool = False,
        provider: str | None = None,
        ttl: int | None = None,
    ) -> list[ScreenerResult]:
        return await asyncio.to_thread(
            self._client.screen_stocks,
            query,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
        )

    async def get_rank(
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
        return await asyncio.to_thread(
            self._client.get_rank,
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_breadth(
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
        return await asyncio.to_thread(
            self._client.get_breadth,
            symbols,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_rotation(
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
        return await asyncio.to_thread(
            self._client.get_rotation,
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_regime(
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
        return await asyncio.to_thread(
            self._client.get_regime,
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_market_top(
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
        """Market-top evidence components before any composite. See sync client."""
        return await asyncio.to_thread(
            self._client.get_market_top,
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

    async def get_matrix(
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
        return await asyncio.to_thread(
            self._client.get_matrix,
            symbols,
            benchmark=benchmark,
            max_workers=max_workers,
            min_interval_ms=min_interval_ms,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            strict=strict,
        )

    async def get_profile(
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
        return await asyncio.to_thread(
            self._client.get_profile,
            symbol,
            window=window,
            bins=bins,
            value_area=value_area,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
        )

    async def get_frames(
        self,
        symbol: str,
        *,
        as_of: str | None = None,
        provider: str | None = None,
        no_cache: bool = False,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Compare trends, breakouts and VCP on completed days, weeks and months."""
        return await asyncio.to_thread(
            self._client.get_frames,
            symbol,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_scan(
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
        return await asyncio.to_thread(
            self._client.get_scan,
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

    async def get_ftd(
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
        return await asyncio.to_thread(
            self._client.get_ftd,
            symbol,
            gain_pct=gain_pct,
            first_day=first_day,
            last_day=last_day,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_structure(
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
        return await asyncio.to_thread(
            self._client.get_structure,
            symbol,
            benchmark=benchmark,
            pivot_width=pivot_width,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_vcp(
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
        return await asyncio.to_thread(
            self._client.get_vcp,
            symbol,
            benchmark=benchmark,
            pivot_width=pivot_width,
            pivot_basis=pivot_basis,
            min_contractions=min_contractions,
            max_final_depth_pct=max_final_depth_pct,
            as_of=as_of,
            provider=provider,
            no_cache=no_cache,
            explain=explain,
        )

    async def get_stage(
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
        """Run the same weekly analysis as OneFinanceClient.get_stage."""
        return await asyncio.to_thread(
            self._client.get_stage,
            symbol,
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
            explain=explain,
            provider=provider,
        )

    async def get_patterns(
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
        """Run the same pattern scan as OneFinanceClient.get_patterns."""
        return await asyncio.to_thread(
            self._client.get_patterns,
            symbol,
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
            as_of=as_of,
            benchmark=benchmark,
            level=level,
            anchor=anchor,
            earnings_session=earnings_session,
            report_date=report_date,
            pivot_width=pivot_width,
            pivot_basis=pivot_basis,
            min_contractions=min_contractions,
            max_final_depth_pct=max_final_depth_pct,
            no_cache=no_cache,
            explain=explain,
            provider=provider,
        )

    async def get_indicator_series(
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
        return await asyncio.to_thread(
            self._client.get_indicator_series,
            symbol,
            series,
            start,
            end,
            cross=cross,
            window=window,
            macd=macd,
            histogram_multiplier=histogram_multiplier,
            signal_smoothing=signal_smoothing,
            seed=seed,
            ddof=ddof,
            vwma_price=vwma_price,
            atr_lookback=atr_lookback,
            pivot_width=pivot_width,
            provider=provider,
            no_cache=no_cache,
            ttl=ttl,
        )

    async def get_indicators(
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
        return await asyncio.to_thread(
            self._client.get_indicators,
            symbol,
            start=start,
            end=end,
            interval=interval,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            with_quote=with_quote,
        )

    async def batch(
        self,
        func: Callable[..., R],
        symbols: Sequence[str],
        *args: Any,
        max_workers: int = 8,
        **kwargs: Any,
    ) -> dict[str, R]:
        return await asyncio.to_thread(
            lambda: self._client.batch(
                func,
                symbols,
                *args,
                max_workers=max_workers,
                **kwargs,
            )
        )
