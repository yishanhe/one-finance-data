"""Publication-time filters on a bounded provider feed."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import NewsArticle


def news_key(symbol: str, provider: str | None) -> str:
    # Older feeds could contain synthetic publication times.
    return make_key("news", symbol=normalize_symbol(symbol), provider=provider, version=2)


def _edge(value: str | None, end: bool) -> datetime | None:
    if value is None:
        return None
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time.max if end else time.min, UTC)
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Supply a UTC date or ISO timestamp with a timezone.") from exc


def publication_window(
    since: str | None, until: str | None
) -> tuple[datetime | None, datetime | None]:
    start, stop = _edge(since, False), _edge(until, True)
    if start and stop and start > stop:
        raise InvalidArgumentError("since must not follow until.")
    return start, stop


class WindowedNews(list[NewsArticle]):
    """Keep original feed coverage even when a publication filter matches nothing."""

    def __init__(
        self, feed: list[NewsArticle], start: datetime | None, stop: datetime | None, limit: int
    ):
        self.feed_sources = sorted({r.source for r in feed})
        self.feed_rows = len(feed)
        self.via_search = any(r.via_search for r in feed)
        self.excluded_undated = 0
        super().__init__()
        for article in feed:
            when = article.published_at
            if when is None or when.tzinfo is None:
                self.excluded_undated += 1
            elif (not start or when >= start) and (not stop or when <= stop) and len(self) < limit:
                self.append(article)


def news_metadata(rows: list[NewsArticle], *, filtered: bool) -> dict[str, Any]:
    unknown = sum(r.published_at is None for r in rows)
    meta: dict[str, Any] = dict(
        source=rows[0].source if rows else "none",
        rows=len(rows),
        sources=sorted({r.source for r in rows}),
        coverage="recent_feed",
        undated_rows=unknown,
        data_quality="partial" if filtered or unknown or not rows else "complete",
    )
    if isinstance(rows, WindowedNews):
        meta.update(
            sources=rows.feed_sources,
            source=rows.feed_sources[0] if rows.feed_sources else "none",
            feed_rows=rows.feed_rows,
            excluded_undated=rows.excluded_undated,
        )
    if (isinstance(rows, WindowedNews) and rows.via_search) or any(r.via_search for r in rows):
        meta.update(news_route="yahoo_search", fallback_used=True)
    return meta
