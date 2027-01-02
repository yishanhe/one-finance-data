"""Unit tests for NasdaqProvider with mocked HTTP responses."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from freezegun import freeze_time

from onefinance.core.errors import NotSupportedError, ProviderError, RateLimitError
from onefinance.providers.nasdaq import NasdaqProvider

_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:nasdaq="http://nasdaq.com/reference/feeds/1.0">
  <channel>
    <item>
      <title>Older Apple story</title>
      <link>https://www.nasdaq.com/articles/older</link>
      <description>
        Apple   news body.
      </description>
      <pubDate>Thu, 10 Dec 2026 12:00:00 +0000</pubDate>
      <dc:creator>Zacks</dc:creator>
      <nasdaq:tickers>AAPL,MSFT</nasdaq:tickers>
    </item>
    <item>
      <title>General market story</title>
      <link>https://www.nasdaq.com/articles/market</link>
      <pubDate>Fri, 11 Dec 2026 15:00:00 +0000</pubDate>
      <nasdaq:tickers>SPY,QQQ</nasdaq:tickers>
    </item>
    <item>
      <title>Newer Apple story</title>
      <link>https://www.nasdaq.com/articles/newer</link>
      <pubDate>Fri, 11 Dec 2026 14:00:00 +0000</pubDate>
      <nasdaq:tickers>GOOG, aapl</nasdaq:tickers>
    </item>
  </channel>
</rss>"""


class _Response:
    def __init__(self, status_code: int, payload: Any = None, content: bytes = b"") -> None:
        self.status_code = status_code
        self._payload = payload
        self.content = content

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _provider(
    body: str, status_code: int = 200, seen: list[dict[str, Any]] | None = None
) -> NasdaqProvider:
    def get(url: str, *, params: dict[str, Any], timeout: float) -> _Response:
        if seen is not None:
            seen.append({"url": url, **params})
        return _Response(status_code, content=body.encode())

    return NasdaqProvider(get=get)


class TestGetNews:
    def test_keeps_only_items_tagged_with_symbol_newest_first(self) -> None:
        seen: list[dict[str, Any]] = []
        articles = _provider(_FEED, seen=seen).get_news("aapl")

        assert [a.title for a in articles] == ["Newer Apple story", "Older Apple story"]
        assert seen[0]["symbol"] == "AAPL"
        older = articles[1]
        assert older.symbol == "AAPL"
        assert older.publisher == "Zacks"
        assert older.summary == "Apple news body."
        assert older.published_at == datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        assert older.source == "nasdaq"
        assert articles[0].publisher == "Nasdaq"

    def test_unknown_symbol_returns_empty(self) -> None:
        assert _provider(_FEED).get_news("ZZZZQ") == []

    def test_limit(self) -> None:
        assert len(_provider(_FEED).get_news("AAPL", limit=1)) == 1

    def test_invalid_xml_raises_provider_error(self) -> None:
        with pytest.raises(ProviderError, match="invalid RSS"):
            _provider("<html>").get_news("AAPL")

    def test_http_error_raises_provider_error(self) -> None:
        with pytest.raises(ProviderError):
            _provider("down", status_code=503).get_news("AAPL")

    def test_supports_news_and_daily_history(self) -> None:
        assert sorted(_provider(_FEED).supported_endpoints) == [
            "news",
            "price_history",
            "short_interest_history",
        ]


def _history(rows: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "data": {"symbol": "AAPL", "totalRecords": len(rows), "tradesTable": {"rows": rows}},
        "status": {"rCode": 200, "bCodeMessage": None},
    }


_NOT_FOUND = {
    "data": None,
    "status": {
        "rCode": 400,
        "bCodeMessage": [{"code": 1001, "errorMessage": "Symbol not exists."}],
    },
}

_ROWS = [
    {"date": "12/16/2026", "close": "$326.57", "volume": "55,218,730", "open": "$326.58",
     "high": "$328.50", "low": "$323.20"},
    {"date": "12/15/2026", "close": "$327.68", "volume": "--", "open": "$332.21",
     "high": "$333.38", "low": "$327.63"},
    {"date": "12/14/2026", "close": "N/A", "volume": "1", "open": "$1", "high": "$1", "low": "$1"},
    {"date": "12/11/2026", "close": "$338.65", "volume": "41,328,810", "open": "$341.42",
     "high": "$342.3525", "low": "$338.15"},
]  # fmt: skip


def _history_provider(*responses: Any, calls: list[dict[str, Any]] | None = None) -> NasdaqProvider:
    queue = list(responses)

    def get(url: str, *, params: dict[str, Any], timeout: float) -> Any:
        if calls is not None:
            calls.append({"url": url, **params})
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return NasdaqProvider(get=get)


