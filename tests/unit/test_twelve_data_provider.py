"""Unit tests for TwelveDataProvider with mocked httpx responses."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from onefinance.core.errors import (
    ConfigError,
    InsufficientDataError,
    NotSupportedError,
    ProviderError,
    RateLimitError,
)
from onefinance.core.models import CompanyInfo, EarningsRecord, PriceBar, Quote
from onefinance.core.series import build_price_series, require_comparable
from onefinance.providers.base import QuoteBatch
from onefinance.providers.twelve_data import TwelveDataProvider


@pytest.fixture
def provider() -> TwelveDataProvider:
    return TwelveDataProvider(api_key="test_key", timeout=5)


def _mock_response(data: Any, status_code: int = 200) -> httpx.Response:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = data
    resp.text = json.dumps(data) if not isinstance(data, str) else data
    return resp


# -----------------------------------------------------------------------
# Constructor
# -----------------------------------------------------------------------


class TestConstructor:
    def test_api_key_from_param(self) -> None:
        p = TwelveDataProvider(api_key="my_key")
        assert p._api_key == "my_key"

    def test_api_key_from_env(self) -> None:
        with patch.dict("os.environ", {"TWELVE_DATA_API_KEY": "env_key"}):
            p = TwelveDataProvider()
            assert p._api_key == "env_key"

    def test_missing_key_raises(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with pytest.raises(ConfigError):
                TwelveDataProvider()

    def test_name(self) -> None:
        assert TwelveDataProvider(api_key="k").name == "twelve_data"


# -----------------------------------------------------------------------
# Rate-limit detection
# -----------------------------------------------------------------------


class TestRateLimitDetection:
    def test_http_429_raises(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({}, 429)):
            with pytest.raises(RateLimitError):
                provider._get("time_series", {})

    def test_body_429_code_raises(self, provider: TwelveDataProvider) -> None:
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response({"code": 429, "message": "Too Many Requests"}),
        ):
            with pytest.raises(RateLimitError):
                provider._get("time_series", {})

    def test_body_error_status_raises_provider_error(self, provider: TwelveDataProvider) -> None:
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response({"status": "error", "message": "Invalid symbol"}),
        ):
            with pytest.raises(ProviderError):
                provider._get("time_series", {})


# -----------------------------------------------------------------------
# get_price_history
# -----------------------------------------------------------------------


class TestGetPriceHistory:
    _ts_data: dict[str, Any] = {
        "meta": {"symbol": "AAPL", "interval": "1day"},
        "values": [
            {
                "datetime": "2024-01-02",
                "open": "184.22",
                "high": "185.88",
                "low": "183.43",
                "close": "184.25",
                "volume": "58414500",
            },
            {
                "datetime": "2024-01-03",
                "open": "185.00",
                "high": "186.10",
                "low": "184.50",
                "close": "185.64",
                "volume": "52000000",
            },
        ],
        "status": "ok",
    }

    def test_returns_bars_through_end_session(self) -> None:
        def daily(request: httpx.Request) -> httpx.Response:
            # A date-only cutoff means midnight, before the daily close.
            end = datetime.fromisoformat(request.url.params["end_date"])
            values = [
                v
                for v in self._ts_data["values"]
                if datetime.fromisoformat(v["datetime"] + " 16:00:00") <= end
            ]
            return httpx.Response(200, json=dict(self._ts_data, values=values))

        with httpx.Client(transport=httpx.MockTransport(daily)) as http:
            provider = TwelveDataProvider(api_key="test", http_client=http)
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert [bar.date.day for bar in bars] == [2, 3]
        assert all(isinstance(b, PriceBar) for b in bars)
        assert bars[0].close == 184.25
        assert bars[0].source == "twelve_data"
        assert {b.split_adjusted for b in bars} == {True}
        assert bars[0].quote_unit is None and bars[0].exchange is None

    @pytest.mark.parametrize(
        ("symbol", "exchange", "zone", "unit", "reason"),
        [
            ("AAPL", "NASDAQ", "America/New_York", "USD", None),
            ("AAPL", "TSX", "America/Toronto", "CAD", "unverified_us_listing"),
            ("AAPL", "LSE", "Europe/London", "GBp", "unverified_usd_units"),
            ("NEW", "NASDAQ", "America/New_York", "USD", "listing_mismatch"),
        ],
    )
    def test_daily_chart_evidence(
        self,
        provider: TwelveDataProvider,
        symbol: str,
        exchange: str,
        zone: str,
        unit: str,
        reason: str | None,
    ) -> None:
        data = dict(
            self._ts_data,
            meta=dict(
                symbol=symbol,
                exchange=exchange,
                exchange_timezone=zone,
                currency=unit,
                interval="1day",
            ),
        )
        start, end = date(2024, 1, 2), date(2024, 1, 3)
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            bars = provider.get_price_history("AAPL", start, end)
        series = build_price_series("AAPL", bars, start, end)
        assert series.metadata["quote_unit"] == unit
        if unit == "GBp":
            assert series.metadata["quote_scale"] == 0.01
        if reason:
            with pytest.raises(InsufficientDataError, match=reason):
                require_comparable(series, "twelve_data")
            return
        require_comparable(series, "twelve_data")
        assert series.metadata["adj_close_basis"] == "close_fallback"
        assert series.records()[0]["volume"] == 58414500
        with pytest.raises(InsufficientDataError, match="unverified_adjusted_close"):
            require_comparable(
                build_price_series("AAPL", bars, start, end, adjusted=True), "twelve_data"
            )

    def test_empty_values_returns_empty(self, provider: TwelveDataProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response({"values": [], "status": "ok"})
        ):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert bars == []

    def test_symbol_uppercased(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._ts_data)):
            bars = provider.get_price_history("aapl", date(2024, 1, 2), date(2024, 1, 3))
        assert bars[0].symbol == "AAPL"

    def test_volume_as_int(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._ts_data)):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert bars[0].volume == 58414500
        assert isinstance(bars[0].volume, int)


# -----------------------------------------------------------------------
# get_quote
# -----------------------------------------------------------------------


class TestGetQuote:
    _quote_data = {
        "symbol": "AAPL",
        "name": "Apple Inc",
        "exchange": "NASDAQ",
        "currency": "USD",
        "datetime": "2024-01-02",
        "timestamp": 1704204000,
        "open": "184.22",
        "high": "186.00",
        "low": "184.00",
        "close": "185.64",
        "volume": "52000000",
        "previous_close": "184.00",
        "change": "1.64",
        "percent_change": "0.89",
        "is_market_open": False,
    }

    def test_returns_quote(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._quote_data)):
            q = provider.get_quote("AAPL")
        assert isinstance(q, Quote)
        assert q.symbol == "AAPL"
        assert q.price == 185.64
        assert q.volume == 52000000
        assert q.source == "twelve_data"

    def test_symbol_uppercased(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._quote_data)):
            q = provider.get_quote("aapl")
        assert q.symbol == "AAPL"

    def test_error_status_raises(self, provider: TwelveDataProvider) -> None:
        # _get() intercepts status=error and raises PROVIDER_ERROR before get_quote sees it
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response({"status": "error", "message": "Symbol not found"}),
        ):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_quote("FAKE")
        assert exc_info.value.code == "PROVIDER_ERROR"

    def test_missing_close_raises(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({})):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_quote("AAPL")
        assert exc_info.value.code == "DATA_NOT_FOUND"

    def test_invalid_timestamp_falls_back(self, provider: TwelveDataProvider) -> None:
        data = dict(
            symbol="AAPL",
            close="185.64",
            volume="52000000",
            timestamp="not-a-number",
        )
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            q = provider.get_quote("AAPL")
        assert q.price == 185.64


# -----------------------------------------------------------------------
# get_quotes
# -----------------------------------------------------------------------


class TestGetQuotes:
    _batch_data = {
        "AAPL": {
            "symbol": "AAPL",
            "close": "185.64",
            "volume": "52000000",
            "timestamp": 1704204000,
        },
        "MSFT": {
            "symbol": "MSFT",
            "close": "400.00",
            "volume": "30000000",
            "timestamp": 1704204000,
        },
    }

    def test_returns_multiple_quotes(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._batch_data)):
            quotes = provider.get_quotes(["AAPL", "MSFT"])
        assert len(quotes) == 2
        assert quotes[0].symbol == "AAPL"
        assert quotes[0].price == 185.64
        assert quotes[1].symbol == "MSFT"
        assert quotes[1].price == 400.00

    def test_single_symbol_dict_normalization(self, provider: TwelveDataProvider) -> None:
        # TwelveData returns a flat dict if only 1 symbol is requested in a batch
        single_data = {
            "symbol": "AAPL",
            "close": "185.64",
            "volume": "52000000",
            "timestamp": 1704204000,
        }
        with patch.object(provider._client, "get", return_value=_mock_response(single_data)):
            quotes = provider.get_quotes(["AAPL"])
        assert len(quotes) == 1
        assert quotes[0].symbol == "AAPL"
        assert quotes[0].price == 185.64

    def test_missing_symbol_preserves_sibling(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._batch_data)):
            results = provider.get_quotes(["AAPL", "FAKE"])
        assert [q.symbol for q in results] == ["AAPL"]
        assert isinstance(results, QuoteBatch)
        assert results.errors["FAKE"].code == "DATA_NOT_FOUND"

    def test_unknown_symbol_in_batch_is_symbol_not_found(
        self, provider: TwelveDataProvider
    ) -> None:
        data = {
            **self._batch_data,
            "FAKE": {
                "code": 404,
                "message": "**symbol** not found: FAKE. Please specify it correctly.",
                "status": "error",
            },
        }
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            results = provider.get_quotes(["AAPL", "FAKE"])
        assert [q.symbol for q in results] == ["AAPL"]
        assert isinstance(results, QuoteBatch)
        assert results.errors["FAKE"].code == "SYMBOL_NOT_FOUND"
        assert results.errors["FAKE"].retry_safe is False

    def test_invalid_batch_response(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response([])):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_quotes(["AAPL"])
        assert exc_info.value.code == "API_ERROR"


# -----------------------------------------------------------------------
# _rate_limit_signals
# -----------------------------------------------------------------------


class TestRateLimitSignals:
    def test_non_200_non_429_returns_false(self, provider: TwelveDataProvider) -> None:
        resp = _mock_response("Not Found", status_code=404)
        is_limit, _ = provider._rate_limit_signals(resp)
        assert is_limit is False

    def test_json_parse_error_returns_false(self, provider: TwelveDataProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.json.side_effect = ValueError("bad json")
        is_limit, _ = provider._rate_limit_signals(resp)
        assert is_limit is False

    def test_json_code_429_returns_true(self, provider: TwelveDataProvider) -> None:
        resp = _mock_response({"code": 429, "message": "rate limit"})
        is_limit, _ = provider._rate_limit_signals(resp)
        assert is_limit is True


# -----------------------------------------------------------------------
# _get — non-200 HTTP
# -----------------------------------------------------------------------


class TestGetHelper:
    def test_non_200_raises_provider_error(self, provider: TwelveDataProvider) -> None:
        resp = _mock_response("Not Found", status_code=404)
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(ProviderError) as exc_info:
                provider._get("time_series")
        assert exc_info.value.code == "NETWORK_ERROR"

    def test_5xx_is_retryable(self, provider: TwelveDataProvider) -> None:
        resp = _mock_response("Server Error", status_code=500)
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(ProviderError) as exc_info:
                provider._get("time_series")
        assert exc_info.value.retry_safe is True

    def test_4xx_not_retryable(self, provider: TwelveDataProvider) -> None:
        resp = _mock_response("Bad Request", status_code=400)
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(ProviderError) as exc_info:
                provider._get("time_series")
        assert exc_info.value.retry_safe is False


# -----------------------------------------------------------------------
# intraday bars
# -----------------------------------------------------------------------


class TestIntradayBars:
    _intraday_data = {
        "values": [
            {
                "datetime": "2024-01-02 09:30:00",
                "open": "184.22",
                "high": "185.00",
                "low": "184.00",
                "close": "184.75",
                "volume": "1500000",
            }
        ]
    }

    @pytest.mark.parametrize(
        "interval,local,utc",
        [
            ("15m", "2026-10-30 09:30:00", "2026-10-30T13:30:00Z"),
            ("1h", "2026-11-02 09:30:00", "2026-11-02T14:30:00Z"),
            ("1h", "2026-11-02T14:30:00Z", "2026-11-02T14:30:00Z"),
        ],
    )
    def test_exchange_timestamp(
        self, provider: TwelveDataProvider, interval: str, local: str, utc: str
    ) -> None:
        data = dict(
            meta=dict(exchange_timezone="America/New_York", symbol="AAPL"),
            values=[dict(self._intraday_data["values"][0], datetime=local)],
        )
        day = date.fromisoformat(local[:10])
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            (bar,) = provider.get_price_history("AAPL", day, day, interval)
        assert bar.date == day and bar.timestamp == datetime.fromisoformat(utc)
        assert bar.timestamp.tzinfo == UTC and bar.split_adjusted is True

    def test_intraday_timestamp_parsed(self, provider: TwelveDataProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._intraday_data)
        ):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 2), "5m")
        assert len(bars) == 1
        assert bars[0].timestamp is not None

    def test_bad_bar_skipped(self, provider: TwelveDataProvider) -> None:
        data = {
            "values": [
                {
                    "datetime": "2024-01-02",
                    "open": "bad",
                    "high": "185.00",
                    "low": "184.00",
                    "close": "184.75",
                    "volume": "1500000",
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 2))
        assert bars == []


# -----------------------------------------------------------------------
# is_rate_limited / cooldown_for
# -----------------------------------------------------------------------


class TestIsRateLimited:
    def test_429_http_response(self, provider: TwelveDataProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 429
        assert provider.is_rate_limited(resp) is True

    def test_json_code_429_response(self, provider: TwelveDataProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.json.return_value = {"code": 429}
        assert provider.is_rate_limited(resp) is True

    def test_json_parse_error_returns_false(self, provider: TwelveDataProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.json.side_effect = ValueError("bad json")
        assert provider.is_rate_limited(resp) is False

    def test_exception_with_429(self, provider: TwelveDataProvider) -> None:
        exc = Exception("HTTP 429")
        assert provider.is_rate_limited(exc) is True

    def test_non_response_returns_false(self, provider: TwelveDataProvider) -> None:
        assert provider.is_rate_limited("some_data") is False

    def test_cooldown_returns_60(self, provider: TwelveDataProvider) -> None:
        assert provider.cooldown_for(None) == 60.0


# -----------------------------------------------------------------------
# get_info
# -----------------------------------------------------------------------

_PROFILE_PAYLOAD = {
    "symbol": "AAPL",
    "name": "Apple Inc",
    "exchange": "NASDAQ",
    "sector": "Technology",
    "industry": "Consumer Electronics",
    "description": "Apple Inc. designs...",
    "website": "https://www.apple.com",
    "employees": 164000,
    "country": "US",
    "currency": "USD",
}


class TestGetInfo:
    def test_returns_company_info(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(_PROFILE_PAYLOAD)):
            info = provider.get_info("AAPL")
        assert isinstance(info, CompanyInfo)
        assert info.symbol == "AAPL"
        assert info.name == "Apple Inc"
        assert info.sector == "Technology"
        assert info.employees == 164000
        assert info.source == "twelve_data"

    def test_missing_name_raises(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({})):
            with pytest.raises(ProviderError, match="No profile found"):
                provider.get_info("AAPL")

    def test_error_response_raises(self, provider: TwelveDataProvider) -> None:
        payload = {"status": "error", "message": "Not found"}
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            with pytest.raises(ProviderError):
                provider.get_info("INVALID")


# -----------------------------------------------------------------------
# get_earnings
# -----------------------------------------------------------------------

# Shape of Twelve Data /earnings (live response, 2026-12).
_EARNINGS_PAYLOAD = {
    "meta": {"symbol": "AAPL", "currency": "USD"},
    "earnings": [
        {"date": "2027-01-28", "time": "After Hours", "eps_estimate": 2.4, "eps_actual": None},
        {
            "date": "2026-11-02",
            "time": "After Hours",
            "eps_estimate": 1.98,
            "eps_actual": 2.1,
            "difference": 0.12,
            "surprise_prc": 6.06,
        },
        {
            "date": "2026-07-30",
            "time": "After Hours",
            "eps_estimate": 1.89,
            "eps_actual": 2.02,
            "difference": 0.13,
            "surprise_prc": 6.88,
        },
    ],
    "status": "ok",
}


class TestGetEarnings:
    def test_maps_reported_quarters(self, provider: TwelveDataProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(_EARNINGS_PAYLOAD)
        ) as mock_get:
            records = provider.get_earnings("AAPL")
        assert "period" not in mock_get.call_args.kwargs["params"]
        assert [r.report_date for r in records] == [date(2026, 11, 2), date(2026, 7, 30)]
        assert all(r.fiscal_date is None and r.period == "unknown" for r in records)
        first = records[0]
        assert isinstance(first, EarningsRecord)
        assert (first.eps_actual, first.eps_estimate, first.eps_surprise) == (2.1, 1.98, 0.12)
        assert first.report_date == date(2026, 11, 2)
        assert first.source == "twelve_data"

    def test_empty_earnings(self, provider: TwelveDataProvider) -> None:
        payload = {"status": "ok", "earnings": []}
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            assert provider.get_earnings("AAPL") == []


class TestPlanGated:
    """The free plan answers 403 for /profile and /earnings outside its demo symbols."""

    _BODY = {
        "code": 403,
        "message": "/profile is available exclusively with grow",
        "status": "error",
    }

    def test_http_403_is_not_supported(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._BODY, 403)):
            with pytest.raises(NotSupportedError) as exc_info:
                provider.get_info("MSFT")
        assert exc_info.value.http_status == 403

    def test_error_body_403_is_not_supported(self, provider: TwelveDataProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._BODY)):
            with pytest.raises(NotSupportedError):
                provider.get_earnings("MSFT")


# -----------------------------------------------------------------------
# Supports
# -----------------------------------------------------------------------


class TestTwelveDataSupports:
    def test_new_endpoints_supported(self, provider: TwelveDataProvider) -> None:
        assert provider.supports("info")
        assert provider.supports("earnings")
        assert not provider.supports("news")  # Twelve Data has no /news endpoint

    def test_still_unsupported(self, provider: TwelveDataProvider) -> None:
        assert not provider.supports("dcf")
        assert not provider.supports("insider_trades")
        assert not provider.supports("option_chain")
