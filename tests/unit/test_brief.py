"""Session and coverage contracts for the watchlist brief."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, NotSupportedError
from onefinance.core.models import NewsArticle, PriceBar, Quote, SecFiling
from onefinance.core.news import NewsPage, NewsQuery, ordered_feed
from onefinance.core.series import PriceSeries, build_price_series
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock

# Monday morning after the observed July 4 holiday.
NOW = datetime(2026, 7, 6, 12, tzinfo=UTC)
CLOSE = datetime(2026, 7, 2, 20, tzinfo=UTC)


@pytest.fixture
def feeds() -> Mock:
    client = Mock(spec=OneFinanceClient)
    client.batch.side_effect = lambda f, names, **kw: {s: f(s) for s in names}
    client.get_morning_brief.side_effect = lambda *a, **kw: OneFinanceClient.get_morning_brief(
        client, *a, **kw
    )
    return client


@use_clock(FixedClock(instant=NOW))
def test_holiday_and_rankings_use_regular_prints(feeds: Mock) -> None:
    q = Quote(
        symbol="ABC",
        price=100,
        prev_close=125,
        volume=10,
        change_pct=-20,
        timestamp=CLOSE,
        fetched_at=NOW,
        source="yfinance",
        pre_market_price=110,
        pre_market_time=NOW,
        post_market_price=101,
        post_market_time=CLOSE + timedelta(minutes=15),
    )
    feeds.get_quotes.return_value = [
        q,
        q.model_copy(
            update=dict(
                symbol="DEF", change_pct=1, volume=0, pre_market_time=NOW + timedelta(seconds=1)
            )
        ),
        q.model_copy(update=dict(symbol="OLD", timestamp=CLOSE - timedelta(minutes=1))),
        NotSupportedError("test", "quote"),
    ]
    env = invoke(
        feeds,
        [
            "brief",
            "ABC",
            "DEF",
            "OLD",
            "XYZ",
            "--views",
            "quotes,breadth,gainers,losers,most_active",
        ],
    )
    data = env["data"]
    assert data["session"] == "pre_market"
    assert datetime.fromisoformat(data["last_close"]) == CLOSE
    views = data["views"]
    rows = views["quotes"]["rows"]
    assert [r["since_close_pct"] for r in rows] == [10, 1, None]
    assert [r["since_close_session"] for r in rows] == ["pre_market", "post_market", None]
    assert views["breadth"]["eligible"] == 2
    assert views["breadth"]["advancing"] == views["breadth"]["declining"] == 1
    assert data["coverage"]["breadth"]["sources"] == ["yfinance"]
    assert views["gainers"]["rows"][0]["symbol"] == "DEF"
    assert views["losers"]["rows"][0]["symbol"] == "ABC"
    assert views["most_active"]["eligible"] == 1
    assert env["metadata"]["partial"]


@use_clock(FixedClock(instant=NOW + timedelta(hours=3)))
def test_open_market_uses_current_trades_and_previous_close(feeds: Mock) -> None:
    trade = Quote(
        symbol="ABC",
        price=105,
        prev_close=100,
        volume=100,
        change_pct=5,
        timestamp=NOW + timedelta(hours=2),
        fetched_at=NOW + timedelta(hours=3),
        source="yfinance",
        pre_market_price=110,
        pre_market_time=NOW,
    )
    feeds.get_quotes.return_value = [
        trade,
        trade.model_copy(update=dict(symbol="OLD", timestamp=CLOSE)),
        trade.model_copy(update=dict(symbol="UNK", timestamp=trade.fetched_at)),
    ]
    result = feeds.get_morning_brief(["ABC", "OLD", "UNK"], views="quotes,breadth")
    assert [r["since_close_pct"] for r in result.views["quotes"]["rows"]] == [5, None, None]
    assert result.views["breadth"]["eligible"] == 1


@use_clock(FixedClock(instant=NOW))
def test_news_boundaries_syndication_and_incomplete_history(feeds: Mock) -> None:
    def articles(
        symbol: str, limit: int, since: str, until: str, history: bool, **kw: Any
    ) -> NewsPage:
        query = NewsQuery.parse(symbol, since, until, None, history, None, limit, None)
        rows = [
            NewsArticle(
                symbol=symbol,
                title=title,
                link=f"https://example.com/{i}",
                publisher=str(i),
                published_at=stamp,
                source="wire",
                fetched_at=NOW,
            )
            for i, (stamp, title) in enumerate(
                [
                    (CLOSE - timedelta(days=14), "Boundary"),
                    (CLOSE - timedelta(days=7), "Prior"),
                    (CLOSE, "At close"),
                    (CLOSE + timedelta(hours=1), "Results"),
                    (CLOSE + timedelta(hours=2), " RESULTS "),
                    (NOW, "Results"),
                    (NOW + timedelta(hours=1), "Future"),
                    (None, "Undated"),
                ]
            )
        ]
        if history and symbol == "DEF":
            # A busy recent week pushes the prior week past the old 1,000-row page.
            rows.extend(
                rows[2].model_copy(update={"title": f"Extra {i}", "link": f"https://wire.org/{i}"})
                for i in range(1000)
            )
        return NewsPage(ordered_feed(rows), query)

    feeds.get_news.side_effect = articles
    result = feeds.get_morning_brief(["ABC", "DEF"], views="news")
    news = result.views["news"]
    assert len(news["rows"]) == 2
    assert len(news["rows"][1]["publications"]) == 2
    assert news["rows"][1]["symbols"] == ["ABC", "DEF"]
    counts = news["by_symbol"]["ABC"]["counts"]
    assert counts["recent_observed"] == counts["prior_observed"] == 1
    assert counts["verified_delta"] is None
    busy = news["by_symbol"]["DEF"]["counts"]
    assert (busy["recent_observed"], busy["prior_observed"]) == (1001, 1)
    assert busy["verified_delta"] is None
    assert all(p["revision"] for p in news["rows"][1]["publications"])
    assert result.coverage["news"]["status"] == "partial"


@use_clock(FixedClock(instant=NOW))
def test_separate_undated_filings_from_verified_events_and_failed_feeds(feeds: Mock) -> None:
    feeds.get_news.side_effect = NotSupportedError("test", "news")
    feeds.get_sec_filings.return_value = [
        SecFiling(
            symbol="ABC",
            form_type="8-K",
            filing_date=CLOSE.date(),
            accepted_at=stamp,
            source="edgar",
            fetched_at=NOW,
        )
        for stamp in (None, CLOSE, CLOSE + timedelta(seconds=1), NOW + timedelta(seconds=1))
    ]
    feeds.get_macro_series.side_effect = NotSupportedError("test", "macro_series")
    result = feeds.get_morning_brief(["ABC"], views="filings,news,macro_series")
    filings = result.views["filings"]["by_symbol"]["ABC"]
    assert len(filings["accepted"]) == len(filings["date_only"]) == 1
    assert filings["accepted"][0].accepted_at == CLOSE + timedelta(seconds=1)
    assert result.metadata()["unavailable_views"] == ["news", "macro_series"]


@use_clock(FixedClock(instant=NOW))
def test_matched_excess_returns_and_absent_sector_observation(feeds: Mock) -> None:
    def prices(symbol: str, start: date, end: date, **kw: Any) -> PriceSeries:
        days = expected_sessions(symbol, start, end)
        assert days
        bars = []
        for day in days:
            if symbol == "XLK" and day == end:
                continue
            p = 100 if day < end else {"ABC": 110, "SPY": 103, "^VIX": 97}[symbol]
            bars.append(
                PriceBar(
                    symbol=symbol,
                    date=day,
                    open=p,
                    close=p,
                    high=p,
                    low=p,
                    adj_close=p,
                    volume=1,
                    source="test",
                    split_adjusted=True,
                    fetched_at=NOW,
                )
            )
        return build_price_series(symbol, bars, start, end)

    feeds.get_price_series.side_effect = prices
    data = invoke(feeds, ["brief", "ABC", "--views", "performance", "--sector", "XLK"])["data"]
    perf = data["views"]["performance"]
    recent = perf["periods"]["recent"]
    assert recent["rows"]["ABC"]["benchmark_excess_pp"] == 7
    assert recent["rows"]["ABC"]["sector_excess_pp"] is None
    assert perf["volatility_history"][recent["end"]] == 97
    assert data["coverage"]["performance"]["status"] == "partial"


@pytest.mark.parametrize("views", ["quotes", "news", "unknown", "indices,"])
def test_missing_watchlist_or_invalid_view(feeds: Mock, views: str) -> None:
    with pytest.raises(InvalidArgumentError):
        feeds.get_morning_brief(views=views)
