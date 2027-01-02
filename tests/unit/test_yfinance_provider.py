"""Unit tests for YFinanceProvider with mocked yfinance responses.

These tests mock ``yf.Ticker`` so they don't hit the network.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import pandas as pd  # type: ignore[import-untyped]
import pytest

from onefinance.core.errors import NotSupportedError, ProviderError
from onefinance.core.models import (
    AnalystData,
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    FundHolding,
    IncomeStatement,
    InstitutionalHolder,
    IpoCalendarEntry,
    MarketStatus,
    NewsArticle,
    OptionChain,
    PriceBar,
    Quote,
    RatingChange,
    SecFiling,
    SectorInfo,
    SplitCalendarEntry,
    SymbolMatch,
)
from onefinance.indicators.core import price_metadata
from onefinance.providers.yfinance_provider import YFinanceProvider


@pytest.fixture
def provider() -> YFinanceProvider:
    return YFinanceProvider(timeout=5)


# -----------------------------------------------------------------------
# get_price_history
# -----------------------------------------------------------------------


class TestGetPriceHistory:
    @pytest.mark.parametrize(
        ("start", "end", "yahoo_end"),
        [
            (date(2026, 9, 21), date(2026, 9, 21), "2026-09-22"),
            (date(2026, 9, 18), date(2026, 9, 21), "2026-09-22"),
            (date(2026, 9, 18), date(2026, 9, 20), "2026-09-21"),
            (date(2024, 2, 28), date(2024, 2, 29), "2024-03-01"),
        ],
    )
    def test_inclusive_end_with_exclusive_yahoo(
        self, provider: YFinanceProvider, start: date, end: date, yahoo_end: str
    ) -> None:
        ticker = MagicMock()

        def history(**kwargs: Any) -> pd.DataFrame:
            # Emulate Yahoo's actual end boundary instead of returning fixed
            # rows that would hide an off-by-one request.
            index = pd.date_range(kwargs["start"], kwargs["end"], inclusive="left")
            return pd.DataFrame(
                {"Open": 1, "High": 2, "Low": 1, "Close": 2, "Volume": 100}, index=index
            )

        ticker.history.side_effect = history
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
            bars = provider.get_price_history("QQQ", start, end)
        assert ticker.history.call_args.kwargs["end"] == yahoo_end
        assert bars[0].date == start
        assert bars[-1].date == end

    def test_returns_price_bars(self, provider: YFinanceProvider) -> None:
        """Normal case: yfinance returns a DataFrame with OHLCV data."""
        index = pd.DatetimeIndex(
            [datetime(2024, 1, 2), datetime(2024, 1, 3)],
            name="Date",
        )
        df = pd.DataFrame(
            {
                "Open": [185.0, 186.0],
                "High": [186.5, 187.0],
                "Low": [184.0, 185.5],
                "Close": [185.64, 186.80],
                "Volume": [50_000_000, 45_000_000],
                "Dividends": [0.0, 0.25],
            },
            index=index,
        )

        mock_ticker = MagicMock()
        mock_ticker.history.return_value = df

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 4))

        assert len(bars) == 2
        assert all(isinstance(b, PriceBar) for b in bars)
        assert bars[0].symbol == "AAPL"
        assert [b.cash_dividend for b in bars] == [0.0, 0.25]
        assert bars[0].open == 185.0
        assert bars[0].close == 185.64
        assert bars[0].volume == 50_000_000
        assert bars[0].source == "yfinance"
        assert bars[0].fetched_at.tzinfo is not None  # UTC

    def test_history_requests_unadjusted_close(self, provider: YFinanceProvider) -> None:
        """Keep Close comparable to live quote price; expose adjusted price separately."""
        index = pd.DatetimeIndex([datetime(2024, 1, 2)], name="Date")
        df = pd.DataFrame(
            {
                "Open": [1200.0],
                "High": [1225.0],
                "Low": [1190.0],
                "Close": [1210.0],
                "Adj Close": [1080.0],
                "Volume": [1_000_000],
            },
            index=index,
        )

        mock_ticker = MagicMock()
        mock_ticker.history.return_value = df
        mock_ticker.history_metadata = {
            "symbol": "285A.T",
            "exchangeName": "JPX",
            "currency": "JPY",
            "exchangeTimezoneName": "Asia/Tokyo",
        }

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            bars = provider.get_price_history("285A.T", date(2024, 1, 2), date(2024, 1, 3))

        mock_ticker.history.assert_called_once()
        assert mock_ticker.history.call_args.kwargs["auto_adjust"] is False
        assert bars[0].close == 1210.0
        assert bars[0].adj_close == 1080.0
        assert bars[0].adj_close_basis == "split_dividend"
        assert bars[0].provider_symbol == "285A.T" and bars[0].quote_unit == "JPY"
        assert bars[0].exchange == "JPX" and bars[0].exchange_timezone == "Asia/Tokyo"

    def test_empty_dataframe_during_sessions_is_unavailable(
        self, provider: YFinanceProvider
    ) -> None:
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = pd.DataFrame()

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as error:
                provider.get_price_history("INVALID", date(2024, 1, 1), date(2024, 1, 2))
            assert error.value.code == "DATA_NOT_FOUND"
            assert provider.get_price_history("AAPL", date(2024, 1, 6), date(2024, 1, 7)) == []

    def test_none_dataframe_during_sessions_is_unavailable(
        self, provider: YFinanceProvider
    ) -> None:
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = None

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as error:
                provider.get_price_history("INVALID", date(2024, 1, 1), date(2024, 1, 2))
            assert error.value.code == "DATA_NOT_FOUND"
            assert provider.get_price_history("AAPL", date(2024, 1, 6), date(2024, 1, 7)) == []

    def test_network_error_raises_provider_error(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.history.side_effect = ConnectionError("network down")

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_price_history("AAPL", date(2024, 1, 1), date(2024, 1, 2))
            assert exc_info.value.code == "NETWORK_ERROR"
            assert exc_info.value.retry_safe is True

    def test_adj_close_fallback_to_close(self, provider: YFinanceProvider) -> None:
        """When 'Adj Close' is missing, fall back to 'Close'."""
        index = pd.DatetimeIndex([datetime(2024, 1, 2)], name="Date")
        df = pd.DataFrame(
            {
                "Open": [185.0],
                "High": [186.5],
                "Low": [184.0],
                "Close": [185.64],
                "Volume": [50_000_000],
                # No "Adj Close" column
            },
            index=index,
        )

        mock_ticker = MagicMock()
        mock_ticker.history.return_value = df

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))

        assert len(bars) == 1
        assert bars[0].adj_close_basis == "close_fallback"
        assert bars[0].adj_close == 185.64  # fell back to Close

    def test_symbol_uppercased(self, provider: YFinanceProvider) -> None:
        index = pd.DatetimeIndex([datetime(2024, 1, 2)], name="Date")
        df = pd.DataFrame(
            {
                "Open": [185.0],
                "High": [186.5],
                "Low": [184.0],
                "Close": [185.64],
                "Volume": [50_000_000],
            },
            index=index,
        )

        mock_ticker = MagicMock()
        mock_ticker.history.return_value = df

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))

        assert bars[0].symbol == "AAPL"


# -----------------------------------------------------------------------
# get_info
# -----------------------------------------------------------------------


class TestGetInfo:
    def test_returns_company_info(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "longName": "Apple Inc.",
            "exchange": "NMS",
            "sector": "Technology",
            "industry": "Consumer Electronics",
            "country": "United States",
            "marketCap": 3_000_000_000_000,
            "longBusinessSummary": "Apple designs, manufactures...",
            "website": "https://apple.com",
            "fullTimeEmployees": 164_000,
            "currency": "USD",
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            info = provider.get_info("AAPL")

        assert isinstance(info, CompanyInfo)
        assert info.symbol == "AAPL"
        assert info.name == "Apple Inc."
        assert info.sector == "Technology"
        assert info.market_cap == 3_000_000_000_000.0
        assert info.employees == 164_000
        assert info.currency == "USD"
        assert info.source == "yfinance"

    def test_minimal_info(self, provider: YFinanceProvider) -> None:
        """yfinance sometimes returns very sparse info dicts."""
        mock_info = {
            "quoteType": "EQUITY",
            "shortName": "Apple",
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            info = provider.get_info("AAPL")

        assert info.name == "Apple"
        assert info.sector is None
        assert info.market_cap is None

    def test_empty_info_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = {}

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_info("INVALID")
            assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_none_info_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = None

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_info("INVALID")
            assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_network_error(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).info = property(
            lambda self: (_ for _ in ()).throw(ConnectionError("fail"))
        )

        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_info("AAPL")
            assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# Rate-limit detection
# -----------------------------------------------------------------------


class TestRateLimitDetection:
    def test_none_response_is_rate_limited(self, provider: YFinanceProvider) -> None:
        assert provider.is_rate_limited(None) is True

    def test_normal_response_not_rate_limited(self, provider: YFinanceProvider) -> None:
        assert provider.is_rate_limited("some data") is False

    def test_rate_limit_exception(self, provider: YFinanceProvider) -> None:
        exc = Exception("Too many requests, rate limited")
        assert provider.is_rate_limited(exc) is True

    def test_429_exception(self, provider: YFinanceProvider) -> None:
        exc = Exception("HTTP 429 error")
        assert provider.is_rate_limited(exc) is True

    def test_cooldown_is_5_minutes(self, provider: YFinanceProvider) -> None:
        assert provider.cooldown_for(None) == 300.0


# -----------------------------------------------------------------------
# Capability discovery
# -----------------------------------------------------------------------


class TestYFinanceCapabilities:
    def test_supports_price_history(self, provider: YFinanceProvider) -> None:
        assert provider.supports("price_history") is True

    def test_supports_info(self, provider: YFinanceProvider) -> None:
        assert provider.supports("info") is True

    def test_supports_ratios(self, provider: YFinanceProvider) -> None:
        assert provider.supports("ratios") is True

    def test_supports_earnings(self, provider: YFinanceProvider) -> None:
        assert provider.supports("earnings") is True

    def test_supports_insider_trades(self, provider: YFinanceProvider) -> None:
        assert provider.supports("insider_trades") is True

    def test_supported_endpoints(self, provider: YFinanceProvider) -> None:
        endpoints = provider.supported_endpoints
        assert "price_history" in endpoints
        assert "info" in endpoints
        assert "ratios" in endpoints
        assert "earnings" in endpoints
        assert "insider_trades" in endpoints
        assert "screen_stocks" in endpoints
        assert "earnings_calendar" in endpoints
        assert "symbol_search" in endpoints
        assert "fund_holdings" in endpoints
        assert "rating_changes" in endpoints


# -----------------------------------------------------------------------
# get_price_history — bad bar skipping
# -----------------------------------------------------------------------


class TestGetPriceHistoryBadBar:
    @staticmethod
    def _history(rows: dict[datetime, tuple[Any, ...]]) -> pd.DataFrame:
        index = pd.DatetimeIndex(list(rows), name="Date")
        columns = ("Open", "High", "Low", "Close", "Volume")
        return pd.DataFrame(
            {name: [row[i] for row in rows.values()] for i, name in enumerate(columns)},
            index=index,
        )

    def _fetch(self, provider: YFinanceProvider, df: pd.DataFrame, end: date) -> list[PriceBar]:
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            return provider.get_price_history("^VIX", date(2025, 12, 23), end)

    def test_drops_empty_placeholder_on_exchange_holiday(self, provider: YFinanceProvider) -> None:
        nan = float("nan")
        df = self._history(
            {
                datetime(2025, 12, 24): (14.09, 14.16, 13.38, 13.47, 0),
                datetime(2025, 12, 25): (nan, nan, nan, nan, 0),
                datetime(2025, 12, 26): (14.12, 14.29, 13.52, 13.6, 0),
            }
        )
        bars = self._fetch(provider, df, date(2025, 12, 26))
        assert [bar.date for bar in bars] == [date(2025, 12, 24), date(2025, 12, 26)]
        assert price_metadata(bars)["data_quality"] == "complete"

    def test_skips_invalid_trading_day_bar_and_reports_gap(
        self, provider: YFinanceProvider
    ) -> None:
        df = self._history(
            {
                datetime(2025, 12, 23): (14.09, 14.45, 13.64, 14.0, 0),
                datetime(2025, 12, 24): (None, None, None, "bad", "bad"),
                datetime(2025, 12, 26): (14.12, 14.29, 13.52, 13.6, 0),
            }
        )
        bars = self._fetch(provider, df, date(2025, 12, 26))
        assert [bar.date for bar in bars] == [date(2025, 12, 23), date(2025, 12, 26)]
        metadata = price_metadata(bars)
        assert metadata["missing_sessions"] == ["2025-12-24"]
        assert metadata["data_quality"] == "partial"

    def test_missing_last_close_is_logged(
        self, provider: YFinanceProvider, caplog: pytest.LogCaptureFixture
    ) -> None:
        df = self._history(
            {
                datetime(2025, 12, 23): (140, 142, 139, 141, 100),
                datetime(2025, 12, 24): (140, 141, 135, float("nan"), 200),
            }
        )
        df["Adj Close"] = df["Close"]
        rows = self._fetch(provider, df, date(2025, 12, 24))
        assert [r.date for r in rows] == [date(2025, 12, 23)]
        assert "2025-12-24 (invalid: Close, Adj Close)" in caplog.text

    def test_fails_when_no_valid_bar_remains(self, provider: YFinanceProvider) -> None:
        df = self._history({datetime(2025, 12, 23): (None, None, None, "bad", "bad")})
        with pytest.raises(ProviderError) as err:
            self._fetch(provider, df, date(2025, 12, 23))
        assert err.value.code == "INVALID_PRICE_BAR"


# -----------------------------------------------------------------------
# get_quote
# -----------------------------------------------------------------------


class TestGetQuote:
    def test_returns_quote(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "currentPrice": 185.64,
            "bid": 185.60,
            "exDividendDate": 1799193600,
            "ask": 185.68,
            "volume": 52_000_000,
            "marketCap": 2_900_000_000_000,
            "previousClose": 183.00,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert isinstance(q, Quote)
        assert q.symbol == "AAPL"
        assert q.price == 185.64
        assert q.bid == 185.60
        assert q.ex_dividend_date == date(2027, 1, 6)
        assert q.ask == 185.68
        assert q.volume == 52_000_000
        assert q.market_cap == 2_900_000_000_000.0
        assert q.source == "yfinance"
        assert q.prev_close == 183.00
        assert q.change_pct == pytest.approx((185.64 - 183.00) / 183.00 * 100, rel=1e-4)

    def _quote(self, provider: YFinanceProvider, symbol: str, info: dict[str, Any]) -> Quote:
        mock_ticker = MagicMock()
        mock_ticker.info = info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            return provider.get_quote(symbol)

    def test_extended_session_stays_apart_from_regular_price(
        self, provider: YFinanceProvider
    ) -> None:
        q = self._quote(
            provider,
            "AAPL",
            {
                "quoteType": "EQUITY",
                "marketState": "POST",
                "regularMarketPrice": 332.67,
                "postMarketPrice": 333.03,
                "postMarketTime": 1_797_296_369,
                "exchangeTimezoneName": "America/New_York",
                "exchangeDataDelayedBy": 0,
                "volume": 1,
            },
        )
        assert q.price == 332.67
        assert (q.market_state, q.post_market_price) == ("POST", 333.03)
        assert q.post_market_time == datetime.fromtimestamp(1_797_296_369, tz=UTC)
        assert q.pre_market_price is None and q.contract_expiry is None

    def test_futures_quote_keeps_raw_contract_fields(self, provider: YFinanceProvider) -> None:
        q = self._quote(
            provider,
            "NQ=F",
            {
                "quoteType": "FUTURE",
                "regularMarketPrice": 26430.25,
                "expireDate": 1_797_552_000,
                "underlyingSymbol": "NQH27.CME",
                "exchangeDataDelayedBy": 10,
                "volume": 1,
            },
        )
        assert q.symbol == "NQ=F"
        assert q.quote_type == "FUTURE"
        assert q.contract_expiry == date(2026, 12, 18)
        assert q.underlying_contract == "NQH27.CME"
        assert q.data_delay_minutes == 10

    def test_timestamp_is_exchange_last_trade_time(self, provider: YFinanceProvider) -> None:
        """Yahoo's regularMarketTime, not the fetch time — staleness must show."""
        mock_info = {
            "quoteType": "EQUITY",
            "regularMarketPrice": 308.91,
            "regularMarketVolume": 132_489_137,
            "regularMarketTime": 1785528001,  # 2026-07-31T20:00:01Z (Fri 16:00 ET close)
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert q.timestamp == datetime(2026, 7, 31, 20, 0, 1, tzinfo=UTC)
        assert q.timestamp != q.fetched_at

    def test_timestamp_falls_back_to_now_without_market_time(
        self, provider: YFinanceProvider
    ) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "regularMarketPrice": 184.00,
            "regularMarketVolume": 40_000_000,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert q.timestamp == q.fetched_at

    def test_timestamp_ignores_unusable_market_time(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "regularMarketPrice": 184.00,
            "regularMarketVolume": 40_000_000,
            "regularMarketTime": 0,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert q.timestamp == q.fetched_at

    def test_falls_back_to_regular_market_previous_close(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "regularMarketPrice": 184.00,
            "regularMarketVolume": 40_000_000,
            "regularMarketPreviousClose": 180.00,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert q.prev_close == 180.00

    def test_falls_back_to_regular_market_price(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "quoteType": "EQUITY",
            "regularMarketPrice": 184.00,
            "regularMarketVolume": 40_000_000,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            q = provider.get_quote("AAPL")
        assert q.price == 184.00

    def test_empty_info_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = {}
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with patch("onefinance.providers.yfinance_provider.yf.Search") as search:
                search.return_value.response = {"quotes": []}
                with pytest.raises(ProviderError) as exc_info:
                    provider.get_quote("INVALID")
        assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_none_info_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = None
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with patch("onefinance.providers.yfinance_provider.yf.Search") as search:
                search.return_value.response = {"quotes": []}
                with pytest.raises(ProviderError) as exc_info:
                    provider.get_quote("INVALID")
        assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).info = PropertyMock(side_effect=ConnectionError("network fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_quote("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_news
# -----------------------------------------------------------------------


class TestGetNews:
    _news_data = [
        {
            "title": "Apple reports record earnings",
            "publisher": "Reuters",
            "link": "https://reuters.com/apple",
            "providerPublishTime": 1704196800,
            "summary": "Apple beat estimates...",
        },
        {
            "title": "Apple launches new product",
            "publisher": "Bloomberg",
            "link": "https://bloomberg.com/apple",
            "providerPublishTime": 1704110400,
        },
    ]

    def test_returns_articles(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.news = self._news_data
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            articles = provider.get_news("AAPL")
        assert len(articles) == 2
        assert all(isinstance(a, NewsArticle) for a in articles)
        assert articles[0].title == "Apple reports record earnings"
        assert articles[0].publisher == "Reuters"
        assert articles[0].source == "yfinance"

    def test_empty_news_is_inconclusive(self, provider: YFinanceProvider) -> None:
        with (
            patch("onefinance.providers.yfinance_provider.yf.Ticker") as ticker,
            patch("onefinance.providers.yfinance_provider.yf.Search") as search,
        ):
            ticker.return_value.news = []
            search.return_value.news = []
            with pytest.raises(ProviderError) as exc:
                provider.get_news("AAPL")
            assert exc.value.code == "DATA_NOT_FOUND" and exc.value.retry_safe

    def test_limit_respected(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.news = self._news_data * 5
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            articles = provider.get_news("AAPL", limit=3)
        assert len(articles) == 3

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).news = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_news("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_corporate_actions
# -----------------------------------------------------------------------


class TestGetCorporateActions:
    def test_returns_dividends_and_splits(self, provider: YFinanceProvider) -> None:
        div_index = pd.DatetimeIndex([datetime(2024, 1, 15)], name="Date")
        divs = pd.Series([0.24], index=div_index)

        split_index = pd.DatetimeIndex([datetime(2023, 8, 25)], name="Date")
        splits = pd.Series([4.0], index=split_index)

        mock_ticker = MagicMock()
        mock_ticker.dividends = divs
        mock_ticker.splits = splits
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            actions = provider.get_corporate_actions("AAPL")
        assert len(actions) == 2
        types = {a.action_type for a in actions}
        assert "dividend" in types
        assert "split" in types

    def test_empty_dividends_and_splits(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.dividends = pd.Series([], dtype=float)
        mock_ticker.splits = pd.Series([], dtype=float)
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            actions = provider.get_corporate_actions("AAPL")
        assert actions == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).dividends = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_corporate_actions("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"

    def test_sorted_descending(self, provider: YFinanceProvider) -> None:
        div_index = pd.DatetimeIndex([datetime(2024, 1, 15), datetime(2023, 10, 15)], name="Date")
        divs = pd.Series([0.24, 0.23], index=div_index)
        mock_ticker = MagicMock()
        mock_ticker.dividends = divs
        mock_ticker.splits = pd.Series([], dtype=float)
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            actions = provider.get_corporate_actions("AAPL")
        assert actions[0].date >= actions[1].date


# -----------------------------------------------------------------------
# get_institutional_holders
# -----------------------------------------------------------------------


class TestGetInstitutionalHolders:
    def test_returns_holders(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {
                "Date Reported": pd.to_datetime(["2026-09-30", "2026-09-30"]),
                "Holder": ["Vanguard Group", "BlackRock"],
                "pctHeld": [0.078, 0.071],
                "Shares": [1_200_000_000, 1_100_000_000],
                "Value": [222_000_000_000, 203_000_000_000],
                "pctChange": [-0.0051, 0.012],
            }
        )
        mock_ticker = MagicMock()
        mock_ticker.institutional_holders = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            holders = provider.get_institutional_holders("AAPL")
        assert len(holders) == 2
        assert all(isinstance(h, InstitutionalHolder) for h in holders)
        assert holders[0].holder_name == "Vanguard Group"
        assert holders[0].source == "yfinance"
        # Yahoo gives no share-count change; pctChange is a fraction -> percent.
        assert holders[0].change is None
        assert holders[0].change_pct == pytest.approx(-0.51)

    def test_empty_dataframe_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.institutional_holders = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            holders = provider.get_institutional_holders("AAPL")
        assert holders == []

    def test_none_dataframe_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.institutional_holders = None
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            holders = provider.get_institutional_holders("AAPL")
        assert holders == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).institutional_holders = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_institutional_holders("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_analyst_data
# -----------------------------------------------------------------------


class TestGetAnalystData:
    def test_returns_analyst_data(self, provider: YFinanceProvider) -> None:
        mock_info = {
            "currency": "USD",
            "regularMarketPrice": 180.0,
            "regularMarketTime": 1735765200,
            "targetHighPrice": 220.0,
            "targetLowPrice": 160.0,
            "targetMeanPrice": 195.0,
            "targetMedianPrice": 197.0,
            "numberOfAnalystOpinions": 35,
        }
        mock_ticker = MagicMock()
        mock_ticker.info = mock_info
        mock_ticker.recommendations = pd.DataFrame(
            {
                "period": ["0m", "-1m"],
                "strongBuy": [6, 5],
                "buy": [20, 18],
                "hold": [12, 13],
                "sell": [3, 3],
                "strongSell": [3, 2],
            }
        )
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            data = provider.get_analyst_data("AAPL")
        assert isinstance(data, AnalystData)
        assert data.target_high == 220.0
        assert data.target_low == 160.0
        assert data.target_mean == 195.0
        assert data.reference_price == 180 and data.reference_unit == "USD"
        assert data.reference_at == datetime.fromtimestamp(1735765200, tz=UTC)
        assert data.target_analyst_count == 35
        assert data.source == "yfinance"
        # Counts come from the current-month row, not numberOfAnalystOpinions.
        assert (data.rating_strong_buy, data.rating_buy, data.rating_hold) == (6, 20, 12)
        assert (data.rating_sell, data.rating_strong_sell) == (3, 3)

    def test_missing_recommendations_leave_counts_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = {"targetMeanPrice": 195.0, "numberOfAnalystOpinions": 35}
        mock_ticker.recommendations = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            data = provider.get_analyst_data("AAPL")
        assert data.rating_buy is None
        assert data.target_analyst_count == 35

    def test_missing_analyst_count_stays_none(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = {"targetMeanPrice": 195.0}
        mock_ticker.recommendations = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            data = provider.get_analyst_data("AAPL")
        assert data.target_analyst_count is None

    @pytest.mark.parametrize("failed", ["info", "recommendations"])
    def test_analyst_inputs_fail_independently(
        self, provider: YFinanceProvider, failed: str
    ) -> None:
        ticker = MagicMock()
        ticker.info = {"targetMeanPrice": 210.0}
        ticker.recommendations = pd.DataFrame({"period": ["0m"], "buy": [15]})
        setattr(type(ticker), failed, PropertyMock(side_effect=ConnectionError("fail")))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
            data = provider.get_analyst_data("AAPL")
        if failed == "info":
            assert data.rating_buy == 15 and data.target_error == "NETWORK_ERROR"
        else:
            assert data.target_mean == 210 and data.rating_error == "NETWORK_ERROR"

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).info = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_analyst_data("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_options_expirations
# -----------------------------------------------------------------------


class TestGetOptionsExpirations:
    def test_returns_dates(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.options = ("2024-01-19", "2024-02-16", "2024-03-15")
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            dates = provider.get_options_expirations("AAPL")
        assert len(dates) == 3
        assert all(isinstance(d, date) for d in dates)
        assert dates[0] == date(2024, 1, 19)

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).options = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_options_expirations("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_option_chain
# -----------------------------------------------------------------------


class TestGetOptionChain:
    def test_returns_option_chain(self, provider: YFinanceProvider) -> None:
        calls_df = pd.DataFrame(
            {
                "contractSymbol": ["AAPL240119C00190000"],
                "strike": [190.0],
                "lastPrice": [5.20],
                "bid": [5.10],
                "ask": [5.30],
                "volume": [1000],
                "openInterest": [5000],
                "impliedVolatility": [0.25],
                "inTheMoney": [False],
            }
        )
        puts_df = pd.DataFrame(
            {
                "contractSymbol": ["AAPL240119P00190000"],
                "strike": [190.0],
                "lastPrice": [3.80],
                "bid": [3.70],
                "ask": [3.90],
                "volume": [800],
                "openInterest": [3000],
                "impliedVolatility": [0.27],
                "inTheMoney": [True],
            }
        )
        mock_chain = MagicMock()
        mock_chain.calls = calls_df
        mock_chain.puts = puts_df

        mock_ticker = MagicMock()
        mock_ticker.option_chain.return_value = mock_chain
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            chain = provider.get_option_chain("AAPL", date(2024, 1, 19))
        assert isinstance(chain, OptionChain)
        assert len(chain.calls) == 1
        assert len(chain.puts) == 1
        assert chain.calls[0].strike == 190.0
        assert chain.source == "yfinance"
        assert (chain.calls[0].quote_quality, chain.calls[0].mid) == ("two_sided", 5.2)

    def test_empty_chain_raises(self, provider: YFinanceProvider) -> None:
        # yfinance returns empty DataFrames on weekends / unavailable symbols.
        # Provider must raise ProviderError so the router falls through to the next provider.
        mock_chain = MagicMock()
        mock_chain.calls = pd.DataFrame()
        mock_chain.puts = pd.DataFrame()
        mock_ticker = MagicMock()
        mock_ticker.option_chain.return_value = mock_chain
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_option_chain("AAPL", date(2024, 1, 19))
        assert exc_info.value.code == "EMPTY_RESPONSE"

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.option_chain.side_effect = ConnectionError("fail")
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_option_chain("AAPL", date(2024, 1, 19))
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_sector_overview
# -----------------------------------------------------------------------


class TestGetSectorOverview:
    def test_returns_sector_info(self, provider: YFinanceProvider) -> None:
        mock_sector = MagicMock()
        mock_sector.overview = {"market_weight": 0.285}
        top_df = pd.DataFrame({"marketCap": [3e12, 2.8e12, 2e12]}, index=["AAPL", "MSFT", "NVDA"])
        mock_sector.top_companies = top_df

        with patch("onefinance.providers.yfinance_provider.yf.Sector", return_value=mock_sector):
            info = provider.get_sector_overview("technology")
        assert isinstance(info, SectorInfo)
        assert info.name == "Technology"
        assert info.market_weight == 0.285
        assert info.top_companies is not None and "AAPL" in info.top_companies
        assert info.source == "yfinance"

    def test_empty_top_companies(self, provider: YFinanceProvider) -> None:
        mock_sector = MagicMock()
        mock_sector.overview = {}
        mock_sector.top_companies = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Sector", return_value=mock_sector):
            info = provider.get_sector_overview("technology")
        assert info.top_companies == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        with patch(
            "onefinance.providers.yfinance_provider.yf.Sector",
            side_effect=ConnectionError("fail"),
        ):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_sector_overview("technology")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_forward_estimates
# -----------------------------------------------------------------------


class TestGetForwardEstimates:
    @pytest.mark.parametrize("revenue_only", [True, False])
    def test_partial_estimate_coverage(
        self, provider: YFinanceProvider, revenue_only: bool
    ) -> None:
        ticker = MagicMock()
        ticker.revenue_estimate = (
            pd.DataFrame({"avg": [120], "currency": ["USD"]}, index=["0q"])
            if revenue_only
            else None
        )
        ticker.earnings_estimate = pd.DataFrame(
            {"avg": [0.0], "currency": ["EUR"], "methodology": ["gaap"]}, index=["+1y"]
        )
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
            rows = provider.get_forward_estimates("TEST")
        assert len(rows) == (2 if revenue_only else 1)
        if revenue_only:
            assert rows[0].frequency == "quarterly"
            assert rows[0].eps_estimate is None
            assert rows[0].revenue_currency == "USD"
        last = rows[-1]
        assert (last.frequency, last.horizon, last.period) == ("annual", "+1y", "next_FY")
        assert last.eps_estimate == 0.0 and last.revenue_estimate is None
        assert last.eps_currency == "EUR" and last.eps_basis == "gaap"
        assert last.estimate_as_of is None and last.fiscal_date is None

    def test_returns_estimates(self, provider: YFinanceProvider) -> None:
        rev_index = pd.Index(["0q", "+1q", "0y", "+1y"])
        rev_df = pd.DataFrame(
            {"avg": [90e9, 95e9, 380e9, 400e9], "growth": [0.05, 0.06, 0.04, 0.05]},
            index=rev_index,
        )
        eps_index = pd.Index(["0q", "+1q", "0y", "+1y"])
        eps_df = pd.DataFrame({"avg": [1.50, 1.60, 6.20, 6.80]}, index=eps_index)

        mock_ticker = MagicMock()
        mock_ticker.revenue_estimate = rev_df
        mock_ticker.earnings_estimate = eps_df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_forward_estimates("AAPL")
        assert len(results) == 4
        assert results[0].symbol == "AAPL"
        assert results[0].revenue_estimate == 90e9
        assert results[0].source == "yfinance"

    def test_empty_estimates_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.revenue_estimate = pd.DataFrame()
        mock_ticker.earnings_estimate = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_forward_estimates("AAPL")
        assert results == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).revenue_estimate = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_forward_estimates("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_financials
# -----------------------------------------------------------------------


def _make_financials_df(data: dict[pd.Timestamp, dict[str, float]]) -> pd.DataFrame:
    """Build a yfinance-style financial DataFrame: columns=dates, index=line-item labels."""
    return pd.DataFrame(data)


class TestGetFinancials:
    def _mock_ticker(self, df: pd.DataFrame, attr: str) -> MagicMock:
        mock_ticker = MagicMock()
        setattr(mock_ticker, attr, df)
        mock_ticker.info = {"currency": "USD"}
        return mock_ticker

    def test_income_statement_annual(self, provider: YFinanceProvider) -> None:
        col = pd.Timestamp("2024-09-28")
        df = _make_financials_df(
            {
                col: {
                    "Total Revenue": 416161e6,
                    "Cost Of Revenue": 220960e6,
                    "Gross Profit": 195201e6,
                    "Operating Income": 133050e6,
                    "Net Income": 112010e6,
                    "Basic EPS": 7.36,
                    "Diluted EPS": 7.34,
                    "EBITDA": 150000e6,
                    "EBIT": 135000e6,
                    "Preferred Stock Dividends": 250e6,
                    "Other Non Operating Income Expenses": -10e6,
                    "Net Income Common Stockholders": 111010e6,
                    "Basic Average Shares": 15000000000,
                    "Diluted Average Shares": 15100000000,
                }
            },
        )
        mock_ticker = self._mock_ticker(df, "income_stmt")
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_financials("AAPL", "income", "annual")
        assert len(results) == 1
        stmt = results[0]
        assert isinstance(stmt, IncomeStatement)
        assert stmt.symbol == "AAPL"
        assert stmt.period == "2024-FY"
        assert stmt.revenue == 416161e6
        assert stmt.eps_basic == 7.36
        assert stmt.currency == "USD"
        assert stmt.source == "yfinance"
        assert stmt.ebit == 135000e6 and stmt.operating_income == 133050e6
        assert stmt.preferred_dividends == 250e6
        assert stmt.other_nonoperating_income == -10e6 and stmt.nonoperating_income is None
        assert stmt.net_income_attributable == 112010e6
        assert stmt.net_income_common == 111010e6
        assert stmt.weighted_avg_shares_basic == 15000000000
        assert stmt.weighted_avg_shares_diluted == 15100000000

    def test_balance_sheet_annual(self, provider: YFinanceProvider) -> None:
        col = pd.Timestamp("2024-09-28")
        df = _make_financials_df(
            {
                col: {
                    "Total Assets": 359500e6,
                    "Total Liabilities Net Minority Interest": 265000e6,
                    "Stockholders Equity": 92500e6,
                    "Total Equity Gross Minority Interest": 94500e6,
                    "Minority Interest": 2000e6,
                    "Cash And Cash Equivalents": 35934e6,
                    "Total Debt": 96000e6,
                    "Accounts Receivable": 20,
                    "Receivables": 30,
                    "Net PPE": 100,
                    "Non Current Deferred Taxes Assets": 9,
                }
            },
        )
        mock_ticker = self._mock_ticker(df, "balance_sheet")
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_financials("AAPL", "balance", "annual")
        assert len(results) == 1
        bs = results[0]
        assert isinstance(bs, BalanceSheet)
        assert bs.total_assets == 359500e6
        assert bs.total_equity == 92500e6 and bs.consolidated_equity == 94500e6
        assert bs.minority_interest == 2000e6
        assert bs.citations["total_equity"].source_field == "Stockholders Equity"
        assert bs.accounts_receivable == 20 and bs.net_receivables == 30
        assert bs.net_ppe == 100 and bs.noncurrent_deferred_tax_assets == 9
        assert bs.period == "2024-FY"

    def test_cashflow_quarterly(self, provider: YFinanceProvider) -> None:
        col = pd.Timestamp("2024-06-29")
        df = _make_financials_df(
            {
                col: {
                    "Operating Cash Flow": 29587e6,
                    "Capital Expenditure": -2456e6,
                    "Free Cash Flow": 27131e6,
                    "Net Business Purchase And Sale": -2,
                    "Purchase Of Business": -3,
                    "Sale Of Business": 1,
                    "Issuance Of Debt": 0,
                    "Repayment Of Debt": -10,
                    "Net Short Term Debt Issuance": -2,
                    "Net Long Term Debt Issuance": -10,
                    "Stock Based Compensation": 4,
                    "Change In Working Capital": -15,
                    "Common Stock Payments": -9,
                    "Common Stock Issuance": 2,
                    "Common Stock Dividend Paid": -3900e6,
                }
            },
        )
        mock_ticker = self._mock_ticker(df, "quarterly_cashflow")
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_financials("AAPL", "cashflow", "quarterly")
        assert len(results) == 1
        cf = results[0]
        assert isinstance(cf, CashFlow)
        assert cf.period == "2024-Q2"
        assert cf.period_basis == "calendar" and cf.period_kind == "quarterly"
        assert cf.fiscal_year is None and cf.fiscal_quarter is None
        assert cf.free_cash_flow == 27131e6
        assert cf.citations["free_cash_flow"].source_field == "Free Cash Flow"
        assert cf.citations["free_cash_flow"].formula is None
        assert cf.citations["debt_issued"].raw_value == 0
        assert "net_debt_issuance" not in cf.citations
        assert (cf.acquisitions_net, cf.business_purchases, cf.business_disposals) == (-2, -3, 1)
        assert (cf.debt_issued, cf.debt_repaid, cf.net_debt_issuance) == (0, -10, None)
        assert (cf.net_short_term_debt_issuance, cf.net_long_term_debt_issuance) == (-2, -10)
        assert cf.stock_based_compensation == 4 and cf.change_in_working_capital == -15
        assert cf.common_stock_repurchased == -9 and cf.common_stock_issued == 2

    def test_unknown_statement_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_financials("AAPL", "unknown", "annual")
        assert exc_info.value.code == "INVALID_ARGUMENT"

    def test_empty_dataframe_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.income_stmt = pd.DataFrame()
        mock_ticker.info = {"currency": "USD"}
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_financials("AAPL", "income", "annual")
        assert results == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).income_stmt = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_financials("AAPL", "income", "annual")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_ratios
# -----------------------------------------------------------------------


class TestGetRatios:
    def _mock_info(self) -> dict[str, object]:
        return {
            "quoteType": "EQUITY",
            "trailingPE": 37.5,
            "priceToBook": 42.6,
            "priceToSalesTrailing12Months": 10.0,
            "debtToEquity": 79.5,
            "currentRatio": 1.07,
            "returnOnEquity": 1.41,
            "returnOnAssets": 0.26,
            "grossMargins": 0.479,
            "operatingMargins": 0.323,
            "profitMargins": 0.272,
            "dividendYield": 0.0034,
            "enterpriseValue": 4.6e12,
            "enterpriseToEbitda": 29.0,
            "enterpriseToRevenue": 10.3,
            "bookValue": 7.26,
            "revenuePerShare": 30.5,
            "quickRatio": 0.9,
        }

    def test_returns_single_ttm_record(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = self._mock_info()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_ratios("AAPL", "annual")
        assert len(results) == 1
        r = results[0]
        from onefinance.core.models import FinancialRatios

        assert isinstance(r, FinancialRatios)
        assert r.symbol == "AAPL"
        assert r.period == "TTM"
        assert r.pe_ratio == pytest.approx(37.5)
        assert r.pb_ratio == pytest.approx(42.6)
        assert r.ps_ratio == pytest.approx(10.0)
        assert r.debt_to_equity == pytest.approx(0.795)
        assert r.gross_margin == pytest.approx(0.479)
        assert r.ev_to_ebitda == pytest.approx(29.0)
        assert r.quick_ratio == pytest.approx(0.9)
        assert r.source == "yfinance"

    def test_fiscal_date_is_latest_quarter_not_retrieval_date(
        self, provider: YFinanceProvider
    ) -> None:
        """At 20:00 ET the UTC date rolls over; fiscal_date must not follow it."""
        from onefinance._clock import use_clock
        from tests.unit.test_clock import FixedClock

        instant = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)  # 2026-12-18 20:00 ET
        info = self._mock_info() | {"mostRecentQuarter": 1790380800}  # 2026-09-26
        mock_ticker = MagicMock()
        mock_ticker.info = info
        with (
            use_clock(FixedClock(instant=instant)),
            patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker),
        ):
            (r,) = provider.get_ratios("AAPL", "annual")
        assert r.fiscal_date == date(2026, 9, 26)
        assert r.fetched_at == instant

    def test_fiscal_date_unknown_is_null(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = self._mock_info()  # no mostRecentQuarter (e.g. an ETF)
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            (r,) = provider.get_ratios("SPY", "annual")
        assert r.fiscal_date is None

    def test_quarterly_period_still_returns_ttm(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = self._mock_info()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_ratios("AAPL", "quarterly")
        assert len(results) == 1
        assert results[0].period == "TTM"

    def test_empty_info_raises_symbol_not_found(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.info = {}
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_ratios("INVALID", "annual")
        assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).info = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_ratios("AAPL", "annual")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_earnings
# -----------------------------------------------------------------------


class TestGetEarnings:
    def test_returns_earnings_records(self, provider: YFinanceProvider) -> None:
        index = pd.DatetimeIndex(
            [datetime(2025, 3, 29), datetime(2025, 6, 28)],
            name="quarter",
        )
        df = pd.DataFrame(
            {
                "epsActual": [1.65, 1.57],
                "epsEstimate": [1.56, 1.43],
                "epsDifference": [0.09, 0.14],
                "surprisePercent": [0.0577, 0.0979],
            },
            index=index,
        )
        mock_ticker = MagicMock()
        mock_ticker.earnings_history = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_earnings("AAPL")
        assert len(results) == 2
        from onefinance.core.models import EarningsRecord

        r = results[0]
        assert isinstance(r, EarningsRecord)
        assert r.symbol == "AAPL"
        assert r.period == "2025-Q1"
        assert r.fiscal_date == date(2025, 3, 29)
        assert r.report_date is None
        assert r.eps_actual == pytest.approx(1.65)
        assert r.eps_estimate == pytest.approx(1.56)
        assert r.eps_surprise == pytest.approx(0.09)
        assert r.revenue_actual is None
        assert r.source == "yfinance"

    def test_joins_report_dates_and_keeps_unmatched_announcements(
        self, provider: YFinanceProvider
    ) -> None:
        history = pd.DataFrame(
            {
                "epsActual": [1.65, 1.57],
                "epsEstimate": [1.56, 1.43],
                "epsDifference": [0.09, 0.14],
                "surprisePercent": [0.0577, 0.0979],
            },
            index=pd.DatetimeIndex(
                [datetime(2025, 3, 29), datetime(2025, 6, 28)],
                name="quarter",
            ),
        )
        dates = pd.DataFrame(
            {
                "EPS Estimate": [1.56, 1.43, 1.70],
                "Reported EPS": [1.65, 1.57, float("nan")],
                "Surprise(%)": [5.77, 9.79, float("nan")],
            },
            index=pd.DatetimeIndex(
                [
                    datetime(2025, 5, 1, 16),
                    datetime(2025, 7, 31, 16),
                    datetime(2025, 10, 30, 16),
                ],
                name="Earnings Date",
            ),
        )
        mock_ticker = MagicMock()
        mock_ticker.earnings_history = history
        mock_ticker.earnings_dates = dates
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_earnings("AAPL")
        assert [(r.fiscal_date, r.report_date) for r in results] == [
            (date(2025, 3, 29), date(2025, 5, 1)),
            (date(2025, 6, 28), date(2025, 7, 31)),
            (None, date(2025, 10, 30)),
        ]
        assert results[2].eps_actual is None
        assert results[2].eps_estimate == pytest.approx(1.70)
        assert results[2].period == "unknown"

    def test_period_label_q2(self, provider: YFinanceProvider) -> None:
        index = pd.DatetimeIndex([datetime(2025, 6, 28)], name="quarter")
        df = pd.DataFrame(
            {
                "epsActual": [1.57],
                "epsEstimate": [1.43],
                "epsDifference": [0.14],
                "surprisePercent": [0.098],
            },
            index=index,
        )
        mock_ticker = MagicMock()
        mock_ticker.earnings_history = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_earnings("AAPL")
        assert results[0].period == "2025-Q2"

    def test_empty_dataframe_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.earnings_history = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_earnings("AAPL")
        assert results == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).earnings_history = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_earnings("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_insider_trades
# -----------------------------------------------------------------------


class TestGetInsiderTrades:
    def _mock_df(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "Shares": 50000,
                    "Value": 15551000.0,
                    "URL": "",
                    "Text": "Sale at price 311.02 per share.",
                    "Insider": "LEVINSON ARTHUR D",
                    "Position": "Director",
                    "Transaction": "",
                    "Start Date": "2026-05-27",
                    "Ownership": "D",
                },
                {
                    "Shares": 10000,
                    "Value": 2500000.0,
                    "URL": "",
                    "Text": "Purchase at price 250.00 per share.",
                    "Insider": "COOK TIMOTHY D",
                    "Position": "Chief Executive Officer",
                    "Transaction": "",
                    "Start Date": "2026-04-10",
                    "Ownership": "D",
                },
            ]
        )

    def test_returns_insider_trades(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.insider_transactions = self._mock_df()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_insider_trades("AAPL")
        assert len(results) == 2
        from onefinance.core.models import InsiderTrade

        t = results[0]
        assert isinstance(t, InsiderTrade)
        assert t.symbol == "AAPL"
        assert t.insider_name == "LEVINSON ARTHUR D"
        assert t.insider_title == "Director"
        assert t.trade_type == "sell"
        assert t.shares == 50000.0
        assert t.total_value == pytest.approx(15551000.0)
        assert t.price_per_share == pytest.approx(311.02)
        assert t.filing_date == date(2026, 5, 27)
        assert t.source == "yfinance"

    def test_buy_trade_type(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.insider_transactions = self._mock_df()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_insider_trades("AAPL")
        assert results[1].trade_type == "buy"

    def test_since_filter_excludes_older(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.insider_transactions = self._mock_df()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_insider_trades("AAPL", since=date(2026, 5, 1))
        assert len(results) == 1
        assert results[0].filing_date == date(2026, 5, 27)

    def test_empty_dataframe_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.insider_transactions = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            results = provider.get_insider_trades("AAPL")
        assert results == []

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).insider_transactions = PropertyMock(side_effect=ConnectionError("fail"))
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_insider_trades("AAPL")
        assert exc_info.value.code == "NETWORK_ERROR"


# ---------------------------------------------------------------------------
# Index-symbol aliases (C5)
# ---------------------------------------------------------------------------


class TestIndexAliases:
    def test_bare_index_names_map_to_caret_form(self) -> None:
        from onefinance.providers.yfinance_provider import _yf_symbol

        assert _yf_symbol("VIX") == "^VIX"
        assert _yf_symbol("vix") == "^VIX"
        assert _yf_symbol("SOX") == "^SOX"
        assert _yf_symbol("SPX") == "^SPX"

    def test_regular_symbols_pass_through(self) -> None:
        from onefinance.providers.yfinance_provider import _yf_symbol

        assert _yf_symbol("AAPL") == "AAPL"
        assert _yf_symbol(" aapl ") == "AAPL"
        assert _yf_symbol("^VIX") == "^VIX"  # already caret-form
        assert _yf_symbol("000660.KS") == "000660.KS"


# -----------------------------------------------------------------------
# screen_stocks
# -----------------------------------------------------------------------

_SCREEN_PATH = "onefinance.providers.yfinance_provider.yf.screen"


class TestScreenStocks:
    def _response(self) -> dict[str, object]:
        return {
            "quotes": [
                {
                    "symbol": "NVDA",
                    "longName": "NVIDIA Corporation",
                    "marketCap": 5.5e12,
                    "regularMarketPrice": 230.52,
                    "regularMarketVolume": 51533286,
                },
                {"symbol": "MSFT", "shortName": "Microsoft", "marketCap": 3.9e12},
            ]
        }

    def test_maps_rows_and_pins_filtered_sector(self, provider: YFinanceProvider) -> None:
        with patch(_SCREEN_PATH, return_value=self._response()) as mock_screen:
            results = provider.screen_stocks("sector=technology&marketCapMoreThan=1000000000")

        assert [r.symbol for r in results] == ["NVDA", "MSFT"]
        nvda = results[0]
        assert nvda.company_name == "NVIDIA Corporation"
        assert nvda.price == 230.52
        assert nvda.volume == 51533286
        assert nvda.sector == "Technology"
        assert nvda.source == "yfinance"
        assert results[1].company_name == "Microsoft"
        assert results[1].price is None

        query = mock_screen.call_args.args[0].to_dict()
        assert query["operator"] == "AND"
        assert {"operator": "EQ", "operands": ["sector", "Technology"]} in query["operands"]
        assert {"operator": "GT", "operands": ["intradaymarketcap", 1e9]} in query["operands"]
        assert mock_screen.call_args.kwargs["size"] == 50

    def test_exchange_alias_and_limit(self, provider: YFinanceProvider) -> None:
        with patch(_SCREEN_PATH, return_value={"quotes": []}) as mock_screen:
            assert provider.screen_stocks("exchange=NASDAQ&limit=10") == []

        query = mock_screen.call_args.args[0].to_dict()
        assert query["operator"] == "OR"
        assert [o["operands"] for o in query["operands"]] == [
            ["exchange", "NMS"],
            ["exchange", "NGM"],
            ["exchange", "NCM"],
        ]
        assert mock_screen.call_args.kwargs["size"] == 10

    @pytest.mark.parametrize(
        ("query", "regions"),
        [
            ("sector=Technology", [["region", "us"]]),
            ("sector=Technology&country=de", [["region", "de"]]),
            ("sector=Technology&country=all", []),
            ("exchange=NYSE&sector=Technology", []),
        ],
    )
    def test_defaults_to_us_listings(
        self, provider: YFinanceProvider, query: str, regions: list[list[str]]
    ) -> None:
        with patch(_SCREEN_PATH, return_value={"quotes": []}) as mock_screen:
            provider.screen_stocks(query)
        query_dict = mock_screen.call_args.args[0].to_dict()
        leaves = query_dict["operands"] if query_dict["operator"] == "AND" else [query_dict]
        assert [o["operands"] for o in leaves if o["operands"][0] == "region"] == regions

    @pytest.mark.parametrize(
        "query",
        [
            "",
            "sector=NotASector",
            "dividendMoreThan=2",
            "isEtf=false&sector=Technology",
            "marketCapMoreThan=abc",
        ],
    )
    def test_inexpressible_query_raises_not_supported(
        self, provider: YFinanceProvider, query: str
    ) -> None:
        with patch(_SCREEN_PATH) as mock_screen, pytest.raises(NotSupportedError):
            provider.screen_stocks(query)
        mock_screen.assert_not_called()

    def test_network_error_raises_provider_error(self, provider: YFinanceProvider) -> None:
        with (
            patch(_SCREEN_PATH, side_effect=RuntimeError("boom")),
            pytest.raises(ProviderError, match="boom"),
        ):
            provider.screen_stocks("sector=Technology")


# -----------------------------------------------------------------------
# get_earnings_calendar
# -----------------------------------------------------------------------

_CALENDARS_PATH = "onefinance.providers.yfinance_provider.yf.Calendars"


def _calendar_df(rows: list[tuple[str, str, str, str, float, float]]) -> pd.DataFrame:
    df = pd.DataFrame(
        rows,
        columns=[
            "Symbol",
            "Event Name",
            "Event Start Date",
            "Timing",
            "EPS Estimate",
            "Reported EPS",
        ],
    ).set_index("Symbol")
    df["Event Start Date"] = pd.to_datetime(df["Event Start Date"], utc=True)
    return df


class TestGetEarningsCalendar:
    def test_maps_rows(self, provider: YFinanceProvider) -> None:
        df = _calendar_df(
            [
                (
                    "nke",
                    "Q1 2027 Earnings Announcement",
                    "2026-10-02 20:00",
                    "AMC",
                    0.27,
                    float("nan"),
                ),
                (
                    "IDDTF",
                    "H1 2026 Earnings Announcement",
                    "2026-10-03 00:00",
                    "TNS",
                    float("nan"),
                    float("nan"),
                ),
                ("ACN", "Q4 2026 Earnings Announcement", "2026-10-01 11:00", "BMO", 3.2, 3.29),
            ]
        )
        cal = MagicMock()
        cal.get_earnings_calendar.return_value = df
        with patch(_CALENDARS_PATH, return_value=cal) as mock_cls:
            results = provider.get_earnings_calendar(date(2026, 10, 1), date(2026, 10, 8))

        # Upper bound is widened by a day so the end date's events are kept.
        assert mock_cls.call_args.kwargs == {"start": date(2026, 10, 1), "end": date(2026, 10, 9)}
        nke, iddtf, acn = results
        assert nke.symbol == "NKE"
        assert nke.report_date == date(2026, 10, 2)
        assert (nke.year, nke.quarter) == (2027, 1)
        assert nke.time_of_day == "amc"
        assert nke.eps_estimate == 0.27
        assert nke.eps_actual is None
        assert (iddtf.year, iddtf.quarter) == (2026, None)
        assert iddtf.time_of_day is None
        assert iddtf.eps_estimate is None
        assert acn.time_of_day == "bmo"
        assert acn.eps_actual == 3.29

    def test_paginates_until_short_page(self, provider: YFinanceProvider) -> None:
        full = _calendar_df(
            [
                (f"S{i}", "Q3 2026 Earnings Announcement", "2026-10-02", "AMC", 1.0, 1.0)
                for i in range(100)
            ]
        )
        short = _calendar_df(
            [("LAST", "Q3 2026 Earnings Announcement", "2026-10-02", "AMC", 1.0, 1.0)]
        )
        cal = MagicMock()
        cal.get_earnings_calendar.side_effect = [full, short]
        with patch(_CALENDARS_PATH, return_value=cal):
            results = provider.get_earnings_calendar(date(2026, 10, 1), date(2026, 10, 8))

        assert len(results) == 101
        offsets = [c.kwargs["offset"] for c in cal.get_earnings_calendar.call_args_list]
        assert offsets == [0, 100]

    def test_drops_rows_past_end(self, provider: YFinanceProvider) -> None:
        df = _calendar_df(
            [("LATE", "Q3 2026 Earnings Announcement", "2026-10-09 11:00", "BMO", 1.0, 1.0)]
        )
        cal = MagicMock()
        cal.get_earnings_calendar.return_value = df
        with patch(_CALENDARS_PATH, return_value=cal):
            assert provider.get_earnings_calendar(date(2026, 10, 1), date(2026, 10, 8)) == []

    def test_network_error_raises_provider_error(self, provider: YFinanceProvider) -> None:
        cal = MagicMock()
        cal.get_earnings_calendar.side_effect = RuntimeError("boom")
        with (
            patch(_CALENDARS_PATH, return_value=cal),
            pytest.raises(ProviderError, match="boom"),
        ):
            provider.get_earnings_calendar(date(2026, 10, 1), date(2026, 10, 8))


class TestEarningsCalendarPageCap:
    """Yahoo stops at 20 pages of 100 rows; busy ranges must be split, not cut."""

    _ROWS_PER_DAY = 600  # 4 days of rows exceed the 2,000-row page cap

    def _fake_calendars(self, start: date, end: date) -> MagicMock:
        # Like Yahoo, the query includes rows dated on ``end`` (one day past the
        # caller's range), so neighbouring chunks overlap by a day.
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        rows = [
            (f"D{day:%m%d}N{n}", "Q4 2026 Earnings Announcement", f"{day} 12:00", "AMC", 1.0, 1.0)
            for day in days
            for n in range(self._ROWS_PER_DAY)
        ]
        cal = MagicMock()
        cal.get_earnings_calendar.side_effect = lambda limit, offset, **_: _calendar_df(
            rows[offset : offset + limit]
        )
        return cal

    def test_splits_range_and_returns_each_row_once(self, provider: YFinanceProvider) -> None:
        start, end = date(2026, 10, 1), date(2026, 10, 10)
        with patch(
            _CALENDARS_PATH, side_effect=lambda start, end: self._fake_calendars(start, end)
        ) as mock_cls:
            results = provider.get_earnings_calendar(start, end)

        assert mock_cls.call_count > 1
        keys = [(r.symbol, r.report_date) for r in results]
        assert len(keys) == len(set(keys)) == 10 * self._ROWS_PER_DAY
        assert {r.report_date for r in results} == {start + timedelta(days=i) for i in range(10)}


class TestGetEconomicCalendar:
    def test_maps_rows_and_drops_day_past_end(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {
                "Region": ["US", "GB", "US", "US"],
                "Event Time": pd.to_datetime(
                    [
                        "2026-12-10 13:30",
                        "2026-12-09 07:00",
                        "2026-12-09 13:30",
                        "2026-12-11 13:30",
                    ],
                    utc=True,
                ),
                "For": ["Nov", "Oct", "Oct", "Nov"],
                "Actual": [2.9, float("nan"), 1.7, float("nan")],
                "Expected": [2.8, 0.1, 1.6, 0.3],
                "Last": [3.0, 0.2, float("nan"), 0.4],
                "Revised": [3.1, float("nan"), 1.5, float("nan")],
            },
            index=pd.Index(["CPI YY", "GDP MM", "Core PCE", "PPI MM"], name="Event"),
        )
        cal = MagicMock()
        cal.get_economic_events_calendar.side_effect = lambda limit, offset, **_: (
            df if offset == 0 else df.iloc[0:0]
        )
        with patch(_CALENDARS_PATH, return_value=cal) as mock_cls:
            events = provider.get_economic_calendar(date(2026, 12, 9), date(2026, 12, 10))

        assert mock_cls.call_args.kwargs["end"] == date(2026, 12, 11)
        assert [(e.event, e.event_date, e.event_time) for e in events] == [
            ("GDP MM", date(2026, 12, 9), "07:00"),
            ("Core PCE", date(2026, 12, 9), "13:30"),
            ("CPI YY", date(2026, 12, 10), "13:30"),
        ]
        gdp, pce, cpi = events
        assert (cpi.country, cpi.actual, cpi.estimate, cpi.previous) == ("US", 2.9, 2.8, 3.0)
        assert (cpi.reference_period, cpi.previous_original, cpi.previous_revised) == (
            "Nov",
            3.1,
            3.0,
        )
        assert (cpi.timezone, cpi.timezone_basis, cpi.unit_basis) == (
            "UTC",
            "adapter_utc",
            "unknown",
        )
        assert cpi.scheduled_at == datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
        assert (cpi.actual_minus_estimate, cpi.actual_minus_prior) == (0.1, -0.1)
        assert (
            cpi.prior_basis,
            cpi.previous_is_revised,
            cpi.prior_revision_status,
            cpi.prior_revision,
        ) == ("revised", True, "revised", -0.1)
        assert (gdp.actual, gdp.previous, gdp.previous_original, gdp.previous_revised) == (
            None,
            0.2,
            None,
            None,
        )
        assert (gdp.prior_basis, gdp.previous_is_revised, gdp.prior_revision_status) == (
            "provider_unspecified",
            None,
            "unknown",
        )
        assert gdp.actual_minus_prior is None
        assert (pce.previous, pce.previous_original, pce.previous_revised) == (None, 1.5, None)
        assert (
            pce.prior_basis,
            pce.previous_is_revised,
            pce.prior_revision_status,
            pce.prior_revision,
        ) == ("missing", None, "unknown", None)
        assert (pce.actual_minus_estimate, pce.actual_minus_prior) == (0.1, None)
        assert cpi.source == "yfinance"


class TestGetNextEarnings:
    def test_earliest_upcoming_date_with_estimates(self, provider: YFinanceProvider) -> None:
        today = date.today()
        ticker = MagicMock()
        ticker.calendar = {
            "Earnings Date": [today + timedelta(days=40), today + timedelta(days=30)],
            "Earnings Average": 2.9,
            "Revenue Average": 156_000_000_000,
            "Is Earnings Date Estimate": False,
        }
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
            entry = provider.get_next_earnings("aapl")
        assert (entry.symbol, entry.report_date) == ("AAPL", today + timedelta(days=30))
        assert (entry.eps_estimate, entry.revenue_estimate) == (2.9, 156e9)
        assert entry.date_is_estimate is False

    def test_estimate_flag_absent_is_none(self, provider: YFinanceProvider) -> None:
        ticker = MagicMock()
        ticker.calendar = {"Earnings Date": [date.today() + timedelta(days=5)]}
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
            assert provider.get_next_earnings("aapl").date_is_estimate is None

    @pytest.mark.parametrize(
        "calendar", [{}, {"Earnings Date": [date(2020, 1, 30)]}], ids=["etf", "only_past"]
    )
    def test_no_upcoming_date_is_data_not_found(
        self, provider: YFinanceProvider, calendar: dict[str, Any]
    ) -> None:
        ticker = MagicMock()
        ticker.calendar = calendar
        with (
            patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker),
            pytest.raises(ProviderError) as exc_info,
        ):
            provider.get_next_earnings("SPY")
        assert exc_info.value.code == "DATA_NOT_FOUND"


def test_client_construction_does_not_import_yfinance() -> None:
    """A process that never calls Yahoo must not pay the yfinance/pandas import."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from onefinance.providers.yfinance_provider import YFinanceProvider\n"
        "YFinanceProvider()\n"
        "assert 'yfinance' not in sys.modules and 'pandas' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# -----------------------------------------------------------------------
# search_symbols / get_fund_holdings / get_rating_changes
# -----------------------------------------------------------------------


class TestSearchSymbols:
    def test_maps_quotes(self, provider: YFinanceProvider) -> None:
        search = MagicMock()
        search.quotes = [
            {
                "symbol": "AAPL",
                "longname": "Apple Inc.",
                "shortname": "Apple",
                "exchDisp": "NASDAQ",
                "typeDisp": "Equity",
            },
            {"symbol": "SAAPL=F", "shortname": "Apple futures", "quoteType": "FUTURE"},
        ]
        with patch("onefinance.providers.yfinance_provider.yf.Search", return_value=search) as ctor:
            results = provider.search_symbols("apple", limit=5)
        ctor.assert_called_once_with("apple", max_results=5, news_count=0)
        assert all(isinstance(r, SymbolMatch) for r in results)
        assert [r.symbol for r in results] == ["AAPL", "SAAPL=F"]
        assert results[0].name == "Apple Inc."
        assert results[0].exchange == "NASDAQ"
        assert results[1].asset_type == "FUTURE"

    def test_network_error_raises(self, provider: YFinanceProvider) -> None:
        with patch(
            "onefinance.providers.yfinance_provider.yf.Search",
            side_effect=ConnectionError("fail"),
        ):
            with pytest.raises(ProviderError):
                provider.search_symbols("apple")


class TestGetFundHoldings:
    def test_maps_top_holdings(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {"Name": ["Apple Inc", "NVIDIA Corp"], "Holding Percent": [0.0815, 0.0582]},
            index=pd.Index(["AAPL", "NVDA"], name="Symbol"),
        )
        mock_ticker = MagicMock()
        mock_ticker.funds_data.top_holdings = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            holdings = provider.get_fund_holdings("spy")
        assert all(isinstance(h, FundHolding) for h in holdings)
        assert holdings[0].fund_symbol == "SPY"
        assert holdings[0].symbol == "AAPL"
        assert holdings[0].weight_pct == pytest.approx(8.15)

    def test_non_fund_raises_not_supported(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).funds_data = PropertyMock(
            side_effect=Exception("AAPL: No Fund data found.")
        )
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(NotSupportedError):
                provider.get_fund_holdings("AAPL")


class TestGetFundSectorWeights:
    def test_maps_sector_weightings(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.funds_data.sector_weightings = {"technology": 0.5426, "energy": 0.0047}
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            weights = provider.get_fund_sector_weights("qqq")
        assert [w.sector for w in weights] == ["technology", "energy"]
        assert weights[0].fund_symbol == "QQQ"
        assert weights[0].weight_pct == pytest.approx(54.26)

    def test_non_fund_raises_not_supported(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        type(mock_ticker).funds_data = PropertyMock(
            side_effect=Exception("AAPL: No Fund data found.")
        )
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            with pytest.raises(NotSupportedError):
                provider.get_fund_sector_weights("AAPL")


class TestGetRatingChanges:
    def test_maps_upgrades_downgrades(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {
                "Firm": ["China Renaissance", "Bernstein"],
                "ToGrade": ["Buy", "Buy"],
                "FromGrade": ["Hold", "Buy"],
                "Action": ["up", "main"],
                "priceTargetAction": ["", "Raises"],
                "currentPriceTarget": [425.0, 380.0],
                "priorPriceTarget": [0.0, 370.0],
            },
            index=pd.DatetimeIndex(
                ["2026-11-11 13:02:36", "2026-11-04 09:04:41"], name="GradeDate"
            ),
        )
        mock_ticker = MagicMock()
        mock_ticker.upgrades_downgrades = df
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            changes = provider.get_rating_changes("AAPL")
        assert all(isinstance(c, RatingChange) for c in changes)
        first = changes[0]
        assert first.date == date(2026, 11, 11)
        assert (first.firm, first.from_grade, first.to_grade) == (
            "China Renaissance",
            "Hold",
            "Buy",
        )
        assert first.action == "up"
        assert first.graded_at == datetime(2026, 11, 11, 13, 2, 36, tzinfo=UTC)
        assert first.price_target_action is None
        assert first.price_target == 425.0
        # Yahoo writes 0.0 for "no prior target".
        assert first.prior_price_target is None
        # Yahoo does not publish per-target dates, units, split basis or pool membership.
        assert first.target_published_date is None
        assert first.price_target_unit is None
        assert first.price_target_split_basis is None
        assert first.in_consensus is None
        assert changes[1].graded_at == datetime(2026, 11, 4, 9, 4, 41, tzinfo=UTC)
        assert changes[1].price_target_action == "Raises"
        assert changes[1].prior_price_target == 370.0

    def test_empty_returns_empty(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.upgrades_downgrades = pd.DataFrame()
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            assert provider.get_rating_changes("AAPL") == []


class TestGetMutualFundHolders:
    def test_maps_holders(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.mutualfund_holders = pd.DataFrame(
            {
                "Date Reported": pd.to_datetime(["2026-09-30"]),
                "Holder": ["Vanguard Total Stock Market Index Fund"],
                "pctHeld": [0.0319],
                "Shares": [463_159_054],
                "Value": [163_981_457_414],
                "pctChange": [-0.0067],
            }
        )
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            holders = provider.get_mutual_fund_holders("AAPL")
        assert holders[0].holder_name == "Vanguard Total Stock Market Index Fund"
        assert holders[0].shares == 463_159_054
        assert holders[0].change_pct == pytest.approx(-0.67)


class TestGetSecFilings:
    def test_maps_filings(self, provider: YFinanceProvider) -> None:
        mock_ticker = MagicMock()
        mock_ticker.sec_filings = [
            {
                "date": date(2026, 11, 3),
                "type": "10-K",
                "title": "Periodic Financial Reports",
                "edgarUrl": "https://finance.yahoo.com/sec-filing/AAPL/x",
            },
            {"type": "8-K"},  # no date: skipped
        ]
        with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=mock_ticker):
            filings = provider.get_sec_filings("AAPL")
        assert len(filings) == 1
        assert isinstance(filings[0], SecFiling)
        assert (filings[0].form_type, filings[0].filing_date) == ("10-K", date(2026, 11, 3))


class TestCalendars:
    def test_ipo_calendar_maps_and_filters_range(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {
                "Company": ["Amplify ETF Trust", "Late Co"],
                "Exchange": ["NYSEArca", "Nasdaq"],
                "Date": pd.to_datetime(["2026-12-14 05:00", "2026-12-30 05:00"], utc=True),
                "Price From": [9.0, float("nan")],
                "Price To": [11.0, float("nan")],
                "Price": [float("nan"), float("nan")],
                "Shares": [5_000_000.0, float("nan")],
                "Action": ["Expected", "Expected"],
            },
            index=pd.Index(["TACK", float("nan")], name="Symbol"),
        )
        cal = MagicMock()
        cal.get_ipo_info_calendar.return_value = df
        with patch("onefinance.providers.yfinance_provider.yf.Calendars", return_value=cal):
            ipos = provider.get_ipo_calendar(date(2026, 12, 1), date(2026, 12, 20))
        assert len(ipos) == 1
        ipo = ipos[0]
        assert isinstance(ipo, IpoCalendarEntry)
        assert (ipo.symbol, ipo.ipo_date, ipo.exchange) == ("TACK", date(2026, 12, 14), "NYSEArca")
        assert (ipo.price_low, ipo.price_high, ipo.price) == (9.0, 11.0, None)
        assert ipo.shares == 5_000_000
        assert ipo.status == "Expected"

    def test_splits_calendar_ratio_is_new_over_old(self, provider: YFinanceProvider) -> None:
        df = pd.DataFrame(
            {
                "Company": ["Reverse Co", "Forward Co"],
                "Payable On": pd.to_datetime(["2026-12-18 05:00", "2026-12-19 05:00"], utc=True),
                "Optionable": [False, True],
                "Old Share Worth": [2, 1],
                "Share Worth": [1, 4],
            },
            index=pd.Index(["REV", "FWD"], name="Symbol"),
        )
        cal = MagicMock()
        cal.get_splits_calendar.return_value = df
        with patch("onefinance.providers.yfinance_provider.yf.Calendars", return_value=cal):
            splits = provider.get_splits_calendar(date(2026, 12, 1), date(2026, 12, 31))
        assert all(isinstance(s, SplitCalendarEntry) for s in splits)
        assert [(s.symbol, s.split_ratio) for s in splits] == [("REV", 0.5), ("FWD", 4.0)]


class TestGetMarketStatus:
    def test_maps_status(self, provider: YFinanceProvider) -> None:
        market = MagicMock()
        market.status = {
            "status": "open",
            "open": datetime(2026, 12, 8, 14, 30, tzinfo=UTC),
            "close": datetime(2026, 12, 8, 21, 0, tzinfo=UTC),
            "timezone": {"$text": "America/New_York"},
        }
        with patch("onefinance.providers.yfinance_provider.yf.Market", return_value=market) as ctor:
            status = provider.get_market_status("us")
        ctor.assert_called_once_with("US")
        assert isinstance(status, MarketStatus)
        assert status.is_open is True
        assert status.timezone == "America/New_York"
        assert status.close_time == datetime(2026, 12, 8, 21, 0, tzinfo=UTC)

    def test_unknown_market_not_supported(self, provider: YFinanceProvider) -> None:
        with patch(
            "onefinance.providers.yfinance_provider.yf.Market",
            side_effect=ValueError("Unknown market"),
        ):
            with pytest.raises(NotSupportedError):
                provider.get_market_status("XX")


class TestGetIndustryOverview:
    def test_maps_industry(self, provider: YFinanceProvider) -> None:
        ind = MagicMock()
        ind.name = "Semiconductors"
        ind.overview = {"market_weight": 0.2857}
        ind.top_companies = pd.DataFrame(
            {"name": ["NVIDIA", "Broadcom"]}, index=pd.Index(["NVDA", "AVGO"], name="symbol")
        )
        with patch("onefinance.providers.yfinance_provider.yf.Industry", return_value=ind) as ctor:
            info = provider.get_industry_overview("Semiconductor Equipment")
        ctor.assert_called_once_with("semiconductor-equipment")
        assert info.name == "Semiconductors"
        assert info.top_companies == ["NVDA", "AVGO"]
