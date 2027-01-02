"""Time-bounded evidence for the morning brief."""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from onefinance.core.catalysts import _event
from onefinance.core.errors import FinanceError
from onefinance.core.models import NewsArticle
from onefinance.core.news import news_metadata

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Row = dict[str, Any]


def _stories(articles: list[NewsArticle]) -> list[Row]:
    """Cluster a canonical URL or a matching headline within a day of first publication."""
    by_id: dict[str, Row] = {}
    by_title: dict[str, Row] = {}
    result: list[Row] = []
    dated = [a for a in articles if a.published_at and a.published_at.tzinfo]
    for a in sorted(dated, key=lambda r: r.published_at.timestamp() if r.published_at else 0):
        stamp = a.published_at
        assert stamp is not None
        title = re.sub(r"\s+", " ", a.title.casefold().strip())
        story = by_id.get(a.article_id or "")
        similar = by_title.get(title)
        if (
            story is None
            and title
            and similar
            and stamp - similar["published_at"] <= timedelta(days=1)
        ):
            story = similar
        if story is None:
            story = dict(title=a.title, published_at=stamp, symbols=[], publications=[])
            result.append(story)
            by_title[title] = story
        if a.article_id:
            by_id[a.article_id] = story
        if a.symbol and a.symbol not in story["symbols"]:
            story["symbols"].append(a.symbol)
        source = dict(
            article_id=a.article_id,
            revision=a.revision,
            publisher=a.publisher,
            source=a.source,
            link=a.link,
            published_at=stamp,
            fetched_at=a.fetched_at,
        )
        if not any(
            (p["source"], p["publisher"], p["link"]) == (a.source, a.publisher, a.link)
            for p in story["publications"]
        ):
            story["publications"].append(source)
    return result[::-1]


def news_view(
    client: OneFinanceClient,
    names: list[str],
    close: datetime,
    until: datetime,
    limit: int,
    no_cache: bool,
) -> Row:
    since = close - timedelta(days=14)
    mid = close - timedelta(days=7)

    def fetch(symbol: str) -> tuple[list[NewsArticle], Row, Row]:
        errors: Row = {}
        overnight = []
        coverage: Row = {}
        for period, start, stop in [("overnight", close, until), ("history", since, close)]:
            try:
                page = client.get_news(
                    symbol,
                    # Read all local matches. Provider request budgets still apply.
                    sys.maxsize,
                    since=start.isoformat(),
                    until=stop.isoformat(),
                    history=period == "history",
                    no_cache=no_cache,
                )
            except FinanceError as exc:
                errors[period] = exc.effective_code
                continue
            meta = news_metadata(page)
            meta["fetched_at"] = min((a.fetched_at for a in page), default=None)
            coverage[period] = meta
            rows = [
                a
                for a in page
                if a.symbol == symbol
                and a.published_at
                and a.published_at.tzinfo
                and start < a.published_at <= stop
            ]
            times = [a.published_at for a in rows if a.published_at]
            meta.update(
                in_window=len(rows),
                first_published=min(times, default=None),
                last_published=max(times, default=None),
            )
            if period == "overnight":
                overnight = rows
                continue
            history = _stories(rows)
            recent = sum(item["published_at"] > mid for item in history)
            prior = len(history) - recent
            complete = page.history_complete and not page.next_cursor and not page.excluded_undated
            coverage["counts"] = dict(
                recent_observed=recent,
                prior_observed=prior,
                observed_delta=recent - prior,
                recent_verified=recent if complete else None,
                prior_verified=prior if complete else None,
                verified_delta=recent - prior if complete else None,
            )
        return overnight, coverage, errors

    batches = client.batch(fetch, names, max_workers=3)
    stories = _stories([a for s in names for a in batches[s][0]])
    return dict(
        start_exclusive=close,
        end_inclusive=until,
        history_edges=[since, mid, close],
        rows=stories[:limit],
        omitted=len(stories[limit:]),
        by_symbol={s: batches[s][1] for s in names},
        errors={s: batches[s][2] for s in names if batches[s][2]},
        coverage="bounded_feed",
        deduplication="article_id_or_same_normalized_title_within_24h",
    )


def issuer_events(
    client: OneFinanceClient,
    names: list[str],
    view: str,
    close: datetime,
    now: datetime,
    no_cache: bool,
) -> Row:
    def fetch(s: str) -> Row:
        try:
            if view == "ratings":
                ratings = client.get_rating_changes(s, no_cache=no_cache)
                return dict(
                    date_only=[
                        r for r in ratings if r.symbol == s and close.date() <= r.date <= now.date()
                    ],
                    coverage="date_only",
                    fetched_at=min((r.fetched_at for r in ratings), default=None),
                    sources=sorted({r.source for r in ratings}),
                )
            filings = client.get_sec_filings(s, no_cache=no_cache)
            accepted = []
            undated = []
            for f in filings:
                if f.symbol != s:
                    continue
                if f.accepted_at and f.accepted_at.tzinfo:
                    if close < f.accepted_at <= now:
                        accepted.append(f)
                elif close.date() <= f.filing_date <= now.date():
                    undated.append(f)
            return dict(
                fetched_at=min((f.fetched_at for f in filings), default=None),
                accepted=accepted,
                date_only=undated,
                sources=sorted({f.source for f in filings}),
            )
        except FinanceError as exc:
            return dict(error=exc.effective_code)

    results = client.batch(fetch, names, max_workers=3)
    return dict(
        start_exclusive=close,
        end_inclusive=now,
        by_symbol={s: results[s] for s in names if "error" not in results[s]},
        errors={s: results[s]["error"] for s in names if "error" in results[s]},
    )


def calendar_view(
    client: OneFinanceClient, names: list[str], view: str, now: datetime, no_cache: bool
) -> Row:
    day = now.date()
    if view == "macro":
        releases = client.get_economic_calendar(
            day, day + timedelta(days=1), country="US", no_cache=no_cache
        )
        events = [e for r in releases if (e := _event(r)).event_date == day]
        return dict(date=day, country="US", rows=events, coverage="provider_calendar", errors={})
    releases_today = client.get_earnings_calendar(day, day, no_cache=no_cache)
    return dict(
        date=day,
        scope="watchlist",
        rows=[_event(r) for r in releases_today if r.symbol in names and r.report_date == day],
        coverage="provider_calendar",
        errors={},
    )
