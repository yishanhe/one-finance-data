"""Unit tests for FinnhubProvider with mocked httpx responses."""

from __future__ import annotations

import json
from datetime import date
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from onefinance.core.errors import ConfigError, NotSupportedError, ProviderError, RateLimitError
from onefinance.core.models import (
    AnalystData,
    CompanyInfo,
    CorporateAction,
    EarningsCalendarEntry,
    EarningsRecord,
    EconomicEvent,
    FinancialRatios,
    ForwardEstimates,
    FundHolding,
    IncomeStatement,
    InsiderTrade,
    IpoCalendarEntry,
    MarketStatus,
    NewsArticle,
    PriceBar,
    Quote,
    RatingChange,
    SymbolMatch,
)
from onefinance.providers.finnhub import FinnhubProvider


@pytest.fixture
def provider() -> FinnhubProvider:
    return FinnhubProvider(api_key="test_key", timeout=5)


def _mock_response(
    data: Any,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = data
    resp.text = json.dumps(data) if not isinstance(data, str) else data
    resp.headers = headers or {}
    return resp


# -----------------------------------------------------------------------
# Constructor
# -----------------------------------------------------------------------


class TestConstructor:
    def test_api_key_from_param(self) -> None:
        p = FinnhubProvider(api_key="my_key")
        assert p._api_key == "my_key"

    def test_api_key_from_env(self) -> None:
        with patch.dict("os.environ", {"FINNHUB_API_KEY": "env_key"}):
            p = FinnhubProvider()
            assert p._api_key == "env_key"

    def test_missing_key_raises(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with pytest.raises(ConfigError):
                FinnhubProvider()

    def test_name(self) -> None:
        p = FinnhubProvider(api_key="k")
        assert p.name == "finnhub"


# -----------------------------------------------------------------------
# Rate-limit detection
# -----------------------------------------------------------------------


class TestRateLimitDetection:
    def test_http_429_raises_rate_limit(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response({}, 429, {"Retry-After": "120"}),
        ):
            with pytest.raises(RateLimitError) as exc_info:
                provider._get("quote", {"symbol": "AAPL"})
        assert exc_info.value.retry_after_seconds == 120

    def test_http_429_default_cooldown(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response({}, 429, {}),
        ):
            with pytest.raises(RateLimitError) as exc_info:
                provider._get("quote", {})
        assert exc_info.value.retry_after_seconds == 60

    def test_non_200_raises_provider_error(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client,
            "get",
            return_value=_mock_response("Server Error", 500),
        ):
            with pytest.raises(ProviderError):
                provider._get("quote", {})


# -----------------------------------------------------------------------
# get_price_history
# -----------------------------------------------------------------------


class TestGetPriceHistory:
    _candle_data = {
        "c": [185.64, 186.01],
        "h": [186.50, 186.90],
        "l": [184.00, 185.20],
        "o": [184.50, 185.64],
        "t": [1704153600, 1704240000],  # 2024-01-02, 2024-01-03 UTC
        "v": [52000000, 48000000],
        "s": "ok",
    }

    def test_returns_price_bars(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._candle_data)):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert len(bars) == 2
        assert all(isinstance(b, PriceBar) for b in bars)
        assert bars[0].symbol == "AAPL"
        assert bars[0].close == 185.64
        assert bars[0].volume == 52000000
        assert bars[0].source == "finnhub"

    def test_no_data_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"s": "no_data"})):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert bars == []

    def test_symbol_uppercased(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._candle_data)):
            bars = provider.get_price_history("aapl", date(2024, 1, 2), date(2024, 1, 3))
        assert bars[0].symbol == "AAPL"

    def test_adj_close_equals_close(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._candle_data)):
            bars = provider.get_price_history("AAPL", date(2024, 1, 2), date(2024, 1, 3))
        assert bars[0].adj_close == bars[0].close


# -----------------------------------------------------------------------
# get_quote
# -----------------------------------------------------------------------


class TestGetQuote:
    _quote_data = {
        "c": 185.64,
        "d": 1.64,
        "dp": 0.89,
        "h": 186.00,
        "l": 184.50,
        "o": 184.80,
        "pc": 184.00,
        "t": 1704204000,
        "v": 52000000,
    }

    def test_returns_quote(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._quote_data)):
            q = provider.get_quote("AAPL")
        assert isinstance(q, Quote)
        assert q.symbol == "AAPL"
        assert q.price == 185.64
        assert q.source == "finnhub"
        assert q.prev_close == 184.00
        assert q.change_pct == pytest.approx((185.64 - 184.00) / 184.00 * 100, rel=1e-4)

    def test_missing_prev_close_leaves_change_pct_none(self, provider: FinnhubProvider) -> None:
        data = {**self._quote_data, "pc": None}
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            q = provider.get_quote("AAPL")
        assert q.prev_close is None
        assert q.change_pct is None

    def test_no_data_raises(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"c": None})):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_quote("AAPL")
        assert exc_info.value.code == "DATA_NOT_FOUND"

    def test_symbol_uppercased(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._quote_data)):
            q = provider.get_quote("aapl")
        assert q.symbol == "AAPL"


# -----------------------------------------------------------------------
# get_info
# -----------------------------------------------------------------------


