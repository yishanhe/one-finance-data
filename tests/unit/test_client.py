"""Unit tests for OneFinanceClient."""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Barrier
from time import sleep
from typing import Any

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.config import AugmentConfig, OneFinanceConfig, StaleConfig
from onefinance.core.errors import (
    AllProvidersFailedError,
    FinanceError,
    InsufficientDataError,
    InvalidArgumentError,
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
    FinancialRatios,
    ForwardEstimates,
    FundHolding,
    IncomeStatement,
    InsiderTrade,
    InstitutionalHolder,
    IpoCalendarEntry,
    MarketSentiment,
    MarketStatus,
    NewsArticle,
    OptionChain,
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
from onefinance.providers.base import BaseProvider

NOW = datetime(2026, 5, 13, 12, 0, 0, tzinfo=UTC)


# -----------------------------------------------------------------------
# Test provider stubs
# -----------------------------------------------------------------------


class _FakeProvider(BaseProvider):
    """Provider that returns canned data for all endpoints."""

    name = "fake"

    def __init__(self) -> None:
        self.call_count: dict[str, int] = {}

    def _track(self, name: str) -> None:
        self.call_count[name] = self.call_count.get(name, 0) + 1

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        self._track("price_history")
        return [
            PriceBar(
                symbol=symbol,
                date=date(2024, 1, 2),
                open=185.0,
                high=186.5,
                low=184.0,
                close=185.64,
                adj_close=185.64,
                volume=50_000_000,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_info(self, symbol: str) -> CompanyInfo:
        self._track("info")
        return CompanyInfo(
            symbol=symbol,
            name=f"{symbol} Inc.",
            source=self.name,
            fetched_at=NOW,
        )

    def get_treasury_rates(
        self, start: date | None = None, end: date | None = None
    ) -> list[TreasuryRate]:
        self._track("treasury_rates")
        return [
            TreasuryRate(
                date=end or date(2026, 7, 2),
                month_1=4.32,
                year_10=4.12,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_quote(self, symbol: str) -> Quote:
        self._track("quote")
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=185.64,
            volume=50_000_000,
            source=self.name,
            fetched_at=NOW,
        )

    def get_financials(
        self, symbol: str, statement: str = "income", period: str = "annual"
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        self._track("financials")
        return [
            IncomeStatement(
                symbol=symbol,
                period="FY2023",
                fiscal_date=date(2023, 9, 30),
                revenue=383_000_000_000.0,
                cost_of_revenue=214_000_000_000.0,
                gross_profit=169_000_000_000.0,
                operating_income=114_000_000_000.0,
                net_income=96_995_000_000.0,
                eps_basic=6.16,
                eps_diluted=6.13,
                currency="USD",
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_insider_trades(self, symbol: str, since: date | None = None) -> list[InsiderTrade]:
        self._track("insider_trades")
        return [
            InsiderTrade(
                symbol=symbol,
                filing_date=date(2024, 1, 15),
                insider_name="Tim Cook",
                trade_type="sell",
                shares=50_000.0,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_ratios(self, symbol: str, period: str = "annual") -> list[FinancialRatios]:
        self._track("ratios")
        return [
            FinancialRatios(
                symbol=symbol,
                period="FY2023",
                fiscal_date=date(2023, 9, 30),
                pe_ratio=29.0,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_earnings(self, symbol: str) -> list[EarningsRecord]:
        self._track("earnings")
        return [
            EarningsRecord(
                symbol=symbol,
                period="2024-Q1",
                eps_actual=0.0,
                fiscal_date=date(2024, 1, 1),
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_dcf(self, symbol: str) -> DCFValuation:
        self._track("dcf")
        return DCFValuation(
            symbol=symbol,
            dcf=195.50,
            stock_price=185.64,
            dcf_date=date(2024, 1, 3),
            source=self.name,
            fetched_at=NOW,
        )

    def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
        self._track("news")
        return [
            NewsArticle(
                symbol=symbol,
                title="Test headline",
                publisher="Reuters",
                link="https://reuters.com/test",
                published_at=NOW,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_corporate_actions(self, symbol: str) -> list[CorporateAction]:
        self._track("corporate_actions")
        return [
            CorporateAction(
                symbol=symbol,
                date=date(2024, 2, 9),
                action_type="dividend",
                amount=0.24,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_institutional_holders(self, symbol: str) -> list[InstitutionalHolder]:
        self._track("institutional_holders")
        return [
            InstitutionalHolder(
                symbol=symbol,
                holder_name="Vanguard Group",
                shares=1_200_000_000,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_analyst_data(self, symbol: str) -> AnalystData:
        self._track("analyst_data")
        return AnalystData(
            symbol=symbol,
            target_mean=195.0,
            source=self.name,
            fetched_at=NOW,
        )

    def get_options_expirations(self, symbol: str) -> list[date]:
        self._track("options_expirations")
        return [date(2024, 1, 19), date(2024, 2, 16)]

    def get_option_chain(self, symbol: str, expiration: date) -> OptionChain:
        self._track("option_chain")
        return OptionChain(
            symbol=symbol,
            expiration_date=expiration,
            calls=[],
            puts=[],
            source=self.name,
            fetched_at=NOW,
        )

    def screen_stocks(self, query: str) -> list[ScreenerResult]:
        self._track("screen_stocks")
        return [
            ScreenerResult(
                symbol="AAPL",
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_sector_overview(self, sector: str) -> SectorInfo:
        self._track("sector_overview")
        return SectorInfo(
            name=sector.title(),
            source=self.name,
            fetched_at=NOW,
        )

    def get_forward_estimates(self, symbol: str) -> list[ForwardEstimates]:
        self._track("forward_estimates")
        return [
            ForwardEstimates(
                symbol=symbol,
                eps_estimate=0.0,
                period="2024-FY",
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_earnings_calendar(
        self, start: date | None = None, end: date | None = None
    ) -> list[EarningsCalendarEntry]:
        self._track("earnings_calendar")
        return [
            EarningsCalendarEntry(
                symbol="AAPL",
                report_date=date(2026, 7, 24),
                source=self.name,
                fetched_at=NOW,
            ),
            EarningsCalendarEntry(
                symbol="MSFT",
                report_date=date(2026, 7, 23),
                source=self.name,
                fetched_at=NOW,
            ),
        ]

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class _FailingProvider(BaseProvider):
    """Provider that always fails."""

    name = "failing"

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        raise ProviderError("NETWORK_ERROR", "network down", provider=self.name, retry_safe=True)

    def get_info(self, symbol: str) -> CompanyInfo:
        raise ProviderError("NETWORK_ERROR", "network down", provider=self.name, retry_safe=True)

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class _ZeroPriceQuoteProvider(BaseProvider):
    """Provider that returns HTTP-200-but-garbage price=0 quotes (like A1)."""

    name = "zero_price"

    def get_quote(self, symbol: str) -> Quote:
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=0.0,
            volume=0,
            source=self.name,
            fetched_at=NOW,
        )

    def get_quotes(self, symbols: list[str]) -> list[Quote]:
        return [self.get_quote(s) for s in symbols]

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class _FlakyProvider(BaseProvider):
    """Provider whose calls succeed until ``fail`` is flipped to True."""

    name = "flaky"

    def __init__(self) -> None:
        self.fail = False

    def get_info(self, symbol: str) -> CompanyInfo:
        if self.fail:
            raise ProviderError(
                "NETWORK_ERROR", "network down", provider=self.name, retry_safe=True
            )
        return CompanyInfo(symbol=symbol, name=f"{symbol} Inc.", source=self.name, fetched_at=NOW)

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        if self.fail:
            raise ProviderError(
                "NETWORK_ERROR", "network down", provider=self.name, retry_safe=True
            )
        return [
            PriceBar(
                symbol=symbol,
                date=date(2024, 1, 2),
                open=185.0,
                high=186.5,
                low=184.0,
                close=185.64,
                adj_close=185.64,
                volume=50_000_000,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def get_forward_estimates(self, symbol: str) -> list[ForwardEstimates]:
        if self.fail:
            raise ProviderError(
                "NETWORK_ERROR", "network down", provider=self.name, retry_safe=True
            )
        return [
            ForwardEstimates(
                symbol=symbol,
                period="+1y",
                eps_estimate=7.0,
                source=self.name,
                fetched_at=NOW,
            )
        ]

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


@pytest.fixture
def fake_provider() -> _FakeProvider:
    return _FakeProvider()


@pytest.fixture
def client(fake_provider: _FakeProvider, tmp_path: Path) -> Generator[OneFinanceClient]:
    c = OneFinanceClient(
        providers=fake_provider,
        cache_dir=tmp_path / "test_cache",
        audit=False,
    )
    yield c
    c.close()


# -----------------------------------------------------------------------
# Basic fetch
# -----------------------------------------------------------------------


class TestGetPriceHistory:
    def test_returns_bars(self, client: OneFinanceClient) -> None:
        bars = client.get_price_history("AAPL", "2024-01-01", "2024-12-31")
        assert len(bars) == 1
        assert bars[0].symbol == "AAPL"
        assert bars[0].source == "fake"

    def test_date_objects_work(self, client: OneFinanceClient) -> None:
        bars = client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31))
        assert len(bars) == 1

    def test_end_defaults_to_today(self, client: OneFinanceClient) -> None:
        bars = client.get_price_history("AAPL", "2024-01-01")
        assert len(bars) == 1

    def test_invalid_date_range(self, client: OneFinanceClient) -> None:
        with pytest.raises(InvalidArgumentError):
            client.get_price_history("AAPL", "2024-12-31", "2024-01-01")


class TestGetInfo:
    def test_returns_info(self, client: OneFinanceClient) -> None:
        info = client.get_info("AAPL")
        assert isinstance(info, CompanyInfo)
        assert info.symbol == "AAPL"
        assert info.name == "AAPL Inc."


class TestGetInfos:
    def test_returns_infos(self, client: OneFinanceClient) -> None:
        infos = client.get_infos(["AAPL", "MSFT"], no_cache=True)
        assert len(infos) == 2
        assert infos[0].symbol == "AAPL"  # type: ignore[union-attr]
        assert infos[1].symbol == "MSFT"  # type: ignore[union-attr]
        assert all(isinstance(info, CompanyInfo) for info in infos)

    def test_partial_cache_hit(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_info("AAPL")
        assert fake_provider.call_count["info"] == 1

        infos = client.get_infos(["AAPL", "MSFT"])

        assert fake_provider.call_count["info"] == 2
        assert len(infos) == 2
        assert infos[0].symbol == "AAPL"  # type: ignore[union-attr]
        assert infos[1].symbol == "MSFT"  # type: ignore[union-attr]

    def test_empty_list_returns_empty(self, client: OneFinanceClient) -> None:
        assert client.get_infos([]) == []

    def test_all_failing_provider_returns_exceptions(self, tmp_path: Path) -> None:
        failing = _FailingProvider()
        c = OneFinanceClient(providers=[failing], cache_dir=tmp_path / "cache", audit=False)
        results = c.get_infos(["AAPL", "MSFT"], no_cache=True)
        assert len(results) == 2
        assert isinstance(results[0], AllProvidersFailedError)
        assert isinstance(results[1], AllProvidersFailedError)
        c.close()


class TestGetTreasuryRates:
    def test_returns_treasury_rates(self, client: OneFinanceClient) -> None:
        rates = client.get_treasury_rates("2026-07-01", "2026-07-02", no_cache=True)

        assert len(rates) == 1
        assert rates[0].date == date(2026, 7, 2)
        assert rates[0].year_10 == 4.12
        assert rates[0].source == "fake"

    def test_curve_uses_dated_baselines_and_complete_pairs(self, client: OneFinanceClient) -> None:
        from unittest.mock import patch

        def rate(day: int, ten: float, two: float, three: float | None) -> TreasuryRate:
            return TreasuryRate(
                date=date(2025, 1, day),
                year_10=ten,
                year_2=two,
                month_3=three,
                source="test",
                fetched_at=NOW,
            )

        rows = [
            rate(24, 4.05, 4.15, 4.5),
            rate(31, 8, 8, 8),
            rate(30, 4.1, 4.05, 4.25),
            rate(22, 4.0, 4.0, None),
        ]
        with patch.object(client, "get_treasury_rates", return_value=rows):
            result = client.get_treasury_curve("2025-01-01", "2025-01-30")
            assert result.shape == "mixed" and result.as_of == date(2025, 1, 30)
            assert result.spreads_bp == {"10y_minus_2y": 5, "10y_minus_3m": -15}
            prior = result.changes["previous"]
            assert prior and prior.yield_change_bp["year_2"] == -10
            assert prior.spread_change_bp == {"10y_minus_2y": 15, "10y_minus_3m": 30}
            weekly = result.changes["7d"]
            assert weekly and weekly.elapsed_days == 8 and weekly.baseline_date == date(2025, 1, 22)
            assert weekly.spread_change_bp == {"10y_minus_2y": 5, "10y_minus_3m": None}
            assert result.changes["30d"] is None and result.metadata()["partial"]
            short = client.get_treasury_curve("2025-01-22", "2025-01-23")
            assert short.shape == "unknown" and short.lag_days == 1
            assert short.spreads_bp["10y_minus_3m"] is None
            assert all(c is None for c in short.changes.values())
            with pytest.raises(InsufficientDataError):
                client.get_treasury_curve("2025-01-01", "2025-01-20")
            with pytest.raises(InvalidArgumentError):
                client.get_treasury_curve("2025-02-01", "2025-01-31")

    def test_second_call_uses_cache(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_treasury_rates("2026-07-01", "2026-07-02")
        client.get_treasury_rates("2026-07-01", "2026-07-02")

        assert fake_provider.call_count["treasury_rates"] == 1


# -----------------------------------------------------------------------
# Cache integration
# -----------------------------------------------------------------------


class TestCacheIntegration:
    def test_second_call_uses_cache(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        """Second call should hit cache, not the provider."""
        client.get_info("AAPL")
        client.get_info("AAPL")
        assert fake_provider.call_count["info"] == 1  # only one provider call

    def test_no_cache_bypasses(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        """no_cache=True should always hit the provider."""
        client.get_info("AAPL", no_cache=True)
        client.get_info("AAPL", no_cache=True)
        assert fake_provider.call_count["info"] == 2  # two provider calls

    def test_no_cache_still_writes(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        """no_cache=True skips read but still writes; subsequent normal fetch is a cache hit."""
        client.get_info("AAPL", no_cache=True)
        # Second call (no no_cache) should hit the cache written by the first call
        client.get_info("AAPL")
        assert fake_provider.call_count["info"] == 1

    def test_different_symbols_different_cache(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_info("AAPL")
        client.get_info("MSFT")
        assert fake_provider.call_count["info"] == 2

    def test_cache_stats_accessible(self, client: OneFinanceClient) -> None:
        client.get_info("AAPL")
        stats = client.cache.stats()
        assert stats["entries"] >= 1

    def test_cache_invalidation(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        """After invalidation, provider is called again."""
        client.get_info("AAPL")
        client.cache.invalidate_by_type("info")
        client.get_info("AAPL")
        assert fake_provider.call_count["info"] == 2


# -----------------------------------------------------------------------
# Provider selection
# -----------------------------------------------------------------------


class TestProviderSelection:
    def test_force_provider(self, tmp_path: Path) -> None:
        p1 = _FakeProvider()
        p1.name = "primary"
        p2 = _FakeProvider()
        p2.name = "secondary"
        client = OneFinanceClient(
            providers=[p1, p2],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        info = client.get_info("AAPL", provider="secondary", no_cache=True)
        assert info.source == "secondary"
        assert p2.call_count.get("info") == 1
        assert p1.call_count.get("info", 0) == 0
        client.close()

    def test_unknown_provider_raises(self, client: OneFinanceClient) -> None:
        with pytest.raises(InvalidArgumentError):
            client.get_info("AAPL", provider="nonexistent")


# -----------------------------------------------------------------------
# Provider fallback
# -----------------------------------------------------------------------


class TestProviderFallback:
    def test_falls_through_on_not_supported(self, tmp_path: Path) -> None:
        """If first provider doesn't support endpoint, try next."""

        # _MinimalProvider from test_base_provider doesn't override get_info
        class _MinimalProv(BaseProvider):
            name = "minimal"

            def is_rate_limited(self, r: Any) -> bool:
                return False

            def cooldown_for(self, r: Any) -> float:
                return 0.0

        minimal = _MinimalProv()
        fake = _FakeProvider()
        client = OneFinanceClient(
            providers=[minimal, fake],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        info = client.get_info("AAPL", no_cache=True)
        assert info.source == "fake"
        client.close()

    def test_all_providers_fail_raises(self, tmp_path: Path) -> None:
        failing = _FailingProvider()
        client = OneFinanceClient(
            providers=[failing],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        with pytest.raises(AllProvidersFailedError) as exc_info:
            client.get_info("AAPL", no_cache=True)
        assert len(exc_info.value.failures) == 1
        client.close()


# -----------------------------------------------------------------------
# Stale-on-error (last-known-good) fallback
# -----------------------------------------------------------------------


class TestStaleOnError:
    def test_serves_last_known_good_when_all_fail(self, tmp_path: Path) -> None:
        """An eligible endpoint serves its LKG copy once every provider fails."""
        flaky = _FlakyProvider()
        client = OneFinanceClient(
            providers=[flaky],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        # Prime the last-known-good copy with a successful fetch.
        first = client.get_info("AAPL")
        assert first.source == "flaky"

        # Now every provider fails; no_cache forces past the primary cache read,
        # so the only thing that can answer is the stale LKG copy.
        flaky.fail = True
        stale = client.get_info("AAPL", no_cache=True)
        assert stale.symbol == "AAPL"
        assert stale.fetched_at == NOW  # original fetch time preserved
        client.close()

    def test_stale_serve_shares_request_id_with_provider_failures(self, tmp_path: Path) -> None:
        """A stale serve is part of the same logical request as the failed provider attempts."""
        flaky = _FlakyProvider()
        client = OneFinanceClient(
            providers=[flaky],
            cache_dir=tmp_path / "cache",
            audit_log_path=tmp_path / "audit.jsonl",
        )
        try:
            client.get_info("AAPL")
            flaky.fail = True

            stale = client.get_info("AAPL", no_cache=True)

            assert stale.symbol == "AAPL"
            rows = client.audit_log.query(endpoint="info", symbol="AAPL", limit=10)
        finally:
            client.close()

        stale_row = next(row for row in rows if row.status == "stale")
        failure_row = next(row for row in rows if row.status == "error")
        assert stale_row.request_id == failure_row.request_id
        assert stale_row.cache_key == failure_row.cache_key

    def test_no_lkg_still_raises(self, tmp_path: Path) -> None:
        """With no prior success there is no LKG copy, so the error propagates."""
        failing = _FailingProvider()
        client = OneFinanceClient(
            providers=[failing],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        with pytest.raises(AllProvidersFailedError):
            client.get_info("AAPL", no_cache=True)
        client.close()

    def test_disabled_config_raises(self, tmp_path: Path) -> None:
        """With stale fallback disabled, a primed endpoint still raises on failure."""
        flaky = _FlakyProvider()
        client = OneFinanceClient(
            providers=[flaky],
            config=OneFinanceConfig(stale=StaleConfig(enabled=False)),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        client.get_info("AAPL")
        flaky.fail = True
        with pytest.raises(AllProvidersFailedError):
            client.get_info("AAPL", no_cache=True)
        client.close()

    def test_date_keyed_endpoint_serves_across_days(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A date-keyed endpoint (estimates) must serve its LKG copy on a *later* day.

        The primary ``cache_key`` embeds ``date.today()`` and rolls over daily,
        so the LKG copy is keyed off a date-free key. Without that, the stale
        fallback would only ever hit within the same day it was written —
        useless for "providers down today, give me yesterday's data".
        """
        flaky = _FlakyProvider()
        client = OneFinanceClient(
            providers=[flaky],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        # Day 1: prime the LKG copy.
        client.get_forward_estimates("AAPL")

        # Advance the clock to a later day so the primary cache_key changes.
        class _LaterDate(date):
            @classmethod
            def today(cls) -> _LaterDate:
                return cls(2099, 1, 1)

        monkeypatch.setattr("onefinance.core.client.date", _LaterDate)

        flaky.fail = True
        stale = client.get_forward_estimates("AAPL", no_cache=True)
        assert len(stale) == 1
        assert stale[0].symbol == "AAPL"
        assert stale[0].eps_estimate == 7.0
        client.close()

    def test_ineligible_endpoint_raises(self, tmp_path: Path) -> None:
        """price_history is not in the stale allow-list, so it raises rather than going stale."""
        flaky = _FlakyProvider()
        client = OneFinanceClient(
            providers=[flaky],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        client.get_price_history("AAPL", start="2024-01-01", end="2024-01-31")
        flaky.fail = True
        with pytest.raises(AllProvidersFailedError):
            client.get_price_history("AAPL", start="2024-01-01", end="2024-01-31", no_cache=True)
        client.close()


# -----------------------------------------------------------------------
# Per-call TTL override
# -----------------------------------------------------------------------


class TestTTLOverride:
    def test_custom_ttl(self, client: OneFinanceClient, fake_provider: _FakeProvider) -> None:
        """Custom TTL should be passed through to cache."""
        # Just verify it doesn't error — TTL correctness is tested in cache tests
        client.get_info("AAPL", ttl=60)
        assert fake_provider.call_count["info"] == 1


# -----------------------------------------------------------------------
# Context manager
# -----------------------------------------------------------------------


class TestContextManager:
    def test_with_statement(self, tmp_path: Path) -> None:
        with OneFinanceClient(
            providers=_FakeProvider(),
            cache_dir=tmp_path / "cache",
            audit=False,
        ) as client:
            info = client.get_info("AAPL")
            assert info.symbol == "AAPL"


# -----------------------------------------------------------------------
# Audit properties
# -----------------------------------------------------------------------


class TestAuditAccess:
    def test_audit_log_property(self, client: OneFinanceClient) -> None:
        from onefinance.audit.log import AuditLog

        assert isinstance(client.audit_log, AuditLog)

    def test_audit_stats(self, client: OneFinanceClient) -> None:
        from onefinance.audit.models import AuditStats

        stats = client.audit_stats()
        assert isinstance(stats, AuditStats)

    def test_providers_property(self, client: OneFinanceClient) -> None:
        from onefinance.core.router import ProviderRouter

        assert isinstance(client.providers, ProviderRouter)

    def test_config_property(self, client: OneFinanceClient) -> None:
        assert isinstance(client.config, OneFinanceConfig)

    def test_provider_and_cache_hit_rows_share_cache_key(
        self, fake_provider: _FakeProvider, tmp_path: Path
    ) -> None:
        c = OneFinanceClient(
            providers=[fake_provider],
            cache_dir=tmp_path / "cache",
            audit_log_path=tmp_path / "audit.jsonl",
        )
        try:
            c.get_option_chain("AAPL", date(2024, 1, 19))
            c.get_option_chain("AAPL", date(2024, 1, 19))

            rows = c.audit_log.query(endpoint="option_chain", symbol="AAPL", limit=10)
        finally:
            c.close()

        provider_row = next(r for r in rows if r.provider == "fake")
        cache_row = next(r for r in rows if r.provider == "cache")
        assert provider_row.status == "success"
        assert cache_row.status == "cache_hit"
        assert provider_row.cache_key is not None
        assert provider_row.cache_key == cache_row.cache_key


# -----------------------------------------------------------------------
# All remaining endpoint methods
# -----------------------------------------------------------------------


class TestGetQuote:
    @pytest.mark.parametrize("symbol", ["", "  ", "AAPL,MSFT", "AAPL MSFT", "A" * 21, "AAPL$"])
    def test_invalid_symbol_never_reaches_provider(
        self, client: OneFinanceClient, fake_provider: _FakeProvider, symbol: str
    ) -> None:
        with pytest.raises(InvalidArgumentError):
            client.get_quote(symbol)
        assert not fake_provider.call_count
        assert not client.providers._state

    @pytest.mark.parametrize("symbol", [" aapl ", "^vix", "brk.b", "brk-b", "0700.hk"])
    def test_normalizes_supported_symbols(self, client: OneFinanceClient, symbol: str) -> None:
        assert client.get_quote(symbol).symbol == symbol.strip().upper()

    def test_returns_quote(self, client: OneFinanceClient) -> None:
        q = client.get_quote("AAPL", no_cache=True)
        assert isinstance(q, Quote)
        assert q.symbol == "AAPL"
        assert q.price == 185.64

    def test_cached_second_call(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_quote("AAPL")
        client.get_quote("AAPL")
        assert fake_provider.call_count["quote"] == 1

    def test_concurrent_cache_misses_share_one_provider_call(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        original = fake_provider.get_quote
        barrier = Barrier(4)

        def delayed_quote(symbol: str) -> Quote:
            sleep(0.05)
            return original(symbol)

        fake_provider.get_quote = delayed_quote  # type: ignore[method-assign]

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(lambda: (barrier.wait(), client.get_quote("AAPL"))[1])
                for _ in range(4)
            ]
            quotes = [future.result() for future in futures]

        assert [quote.symbol for quote in quotes] == ["AAPL"] * 4
        assert fake_provider.call_count["quote"] == 1
        assert not client._cached_dispatcher._locks._locks

    def test_no_cache_requests_are_not_coalesced(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        barrier = Barrier(3)

        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [
                executor.submit(
                    lambda: (barrier.wait(), client.get_quote("AAPL", no_cache=True))[1]
                )
                for _ in range(3)
            ]
            [future.result() for future in futures]

        assert fake_provider.call_count["quote"] == 3

    def test_zero_price_falls_through_to_next_provider(self, tmp_path: Path) -> None:
        zero = _ZeroPriceQuoteProvider()
        good = _FakeProvider()
        c = OneFinanceClient(providers=[zero, good], cache_dir=tmp_path / "cache", audit=False)
        q = c.get_quote("VIX3M", no_cache=True)
        assert q.price == 185.64
        assert q.source == "fake"
        c.close()

    def test_zero_price_only_provider_raises(self, tmp_path: Path) -> None:
        zero = _ZeroPriceQuoteProvider()
        c = OneFinanceClient(providers=[zero], cache_dir=tmp_path / "cache", audit=False)
        with pytest.raises(AllProvidersFailedError):
            c.get_quote("VIX3M", no_cache=True)
        c.close()

    def test_zero_price_symbol_is_negative_cached(self, tmp_path: Path) -> None:
        zero = _ZeroPriceQuoteProvider()
        good = _FakeProvider()
        c = OneFinanceClient(providers=[zero, good], cache_dir=tmp_path / "cache", audit=False)
        c.get_quote("VIX3M", no_cache=True)
        assert c.cache.get_negative("zero_price", "quote", "VIX3M") is True
        c.close()


class TestGetQuotes:
    def test_validates_entire_batch_before_dispatch(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        with pytest.raises(InvalidArgumentError):
            client.get_quotes(["AAPL", "MSFT,GOOG"])
        assert not fake_provider.call_count
        assert not client.providers._state

    def test_normalization_preserves_order_and_duplicates(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        results = client.get_quotes([" aapl ", "msft", "AAPL"])
        assert [q.symbol for q in results if isinstance(q, Quote)] == ["AAPL", "MSFT", "AAPL"]
        assert fake_provider.call_count["quote"] == 2

    def test_returns_quotes(self, client: OneFinanceClient) -> None:
        quotes = client.get_quotes(["AAPL", "MSFT"], no_cache=True)
        assert len(quotes) == 2
        assert quotes[0].symbol == "AAPL"  # type: ignore[union-attr]
        assert quotes[1].symbol == "MSFT"  # type: ignore[union-attr]

    def test_zero_price_quote_dropped_as_batch_result_missing(self, tmp_path: Path) -> None:
        zero = _ZeroPriceQuoteProvider()
        c = OneFinanceClient(providers=[zero], cache_dir=tmp_path / "cache", audit=False)
        results = c.get_quotes(["VIX3M"], no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], FinanceError)
        assert results[0].code == "BATCH_RESULT_MISSING"
        c.close()

    def test_batch_never_assigns_result_by_position(self, tmp_path: Path) -> None:
        class _WrongSymbolProvider(_FakeProvider):
            name = "wrong"

            def get_quotes(self, symbols: list[str]) -> list[Quote]:
                return [self.get_quote("OTHER") for _ in symbols]

        c = OneFinanceClient(
            providers=[_WrongSymbolProvider()],
            fallback_order=["wrong"],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        results = c.get_quotes(["AAPL"], no_cache=True)
        assert isinstance(results[0], FinanceError)
        assert results[0].code == "BATCH_RESULT_MISSING"
        results = c.get_quotes(["AAPL"], no_cache=False)
        assert isinstance(results[0], FinanceError)
        assert results[0].code == "BATCH_RESULT_MISSING"
        c.close()

    @pytest.mark.parametrize("endpoint", ["quotes", "infos"])
    @pytest.mark.parametrize("mode", ["fallback", "forced", "cooldown", "unsupported"])
    def test_batch_retries_only_missing_symbols(
        self, tmp_path: Path, endpoint: str, mode: str
    ) -> None:
        class _PartialProvider(_FakeProvider):
            name = "partial"

            def get_quotes(self, symbols: list[str]) -> list[Quote]:
                return [self.get_quote(symbols[0])] if symbols else []

            def get_infos(self, symbols: list[str]) -> list[CompanyInfo]:
                return [self.get_info(symbols[0])] if symbols else []

        partial = _PartialProvider()
        fallback = _FakeProvider()
        c = OneFinanceClient(
            providers=[partial, fallback],
            fallback_order=["partial", "fake"],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        if mode == "cooldown":
            c._router._state_for("fake", endpoint).mark_failure("test", 60)
        elif mode == "unsupported":
            c._cache.set_negative("fake", endpoint, "MSFT")
        results = getattr(c, f"get_{endpoint}")(
            ["AAPL", "MSFT"],
            no_cache=True,
            provider="partial" if mode == "forced" else None,
        )
        assert results[0].symbol == "AAPL"
        if mode == "fallback":
            assert results[1].symbol == "MSFT"
        else:
            assert isinstance(results[1], FinanceError)
            assert results[1].code == "BATCH_RESULT_MISSING"
        metric = "quote" if endpoint == "quotes" else "info"
        assert partial.call_count[metric] == 1
        assert fallback.call_count.get(metric, 0) == (1 if mode == "fallback" else 0)
        c.close()

    def test_batch_keeps_partial_success_when_fallback_fails(self, tmp_path: Path) -> None:
        class _PartialProvider(_FakeProvider):
            name = "partial"

            def get_quotes(self, symbols: list[str]) -> list[Quote]:
                return [self.get_quote(symbols[0])] if symbols else []

        class _FailingQuotesProvider(_FakeProvider):
            name = "failing_quotes"

            def get_quotes(self, symbols: list[str]) -> list[Quote]:
                raise ProviderError("NETWORK_ERROR", "network down", provider=self.name)

        partial = _PartialProvider()
        c = OneFinanceClient(
            providers=[partial, _FailingQuotesProvider()],
            fallback_order=["partial", "failing_quotes"],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        results = c.get_quotes(["AAPL", "MSFT"], no_cache=True)
        assert results[0].symbol == "AAPL"  # type: ignore[union-attr]
        assert isinstance(results[1], FinanceError)
        assert results[1].code == "BATCH_RESULT_MISSING"
        c.close()

    def test_partial_cache_hit(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        # 1. Fetch AAPL (caches AAPL)
        client.get_quote("AAPL")
        assert fake_provider.call_count["quote"] == 1

        # 2. Fetch AAPL and MSFT
        # AAPL should hit cache, MSFT should route to provider
        quotes = client.get_quotes(["AAPL", "MSFT"])

        # Total provider quote calls should be 2: one for AAPL above, one for MSFT here
        assert fake_provider.call_count["quote"] == 2
        assert len(quotes) == 2
        assert quotes[0].symbol == "AAPL"  # type: ignore[union-attr]
        assert quotes[1].symbol == "MSFT"  # type: ignore[union-attr]

    def test_duplicate_symbols_are_fetched_once(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        quotes = client.get_quotes(["AAPL", "AAPL", "MSFT"])

        assert [quote.symbol for quote in quotes] == ["AAPL", "AAPL", "MSFT"]  # type: ignore[union-attr]
        assert fake_provider.call_count["quote"] == 2

    def test_concurrent_overlapping_batches_share_provider_results(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        original = fake_provider.get_quote
        barrier = Barrier(2)

        def delayed_quote(symbol: str) -> Quote:
            sleep(0.05)
            return original(symbol)

        fake_provider.get_quote = delayed_quote  # type: ignore[method-assign]

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                lambda: (barrier.wait(), client.get_quotes(["AAPL", "MSFT"]))[1]
            )
            second = executor.submit(
                lambda: (barrier.wait(), client.get_quotes(["MSFT", "GOOG"]))[1]
            )
            first_result = first.result()
            second_result = second.result()

        assert [quote.symbol for quote in first_result] == ["AAPL", "MSFT"]  # type: ignore[union-attr]
        assert [quote.symbol for quote in second_result] == ["MSFT", "GOOG"]  # type: ignore[union-attr]
        assert fake_provider.call_count["quote"] == 3
        assert not client._cached_dispatcher._locks._locks

    def test_no_cache_batches_are_not_coalesced(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(
                    lambda: (
                        barrier.wait(),
                        client.get_quotes(["AAPL", "MSFT"], no_cache=True),
                    )[1]
                )
                for _ in range(2)
            ]
            [future.result() for future in futures]

        assert fake_provider.call_count["quote"] == 4

    def test_empty_list_returns_empty(self, client: OneFinanceClient) -> None:
        assert client.get_quotes([]) == []

    def test_all_failing_provider_returns_exceptions(self, tmp_path: Path) -> None:
        failing = _FailingProvider()
        c = OneFinanceClient(providers=[failing], cache_dir=tmp_path / "cache", audit=False)
        # Should return list of exceptions
        results = c.get_quotes(["AAPL", "MSFT"], no_cache=True)
        assert len(results) == 2
        assert isinstance(results[0], AllProvidersFailedError)
        assert isinstance(results[1], AllProvidersFailedError)
        c.close()


class TestGetFinancials:
    def test_returns_financials(self, client: OneFinanceClient) -> None:
        results = client.get_financials("AAPL", no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], IncomeStatement)


class TestGetInsiderTrades:
    def test_returns_trades(self, client: OneFinanceClient) -> None:
        results = client.get_insider_trades("AAPL", no_cache=True)
        assert len(results) == 1
        assert results[0].insider_name == "Tim Cook"

    def test_with_since_date(self, client: OneFinanceClient) -> None:
        results = client.get_insider_trades("AAPL", since="2024-01-01", no_cache=True)
        assert len(results) == 1

    def test_with_since_date_object(self, client: OneFinanceClient) -> None:
        results = client.get_insider_trades("AAPL", since=date(2024, 1, 1), no_cache=True)
        assert len(results) == 1


class TestGetRatios:
    def test_ratio_source_isolation(self, tmp_path: Path) -> None:
        from tests.unit.test_cli_cache_metadata import invoke

        class Other(_FakeProvider):
            name = "other"
            fail = False

            def get_ratios(self, symbol: str, period: str = "annual") -> list[FinancialRatios]:
                if self.fail:
                    raise ProviderError("DATA_NOT_FOUND", "offline", provider=self.name)
                return super().get_ratios(symbol, period)

        other = Other()
        tier = {"default": ["fake", "other"], "fresh": ["fake", "other"]}
        with OneFinanceClient(
            providers=[_FakeProvider(), other],
            config=OneFinanceConfig(tiers={"ratios": tier}, fallback_order=[]),
            cache_dir=tmp_path,
            audit=False,
        ) as client:
            assert client.get_ratios("AAPL")[0].source == "fake"
            forced = ["ratios", "AAPL", "--provider", "other"]
            assert not invoke(client, [*forced, "--dry-run"])["plan"]["cache_hit_predicted"]
            other.fail = True
            # No copy exists for "other". The automatic copy cannot answer.
            with pytest.raises(AllProvidersFailedError):
                client.get_ratios("AAPL", provider="other", no_cache=True)
            other.fail = False
            assert client.get_ratios("AAPL", provider="other")[0].source == "other"
            assert invoke(client, [*forced, "--dry-run"])["plan"]["cache_hit_predicted"]
            assert client.get_ratios("AAPL")[0].source == "fake"
            assert client.get_ratios("AAPL", provider="fake", no_cache=True)[0].source == "fake"
            other.fail = True
            stale = invoke(client, [*forced, "--no-cache"])
            assert stale["metadata"]["cache_status"] == "stale"
            assert stale["data"][0]["source"] == "other"

    def test_returns_ratios(self, client: OneFinanceClient) -> None:
        results = client.get_ratios("AAPL", no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], FinancialRatios)

    def test_fresh_flag(self, client: OneFinanceClient) -> None:
        results = client.get_ratios("AAPL", fresh=True, no_cache=True)
        assert len(results) == 1

    def test_empty_ratios_fall_through_to_next_provider(self, tmp_path: Path) -> None:
        """An ETF (SPY) gets no rows or an all-null row; the next provider must serve it."""

        class EmptyRatiosProvider(BaseProvider):
            name = "empty"

            def get_ratios(self, symbol: str, period: str) -> list[FinancialRatios]:
                return [
                    FinancialRatios(symbol=symbol, period="TTM", source=self.name, fetched_at=NOW)
                ]

            def is_rate_limited(self, response: Any) -> bool:
                return False

            def cooldown_for(self, response: Any) -> float:
                return 0.0

        tier = {"default": ["empty", "fake"], "fresh": ["empty", "fake"]}
        c = OneFinanceClient(
            providers=[EmptyRatiosProvider(), _FakeProvider()],
            config=OneFinanceConfig(tiers={"ratios": tier}, fallback_order=[]),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            assert [r.source for r in c.get_ratios("SPY", no_cache=True)] == ["fake"]
            assert c.get_ratios("SPY", no_cache=True, provider="empty") == []  # forced: as is
        finally:
            c.close()


class TestGetEarnings:
    def test_returns_earnings(self, client: OneFinanceClient) -> None:
        results = client.get_earnings("AAPL", no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], EarningsRecord)

    def test_fresh_flag(self, client: OneFinanceClient) -> None:
        results = client.get_earnings("AAPL", fresh=True, no_cache=True)
        assert len(results) == 1


class TestGetDcf:
    def test_returns_dcf(self, client: OneFinanceClient) -> None:
        result = client.get_dcf("AAPL", no_cache=True)
        assert isinstance(result, DCFValuation)
        assert result.symbol == "AAPL"
        assert result.dcf == 195.50


class TestGetNews:
    def test_returns_news(self, client: OneFinanceClient) -> None:
        articles = client.get_news("AAPL", no_cache=True)
        assert len(articles) == 1
        assert isinstance(articles[0], NewsArticle)

    def test_empty_news_falls_through_to_next_provider(self, tmp_path: Path) -> None:
        class EmptyNewsProvider(BaseProvider):
            name = "empty"

            def __init__(self) -> None:
                self.calls = 0

            def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
                self.calls += 1
                return []

            def is_rate_limited(self, response: Any) -> bool:
                return False

            def cooldown_for(self, response: Any) -> float:
                return 0.0

        empty = EmptyNewsProvider()
        good = _FakeProvider()
        c = OneFinanceClient(
            providers=[empty, good],
            config=OneFinanceConfig(tiers={"news": ["empty", "fake"]}, fallback_order=[]),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            articles = c.get_news("AAPL", no_cache=True)
        finally:
            c.close()

        assert empty.calls == 1
        assert good.call_count["news"] == 1
        assert len(articles) == 1
        assert articles[0].source == "fake"

    def test_forced_empty_news_provider_returns_empty(self, tmp_path: Path) -> None:
        class EmptyNewsProvider(BaseProvider):
            name = "empty"

            def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
                return []

            def is_rate_limited(self, response: Any) -> bool:
                return False

            def cooldown_for(self, response: Any) -> float:
                return 0.0

        c = OneFinanceClient(
            providers=[EmptyNewsProvider()],
            config=OneFinanceConfig(tiers={"news": ["empty"]}, fallback_order=[]),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            articles = c.get_news("AAPL", no_cache=True, provider="empty")
        finally:
            c.close()

        assert articles == []


class TestGetCorporateActions:
    def test_returns_actions(self, client: OneFinanceClient) -> None:
        actions = client.get_corporate_actions("AAPL", no_cache=True)
        assert len(actions) == 1
        assert isinstance(actions[0], CorporateAction)


class TestGetInstitutionalHolders:
    def test_returns_holders(self, client: OneFinanceClient) -> None:
        holders = client.get_institutional_holders("AAPL", no_cache=True)
        assert len(holders) == 1
        assert isinstance(holders[0], InstitutionalHolder)


class TestGetAnalystData:
    def test_returns_analyst_data(self, client: OneFinanceClient) -> None:
        data = client.get_analyst_data("AAPL", no_cache=True)
        assert isinstance(data, AnalystData)
        assert data.symbol == "AAPL"


class TestGetOptionsExpirations:
    def test_returns_dates(self, client: OneFinanceClient) -> None:
        dates = client.get_options_expirations("AAPL", no_cache=True)
        assert len(dates) == 2
        assert all(isinstance(d, date) for d in dates)


class TestGetOptionChain:
    def test_returns_chain(self, client: OneFinanceClient) -> None:
        chain = client.get_option_chain("AAPL", date(2024, 1, 19), no_cache=True)
        assert isinstance(chain, OptionChain)
        assert chain.symbol == "AAPL"


class TestScreenStocks:
    def test_returns_results(self, client: OneFinanceClient) -> None:
        results = client.screen_stocks("sector=Technology", no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], ScreenerResult)


class TestGetSectorOverview:
    def test_returns_sector_info(self, client: OneFinanceClient) -> None:
        info = client.get_sector_overview("technology", no_cache=True)
        assert isinstance(info, SectorInfo)
        assert info.name == "Technology"


class TestGetForwardEstimates:
    def test_returns_estimates(self, client: OneFinanceClient) -> None:
        results = client.get_forward_estimates("AAPL", no_cache=True)
        assert len(results) == 1
        assert isinstance(results[0], ForwardEstimates)


# -----------------------------------------------------------------------
# check_providers
# -----------------------------------------------------------------------


class TestGetEarningsCalendar:
    def test_returns_entries(self, client: OneFinanceClient) -> None:
        results = client.get_earnings_calendar(no_cache=True)
        assert len(results) == 2
        assert all(isinstance(r, EarningsCalendarEntry) for r in results)

    def test_symbol_filter(self, client: OneFinanceClient) -> None:
        results = client.get_earnings_calendar(symbol="AAPL", no_cache=True)
        assert len(results) == 1
        assert results[0].symbol == "AAPL"

    def test_symbol_filter_no_match(self, client: OneFinanceClient) -> None:
        results = client.get_earnings_calendar(symbol="TSLA", no_cache=True)
        assert results == []

    def test_accepts_string_dates(self, client: OneFinanceClient) -> None:
        results = client.get_earnings_calendar(start="2026-07-01", end="2026-07-31", no_cache=True)
        assert len(results) == 2

    def test_accepts_date_objects(self, client: OneFinanceClient) -> None:
        results = client.get_earnings_calendar(
            start=date(2026, 7, 1), end=date(2026, 7, 31), no_cache=True
        )
        assert len(results) == 2

    def test_cache_hit_on_second_call(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_earnings_calendar()
        client.get_earnings_calendar()
        assert fake_provider.call_count.get("earnings_calendar", 0) == 1

    def test_no_cache_skips_cache(
        self, client: OneFinanceClient, fake_provider: _FakeProvider
    ) -> None:
        client.get_earnings_calendar()
        client.get_earnings_calendar(no_cache=True)
        assert fake_provider.call_count.get("earnings_calendar", 0) == 2


class TestCheckProviders:
    def test_returns_report(self, client: OneFinanceClient) -> None:
        report = client.check_providers()
        assert isinstance(report, dict)
        assert "providers" in report


class TestGetShortInterest:
    def test_returns_result_from_cached_fetch(self, client: OneFinanceClient) -> None:
        from unittest.mock import patch

        expected = ShortInterest(
            symbol="AAPL",
            short_interest=50_000_000,
            short_float_pct=2.5,
            days_to_cover=1.2,
            settlement_date=None,
            source="fmp",
            fetched_at=NOW,
        )
        with patch.object(OneFinanceClient, "_cached_fetch", return_value=expected):
            result = client.get_short_interest("AAPL")
        assert isinstance(result, ShortInterest)
        assert result.symbol == "AAPL"
        assert result.short_float_pct == 2.5

    def test_symbol_uppercased(self, client: OneFinanceClient) -> None:
        from unittest.mock import patch

        expected = ShortInterest(symbol="AAPL", source="fmp", fetched_at=NOW)
        with patch.object(OneFinanceClient, "_cached_fetch", return_value=expected) as mock_cf:
            client.get_short_interest("aapl")
        call_kwargs = mock_cf.call_args.kwargs
        assert call_kwargs["symbol"] == "AAPL"


class TestGetMarketSentiment:
    def test_returns_result_from_cached_fetch(self, client: OneFinanceClient) -> None:
        from unittest.mock import patch

        expected = MarketSentiment(
            pcr_equity=0.72,
            pcr_index=1.10,
            pcr_total=0.85,
            as_of_date=None,
            source="fmp",
            fetched_at=NOW,
        )
        with patch.object(OneFinanceClient, "_cached_fetch", return_value=expected):
            result = client.get_market_sentiment()
        assert isinstance(result, MarketSentiment)
        assert result.pcr_total == 0.85

    def test_uses_market_sentiment_endpoint(self, client: OneFinanceClient) -> None:
        from unittest.mock import patch

        expected = MarketSentiment(source="fmp", fetched_at=NOW)
        with patch.object(OneFinanceClient, "_cached_fetch", return_value=expected) as mock_cf:
            client.get_market_sentiment()
        assert mock_cf.call_args.kwargs["endpoint"] == "market_sentiment"


# -----------------------------------------------------------------------
# Price-history range subsumption — serve subranges from a cached superset
# -----------------------------------------------------------------------


class _RangeProvider(BaseProvider):
    """Provider returning one daily bar per calendar day in [start, end]."""

    name = "range"

    def __init__(self) -> None:
        self.calls = 0
        self.requests: list[tuple[date, date, str]] = []

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        self.calls += 1
        self.requests.append((start, end, interval))
        bars: list[PriceBar] = []
        d = start
        while d <= end:
            bars.append(
                PriceBar(
                    symbol=symbol,
                    date=d,
                    open=100.0,
                    high=101.0,
                    low=99.0,
                    close=100.5,
                    adj_close=100.5,
                    volume=1_000_000,
                    source=self.name,
                    # Real fetch time: indicators drop bars fetched before their
                    # session closed, so a fixed past timestamp empties the window.
                    fetched_at=datetime.now(UTC),
                )
            )
            d = d.fromordinal(d.toordinal() + 1)
        return bars

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class TestPriceHistoryRangeSubsumption:
    @pytest.fixture
    def range_provider(self) -> _RangeProvider:
        return _RangeProvider()

    @pytest.fixture
    def range_client(
        self, range_provider: _RangeProvider, tmp_path: Path
    ) -> Generator[OneFinanceClient]:
        c = OneFinanceClient(
            providers=range_provider,
            cache_dir=tmp_path / "range_cache",
            audit=False,
        )
        yield c
        c.close()

    def test_subrange_served_from_cached_superset(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        wide = range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31))
        assert range_provider.calls == 1
        assert len(wide) == 366  # 2024 is a leap year

        sub = range_client.get_price_history("AAPL", date(2024, 3, 1), date(2024, 3, 31))
        # No new provider call — served by slicing the cached superset
        assert range_provider.calls == 1
        assert len(sub) == 31
        assert all(date(2024, 3, 1) <= b.date <= date(2024, 3, 31) for b in sub)

    def test_non_covering_range_still_fetches(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        range_client.get_price_history("AAPL", date(2024, 3, 1), date(2024, 3, 31))
        assert range_provider.calls == 1
        # Wider range is NOT covered by the narrow cached entry → must fetch
        range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31))
        assert range_provider.calls == 2

    def test_different_interval_not_reused(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31), interval="1d")
        assert range_provider.calls == 1
        range_client.get_price_history("AAPL", date(2024, 3, 1), date(2024, 3, 31), interval="1wk")
        assert range_provider.calls == 2

    def test_intraday_interval_not_subsumed(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        # Intraday providers cap responses, so a cached superset may be
        # incomplete — subsumption must NOT serve subranges for non-daily bars.
        range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31), interval="1wk")
        assert range_provider.calls == 1
        range_client.get_price_history("AAPL", date(2024, 3, 1), date(2024, 3, 31), interval="1wk")
        assert range_provider.calls == 2  # covering subrange still re-fetches

    def test_no_cache_bypasses_subsumption(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31))
        assert range_provider.calls == 1
        range_client.get_price_history("AAPL", date(2024, 3, 1), date(2024, 3, 31), no_cache=True)
        assert range_provider.calls == 2

    def test_same_start_wider_range_fetches_only_missing_tail(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        first = range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 5))
        assert len(first) == 5

        extended = range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 10))

        assert len(extended) == 10
        assert range_provider.calls == 2
        assert range_provider.requests == [
            (date(2024, 1, 1), date(2024, 1, 5), "1d"),
            (date(2024, 1, 6), date(2024, 1, 10), "1d"),
        ]

    def test_wider_request_after_extension_makes_no_provider_call(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        # Audit-log pattern: a long cached base, then a short and a long window
        # that both end on a new date. The second window must reuse the tail
        # that the first one fetched.
        range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 5))
        narrow = range_client.get_price_history("AAPL", date(2024, 1, 4), date(2024, 1, 10))
        wide = range_client.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 10))

        assert [bar.date for bar in narrow] == [date(2024, 1, day) for day in range(4, 11)]
        assert [bar.date for bar in wide] == [date(2024, 1, day) for day in range(2, 11)]
        assert range_provider.requests == [
            (date(2024, 1, 1), date(2024, 1, 5), "1d"),
            (date(2024, 1, 6), date(2024, 1, 10), "1d"),
        ]

    def test_rolling_window_fetches_only_missing_tail_and_preserves_old_key(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        original = range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 5))
        rolled = range_client.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 10))

        assert [bar.date for bar in original] == [date(2024, 1, day) for day in range(1, 6)]
        assert [bar.date for bar in rolled] == [date(2024, 1, day) for day in range(2, 11)]
        assert range_provider.requests == [
            (date(2024, 1, 1), date(2024, 1, 5), "1d"),
            (date(2024, 1, 6), date(2024, 1, 10), "1d"),
        ]

        rolled_again = range_client.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 10))
        assert [bar.date for bar in rolled_again] == [date(2024, 1, day) for day in range(2, 11)]

        old_again = range_client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 5))
        assert [bar.date for bar in old_again] == [date(2024, 1, day) for day in range(1, 6)]
        assert range_provider.calls == 2

    def test_indicators_reuse_cached_history(
        self, range_client: OneFinanceClient, range_provider: _RangeProvider
    ) -> None:
        from datetime import timedelta

        end = date.today()
        start = end - timedelta(days=365)
        range_client.get_price_history("AAPL", start, end)
        assert range_provider.calls == 1
        # Default indicators window (last 180 days) is covered by the year above
        subsumed = range_client.get_indicators("AAPL")
        assert range_provider.calls == 1
        # The subsumed result must equal a direct (uncached) fetch
        fresh = range_client.get_indicators("AAPL", no_cache=True)
        assert range_provider.calls == 2  # no_cache forces a real fetch
        # computed_at is a wall-clock timestamp and differs between the calls.
        assert subsumed.model_dump(exclude={"computed_at"}) == fresh.model_dump(
            exclude={"computed_at"}
        )


# -----------------------------------------------------------------------
# Augment + cache integration
# -----------------------------------------------------------------------


class _ZeroVolumeProvider(BaseProvider):
    """Primary provider that returns a Quote with volume=0 (e.g. Finnhub free tier)."""

    name = "zero_vol"

    def __init__(self) -> None:
        self.call_count = 0

    def get_quote(self, symbol: str) -> Quote:
        self.call_count += 1
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=150.0,
            volume=0,
            source=self.name,
            fetched_at=NOW,
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class _FullVolumeProvider(BaseProvider):
    """Filler provider that returns a Quote with real volume."""

    name = "full_vol"

    def __init__(self) -> None:
        self.call_count = 0

    def get_quote(self, symbol: str) -> Quote:
        self.call_count += 1
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=150.5,
            volume=5_000_000,
            source=self.name,
            fetched_at=NOW,
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class TestAugmentCache:
    """Verify that the merged (augmented) result is what gets cached."""

    @pytest.fixture
    def aug_client(
        self,
        tmp_path: Path,
    ) -> Generator[tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]]:
        primary = _ZeroVolumeProvider()
        filler = _FullVolumeProvider()
        config = OneFinanceConfig(
            tiers={"quote": ["zero_vol", "full_vol"]},
            augment=AugmentConfig(enabled=True, fields={"quote": ["volume", "bid", "ask"]}),
        )
        c = OneFinanceClient(
            providers=[primary, filler],
            config=config,
            cache_dir=tmp_path / "aug_cache",
            audit=False,
        )
        yield c, primary, filler
        c.close()

    def test_enriched_batch_deduplicates_and_reuses_single_cache(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, filler = aug_client
        results = client.get_quotes(["aapl", "AAPL"], enrich=True, no_cache=True)
        assert results[0] == results[1]
        assert isinstance(results[0], Quote)
        assert results[0].volume == 5_000_000
        assert primary.call_count == filler.call_count == 1
        assert client.get_quote("AAPL") == results[0]
        assert primary.call_count == 1

    def test_lightweight_single_reuses_enriched_quote_without_copying_cache(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, filler = aug_client
        enriched = client.get_quote("AAPL")
        assert client.get_quote("aapl", enrich=False) == enriched
        assert primary.call_count == filler.call_count == 1
        # Reuse must not create a second copy with a renewed freshness window.
        key = client.cache.make_key("quote_unenriched", symbol="AAPL")
        assert client.cache.get(key) is None

    def test_complete_lightweight_quote_satisfies_enriched_request(self, tmp_path: Path) -> None:
        provider = _FullVolumeProvider()
        with OneFinanceClient(
            providers=[provider], cache_dir=tmp_path / "cache", audit_log_path=tmp_path / "audit"
        ) as client:
            quote = client.get_quotes(["AAPL"])[0]
            assert client.get_quote("AAPL") == quote
            assert provider.call_count == 1
            hit = client.audit_log.query(status="cache_hit", endpoint="quote")[0]
            assert hit.cache_reason == "compatible_quote"
            assert client.cache.get(client.cache.make_key("quote", symbol="AAPL")) is None

    @pytest.mark.parametrize("enrich", [False, True])
    def test_compatible_quote_keeps_original_expiry(self, tmp_path: Path, enrich: bool) -> None:
        from freezegun import freeze_time

        provider = _FullVolumeProvider()
        with (
            OneFinanceClient(providers=[provider], cache_dir=tmp_path / "cache", audit=False) as c,
            freeze_time("2026-09-18 14:00:00") as clock,
        ):
            original = c.get_quote("AAPL", enrich=not enrich, ttl=10)
            clock.tick(9)
            assert c.get_quote("AAPL", enrich=enrich, ttl=3600) == original
            assert provider.call_count == 1
            clock.tick(2)
            c.get_quote("AAPL", enrich=enrich)
            assert provider.call_count == 2

    @pytest.mark.parametrize("enrich", [False, True])
    def test_no_cache_bypasses_compatible_quote(self, tmp_path: Path, enrich: bool) -> None:
        provider = _FullVolumeProvider()
        with OneFinanceClient(
            providers=[provider], cache_dir=tmp_path / "cache", audit=False
        ) as client:
            client.get_quote("AAPL", enrich=not enrich)
            client.get_quote("AAPL", enrich=enrich, no_cache=True)
            assert provider.call_count == 2

    def test_custom_missing_trigger_prevents_lightweight_reuse(self, tmp_path: Path) -> None:
        provider = _FullVolumeProvider()  # has volume but no bid
        config = OneFinanceConfig(augment=AugmentConfig(fields={"quote": ["volume", "bid"]}))
        with OneFinanceClient(
            providers=[provider], config=config, cache_dir=tmp_path / "cache", audit=False
        ) as client:
            client.get_quotes(["AAPL"])
            client.get_quote("AAPL")
            assert provider.call_count == 2

    def test_invalidation_removes_filler_used_by_enriched_quote(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, filler = aug_client
        client.get_quote("AAPL")
        client.cache.invalidate_by_type("quote")
        client.get_quote("AAPL")
        assert primary.call_count == filler.call_count == 2

    def test_batch_does_not_satisfy_enriched_single_quote(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, filler = aug_client
        batch = client.get_quotes(["AAPL"])
        assert isinstance(batch[0], Quote)
        assert batch[0].volume == 0
        assert filler.call_count == 0

        assert client.get_quote("AAPL", enrich=False).volume == 0
        assert primary.call_count == 1
        assert client.get_quote("AAPL").volume == 5_000_000
        assert filler.call_count == 1

    def test_batch_refresh_cannot_overwrite_enriched_single_quote(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, filler = aug_client
        enriched = client.get_quote("AAPL")
        assert client.get_quotes(["AAPL"])[0] == enriched
        assert primary.call_count == 1

        refreshed = client.get_quotes(["AAPL"], no_cache=True)
        assert isinstance(refreshed[0], Quote)
        assert refreshed[0].volume == 0
        assert primary.call_count == 2
        assert client.get_quote("AAPL") == enriched
        assert filler.call_count == 1

    def test_quote_invalidation_evicts_batch_cache(
        self, aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider]
    ) -> None:
        client, primary, _ = aug_client
        client.get_quotes(["AAPL"])
        client.cache.invalidate_by_type("quote")
        client.get_quotes(["AAPL"])
        assert primary.call_count == 2

    def test_augmented_result_is_cached(
        self,
        aug_client: tuple[OneFinanceClient, _ZeroVolumeProvider, _FullVolumeProvider],
    ) -> None:
        """First call: primary returns volume=0, filler augments; merged is cached.
        Second call: cache hit — filler is NOT called again.
        """
        client, primary, filler = aug_client

        # First call — cache miss, augment triggered
        q1 = client.get_quote("AAPL")
        assert q1.volume == 5_000_000
        assert q1.source == "zero_vol+full_vol"
        assert primary.call_count == 1
        assert filler.call_count == 1

        # Second call — cache hit with merged result
        q2 = client.get_quote("AAPL")
        assert q2.volume == 5_000_000
        assert q2.source == "zero_vol+full_vol"
        assert primary.call_count == 1  # not called again
        assert filler.call_count == 1  # not called again (result was cached)


# ---------------------------------------------------------------------------
# fallback_order parameter on OneFinanceClient
# ---------------------------------------------------------------------------


class _NamedFailingProvider(BaseProvider):
    """Provider that always raises ProviderError (configurable name)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def get_quote(self, symbol: str) -> Quote:
        raise ProviderError(
            code="NETWORK_ERROR",
            message=f"{self.name} failed",
            provider=self.name,
            retry_safe=True,
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 60.0


class TestFallbackOrder:
    """Verify fallback_order parameter wires through to the router."""

    def test_fallback_provider_used_when_primary_fails(self, tmp_path: Path) -> None:
        primary = _NamedFailingProvider("primary")
        fallback = _FakeProvider()
        fallback.name = "fallback"

        c = OneFinanceClient(
            providers=[primary, fallback],
            config=OneFinanceConfig(tiers={"quote": ["primary"]}),
            fallback_order=["fallback"],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            q = c.get_quote("AAPL")
            assert q.source == "fallback"
        finally:
            c.close()

    def test_empty_fallback_order_no_extra_providers(self, tmp_path: Path) -> None:
        primary = _NamedFailingProvider("primary")
        fallback = _FakeProvider()
        fallback.name = "fallback"

        c = OneFinanceClient(
            providers=[primary, fallback],
            config=OneFinanceConfig(tiers={"quote": ["primary"]}),
            fallback_order=[],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            with pytest.raises(AllProvidersFailedError):
                c.get_quote("AAPL")
        finally:
            c.close()

    def test_fallback_order_override_persists_to_config(self, tmp_path: Path) -> None:
        c = OneFinanceClient(
            providers=[_FakeProvider()],
            fallback_order=["yfinance", "fmp"],
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        try:
            assert c._config.fallback_order == ["yfinance", "fmp"]
        finally:
            c.close()


def test_batch_audit_completion_and_bypass(tmp_path: Path) -> None:
    provider = _FakeProvider()
    with OneFinanceClient(
        providers=[provider], cache_dir=tmp_path / "cache", audit_log_path=tmp_path / "audit.jsonl"
    ) as client:
        client.get_quotes(["AAPL", "MSFT", "AAPL"], no_cache=True)
        rows = client.audit_log.query(limit=100)
        assert len({row.request_id for row in rows}) == 1
        assert len([row for row in rows if row.status == "request_complete"]) == 1
        assert [row.cache_reason for row in rows if row.status == "cache_lookup"] == [
            "bypass",
            "bypass",
        ]
        assert len([row for row in rows if row.status == "cache_store"]) == 2
        client.get_quotes(["AAPL", "MSFT", "AAPL"])
        stats = client.audit_stats()
        assert stats.completed_requests == stats.logical_requests == 2
        assert stats.cache_hits == 2
        assert stats.cache_hit_rate == 0.5


def test_failed_batch_has_error_completion(tmp_path: Path) -> None:
    with OneFinanceClient(
        providers=[], cache_dir=tmp_path / "cache", audit_log_path=tmp_path / "audit.jsonl"
    ) as client:
        result = client.get_quotes(["AAPL"])
        assert isinstance(result[0], FinanceError)
        assert client.audit_log.query(status="request_complete")[0].outcome == "error"


# -----------------------------------------------------------------------
# Symbol search, fund holdings, rating changes, analyst augmentation
# -----------------------------------------------------------------------


class _DiscoveryProvider(BaseProvider):
    """Configurable provider for the discovery endpoints."""

    def __init__(
        self,
        name: str,
        *,
        matches: list[str] | None = None,
        changes: list[date] | None = None,
        ratings: bool = True,
    ) -> None:
        self.name = name
        self._matches = matches or []
        self._changes = changes or []
        self._ratings = ratings
        self.calls: dict[str, int] = {}

    def _track(self, endpoint: str) -> None:
        self.calls[endpoint] = self.calls.get(endpoint, 0) + 1

    def search_symbols(self, query: str, limit: int = 10) -> list[SymbolMatch]:
        self._track("symbol_search")
        return [SymbolMatch(symbol=s, source=self.name, fetched_at=NOW) for s in self._matches]

    def get_fund_holdings(self, symbol: str) -> list[FundHolding]:
        self._track("fund_holdings")
        return [
            FundHolding(
                fund_symbol=symbol, symbol="AAPL", weight_pct=8.1, source=self.name, fetched_at=NOW
            )
        ]

    def get_rating_changes(self, symbol: str) -> list[RatingChange]:
        self._track("rating_changes")
        return [
            RatingChange(symbol=symbol, date=d, firm="Firm", source=self.name, fetched_at=NOW)
            for d in self._changes
        ]

    def get_analyst_data(self, symbol: str) -> AnalystData:
        self._track("analyst_data")
        counts: dict[str, Any] = (
            {"rating_buy": 20, "rating_hold": 12, "rating_sell": 3, "rating_strong_buy": 6}
            if self._ratings
            else {}
        )
        return AnalystData(
            symbol=symbol, target_mean=300.0, source=self.name, fetched_at=NOW, **counts
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


def _discovery_client(
    tmp_path: Path, providers: list[_DiscoveryProvider], endpoint: str
) -> OneFinanceClient:
    return OneFinanceClient(
        providers=list[BaseProvider](providers),
        config=OneFinanceConfig(tiers={endpoint: [p.name for p in providers]}, fallback_order=[]),
        cache_dir=tmp_path / "cache",
        audit=False,
    )


class TestSearchSymbols:
    def test_empty_provider_falls_through(self, tmp_path: Path) -> None:
        empty = _DiscoveryProvider("empty")
        good = _DiscoveryProvider("good", matches=["AAPL", "APLE"])
        c = _discovery_client(tmp_path, [empty, good], "symbol_search")
        try:
            results = c.search_symbols("apple")
        finally:
            c.close()
        assert empty.calls["symbol_search"] == 1
        assert [r.symbol for r in results] == ["AAPL", "APLE"]
        assert results[0].source == "good"

    def test_limit_and_query_normalisation_share_cache(self, tmp_path: Path) -> None:
        good = _DiscoveryProvider("good", matches=["AAPL", "APLE", "APC.DE"])
        c = _discovery_client(tmp_path, [good], "symbol_search")
        try:
            assert [r.symbol for r in c.search_symbols("Apple ", limit=1)] == ["AAPL"]
            assert len(c.search_symbols("apple", limit=10)) == 3
        finally:
            c.close()
        assert good.calls["symbol_search"] == 1

    def test_blank_query_rejected(self, tmp_path: Path) -> None:
        c = _discovery_client(tmp_path, [_DiscoveryProvider("good")], "symbol_search")
        try:
            with pytest.raises(InvalidArgumentError):
                c.search_symbols("   ")
        finally:
            c.close()


class TestFundHoldings:
    def test_returns_holdings(self, tmp_path: Path) -> None:
        c = _discovery_client(tmp_path, [_DiscoveryProvider("good")], "fund_holdings")
        try:
            holdings = c.get_fund_holdings("spy")
        finally:
            c.close()
        assert holdings[0].fund_symbol == "SPY"
        assert holdings[0].weight_pct == 8.1


class TestRatingChanges:
    def test_newest_first_and_empty_falls_through(self, tmp_path: Path) -> None:
        empty = _DiscoveryProvider("empty")
        good = _DiscoveryProvider("good", changes=[date(2026, 1, 5), date(2026, 3, 1)])
        c = _discovery_client(tmp_path, [empty, good], "rating_changes")
        try:
            changes = c.get_rating_changes("AAPL")
        finally:
            c.close()
        assert [ch.date for ch in changes] == [date(2026, 3, 1), date(2026, 1, 5)]
        assert changes[0].source == "good"

    def test_forced_empty_provider_returns_empty(self, tmp_path: Path) -> None:
        c = _discovery_client(tmp_path, [_DiscoveryProvider("empty")], "rating_changes")
        try:
            assert c.get_rating_changes("AAPL", provider="empty") == []
        finally:
            c.close()


class TestAnalystRatingAugment:
    def test_missing_rating_counts_filled_from_next_provider(self, tmp_path: Path) -> None:
        targets_only = _DiscoveryProvider("targets", ratings=False)
        with_ratings = _DiscoveryProvider("ratings")
        c = _discovery_client(tmp_path, [targets_only, with_ratings], "analyst_data")
        try:
            data = c.get_analyst_data("AAPL", no_cache=True)
        finally:
            c.close()
        assert data.target_mean == 300.0
        assert (data.rating_buy, data.rating_hold, data.rating_strong_buy) == (20, 12, 6)
        assert data.source == "targets+ratings"


class _ReferenceProvider(BaseProvider):
    """Provider for filings, IPO/split calendars, market status, and industries."""

    def __init__(self, name: str = "ref", *, filings: bool = True) -> None:
        self.name = name
        self._filings = filings
        self.calls: dict[str, list[Any]] = {}

    def _track(self, endpoint: str, arg: Any) -> None:
        self.calls.setdefault(endpoint, []).append(arg)

    def get_sec_filings(self, symbol: str) -> list[SecFiling]:
        self._track("sec_filings", symbol)
        if not self._filings:
            return []
        rows = [("10-Q", date(2026, 8, 1)), ("10-K", date(2026, 11, 3)), ("4", date(2026, 12, 3))]
        return [
            SecFiling(symbol=symbol, filing_date=d, form_type=f, source=self.name, fetched_at=NOW)
            for f, d in rows
        ]

    def get_ipo_calendar(self, start: date, end: date) -> list[IpoCalendarEntry]:
        self._track("ipo_calendar", (start, end))
        return [IpoCalendarEntry(company="NewCo", ipo_date=start, source=self.name, fetched_at=NOW)]

    def get_splits_calendar(self, start: date, end: date) -> list[SplitCalendarEntry]:
        self._track("splits_calendar", (start, end))
        return [
            SplitCalendarEntry(
                symbol=s, split_date=start, split_ratio=r, source=self.name, fetched_at=NOW
            )
            for s, r in (("AAA", 2.0), ("BBB", 0.5))
        ]

    def get_market_status(self, market: str) -> MarketStatus:
        self._track("market_status", market)
        return MarketStatus(market=market, is_open=True, source=self.name, fetched_at=NOW)

    def get_industry_overview(self, industry: str) -> SectorInfo:
        self._track("industry_overview", industry)
        return SectorInfo(name=industry, source=self.name, fetched_at=NOW)

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


def _reference_client(
    tmp_path: Path, providers: list[_ReferenceProvider], endpoint: str
) -> OneFinanceClient:
    return OneFinanceClient(
        providers=list[BaseProvider](providers),
        config=OneFinanceConfig(tiers={endpoint: [p.name for p in providers]}, fallback_order=[]),
        cache_dir=tmp_path / "cache",
        audit=False,
    )


class TestSecFilings:
    def test_sorted_filtered_and_limited_from_one_fetch(self, tmp_path: Path) -> None:
        ref = _ReferenceProvider()
        c = _reference_client(tmp_path, [ref], "sec_filings")
        try:
            newest = c.get_sec_filings("aapl")
            annual = c.get_sec_filings("AAPL", form="10-k")
            mixed = c.get_sec_filings("AAPL", form="10-q, 10-K", limit=1)
            assert mixed == annual
            with pytest.raises(InvalidArgumentError):
                c.get_sec_filings("AAPL", form="10-K,")
            latest = c.get_sec_filings("AAPL", limit=1)
        finally:
            c.close()
        assert [f.form_type for f in newest] == ["4", "10-K", "10-Q"]
        assert [f.form_type for f in annual] == ["10-K"]
        assert [f.form_type for f in latest] == ["4"]
        assert ref.calls["sec_filings"] == ["AAPL"]

    def test_empty_provider_falls_through(self, tmp_path: Path) -> None:
        empty = _ReferenceProvider("empty", filings=False)
        good = _ReferenceProvider("good")
        c = _reference_client(tmp_path, [empty, good], "sec_filings")
        try:
            filings = c.get_sec_filings("AAPL")
        finally:
            c.close()
        assert filings[0].source == "good"


class TestIpoAndSplitCalendars:
    def test_ipo_subrange_reuses_cached_range(self, tmp_path: Path) -> None:
        ref = _ReferenceProvider()
        c = _reference_client(tmp_path, [ref], "ipo_calendar")
        try:
            c.get_ipo_calendar("2026-12-01", "2026-12-31")
            sub = c.get_ipo_calendar("2026-12-01", "2026-12-10")
        finally:
            c.close()
        assert len(ref.calls["ipo_calendar"]) == 1
        assert sub[0].ipo_date == date(2026, 12, 1)

    def test_splits_symbol_filter(self, tmp_path: Path) -> None:
        c = _reference_client(tmp_path, [_ReferenceProvider()], "splits_calendar")
        try:
            splits = c.get_splits_calendar("2026-12-01", "2026-12-07", symbol="bbb")
        finally:
            c.close()
        assert [(s.symbol, s.split_ratio) for s in splits] == [("BBB", 0.5)]


class TestMarketStatusAndIndustry:
    def test_market_key_normalised(self, tmp_path: Path) -> None:
        ref = _ReferenceProvider()
        c = _reference_client(tmp_path, [ref], "market_status")
        try:
            assert c.get_market_status(" us ").is_open is True
            c.get_market_status("US")
            with pytest.raises(InvalidArgumentError):
                c.get_market_status("  ")
        finally:
            c.close()
        assert ref.calls["market_status"] == ["US"]

    def test_industry_key_normalised(self, tmp_path: Path) -> None:
        ref = _ReferenceProvider()
        c = _reference_client(tmp_path, [ref], "industry_overview")
        try:
            c.get_industry_overview("Consumer Electronics")
            c.get_industry_overview("consumer-electronics")
        finally:
            c.close()
        assert ref.calls["industry_overview"] == ["consumer-electronics"]


_ARCHIVE = "https://www.sec.gov/Archives/edgar/data/320193/{acc}/doc.htm"
_TEN_K_TEXT = (
    "Item 1A. Risk Factors\n0\n1\n2\n" + "line\n" * 30 + "Item 1B. Unresolved\nnone\n"
    "Item 7. Management's Discussion\nGrowth."
)


class _FilingTextProvider(BaseProvider):
    name = "edgar"

    def __init__(self) -> None:
        self.text_calls = 0

    def get_sec_filings(self, symbol: str) -> list[SecFiling]:
        rows = [
            ("000032019325000010", date(2025, 11, 1)),
            ("000032019326000026", date(2026, 11, 3)),
        ]
        return [
            SecFiling(
                symbol=symbol,
                filing_date=d,
                form_type="10-K",
                url=_ARCHIVE.format(acc=acc),
                accession=f"{acc[:10]}-{acc[10:12]}-{acc[12:]}",
                cik="0000320193",
                source=self.name,
                fetched_at=NOW,
            )
            for acc, d in rows
        ]

    def get_sec_filing_text(self, filing: SecFiling) -> SecFilingDocument:
        self.text_calls += 1
        return SecFilingDocument(
            symbol=filing.symbol,
            form_type=filing.form_type,
            filing_date=filing.filing_date,
            url=filing.url or "",
            text=_TEN_K_TEXT,
            source=self.name,
            fetched_at=NOW,
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class TestSecFilingSection:
    @pytest.fixture
    def setup(self, tmp_path: Path) -> Generator[tuple[OneFinanceClient, _FilingTextProvider]]:
        provider = _FilingTextProvider()
        client = OneFinanceClient(
            providers=[provider],
            config=OneFinanceConfig(
                tiers={"sec_filings": ["edgar"], "sec_filing_text": ["edgar"]}, fallback_order=[]
            ),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        yield client, provider
        client.close()

    def test_newest_filing_section_and_document_cache(
        self, setup: tuple[OneFinanceClient, _FilingTextProvider]
    ) -> None:
        client, provider = setup
        risk = client.get_sec_filing_section("aapl", "risk_factors")
        mda = client.get_sec_filing_section("AAPL", "mda")
        assert risk.accession == "0000320193-26-000026"
        assert risk.filing_date == date(2026, 11, 3)
        assert risk.title == "Item 1A. Risk Factors"
        assert "Unresolved" not in risk.text and risk.next_offset is None
        assert mda.text.endswith("Growth.")
        tables = client.get_filing_tables("AAPL", form="10-K,10-Q", scope="text", query="Growth")
        assert tables.filings[0].form_type == "10-K" and tables.total_matches
        assert provider.text_calls == 1
        diff = client.get_filing_diff("AAPL")
        assert diff.before.cik == risk.cik == "0000320193"
        assert provider.text_calls == 2  # only the earlier document was missing

    def test_older_filing_by_accession(
        self, setup: tuple[OneFinanceClient, _FilingTextProvider]
    ) -> None:
        client, _ = setup
        result = client.get_sec_filing_section("AAPL", "mda", accession="000032019325000010")
        assert result.accession == "0000320193-25-000010"
        assert result.filing_date == date(2025, 11, 1)

    def test_pages_cover_the_section_exactly(
        self, setup: tuple[OneFinanceClient, _FilingTextProvider]
    ) -> None:
        client, _ = setup
        full = client.get_sec_filing_section("AAPL", "risk_factors")
        pages: list[tuple[int, int | None]] = []
        offset: int | None = 0
        while offset is not None:
            page = client.get_sec_filing_section(
                "AAPL", "risk_factors", offset=offset, max_chars=40
            )
            assert page.total_chars == full.total_chars
            pages.append((offset, page.next_offset))
            offset = page.next_offset
        assert len(pages) > 1
        assert all(nxt is None or nxt - start <= 40 for start, nxt in pages)

    def test_unknown_section_and_missing_heading(
        self, setup: tuple[OneFinanceClient, _FilingTextProvider]
    ) -> None:
        client, _ = setup
        with pytest.raises(InvalidArgumentError, match="Allowed"):
            client.get_sec_filing_section("AAPL", "bogus")
        with pytest.raises(InsufficientDataError, match="section='full'"):
            client.get_sec_filing_section("AAPL", "business")


class _FlakyCalendarProvider(BaseProvider):
    """Answers the first calendar call with no rows, later calls with one row."""

    name = "cal"

    def __init__(self) -> None:
        self.calendar_calls = 0

    def get_earnings_calendar(
        self, start: date | None = None, end: date | None = None
    ) -> list[EarningsCalendarEntry]:
        self.calendar_calls += 1
        if self.calendar_calls == 1:
            return []
        return [
            EarningsCalendarEntry(
                symbol="AAPL", report_date=date(2027, 1, 28), source=self.name, fetched_at=NOW
            )
        ]

    def get_next_earnings(self, symbol: str) -> EarningsCalendarEntry:
        return EarningsCalendarEntry(
            symbol=symbol, report_date=date(2027, 1, 28), source=self.name, fetched_at=NOW
        )

    def is_rate_limited(self, response: Any) -> bool:
        return False

    def cooldown_for(self, response: Any) -> float:
        return 0.0


class TestEarningsCalendarCoverage:
    @pytest.fixture
    def setup(self, tmp_path: Path) -> Generator[tuple[OneFinanceClient, _FlakyCalendarProvider]]:
        provider = _FlakyCalendarProvider()
        client = OneFinanceClient(
            providers=[provider],
            config=OneFinanceConfig(
                tiers={"earnings_calendar": ["cal"], "next_earnings": ["cal"]}, fallback_order=[]
            ),
            cache_dir=tmp_path / "cache",
            audit=False,
        )
        yield client, provider
        client.close()

    def test_empty_wide_range_does_not_answer_narrower_range(
        self, setup: tuple[OneFinanceClient, _FlakyCalendarProvider]
    ) -> None:
        client, provider = setup
        assert client.get_earnings_calendar(date(2027, 1, 1), date(2027, 12, 31)) == []
        narrow = client.get_earnings_calendar(date(2027, 1, 1), date(2027, 3, 31))
        assert [e.symbol for e in narrow] == ["AAPL"]
        assert provider.calendar_calls == 2

    def test_non_empty_wide_range_still_covers_narrower_range(
        self, setup: tuple[OneFinanceClient, _FlakyCalendarProvider]
    ) -> None:
        client, provider = setup
        client.get_earnings_calendar(date(2027, 1, 1), date(2027, 1, 2))  # the empty answer
        wide = client.get_earnings_calendar(date(2027, 1, 1), date(2027, 12, 31))
        narrow = client.get_earnings_calendar(date(2027, 1, 15), date(2027, 2, 15))
        assert [e.report_date for e in wide] == [e.report_date for e in narrow]
        assert provider.calendar_calls == 2

    def test_next_earnings_per_symbol(
        self, setup: tuple[OneFinanceClient, _FlakyCalendarProvider]
    ) -> None:
        client, provider = setup
        entry = client.get_next_earnings("aapl")
        assert (entry.symbol, entry.report_date) == ("AAPL", date(2027, 1, 28))
        assert provider.calendar_calls == 0  # no market-wide calendar scan


def test_batch_workers_report_cache_activity(tmp_path: Path) -> None:
    from onefinance.audit._capture import capture_cache_activity, observe_cache_activity

    client = OneFinanceClient(providers=[], cache_dir=tmp_path / "cache", audit=False)

    def fetch(symbol: str) -> str:
        observe_cache_activity(f"req-{symbol}", "quote", "cache_hit", None)
        return symbol

    try:
        with capture_cache_activity() as activity:
            client.batch(fetch, ["AAPL", "MSFT", "NVDA"])
    finally:
        client.close()
    assert len(activity.metadata["cache_requests"]) == 3


@pytest.mark.parametrize("placeholder", [False, True])
def test_empty_earnings_and_estimates_fallback(tmp_path: Path, placeholder: bool) -> None:
    class Empty(_FakeProvider):
        name = "empty"

        def get_earnings(self, symbol: str) -> list[EarningsRecord]:
            if symbol == "DATES":
                return [
                    EarningsRecord(
                        symbol=symbol,
                        period="unknown",
                        report_date=NOW.date(),
                        source=self.name,
                        fetched_at=NOW,
                    )
                ]
            return (
                [
                    EarningsRecord(
                        symbol=symbol,
                        period="FY",
                        fiscal_date=NOW.date(),
                        source=self.name,
                        fetched_at=NOW,
                    )
                ]
                if placeholder
                else []
            )

        def get_forward_estimates(self, symbol: str) -> list[ForwardEstimates]:
            return (
                [ForwardEstimates(symbol=symbol, period="FY", source=self.name, fetched_at=NOW)]
                if placeholder
                else []
            )

    order = ["empty", "fake"]
    tier = {"default": order, "fresh": order}
    good = _FakeProvider()
    c = OneFinanceClient(
        providers=[Empty(), good],
        config=OneFinanceConfig(
            tiers={"earnings": tier, "forward_estimates": order}, fallback_order=[]
        ),
        cache_dir=tmp_path / "cache",
        audit=False,
    )
    try:
        assert c.get_earnings("TEST", provider="empty") == []
        assert c.get_forward_estimates("TEST", provider="empty") == []
        assert c.get_earnings("TEST")[0].eps_actual == 0
        assert c.get_forward_estimates("TEST")[0].eps_estimate == 0
        assert c.get_earnings("DATES")[0].report_date == NOW.date()
        assert c.get_earnings("TEST", provider="empty") == []
        assert c.get_forward_estimates("TEST", provider="empty") == []
        assert c.get_earnings("TEST")[0].source == "fake"
        assert c.get_forward_estimates("TEST")[0].source == "fake"
        assert good.call_count == {"earnings": 1, "forward_estimates": 1}
    finally:
        c.close()

    c = OneFinanceClient(
        providers=[Empty()], fallback_order=["empty"], cache_dir=tmp_path / "none", audit=False
    )
    try:
        for fetch in (c.get_earnings, c.get_forward_estimates):
            with pytest.raises(AllProvidersFailedError) as caught:
                fetch("TEST")
            assert caught.value.failures[0][1].code == "DATA_NOT_FOUND"
    finally:
        c.close()
