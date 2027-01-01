from pathlib import Path
from typing import Any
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
        assert [row.title for row in raw] == ["After", "Match", "Start", "Listed", "No time"]
        assert raw[3].listed_at and raw[3].published_at is None
        assert raw[4].published_at is None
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


@pytest.mark.asyncio
async def test_market_pages_across_cli_and_mcp(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server
    from onefinance.providers.finnhub import FinnhubProvider

    def story(title: str, path: str, stamp: int, summary: str = "") -> dict[str, object]:
        return dict(
            headline=title,
            url="https://example.org/" + path,
            datetime=stamp,
            category="business",
            source="Publisher",
            summary=summary,
            related="ABC,DEF",
        )

    # The same story occurs on both sides of the first page boundary.
    feed = [
        story("Early", "first?id=2", 1704196800, "c++ event") | {"id": 42},
        story("C++ syndicated", "wire", 1704196750) | {"id": 42},
        story("C++ release", "first?id=1&utm_source=test", 1704196900),
        story("C++ copy", "first?id=1#fragment", 1704196850),
        story("Different", "other", 1704196950),
        story("C++ unknown", "third", 0),
    ]
    provider = FinnhubProvider(api_key="test")
    with (
        patch.object(provider, "_get", return_value=feed),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        cli = invoke(c, ["news", "--keyword", "C++", "--limit", "1"])
        meta = cli["metadata"]
        assert meta["duplicates_removed"] == 2 and meta["matched_rows"] == 3
        assert meta["history_complete"] is False
        (first,) = cli["data"]
        assert first["symbol"] is None and first["title"] == "C++ release"
        assert first["related_symbols"] == ["ABC", "DEF"] and first["category"] == "business"
        cursor = meta["next_cursor"]
        result = await build_server(c).call_tool(
            "get_news", {"keyword": "c++", "cursor": cursor, "limit": 2}
        )
        assert hasattr(result, "structured_content") and result.structured_content
        mcp = result.structured_content
        assert [row["title"] for row in mcp["data"]] == ["Early", "C++ unknown"]
        assert mcp["metadata"]["next_cursor"] is None
        ids = {r["article_id"] for r in [first, *mcp["data"]]}
        assert len(ids) == 3 and None not in ids
        assert c.get_news("ABC", keyword="release")[0].article_id == first["article_id"]
        with pytest.raises(InvalidArgumentError, match="filters"):
            c.get_news(keyword="different", cursor=cursor)
        with pytest.raises(InvalidArgumentError, match="filters"):
            c.get_news("ABC", keyword="c++", cursor=cursor)
        feed.append(story("C++ update", "updated", 1704196990))
        with pytest.raises(InvalidArgumentError, match="Restart"):
            c.get_news(keyword="c++", cursor=cursor, no_cache=True)


def test_archive_isolation_and_exact_window(tmp_path: Path) -> None:
    from onefinance.providers.alpha_vantage import AlphaVantageProvider
    from tests.unit.test_alpha_vantage_provider import _NEWS_PAYLOAD

    provider = AlphaVantageProvider(api_key="test")
    with (
        patch.object(provider, "_get", return_value=_NEWS_PAYLOAD) as get,
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        args = [
            "news",
            "--history",
            "--since",
            "2024-01-05T09:29:59-05:00",
            "--until",
            "2024-01-05T14:30:00Z",
        ]
        page = invoke(c, [*args, "--keyword", "earnings"])
        # Both provider rows were returned, but only one has this topic.
        assert [a["title"] for a in page["data"]] == ["Apple Reports Record Revenue"]
        assert page["metadata"]["coverage"] == "provider_window"
        assert page["metadata"]["feed_rows"] == 2 and page["metadata"]["data_quality"] == "partial"
        params = get.call_args.args[1]
        assert "tickers" not in params
        assert params["time_from"] == "20240105T1429" and params["time_to"] == "20240105T1431"
        assert invoke(c, [*args, "--dry-run"])["plan"]["cache_hit_predicted"]
        assert len(c.get_news()) == 2
        assert len(c.get_news("AAPL")) == 1
        assert not c.get_news(history=True, since="2024-01-05T14:30:01Z", until="2024-01-06")


@pytest.mark.parametrize(
    "args",
    [
        {"history": True, "since": "2024-01-01"},
        {"keyword": "  "},
        {"cursor": "unknown"},
        {"provider": "yfinance"},
        {
            "provider": "nasdaq",
            "symbol": "ABC",
            "history": True,
            "since": "2024-01-01",
            "until": "2024-01-02",
        },
        {"provider": "finnhub", "history": True, "since": "2024-01-01", "until": "2024-01-02"},
    ],
)
def test_unsupported_queries_do_not_return_a_different_feed(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    with (
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as c,
        pytest.raises(InvalidArgumentError),
    ):
        c.get_news(**args)