class TestGetInfo:
    _profile_data = {
        "name": "Apple Inc",
        "exchange": "NASDAQ NMS - GLOBAL MARKET",
        "finnhubIndustry": "Technology",
        "country": "US",
        "currency": "USD",
        "marketCapitalization": 2900000.0,
        "weburl": "https://www.apple.com/",
        "ticker": "AAPL",
    }

    def test_returns_company_info(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._profile_data)):
            info = provider.get_info("AAPL")
        assert isinstance(info, CompanyInfo)
        assert info.name == "Apple Inc"
        assert info.industry == "Technology"
        assert info.country == "US"
        assert info.currency == "USD"
        assert info.source == "finnhub"

    def test_market_cap_converted_from_millions(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._profile_data)):
            info = provider.get_info("AAPL")
        assert info.market_cap == 2_900_000.0 * 1_000_000

    def test_empty_response_raises(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({})):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_info("FAKE")
        assert exc_info.value.code == "SYMBOL_NOT_FOUND"


# -----------------------------------------------------------------------
# get_financials
# -----------------------------------------------------------------------


class TestFinancialsRequest:
    def test_uses_stock_financials_reported_path(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response({"data": []})
        ) as mock_get:
            provider.get_financials("AAPL", "income", "annual")
        assert mock_get.call_args.args[0].endswith("/stock/financials-reported")

    def test_non_json_body_raises_provider_error(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.text = "<a href='/'>Found</a>"
        resp.headers = {}
        resp.json.side_effect = ValueError("Expecting value")
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(ProviderError, match="non-JSON"):
                provider.get_financials("AAPL", "income", "annual")


class TestGetFinancials:
    def test_quarterly_request_can_return_cumulative_income(
        self, provider: FinnhubProvider
    ) -> None:
        item = {
            "year": 2027,
            "quarter": 3,
            "startDate": "2026-01-26 00:00:00",
            "endDate": "2026-10-25 00:00:00",
            "filedDate": "2026-12-09",
            "acceptedDate": "2026-12-09T12:00:00Z",
            "report": {"ic": [{"concept": "us-gaap_Revenues", "value": 10}]},
        }
        with patch.object(provider, "_get", return_value={"data": [item]}):
            row = provider.get_financials("NVDA", "income", "quarterly")[0]
        assert row.period == "2027-Q3" and row.period_basis == "issuer"
        assert (row.period_kind, row.period_days) == ("ytd", 273)
        assert row.fiscal_start == date(2026, 1, 26)
        assert row.filing_date == date(2026, 12, 9)
        assert row.accepted_at is not None
        assert row.accepted_at.isoformat() == "2026-12-09T12:00:00+00:00"

    _income_data = {
        "data": [
            {
                "endDate": "2023-09-30",
                "year": 2023,
                "quarter": 0,
                "report": {
                    "ic": [
                        {
                            "concept": "us-gaap:IncomeTaxExpenseBenefit",
                            "unit": "USD",
                            "value": -100,
                        },
                        {
                            "concept": "us-gaap:Revenues",
                            "label": "Revenue",
                            "unit": "USD",
                            "value": 383285000000,
                        },
                        {
                            "concept": "us-gaap:CostOfRevenue",
                            "label": "Cost",
                            "unit": "USD",
                            "value": 214137000000,
                        },
                        {
                            "concept": "us-gaap:GrossProfit",
                            "label": "Gross Profit",
                            "unit": "USD",
                            "value": 169148000000,
                        },
                        {
                            "concept": "us-gaap:OperatingIncomeLoss",
                            "label": "Op Income",
                            "unit": "USD",
                            "value": 114301000000,
                        },
                        {
                            "concept": "us-gaap:NetIncomeLoss",
                            "label": "Net Income",
                            "unit": "USD",
                            "value": 96995000000,
                        },
                        {
                            "concept": "us-gaap:EarningsPerShareBasic",
                            "label": "EPS Basic",
                            "unit": "USD/shares",
                            "value": 6.16,
                        },
                        {
                            "concept": "us-gaap:EarningsPerShareDiluted",
                            "label": "EPS Diluted",
                            "unit": "USD/shares",
                            "value": 6.13,
                        },
                    ],
                    "bs": [],
                    "cf": [],
                },
            }
        ],
    }

    def test_income_statement(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._income_data)):
            results = provider.get_financials("AAPL", "income", "annual")
        assert len(results) == 1
        stmt = results[0]
        assert isinstance(stmt, IncomeStatement)
        assert stmt.revenue == 383285000000
        assert stmt.income_tax_expense == -100
        assert stmt.ebit is None and stmt.operating_income == 114301000000
        assert stmt.net_income == 96995000000
        assert stmt.net_income_attributable == 96995000000
        assert stmt.period == "2023-FY"
        assert stmt.source == "finnhub"

    def test_income_statement_accepts_underscore_concepts(self, provider: FinnhubProvider) -> None:
        payload = {
            "data": [
                {
                    "endDate": "2023-09-30",
                    "year": 2023,
                    "quarter": 0,
                    "report": {
                        "ic": [
                            {
                                "concept": "us-gaap_Revenues",
                                "value": 383285000000,
                            },
                            {
                                "concept": "us-gaap_NetIncomeLoss",
                                "value": 96995000000,
                            },
                            {
                                "concept": "us-gaap_WeightedAverageNumberOfSharesOutstandingBasic",
                                "value": 15000000000,
                            },
                            {
                                "concept": (
                                    "us-gaap_WeightedAverageNumberOfDilutedSharesOutstanding"
                                ),
                                "value": 15100000000,
                            },
                        ]
                    },
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            stmt = provider.get_financials("AAPL", "income", "annual")[0]
        assert isinstance(stmt, IncomeStatement)
        assert stmt.revenue == 383285000000
        assert stmt.net_income_attributable == 96995000000
        assert stmt.net_income_common == 96995000000
        assert stmt.weighted_avg_shares_basic == 15000000000
        assert stmt.weighted_avg_shares_diluted == 15100000000

    def test_invalid_statement_raises(self, provider: FinnhubProvider) -> None:
        with pytest.raises(ProviderError) as exc_info:
            provider.get_financials("AAPL", "invalid", "annual")
        assert exc_info.value.code == "INVALID_ARGUMENT"

    def test_empty_data_returns_empty_list(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"data": []})):
            results = provider.get_financials("AAPL", "income", "annual")
        assert results == []


# -----------------------------------------------------------------------
# get_ratios
# -----------------------------------------------------------------------


class TestGetRatios:
    _metric_data = {
        "metric": {
            "peAnnual": 29.5,
            "pbAnnual": 47.3,
            "psTTM": 7.8,
            "roeTTM": 1.56,
            "roaRfy": 0.28,
            "grossMarginTTM": 0.443,
            "operatingMarginTTM": 0.298,
            "netProfitMarginTTM": 0.253,
            "dividendYieldIndicatedAnnual": 0.0051,
            "currentRatioAnnual": 0.99,
            "totalDebt/totalEquityAnnual": 1.79,
        }
    }

    def test_returns_ratios(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._metric_data)):
            results = provider.get_ratios("AAPL", "annual")
        assert len(results) == 1
        r = results[0]
        assert isinstance(r, FinancialRatios)
        assert r.pe_ratio == 29.5
        assert r.pb_ratio == 47.3
        assert r.source == "finnhub"
        assert r.fiscal_date is None  # /stock/metric has no period end

    def test_empty_metric_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"metric": {}})):
            results = provider.get_ratios("AAPL", "annual")
        assert results == []


