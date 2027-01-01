from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.news import news_key, publication_window
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_cli_cache_metadata import invoke


@pytest.mark.asyncio
async def test_recent_window_filters_before_limit_and_preserves_raw_cache(tmp_path: Path) -> None:

    from onefinance.mcp_server import build_server

    with (
        patch("onefinance.providers.yfinance_provider.yf.Ticker") as ticker,
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as c,
    ):
        ticker.return_value.news = [
            {
                "content": {
                    "title": "Listed",
                    "displayTime": "2026-12-01T12:34:00Z",
                    "pubDate": "bad",
                }
            },
            {"title": "No time"},
            {"title": "After", "pubDate": "2026-12-02T00:00:00Z"},
            {"title": "Match", "pubDate": "2026-12-02T00:59:59+01:00"},
            {"title": "Start", "pubDate": "2026-12-01T00:00:00Z"},
        ]
        window = {"since": "2026-12-01", "until": "2026-12-01"}
        cli = invoke(
            c,
            ["news", "ABC", "--since", window["since"], "--until", window["until"], "--limit", "1"],
        )
        assert [r["title"] for r in cli["data"]] == ["Match"]
        result = await build_server(c).call_tool("get_news", {"symbol": "ABC", **window})
        assert hasattr(result, "structured_content")
        mcp = result.structured_content
        assert mcp and [r["title"] for r in mcp["data"]] == ["Match", "Start"]
        for response in (cli, mcp):
            assert response["metadata"]["data_quality"] == "partial"
            assert response["metadata"]["coverage"] == "recent_feed"
            assert response["metadata"]["excluded_undated"] == 2
        empty = invoke(c, ["news", "ABC", "--until", "1995-01-01"])
        assert empty["data"] == [] and empty["metadata"]["sources"] == ["yfinance"]
        raw = c.get_news("ABC")
        assert raw[0].listed_at and raw[0].published_at is None
        assert raw[1].published_at is None
        assert c.get_news("ABC", until="2026-11-30T23:59:59Z") == []
        assert ticker.call_count == 1
        assert c._cache.get_last_known_good(news_key("ABC", "yfinance")) == raw
        assert c._cache.get_last_known_good(news_key("ABC", "nasdaq")) is None
        assert news_key("ABC", None) != news_key("ABC", "yfinance")


@pytest.mark.parametrize(
    "start,end", [("2026-12-01T01:00", None), ("2026-12-10", "2026-12-01"), (None, "bad")]
)
def test_bad_news_window(start: str | None, end: str | None) -> None:
    with pytest.raises(InvalidArgumentError):
        publication_window(start, end)
