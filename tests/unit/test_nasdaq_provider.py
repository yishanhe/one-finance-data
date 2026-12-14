"""Unit tests for NasdaqProvider with mocked HTTP responses."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from onefinance.core.errors import ProviderError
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


def _provider(
    body: str, status_code: int = 200, seen: list[httpx.Request] | None = None
) -> NasdaqProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status_code, request=request, text=body)

    return NasdaqProvider(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


class TestGetNews:
    def test_keeps_only_items_tagged_with_symbol_newest_first(self) -> None:
        seen: list[httpx.Request] = []
        articles = _provider(_FEED, seen=seen).get_news("aapl")

        assert [a.title for a in articles] == ["Newer Apple story", "Older Apple story"]
        assert seen[0].url.params["symbol"] == "AAPL"
        assert seen[0].headers["User-Agent"].startswith("onefinance/")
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

    def test_supports_only_news(self) -> None:
        assert _provider(_FEED).supported_endpoints == ["news"]