# -----------------------------------------------------------------------
# get_earnings
# -----------------------------------------------------------------------


class TestGetEarnings:
    _earnings_data = [
        {
            "actual": 2.18,
            "estimate": 2.10,
            "period": "2024-03-31",
            "quarter": 2,
            "surprise": 0.08,
            "surprisePercent": 3.81,
            "year": 2024,
        },
        {
            "actual": 2.46,
            "estimate": 2.35,
            "period": "2023-12-31",
            "quarter": 1,
            "surprise": 0.11,
            "surprisePercent": 4.68,
            "year": 2024,
        },
    ]

    def test_returns_earnings(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._earnings_data)
        ):
            results = provider.get_earnings("AAPL")
        assert len(results) == 2
        assert all(isinstance(r, EarningsRecord) for r in results)
        assert results[0].eps_actual == 2.18
        assert results[0].eps_estimate == 2.10
        assert results[0].eps_surprise == 0.08
        assert results[0].period == "2024-Q2"
        assert results[0].period_basis == "issuer"
        assert (results[0].fiscal_year, results[0].fiscal_quarter) == (2024, 2)
        assert results[0].fiscal_date == date(2024, 3, 31)
        assert results[0].report_date is None
        assert results[0].source == "finnhub"

    def test_empty_response_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response([])):
            results = provider.get_earnings("AAPL")
        assert results == []

    def test_revenue_fields_are_none(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._earnings_data)
        ):
            results = provider.get_earnings("AAPL")
        assert results[0].revenue_actual is None
        assert results[0].revenue_estimate is None


# -----------------------------------------------------------------------
# get_insider_trades
# -----------------------------------------------------------------------


class TestGetInsiderTrades:
    _trades_data = {
        "data": [
            {
                "change": -50000,
                "filingDate": "2024-01-15",
                "name": "Tim Cook",
                "share": 3000000,
                "source": "A",
                "symbol": "AAPL",
                "transactionDate": "2024-01-12",
                "transactionPrice": 185.64,
                "transactionCode": "S",
            },
            {
                "change": 10000,
                "filingDate": "2024-01-10",
                "name": "Luca Maestri",
                "share": 500000,
                "source": "O",
                "symbol": "AAPL",
                "transactionDate": "2024-01-09",
                "transactionPrice": 183.00,
                "transactionCode": "P",
            },
        ]
    }

    def test_returns_trades(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._trades_data)):
            results = provider.get_insider_trades("AAPL")
        assert len(results) == 2
        assert all(isinstance(r, InsiderTrade) for r in results)
        assert results[0].insider_name == "Tim Cook"
        assert results[0].trade_type == "sell"
        assert results[1].trade_type == "buy"
        assert results[0].source == "finnhub"

    def test_since_filter(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._trades_data)):
            results = provider.get_insider_trades("AAPL", since=date(2024, 1, 12))
        assert len(results) == 1
        assert results[0].insider_name == "Tim Cook"

    def test_empty_data_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"data": []})):
            results = provider.get_insider_trades("AAPL")
        assert results == []


# -----------------------------------------------------------------------
# XBRL field selection and evidence
# -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second", "expected", "selected"),
    [
        ("100.5", "200", 100.5, "us-gaap:Revenues"),
        ("bad", "200", 200, "us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("bad", "bad", None, None),
        (None, None, None, None),
        (0, "500", 0, "us-gaap:Revenues"),
    ],
)
def test_xbrl_selection_and_citations(
    provider: FinnhubProvider, first: Any, second: Any, expected: float | None, selected: str | None
) -> None:
    concepts = [
        {"concept": k, "value": v, "unit": "usd"}
        for k, v in (
            ("us-gaap:Revenues", first),
            ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", second),
        )
        if v is not None
    ]
    entry = {
        "endDate": "2026-09-26",
        "accessNumber": "0000320193-26-000026",
        "cik": "320193",
        "form": "10-K",
        "report": {"ic": concepts},
    }
    with patch.object(provider, "_get", return_value={"data": [entry]}):
        row = provider.get_financials("AAPL", "income", "annual")[0]
    assert isinstance(row, IncomeStatement)
    assert row.revenue == expected
    if selected is None:
        assert "revenue" not in row.citations
    else:
        ref = row.citations["revenue"]
        assert ref.source_field == selected and ref.raw_value == expected
        assert ref.unit == "usd" and ref.tag == selected.replace("_", ":")
        assert ref.form == "10-K" and ref.accession == entry["accessNumber"]
        assert (
            ref.url
            == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/0000320193-26-000026-index.html"
        )