class TestGetPriceHistory:
    @freeze_time("2026-12-17 18:00:00", tz_offset=0)
    def test_parses_filters_and_sorts(self) -> None:
        calls: list[dict[str, Any]] = []
        provider = _history_provider(_Response(200, _history(_ROWS)), calls=calls)
        bars = provider.get_price_history("aapl", date(2026, 12, 12), date(2026, 12, 16))

        assert [(b.date.day, b.close, b.volume) for b in bars] == [
            (15, 327.68, 0),
            (16, 326.57, 55_218_730),
        ]  # 12/11 is before start; 12/14 has no valid close
        bar = bars[-1]
        assert (bar.adj_close, bar.split_adjusted, bar.split_ratio, bar.source) == (
            326.57,
            True,
            None,
            "nasdaq",
        )
        # Asks through today (US/Eastern) and filters locally.
        assert calls[0]["url"].endswith("/AAPL/historical")
        assert (calls[0]["fromdate"], calls[0]["todate"], calls[0]["assetclass"]) == (
            "2026-12-12",
            "2026-12-17",
            "stocks",
        )

    @freeze_time("2026-12-17 18:00:00", tz_offset=0)
    def test_placeholder_row_and_volume_sentinel(self) -> None:
        """SPY 2026-04-20: a flat N/A-volume row repeated the prior close (708.72 was real)."""
        rows = [
            {"date": "04/21/2026", "close": "704.08", "volume": "58,941,380", "open": "710.28",
             "high": "711.275", "low": "702.64"},
            {"date": "04/20/2026", "close": "710.14", "volume": "N/A", "open": "710.14",
             "high": "710.14", "low": "710.14"},
            {"date": "04/17/2026", "close": "710.14", "volume": "9,999,999", "open": "706.14",
             "high": "712.39", "low": "705.76"},
        ]  # fmt: skip
        provider = _history_provider(_Response(200, _history(rows)))
        bars = provider.get_price_history("SPY", date(2026, 4, 17), date(2026, 4, 21))
        assert [(b.date.day, b.close, b.volume) for b in bars] == [
            (17, 710.14, 0),  # real close; the sentinel volume becomes unknown (0)
            (21, 704.08, 58_941_380),
        ]  # 04-20 dropped: the series reports it as a missing session instead

    def test_etf_falls_back_and_asset_class_is_remembered(self) -> None:
        calls: list[dict[str, Any]] = []
        provider = _history_provider(
            _Response(200, _NOT_FOUND),
            _Response(200, _history(_ROWS)),
            _Response(200, _history(_ROWS)),
            calls=calls,
        )
        provider.get_price_history("QQQ", date(2026, 12, 1), date(2026, 12, 16))
        provider.get_price_history("QQQ", date(2026, 12, 1), date(2026, 12, 16))
        assert [c["assetclass"] for c in calls] == ["stocks", "etf", "etf"]

    def test_unknown_symbol(self) -> None:
        provider = _history_provider(_Response(200, _NOT_FOUND), _Response(200, _NOT_FOUND))
        with pytest.raises(ProviderError) as exc:
            provider.get_price_history("ZZZZQ", date(2026, 12, 1), date(2026, 12, 16))
        assert (exc.value.code, exc.value.retry_safe) == ("SYMBOL_NOT_FOUND", False)

    @pytest.mark.parametrize("symbol", ["^VIX", "NQ=F", "BTC-USD", "7203.T"])
    def test_unlisted_symbols_are_not_supported(self, symbol: str) -> None:
        with pytest.raises(NotSupportedError):
            _history_provider().get_price_history(symbol, date(2026, 12, 1), date(2026, 12, 16))

    def test_intraday_is_not_supported(self) -> None:
        with pytest.raises(NotSupportedError):
            _history_provider().get_price_history(
                "AAPL", date(2026, 12, 1), date(2026, 12, 16), "1h"
            )

    def test_class_share_uses_dot(self) -> None:
        calls: list[dict[str, Any]] = []
        provider = _history_provider(_Response(200, _history(_ROWS)), calls=calls)
        bars = provider.get_price_history("BRK-B", date(2026, 12, 1), date(2026, 12, 16))
        assert calls[0]["url"].endswith("/BRK.B/historical")
        assert bars[0].symbol == "BRK-B"

    def test_rate_limit(self) -> None:
        with pytest.raises(RateLimitError) as exc:
            _history_provider(_Response(429, {})).get_price_history(
                "AAPL", date(2026, 12, 1), date(2026, 12, 16)
            )
        assert exc.value.retry_after_seconds == 60

    @pytest.mark.parametrize(
        ("response", "code", "retry_safe"),
        [
            (_Response(503, {}), "NETWORK_ERROR", True),
            (_Response(403, {}), "NETWORK_ERROR", False),
            (_Response(200, ValueError("bad json")), "PROVIDER_ERROR", True),
            (TimeoutError("stalled"), "NETWORK_ERROR", True),
        ],
    )
    def test_failures(self, response: Any, code: str, retry_safe: bool) -> None:
        with pytest.raises(ProviderError) as exc:
            _history_provider(response).get_price_history(
                "AAPL", date(2026, 12, 1), date(2026, 12, 16)
            )
        assert (exc.value.code, exc.value.retry_safe) == (code, retry_safe)
