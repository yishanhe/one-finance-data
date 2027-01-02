import json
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
        {"article_id": "not-an-id"},
        {"article_id": "url_" + "b" * 32, "cursor": "next"},
        {"evidence": {}},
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


def test_archive_revisions_across_continuations_and_disk_cache(tmp_path: Path) -> None:
    from onefinance.providers.massive import MassiveProvider

    first = dict(
        id="wire",
        article_url="https://example.org/wire",
        title="Preliminary",
        published_utc="2024-01-03T09:00:00Z",
        tickers=["ABC"],
    )
    corrected = first | dict(title="Corrected", event_type="guidance", impact=3, impact_unit="bps")
    other = dict(
        article_url="https://example.org/story",
        title="Other",
        impact=5,
        published_utc="2024-01-01T10:00:00Z",
    )
    url = "https://api.massive.com/v2/reference/news?cursor=upstream"
    pages = [dict(results=[first], next_url=url), dict(results=[corrected, other], next_url=url)]
    args = [
        "news",
        "ABC",
        "--history",
        "--since",
        "2024-01-01",
        "--until",
        "2024-01-03",
        "--limit",
        "1",
    ]
    provider = MassiveProvider(api_key="test")
    with (
        patch.object(provider, "_get", side_effect=pages),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        result = invoke(c, args)
        meta = result["metadata"]
        evidence = meta["archive"]
        assert "upstream" not in str(result)
        assert evidence["windows"][-1]["issues"] == ["repeated_continuation"]
        assert evidence["unobserved_dates"] == [dict(since="2024-01-02", until="2024-01-02")]
        assert evidence["boundary_duplicates"] == 1 and meta["matched_rows"] == 2
        assert meta["issuer_tag_counts"] == dict(matched=1, missing=1, other=0, market=0)
        assert meta["event_typed_articles"] == 1 and meta["verified_issuer_events"] is None
        (article,) = result["data"]
        assert (article["title"], article["impact"], article["impact_unit"]) == (
            "Corrected",
            3,
            "bps",
        )
        versions = evidence["revisions"][article["article_id"]]
        assert len(versions) == 2 and versions[-1] == article["revision"]
        assert invoke(c, [*args, "--keyword", "Preliminary"])["data"] == []
    provider = MassiveProvider(api_key="test")
    with (
        patch.object(provider, "_get", return_value=dict(results=[first, other])),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        second = invoke(c, [*args, "--cursor", meta["next_cursor"]])
        assert second["metadata"]["archive"] == evidence
        assert second["data"][0]["impact"] is None
        with pytest.raises(InvalidArgumentError, match="Restart"):
            c.get_news(
                "ABC",
                history=True,
                since="2024-01-01",
                until="2024-01-03",
                cursor=meta["next_cursor"],
                no_cache=True,
            )


def test_archive_split_uses_raw_rows_before_tag_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from onefinance.providers.alpha_vantage import AlphaVantageProvider
    from tests.unit.test_alpha_vantage_provider import _NEWS_PAYLOAD

    monkeypatch.setattr("onefinance.core.news_archive._LIMIT", 2)
    latest = _NEWS_PAYLOAD["feed"][0]
    assert isinstance(latest, dict)
    older = latest | dict(
        title="Earlier", time_published="20240105T142900", url="https://example.org/first"
    )
    provider = AlphaVantageProvider(api_key="test")
    with (
        patch.object(
            provider, "_get", side_effect=[_NEWS_PAYLOAD, dict(feed=[latest]), dict(feed=[older])]
        ),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        page = c.get_news(
            "AAPL", history=True, since="2024-01-05T14:29Z", until="2024-01-05T14:30Z"
        )
        assert [a.title for a in page] == ["Apple Reports Record Revenue", "Earlier"]
        assert page.archive and page.archive["requests"] == 3
        window = page.archive["windows"][0]
        assert window["rejected_tags"] == 1 and "row_limit" in window["issues"]
        assert page.archive["unresolved_until"] is None


@pytest.mark.parametrize("limited", [True, False])
def test_finnhub_unfinished_refill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limited: bool
) -> None:
    from onefinance.core.errors import RateLimitError
    from onefinance.providers.finnhub import FinnhubProvider

    monkeypatch.setattr("onefinance.core.news_archive._MAX_REQUESTS", 2)
    story = dict(headline="Watch", datetime=1704196800, related="DEF", id=1)
    more = dict(headline="More", datetime=1704153600, related="ABC", id=2)
    provider = FinnhubProvider(api_key="test")
    with (
        patch.object(
            provider,
            "_get",
            side_effect=[
                [story],
                RateLimitError("finnhub", "slow down") if limited else [story, more],
            ],
        ),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        page = c.get_news("ABC", history=True, since="2024-01-01", until="2024-01-03")
        assert page.archive and page[0].issuer_tag == "other"
        last = page.archive["windows"][-1]
        if limited:
            assert len(page) == 1 and last["error_code"] == "PROVIDER_QUOTA_EXHAUSTED"
            assert page.archive["unresolved_until"].startswith("2024-01-02")
        else:
            assert len(page) == 2 and "request_limit" in last["issues"]
            assert page.archive["unresolved_until"].startswith("2024-01-01")


@pytest.mark.asyncio
async def test_article_lookup_pins_caller_evidence_to_one_version(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server
    from onefinance.providers.alpha_vantage import AlphaVantageProvider
    from tests.unit.test_alpha_vantage_provider import _NEWS_PAYLOAD

    provider = AlphaVantageProvider(api_key="test")
    with (
        patch.object(provider, "_get", return_value=_NEWS_PAYLOAD),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c,
    ):
        article = c.get_news()[1]
        assert article.article_id
        args = ["news", "--limit", "1", "--article-id", article.article_id]
        lookup = invoke(c, args)
        assert lookup["data"] == [article.model_dump(mode="json")]
        meta = lookup["metadata"]["article_evidence"]
        assert meta["status"] == "metadata_only"
        assert set(meta["missing_fields"]) == {"figures", "quotes", "related_symbols"}
        extract = dict(
            link=article.link,
            revision=article.revision,
            related_symbols=["ABC"],
            figures=[dict(label="sales", value=0, unit="USD", as_of="2023-12-31")],
            quotes=[dict(speaker="CFO", text="No change.")],
        )
        file = tmp_path / "extract.json"
        file.write_text(json.dumps(extract))
        response = invoke(c, [*args, "--evidence-file", str(file)])
        evidence = response["metadata"]["article_evidence"]
        assert evidence["status"] == "caller_extract" and evidence["missing_fields"] == []
        assert evidence["supplied"] == extract and response["data"] == lookup["data"]
        result = await build_server(c).call_tool(
            "get_news", dict(article_id=article.article_id, evidence=extract)
        )
        assert hasattr(result, "structured_content") and result.structured_content
        assert result.structured_content["metadata"]["article_evidence"] == evidence
        # The shared feed must never retain caller data.
        assert c.get_news(article_id=article.article_id).article_evidence == meta
        missing = c.get_news(article_id=article.article_id, keyword="absent")
        assert not missing and missing.article_evidence
        assert missing.article_evidence["status"] == "not_found_in_feed"
        invalid: list[dict[str, Any]] = [
            dict(revision="a" * 32),
            dict(link="https://example.org/other"),
            dict(figures=[dict(label="sales", value=True, unit="USD", as_of="2024-01-01")]),
            dict(quotes=[dict(speaker=" ", text="No change.")]),
        ]
        for change in invalid:
            with pytest.raises(InvalidArgumentError):
                c.get_news(article_id=article.article_id, evidence=extract | change)
