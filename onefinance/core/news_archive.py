"""Bounded provider paging for historical news, before local search and cursors."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from onefinance.core.errors import FinanceError
from onefinance.core.models import NewsArchive, NewsArticle, NewsWindow
from onefinance.core.news import NewsQuery, ordered_feed
from onefinance.providers._news import NewsBatch
from onefinance.providers._utils import utc_now
from onefinance.providers.base import BaseProvider
from onefinance.providers.massive import MassiveProvider

_MAX_REQUESTS = 8
_LIMIT = 1000
_TICK = timedelta(microseconds=1)


def fetch_archive(provider: BaseProvider, query: NewsQuery) -> NewsArchive:
    """Refill Finnhub's oldest day, split saturated AV ranges or follow Massive cursors."""
    assert query.start and query.stop
    now = utc_now()
    pending = [(query.start, query.stop)]
    windows: list[NewsWindow] = []
    articles: dict[str, NewsArticle] = {}
    cursor = None
    seen: set[str] = set()
    revisions: dict[str, list[str]] = {}
    aliases: dict[str, str] = {}
    last_page: dict[str, int] = {}
    duplicates = 0
    unresolved = None
    while pending and len(windows) < _MAX_REQUESTS:
        start, stop = pending.pop()
        try:
            if cursor and isinstance(provider, MassiveProvider):
                batch = provider.query_news(
                    query.symbol, _LIMIT, start=start, stop=stop, cursor=cursor
                )
            else:
                batch = provider.query_news(query.symbol, _LIMIT, start=start, stop=stop)
        except FinanceError as exc:
            if not articles:
                raise
            windows.append(
                NewsWindow(
                    since=start,
                    until=stop,
                    raw_rows=0,
                    parsed_rows=0,
                    earliest=None,
                    latest=None,
                    issues=["provider_error"],
                    error_code=exc.effective_code,
                )
            )
            unresolved = stop
            break
        raw = batch.raw_count if isinstance(batch, NewsBatch) else len(batch)
        rejected = batch.rejected_tags if isinstance(batch, NewsBatch) else 0
        page = ordered_feed(batch)
        stamps = [
            a.published_at for a in page if a.published_at and start <= a.published_at <= stop
        ]
        earliest = min(stamps, default=None)
        issues = []
        if not stamps:
            issues.append("no_dated_rows_in_window")
        if raw > len(page) + rejected:
            issues.append("unparsed_rows")
        if raw >= _LIMIT or (provider.name == "finnhub" and raw >= 250):
            issues.append("row_limit")
        if provider.name == "finnhub":
            # Responses at 248 or 249 rows can also omit days. Ask for the whole
            # oldest date again. A midnight story may occur in both responses.
            if earliest and earliest.date() < stop.date():
                through = datetime.combine(earliest.date(), time.max, UTC)
                pending.append((start, through))
            elif start.date() < stop.date() and raw:
                pending.append((start, datetime.combine(stop.date(), time.min, UTC) - _TICK))
            if raw and (not earliest or earliest.date() == stop.date()):
                issues.append("day_boundary_unverified")
        elif provider.name == "alpha_vantage" and raw >= _LIMIT:
            first = start.replace(second=0, microsecond=0)
            minutes = (stop - first) // timedelta(minutes=1)
            if minutes:
                mid = first + timedelta(minutes=(minutes + 1) // 2)
                pending.extend([(start, mid - _TICK), (mid, stop)])
            else:
                issues.append("minute_saturated")
        elif isinstance(batch, NewsBatch) and (batch.next_cursor or batch.invalid_cursor):
            cursor = batch.next_cursor
            if not cursor or cursor in seen:
                issues.append("invalid_continuation" if not cursor else "repeated_continuation")
                unresolved = stop
            else:
                seen.add(cursor)
                pending.append((start, stop))
        for item in page:
            assert item.article_id and item.revision
            native = "id:" + item.provider_id if item.provider_id else item.article_id
            key = aliases.get(native) or aliases.get(item.article_id, item.article_id)
            aliases[native] = aliases[item.article_id] = key
            previous = articles.get(key)
            if previous:
                assert previous.revision
                if last_page[key] != len(windows):
                    duplicates += 1
                if previous.revision != item.revision:
                    versions = revisions.setdefault(key, [previous.revision])
                    if item.revision not in versions:
                        versions.append(item.revision)
                # Each response is newest first. On a later request a correction
                # supersedes the earlier text, even for keyword searches.
                if last_page[key] == len(windows):
                    continue
            articles[key] = item
            last_page[key] = len(windows)
        windows.append(
            NewsWindow(
                since=start,
                until=stop,
                raw_rows=raw,
                parsed_rows=len(page),
                rejected_tags=rejected,
                earliest=earliest,
                latest=max(stamps, default=None),
                issues=issues,
            )
        )
    if pending and unresolved is None:
        unresolved = pending[-1][1]
        windows[-1].issues.append("request_limit")
    latest = sorted(
        articles.values(),
        key=lambda a: a.published_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return NewsArchive(
        source=provider.name,
        fetched_at=now,
        articles=latest,
        windows=windows,
        unresolved_until=unresolved,
        boundary_duplicates=duplicates,
        revisions={str(articles[k].article_id): v for k, v in revisions.items()},
    )


def coverage(archive: NewsArchive, query: NewsQuery) -> dict[str, Any]:
    """UTC days with no observed publication are evidence gaps, not verified silence."""
    assert query.start and query.stop
    dates = {
        a.published_at.date().toordinal()
        for a in archive.articles
        if a.published_at and query.start <= a.published_at <= query.stop
    }
    holes = []
    day = query.start.date().toordinal()
    for observed in [*sorted(dates), query.stop.date().toordinal() + 1]:
        if day < observed:
            holes.append(
                dict(
                    since=date.fromordinal(day).isoformat(),
                    until=date.fromordinal(observed - 1).isoformat(),
                )
            )
        day = observed + 1
    return dict(
        requests=len(archive.windows),
        request_limit=_MAX_REQUESTS,
        windows=[w.model_dump(mode="json") for w in archive.windows],
        unobserved_dates=holes,
        unresolved_until=archive.unresolved_until.isoformat() if archive.unresolved_until else None,
        boundary_duplicates=archive.boundary_duplicates,
        revisions=archive.revisions,
    )
