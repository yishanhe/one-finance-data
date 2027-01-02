"""Search one bounded news feed with reproducible publication ordering and pages."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import NewsArchive, NewsArticle
from onefinance.core.news_evidence import ArticleExtract, article_evidence, parse_extract


def news_key(
    symbol: str | None,
    provider: str | None,
    start: datetime | None = None,
    stop: datetime | None = None,
) -> str:
    # Keep local keyword, pagination and recent time filters out of the feed key.
    return make_key(
        "news",
        symbol=normalize_symbol(symbol) if symbol is not None else None,
        provider=provider,
        start=start,
        stop=stop,
        version=4,
    )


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


def _digest(value: object) -> str:
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]


def _identity(item: NewsArticle) -> str:
    """Prefer the publisher URL across symbols. Preserve content-selecting query keys."""
    try:
        parts = urlsplit(item.link)
        if parts.scheme in ("https", "http") and parts.hostname:
            query = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}
            ]
            url = urlunsplit(("", parts.netloc.lower(), parts.path or "/", urlencode(query), ""))
            return "url_" + _digest(url)
    except ValueError:
        # An invalid publisher URL can still have an independent provider identifier.
        pass
    if item.provider_id:
        return "source_" + _digest([item.source, item.provider_id])
    when = item.published_at
    return "content_" + _digest(
        [
            item.publisher.casefold(),
            item.title.casefold(),
            when.astimezone(UTC).isoformat() if when and when.tzinfo else None,
        ]
    )


def ordered_feed(rows: list[NewsArticle]) -> list[NewsArticle]:
    """Keep undated articles last, without substituting listing or retrieval time."""
    items = []
    for row in rows:
        stamp = row.published_at
        published = stamp.astimezone(UTC) if stamp and stamp.tzinfo else None
        tags = {s.upper() for s in row.related_symbols}
        tags.update(tag.symbol.upper() for tag in row.ticker_sentiment)
        issuer_tag = (
            "market"
            if not row.symbol
            else "matched"
            if row.symbol in tags
            else "other"
            if tags
            else "missing"
        )
        content = row.model_dump(
            mode="json",
            exclude={
                "symbol",
                "fetched_at",
                "via_search",
                "link",
                "listed_at",
                "article_id",
                "issuer_tag",
                "revision",
                "published_at",
            },
        )
        items.append(
            row.model_copy(
                update=dict(
                    article_id=_identity(row),
                    published_at=published,
                    issuer_tag=issuer_tag,
                    revision=_digest([str(published), content]),
                )
            )
        )
    return sorted(
        items, key=lambda r: r.published_at or datetime.min.replace(tzinfo=UTC), reverse=True
    )


@dataclass(frozen=True)
class NewsQuery:
    symbol: str | None
    start: datetime | None
    stop: datetime | None
    keyword: str | None
    history: bool
    provider: str | None
    limit: int
    offset: int
    fingerprint: str
    snapshot: str | None
    article_id: str | None
    extract: ArticleExtract | None

    @classmethod
    def parse(
        cls,
        symbol: str | None,
        since: str | None,
        until: str | None,
        keyword: str | None,
        history: bool,
        provider: str | None,
        limit: int,
        cursor: str | None,
        article_id: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> NewsQuery:
        if article_id is not None:
            if not re.fullmatch(r"(url|source|content)_[0-9a-f]{32}", article_id):
                raise InvalidArgumentError("Supply an article_id returned by news.")
            if cursor is not None:
                raise InvalidArgumentError("Article lookup searches the full feed. Omit cursor.")
        elif evidence is not None:
            raise InvalidArgumentError("Article evidence requires article_id.")
        extract = parse_extract(evidence) if evidence is not None else None
        sym = normalize_symbol(symbol) if symbol is not None else None
        start, stop = publication_window(since, until)
        if limit < 1:
            raise InvalidArgumentError("News limit must be positive.")
        if keyword is not None:
            keyword = keyword.strip().casefold()
            if not 1 <= len(keyword) <= 256:
                raise InvalidArgumentError("Supply 1 to 256 characters for keyword.")
        if history:
            if not start or not stop:
                raise InvalidArgumentError("Historical news requires both since and until.")
            allowed = {"alpha_vantage", "massive"}
            if sym:
                allowed.add("finnhub")
            if provider and provider not in allowed:
                raise InvalidArgumentError(
                    "Historical news requires " + ", ".join(sorted(allowed)) + "."
                )
        elif (
            not sym
            and provider
            and provider not in {"nasdaq", "finnhub", "alpha_vantage", "massive"}
        ):
            raise InvalidArgumentError(
                "Market news requires Nasdaq, Finnhub, Alpha Vantage or Massive."
            )
        fingerprint = _digest([sym, str(start), str(stop), keyword, history, provider])
        offset, snapshot = 0, None
        if cursor is not None:
            match = re.fullmatch(r"n1\.([a-f0-9]{32})\.([a-f0-9]{32})\.([1-9][0-9]{0,5})", cursor)
            if not match or match[1] != fingerprint:
                raise InvalidArgumentError("Invalid news cursor or changed query filters.")
            offset, snapshot = int(match[3]), match[2]
        return cls(
            sym,
            start,
            stop,
            keyword,
            history,
            provider,
            limit,
            offset,
            fingerprint,
            snapshot,
            article_id,
            extract,
        )

    def key(self, provider: str | None) -> str:
        return news_key(
            self.symbol,
            provider,
            self.start if self.history else None,
            self.stop if self.history else None,
        )


class NewsPage(list[NewsArticle]):
    """A list with coverage and a continuation bound to the filtered article sequence."""

    history_complete = False

    def __init__(self, feed: list[NewsArticle] | NewsArchive, query: NewsQuery):
        self.archive = None
        self.duplicates = 0
        if isinstance(feed, NewsArchive):
            from onefinance.core.news_archive import coverage

            self.archive = coverage(feed, query)
            self.feed_sources = [feed.source]
            self.duplicates = sum(w.parsed_rows for w in feed.windows) - len(feed.articles)
            feed = feed.articles
        else:
            self.feed_sources = sorted({r.source for r in feed})
        self.feed_rows = len(feed) + self.duplicates
        self.via_search = any(r.via_search for r in feed)
        self.excluded_undated = 0
        self.coverage = "provider_window" if query.history else "recent_feed"
        self.filtered = bool(query.keyword or query.start or query.stop)
        seen: set[str] = set()
        native_ids: set[tuple[str, str]] = set()
        unique = []
        for article in feed:
            when = article.published_at
            if query.start or query.stop:
                if when is None:
                    self.excluded_undated += 1
                    continue
                if (query.start and when < query.start) or (query.stop and when > query.stop):
                    continue
            if query.keyword and not any(
                query.keyword in value.casefold()
                for value in (
                    article.title,
                    article.summary or "",
                    *article.keywords,
                    *(t.name for t in article.topics),
                )
            ):
                continue
            assert article.article_id
            native = (article.source, article.provider_id) if article.provider_id else None
            duplicate = article.article_id in seen or native in native_ids
            seen.add(article.article_id)
            if native:
                native_ids.add(native)
            if duplicate:
                self.duplicates += 1
                continue
            unique.append(article)
        self.article_evidence = None
        if query.article_id:
            unique = [a for a in unique if a.article_id == query.article_id]
            self.article_evidence = article_evidence(
                query.article_id, unique[0] if unique else None, query.extract
            )
            self.filtered = True
        self.matched_rows = len(unique)
        self.tag_counts = {
            tag: sum(a.issuer_tag == tag for a in unique)
            for tag in ("matched", "missing", "other", "market")
        }
        self.typed_articles = sum(bool(a.event_type) for a in unique)
        snapshot = _digest([[r.source, r.article_id, r.revision] for r in unique])
        if query.snapshot and (query.snapshot != snapshot or query.offset >= len(unique)):
            raise InvalidArgumentError(
                "News feed changed or cursor expired. Restart at the first page."
            )
        end = query.offset + query.limit
        self.next_cursor = f"n1.{query.fingerprint}.{snapshot}.{end}" if end < len(unique) else None
        super().__init__(unique[query.offset : end])


def news_metadata(rows: list[NewsArticle]) -> dict[str, Any]:
    unknown = sum(r.published_at is None for r in rows)
    meta: dict[str, Any] = dict(
        source=rows[0].source if rows else "none",
        rows=len(rows),
        sources=sorted({r.source for r in rows}),
        coverage="recent_feed",
        history_complete=False,
        undated_rows=unknown,
        data_quality="partial" if unknown or not rows else "complete",
    )
    if isinstance(rows, NewsPage):
        meta.update(
            sources=rows.feed_sources,
            source=rows.feed_sources[0] if rows.feed_sources else "none",
            feed_rows=rows.feed_rows,
            coverage=rows.coverage,
            excluded_undated=rows.excluded_undated,
            duplicates_removed=rows.duplicates,
            issuer_tag_counts=rows.tag_counts,
            event_typed_articles=rows.typed_articles,
            verified_issuer_events=None,
            matched_rows=rows.matched_rows,
            next_cursor=rows.next_cursor,
        )
        if rows.article_evidence is not None:
            meta["article_evidence"] = rows.article_evidence
        if rows.archive is not None:
            meta["archive"] = rows.archive
        if rows.filtered:
            meta["data_quality"] = "partial"
    if (isinstance(rows, NewsPage) and rows.via_search) or any(r.via_search for r in rows):
        meta.update(news_route="yahoo_search", fallback_used=True)
    return meta