# -----------------------------------------------------------------------
# get_news
# -----------------------------------------------------------------------


class TestGetNews:
    _news_data = [
        {
            "headline": "Apple Reports Record Revenue",
            "source": "Reuters",
            "url": "https://reuters.com/apple",
            "datetime": 1704196800,
            "summary": "Apple beat Q1 estimates...",
        },
        {
            "headline": "Apple Unveils New Product",
            "source": "Bloomberg",
            "url": "https://bloomberg.com/apple",
            "datetime": 1704110400,
            "summary": "Apple announced...",
        },
    ]

    def test_unknown_times_and_january_window(self, provider: FinnhubProvider) -> None:
        from freezegun import freeze_time

        with (
            freeze_time("2027-01-01"),
            patch.object(
                provider,
                "_get",
                return_value=[
                    {"headline": "one"},
                    {"headline": "two", "datetime": 0},
                    {"headline": "three", "datetime": "bad"},
                ],
            ) as fetch,
        ):
            articles = provider.get_news("AAPL")
        assert len(articles) == 3 and all(a.published_at is None for a in articles)
        assert fetch.call_args.kwargs["params"]["from"] == "2026-12-02"

    def test_returns_articles(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._news_data)):
            articles = provider.get_news("AAPL")
        assert len(articles) == 2
        assert all(isinstance(a, NewsArticle) for a in articles)
        assert articles[0].title == "Apple Reports Record Revenue"
        assert articles[0].publisher == "Reuters"
        assert articles[0].source == "finnhub"

    def test_empty_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response([])):
            articles = provider.get_news("AAPL")
        assert articles == []

    def test_non_list_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({})):
            articles = provider.get_news("AAPL")
        assert articles == []

    def test_limit_respected(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._news_data * 3)
        ):
            articles = provider.get_news("AAPL", limit=3)
        assert len(articles) == 3


# -----------------------------------------------------------------------
# get_analyst_data
# -----------------------------------------------------------------------


class TestGetAnalystData:
    _pt_data = {
        "targetHigh": 220.0,
        "targetLow": 160.0,
        "targetMean": 195.0,
        "targetMedian": 197.0,
    }
    _rec_data = [{"buy": 25, "hold": 10, "sell": 3, "strongBuy": 15, "strongSell": 1}]

    def test_returns_analyst_data(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response(self._pt_data), _mock_response(self._rec_data)]
        with patch.object(provider._client, "get", side_effect=responses):
            data = provider.get_analyst_data("AAPL")
        assert isinstance(data, AnalystData)
        assert data.target_high == 220.0
        assert data.target_mean == 195.0
        assert data.rating_buy == 25
        assert data.source == "finnhub"

    def test_empty_both_raises(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response({}), _mock_response([])]
        with patch.object(provider._client, "get", side_effect=responses):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_analyst_data("AAPL")
        assert exc_info.value.code == "SYMBOL_NOT_FOUND"

    def test_recommendation_list_used(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response({}), _mock_response(self._rec_data)]
        with patch.object(provider._client, "get", side_effect=responses):
            data = provider.get_analyst_data("AAPL")
        assert data.rating_buy == 25


# -----------------------------------------------------------------------
# get_forward_estimates
# -----------------------------------------------------------------------


class TestGetForwardEstimates:
    def test_frequency_and_date_separate_consensus_rows(self, provider: FinnhubProvider) -> None:
        responses = [
            _mock_response({"freq": "annual", "data": [{"period": "2026-12-31", "revenueAvg": 1}]}),
            _mock_response(
                {
                    "freq": "quarterly",
                    "data": [
                        {"period": "2026-12-31", "epsAvg": 2},
                        {"period": "FY+2", "epsAvg": 3},
                    ],
                }
            ),
        ]
        with patch.object(provider._client, "get", side_effect=responses):
            annual, quarter, relative = provider.get_forward_estimates("TEST")
        assert annual.frequency == "annual" and annual.eps_estimate is None
        assert annual.fiscal_date == quarter.fiscal_date == date(2026, 12, 31)
        assert quarter.frequency == "quarterly" and quarter.revenue_estimate is None
        assert relative.fiscal_date is None and relative.eps_estimate == 3

    _rev_data = {
        "data": [
            {"period": "2024-12-31", "revenueAvg": 400_000_000_000},
            {"period": "2025-12-31", "revenueAvg": 430_000_000_000},
        ]
    }
    _eps_data = {
        "data": [
            {"period": "2024-12-31", "epsAvg": 6.80},
            {"period": "2025-12-31", "epsAvg": 7.50},
        ]
    }

    def test_returns_estimates(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response(self._rev_data), _mock_response(self._eps_data)]
        with patch.object(provider._client, "get", side_effect=responses):
            results = provider.get_forward_estimates("AAPL")
        assert len(results) == 2
        assert all(isinstance(r, ForwardEstimates) for r in results)
        assert results[0].source == "finnhub"

    def test_empty_returns_empty(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response({}), _mock_response({})]
        with patch.object(provider._client, "get", side_effect=responses):
            results = provider.get_forward_estimates("AAPL")
        assert results == []

    def test_period_without_period_key_skipped(self, provider: FinnhubProvider) -> None:
        rev_data = {"data": [{"revenueAvg": 400e9}]}  # no "period" key
        responses = [_mock_response(rev_data), _mock_response({})]
        with patch.object(provider._client, "get", side_effect=responses):
            results = provider.get_forward_estimates("AAPL")
        assert results == []


# -----------------------------------------------------------------------
# is_rate_limited / cooldown_for
# -----------------------------------------------------------------------


class TestIsRateLimited:
    def test_429_http_response_is_rate_limited(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 429
        assert provider.is_rate_limited(resp) is True

    def test_200_http_response_not_rate_limited(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        assert provider.is_rate_limited(resp) is False

    def test_exception_with_429_string(self, provider: FinnhubProvider) -> None:
        exc = Exception("HTTP 429 Too Many Requests")
        assert provider.is_rate_limited(exc) is True

    def test_non_exception_not_rate_limited(self, provider: FinnhubProvider) -> None:
        assert provider.is_rate_limited("some_data") is False

    def test_cooldown_uses_retry_after_header(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.headers = {"Retry-After": "120"}
        assert provider.cooldown_for(resp) == 120.0

    def test_cooldown_default_when_no_header(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.headers = {}
        assert provider.cooldown_for(resp) == 60.0

    def test_cooldown_non_response_default(self, provider: FinnhubProvider) -> None:
        assert provider.cooldown_for(None) == 60.0

    def test_cooldown_bad_retry_after_header_returns_default(
        self, provider: FinnhubProvider
    ) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.headers = {"Retry-After": "not-a-number"}
        assert provider.cooldown_for(resp) == 60.0


# -----------------------------------------------------------------------
# _get helper — non-200 response
# -----------------------------------------------------------------------


class TestGetHelper:
    def test_403_raises_not_supported(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 403
        resp.text = '{"error":"You don\'t have access to this resource"}'
        with patch.object(provider._client, "get", return_value=resp):
            from onefinance.core.errors import NotSupportedError

            with pytest.raises(NotSupportedError) as exc_info:
                provider._get("stock/candle")
        assert exc_info.value.code == "NOT_SUPPORTED"
        assert exc_info.value.http_status == 403

    def test_non_200_non_403_raises_provider_error(self, provider: FinnhubProvider) -> None:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 500
        resp.text = "Internal Server Error"
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(ProviderError) as exc_info:
                provider._get("stock/metric")
        assert exc_info.value.code == "NETWORK_ERROR"


# -----------------------------------------------------------------------
# get_financials — balance sheet and cashflow
# -----------------------------------------------------------------------


class TestGetFinancialsBalanceAndCash:
    _xbrl_data = {
        "data": [
            {
                "endDate": "2023-09-30",
                "year": 2023,
                "quarter": 0,
                "report": {
                    "bs": [
                        {"concept": "us-gaap_AccountsPayableCurrent", "value": 203},
                        {"concept": "us-gaap_RetainedEarningsAccumulatedDeficit", "value": -20},
                        {"concept": "us-gaap:Assets", "value": 352_755_000_000},
                        {"concept": "us-gaap:Liabilities", "value": 290_455_000_000},
                        {
                            "concept": "us-gaap:StockholdersEquity",
                            "value": 62_146_000_000,
                        },
                        {
                            "concept": "us-gaap:CashAndCashEquivalentsAtCarryingValue",
                            "value": 29_965_000_000,
                        },
                        {"concept": "us-gaap:LongTermDebt", "value": 95_281_000_000},
                        {"concept": "us-gaap_ShortTermBorrowings", "value": 0},
                    ],
                    "ic": [],
                    "cf": [],
                },
            }
        ]
    }

    def test_returns_balance_sheet(self, provider: FinnhubProvider) -> None:
        from onefinance.core.models import BalanceSheet

        with patch.object(provider._client, "get", return_value=_mock_response(self._xbrl_data)):
            results = provider.get_financials("AAPL", statement="balance", period="annual")
        assert len(results) == 1
        assert isinstance(results[0], BalanceSheet)
        assert results[0].total_assets == 352_755_000_000
        assert results[0].accounts_payable == 203 and results[0].retained_earnings == -20
        assert results[0].total_debt is None
        assert results[0].long_term_debt == 95_281_000_000
        assert results[0].short_term_borrowings == 0

    def test_returns_cashflow(self, provider: FinnhubProvider) -> None:
        from onefinance.core.models import CashFlow

        cf_data = {
            "data": [
                {
                    "endDate": "2023-09-30",
                    "year": 2023,
                    "quarter": 0,
                    "report": {
                        "bs": [],
                        "ic": [],
                        "cf": [
                            {
                                "concept": "us-gaap:NetCashProvidedByUsedInOperatingActivities",
                                "value": 110_543_000_000,
                            },
                            {
                                "concept": "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
                                "value": 10_959_000_000,
                            },
                            {"concept": "us-gaap:PaymentsOfDividends", "value": 14_992_000_000},
                            {
                                "concept": "us-gaap_PaymentsToAcquireProductiveAssets",
                                "value": 12_000_000_000,
                            },
                        ],
                    },
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(cf_data)):
            results = provider.get_financials("AAPL", statement="cashflow", period="annual")
        assert len(results) == 1
        assert isinstance(results[0], CashFlow)
        assert results[0].operating_cash_flow == 110_543_000_000
        assert results[0].free_cash_flow == 99_584_000_000
        assert results[0].cash_after_productive_asset_purchases == 98_543_000_000

    def test_invalid_end_date_skipped(self, provider: FinnhubProvider) -> None:
        bad_data = {
            "data": [
                {
                    "endDate": "not-a-date",
                    "year": 2023,
                    "quarter": 1,
                    "report": {"bs": [], "ic": [], "cf": []},
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(bad_data)):
            results = provider.get_financials("AAPL", statement="balance", period="annual")
        assert results == []


# -----------------------------------------------------------------------
# get_earnings / get_insider_trades edge cases
# -----------------------------------------------------------------------


class TestGetEarningsEdgeCases:
    def test_invalid_period_date_skipped(self, provider: FinnhubProvider) -> None:
        data = [{"period": "not-a-date", "actual": 2.18, "estimate": 2.10}]
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            results = provider.get_earnings("AAPL")
        assert results == []


class TestGetInsiderTradesEdgeCases:
    def test_missing_filing_date_skipped(self, provider: FinnhubProvider) -> None:
        data = {
            "data": [
                {"name": "Tim Cook", "change": -50000, "transactionCode": "S"},
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            results = provider.get_insider_trades("AAPL")
        assert results == []

    def test_invalid_filing_date_skipped(self, provider: FinnhubProvider) -> None:
        data = {
            "data": [
                {
                    "filingDate": "not-a-date",
                    "name": "Tim Cook",
                    "change": -50000,
                    "transactionCode": "S",
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            results = provider.get_insider_trades("AAPL")
        assert results == []

    def test_exercise_trade_type(self, provider: FinnhubProvider) -> None:
        data = {
            "data": [
                {
                    "filingDate": "2024-01-15",
                    "transactionDate": "2024-01-12",
                    "name": "Tim Cook",
                    "change": 10000,
                    "transactionCode": "M",
                    "transactionPrice": 150.0,
                    "share": 300000,
                    "source": "A",
                }
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(data)):
            results = provider.get_insider_trades("AAPL")
        assert len(results) == 1
        assert results[0].trade_type == "exercise"


# -----------------------------------------------------------------------
# get_forward_estimates — eps data period without key
# -----------------------------------------------------------------------


class TestGetForwardEstimatesEdgeCases:
    def test_eps_without_period_skipped(self, provider: FinnhubProvider) -> None:
        rev_data: dict[str, object] = {}
        eps_data = {"data": [{"epsAvg": 6.80}]}  # no "period" key
        responses = [_mock_response(rev_data), _mock_response(eps_data)]
        with patch.object(provider._client, "get", side_effect=responses):
            results = provider.get_forward_estimates("AAPL")
        assert results == []


# -----------------------------------------------------------------------
# get_earnings_calendar
# -----------------------------------------------------------------------


class TestGetNextEarnings:
    def test_symbol_query_returns_earliest_report(self, provider: FinnhubProvider) -> None:
        payload = {
            "earningsCalendar": [
                {"date": "2027-04-30", "symbol": "AAPL", "hour": "amc", "year": 2027, "quarter": 2},
                {"date": "2027-01-28", "symbol": "AAPL", "hour": "amc", "year": 2027, "quarter": 1},
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(payload)) as get:
            entry = provider.get_next_earnings("aapl")
        assert (entry.report_date, entry.quarter, entry.time_of_day) == (
            date(2027, 1, 28),
            1,
            "amc",
        )
        assert get.call_args.kwargs["params"]["symbol"] == "AAPL"

    def test_no_upcoming_report_is_data_not_found(self, provider: FinnhubProvider) -> None:
        empty = _mock_response({"earningsCalendar": []})
        with patch.object(provider._client, "get", return_value=empty):
            with pytest.raises(ProviderError) as exc_info:
                provider.get_next_earnings("SPY")
        assert exc_info.value.code == "DATA_NOT_FOUND"


class TestGetEarningsCalendar:
    _calendar_payload = {
        "earningsCalendar": [
            {
                "date": "2026-06-05",
                "epsActual": None,
                "epsEstimate": 1.40,
                "hour": "amc",
                "quarter": 3,
                "revenueActual": None,
                "revenueEstimate": 94500000000.0,
                "symbol": "AAPL",
                "year": 2026,
            },
            {
                "date": "2026-06-04",
                "epsActual": 3.12,
                "epsEstimate": 3.10,
                "hour": "bmo",
                "quarter": 2,
                "revenueActual": 70100000000.0,
                "revenueEstimate": 70000000000.0,
                "symbol": "MSFT",
                "year": 2026,
            },
        ]
    }

    def test_returns_entries(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._calendar_payload)
        ):
            results = provider.get_earnings_calendar()
        assert len(results) == 2
        assert all(isinstance(r, EarningsCalendarEntry) for r in results)

    def test_field_mapping(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._calendar_payload)
        ):
            results = provider.get_earnings_calendar()
        aapl = next(r for r in results if r.symbol == "AAPL")
        assert aapl.report_date == date(2026, 6, 5)
        assert aapl.eps_estimate == 1.40
        assert aapl.eps_actual is None
        assert aapl.time_of_day == "amc"
        assert aapl.quarter == 3
        assert aapl.year == 2026
        assert aapl.source == "finnhub"

    def test_bmo_time_of_day(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._calendar_payload)
        ):
            results = provider.get_earnings_calendar()
        msft = next(r for r in results if r.symbol == "MSFT")
        assert msft.time_of_day == "bmo"

    def test_empty_hour_maps_to_none(self, provider: FinnhubProvider) -> None:
        payload = {
            "earningsCalendar": [
                {"symbol": "XYZ", "date": "2026-06-05", "hour": "", "quarter": 1, "year": 2026}
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            results = provider.get_earnings_calendar()
        assert results[0].time_of_day is None

    def test_date_range_passed(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response(self._calendar_payload)
        ) as mock_get:
            provider.get_earnings_calendar(start=date(2026, 6, 1), end=date(2026, 6, 7))
        call_kwargs = mock_get.call_args
        params = call_kwargs[1].get("params", call_kwargs[0][1] if len(call_kwargs[0]) > 1 else {})
        assert "from" in params or "from" in str(call_kwargs)

    def test_empty_calendar_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response({"earningsCalendar": []})
        ):
            results = provider.get_earnings_calendar()
        assert results == []

    def test_non_dict_response_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response([])):
            results = provider.get_earnings_calendar()
        assert results == []

    def test_skips_entry_without_symbol(self, provider: FinnhubProvider) -> None:
        payload = {
            "earningsCalendar": [
                {"date": "2026-06-05", "hour": "amc"},
                {"symbol": "AAPL", "date": "2026-06-05", "hour": "amc"},
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            results = provider.get_earnings_calendar()
        assert len(results) == 1
        assert results[0].symbol == "AAPL"

    def test_supports_earnings_calendar_endpoint(self, provider: FinnhubProvider) -> None:
        assert provider.supports("earnings_calendar") is True


class TestGetCorporateActions:
    def test_returns_dividends(self, provider: FinnhubProvider) -> None:
        div_payload = [
            {"date": "2024-08-09", "amount": 0.25, "symbol": "AAPL", "currency": "USD"},
            {"date": "2024-05-10", "amount": 0.25, "symbol": "AAPL", "currency": "USD"},
        ]
        split_payload: list[dict[str, object]] = []
        responses = [_mock_response(div_payload), _mock_response(split_payload)]
        with patch.object(provider._client, "get", side_effect=responses):
            actions = provider.get_corporate_actions("AAPL")
        assert len(actions) == 2
        assert all(isinstance(a, CorporateAction) for a in actions)
        assert all(a.action_type == "dividend" for a in actions)
        assert actions[0].amount == 0.25
        assert actions[0].source == "finnhub"

    def test_returns_splits(self, provider: FinnhubProvider) -> None:
        div_payload: list[dict[str, object]] = []
        split_payload = [
            {"date": "2020-08-28", "fromFactor": 1, "toFactor": 4, "symbol": "AAPL"},
        ]
        responses = [_mock_response(div_payload), _mock_response(split_payload)]
        with patch.object(provider._client, "get", side_effect=responses):
            actions = provider.get_corporate_actions("AAPL")
        assert len(actions) == 1
        assert actions[0].action_type == "split"
        assert actions[0].split_ratio == 4.0

    def test_sorted_descending(self, provider: FinnhubProvider) -> None:
        div_payload = [
            {"date": "2024-02-09", "amount": 0.24, "symbol": "AAPL"},
            {"date": "2024-08-09", "amount": 0.25, "symbol": "AAPL"},
        ]
        responses = [_mock_response(div_payload), _mock_response([])]
        with patch.object(provider._client, "get", side_effect=responses):
            actions = provider.get_corporate_actions("AAPL")
        assert actions[0].date > actions[1].date

    def test_returns_empty_on_no_data(self, provider: FinnhubProvider) -> None:
        responses = [_mock_response([]), _mock_response([])]
        with patch.object(provider._client, "get", side_effect=responses):
            actions = provider.get_corporate_actions("AAPL")
        assert actions == []

    def test_supports_corporate_actions_endpoint(self, provider: FinnhubProvider) -> None:
        assert provider.supports("corporate_actions") is True


# -----------------------------------------------------------------------
# get_economic_calendar
# -----------------------------------------------------------------------


class TestGetEconomicCalendar:
    _payload = {
        "economicCalendar": [
            {
                "event": "Initial Jobless Claims",
                "time": "2025-07-03 08:30:00",
                "country": "US",
                "currency": "USD",
                "unit": "K",
                "estimate": 238.0,
                "actual": None,
                "prev": 234.0,
                "impact": 2,
            },
            {
                "event": "GDP Growth Rate",
                "time": "2025-07-30",
                "country": "US",
                "currency": "USD",
                "unit": "%",
                "estimate": 2.0,
                "actual": None,
                "prev": 1.4,
                "impact": 2,
            },
        ]
    }

    def test_returns_events(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._payload)):
            results = provider.get_economic_calendar()
        assert len(results) == 2
        assert all(isinstance(r, EconomicEvent) for r in results)
        assert results[0].event == "Initial Jobless Claims"
        assert results[0].event_time == "08:30"
        assert results[0].country == "US"
        assert results[0].impact == "high"
        assert results[0].previous == 234.0
        assert (results[0].timezone, results[0].timezone_basis, results[0].scheduled_at) == (
            None,
            "unknown",
            None,
        )
        assert (
            results[0].unit_basis,
            results[0].prior_basis,
            results[0].prior_revision_status,
        ) == ("provider", "provider_unspecified", "unknown")
        assert results[0].source == "finnhub"

    def test_date_without_time(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._payload)):
            results = provider.get_economic_calendar()
        assert results[1].event_time is None
        assert results[1].event_date.isoformat() == "2025-07-30"
        assert (results[1].timezone_basis, results[1].scheduled_at) == ("date_only", None)

    def test_with_date_range(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response(self._payload)):
            results = provider.get_economic_calendar(start=date(2025, 7, 1), end=date(2025, 7, 31))
        assert len(results) == 2

    def test_empty_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(
            provider._client, "get", return_value=_mock_response({"economicCalendar": []})
        ):
            assert provider.get_economic_calendar() == []

    def test_non_dict_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response([])):
            assert provider.get_economic_calendar() == []

    def test_impact_mapping(self, provider: FinnhubProvider) -> None:
        payload = {
            "economicCalendar": [
                {"event": "A", "time": "2025-07-01", "impact": 0},
                {"event": "B", "time": "2025-07-01", "impact": 1},
                {"event": "C", "time": "2025-07-01", "impact": 2},
                {"event": "D", "time": "2025-07-01", "impact": None},
            ]
        }
        with patch.object(provider._client, "get", return_value=_mock_response(payload)):
            results = provider.get_economic_calendar()
        assert [r.impact for r in results] == ["low", "medium", "high", None]

    def test_supports_economic_calendar_endpoint(self, provider: FinnhubProvider) -> None:
        assert provider.supports("economic_calendar") is True


class TestSearchSymbols:
    def test_maps_results_and_applies_limit(self, provider: FinnhubProvider) -> None:
        resp = _mock_response(
            {
                "count": 3,
                "result": [
                    {
                        "description": "Apple Inc.",
                        "displaySymbol": "AAPL",
                        "symbol": "AAPL",
                        "type": "Common Stock",
                    },
                    {"description": "Apple Hospitality", "symbol": "APLE", "type": "REIT"},
                    {"description": "Extra", "symbol": "XTRA", "type": "Common Stock"},
                ],
            }
        )
        with patch.object(provider._client, "get", return_value=resp):
            results = provider.search_symbols("apple", limit=2)
        assert all(isinstance(r, SymbolMatch) for r in results)
        assert [r.symbol for r in results] == ["AAPL", "APLE"]
        assert results[0].name == "Apple Inc."
        assert results[0].asset_type == "Common Stock"
        assert results[0].exchange is None

    def test_no_result_key_returns_empty(self, provider: FinnhubProvider) -> None:
        with patch.object(provider._client, "get", return_value=_mock_response({"count": 0})):
            assert provider.search_symbols("zzzz") == []


class TestGetIpoCalendar:
    def test_maps_entries_and_price_range(self, provider: FinnhubProvider) -> None:
        resp = _mock_response(
            {
                "ipoCalendar": [
                    {
                        "date": "2026-12-04",
                        "exchange": "NASDAQ Global",
                        "name": "Football Manager SPAC Inc.",
                        "numberOfShares": 8000000,
                        "price": "10.00",
                        "status": "priced",
                        "symbol": "FBLLU",
                    },
                    {
                        "date": "2026-12-10",
                        "exchange": None,
                        "name": "Range Co",
                        "price": "9.00-11.00",
                        "status": "expected",
                        "symbol": None,
                    },
                ]
            }
        )
        with patch.object(provider._client, "get", return_value=resp):
            ipos = provider.get_ipo_calendar(date(2026, 12, 1), date(2026, 12, 20))
        assert all(isinstance(i, IpoCalendarEntry) for i in ipos)
        assert (ipos[0].symbol, ipos[0].price, ipos[0].shares) == ("FBLLU", 10.0, 8_000_000)
        assert (ipos[1].symbol, ipos[1].price_low, ipos[1].price_high) == (None, 9.0, 11.0)


class TestGetMarketStatus:
    def test_maps_status(self, provider: FinnhubProvider) -> None:
        resp = _mock_response(
            {
                "exchange": "US",
                "holiday": None,
                "isOpen": True,
                "session": "pre-market",
                "timezone": "America/New_York",
            }
        )
        with patch.object(provider._client, "get", return_value=resp):
            status = provider.get_market_status("us")
        assert isinstance(status, MarketStatus)
        assert (status.market, status.is_open, status.session) == ("US", True, "pre-market")

    def test_closed_without_session_reports_closed(self, provider: FinnhubProvider) -> None:
        resp = _mock_response({"exchange": "US", "isOpen": False, "session": None})
        with patch.object(provider._client, "get", return_value=resp):
            assert provider.get_market_status("US").session == "closed"


# Payload fields below follow Finnhub's OpenAPI models (UpgradeDowngrade, ETFsHoldings).


class TestGetRatingChanges:
    def test_maps_upgrade_downgrade(self, provider: FinnhubProvider) -> None:
        resp = _mock_response(
            [
                {
                    "symbol": "AAPL",
                    "gradeTime": 1794182400,  # 2026-11-09 UTC
                    "fromGrade": "Hold",
                    "toGrade": "Buy",
                    "company": "China Renaissance",
                    "action": "up",
                },
                {"symbol": "AAPL", "company": "No Time"},
            ]
        )
        with patch.object(provider._client, "get", return_value=resp):
            changes = provider.get_rating_changes("AAPL")
        assert len(changes) == 1
        assert isinstance(changes[0], RatingChange)
        assert changes[0].date == date(2026, 11, 9)
        assert (changes[0].firm, changes[0].action) == ("China Renaissance", "up")

    def test_plan_gated_raises_not_supported(self, provider: FinnhubProvider) -> None:
        resp = _mock_response({"error": "You don't have access to this resource."}, 403)
        with patch.object(provider._client, "get", return_value=resp):
            with pytest.raises(NotSupportedError):
                provider.get_rating_changes("AAPL")


class TestGetFundHoldings:
    def test_maps_holdings(self, provider: FinnhubProvider) -> None:
        resp = _mock_response(
            {
                "symbol": "SPY",
                "atDate": "2026-12-05",
                "numberOfHoldings": 503,
                "holdings": [
                    {
                        "symbol": "AAPL",
                        "name": "APPLE INC",
                        "isin": "US0378331005",
                        "cusip": "037833100",
                        "share": 188106081.0,
                        "percent": 7.137,
                        "value": 44744793487.47,
                        "assetType": "Equity",
                    }
                ],
            }
        )
        with patch.object(provider._client, "get", return_value=resp):
            holdings = provider.get_fund_holdings("SPY")
        assert all(isinstance(h, FundHolding) for h in holdings)
        assert (holdings[0].symbol, holdings[0].weight_pct) == ("AAPL", 7.137)
