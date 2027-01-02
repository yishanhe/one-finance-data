"""Provider article detail evidence (R153).

No current provider offers a licensed article-detail endpoint:
Massive (``/v2/reference/news``), Finnhub (``/company-news``,
``/news``) and Alpha Vantage (``NEWS_SENTIMENT``) are list/summary
feeds, FMP stock news is plan-gated with no detail endpoint in the
tier, and Nasdaq RSS / Yahoo are list feeds. Verified against the
provider code and live feeds on 2027-01-02; keyed providers were
not configured in that shell, so their list-only shape is from the
adapter code, not a live detail probe.

Until a licensed detail feed exists, this module provides the
feed-adapter interface such a feed plugs into, plus two resolvers
behind it:

- a caller-authorized feed (rows the caller is licensed to supply,
  with source and license terms required), which can carry real
  revision/version evidence; and
- a provider-feed resolver that matches a native provider article
  ID inside that provider's own news feed and returns metadata
  only, explicitly flagged ``revisions_unavailable_from_publisher``
  rather than dressed up as versioned evidence.

Resolution is strictly within one feed: a caller feed whose ID does
not match the requested feed, or rows declaring a different feed,
are rejected, and R123 article IDs (``url_``/``source_``/
``content_`` hashes) are refused here — caller extracts bound to an
observed link/revision stay in ``news --article-id
--evidence-file`` and are never merged into detail evidence.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol

from pydantic import AwareDatetime, Field

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.input_schemas import parse_inputs
from onefinance.core.models import FinanceModel, NewsArticle
from onefinance.core.status import DataStatusValue

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]

PROVIDER_FEEDS = ("massive", "finnhub", "alpha_vantage", "nasdaq", "yfinance", "fmp")
_R123_ID = re.compile(r"(url|source|content)_[0-9a-f]{32}$")


class FeedArticleRow(FinanceModel):
    """One article version as supplied by a licensed/caller feed."""

    article_id: Label
    feed_id: str | None = None  # when stated, must match the feed
    revision: str | None = None
    version: str | None = None
    published_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    publisher: Label
    title: Label
    link: str = Field(pattern=r"^https?://\S+$")
    summary: str | None = None
    body: str | None = None
    related_symbols: list[str] = Field(default_factory=list)


class CallerFeedInputs(FinanceModel):
    feed_id: Label
    source: Label  # who supplied the feed rows
    license: Label  # license terms label; required, never assumed
    license_url: str | None = None
    revisions_available: bool = False
    rows: list[FeedArticleRow] = Field(default_factory=list, max_length=1000)


class ArticleDetailFeed(Protocol):
    """Adapter interface a licensed detail feed implements.

    ``resolve`` returns every known version of ``article_id`` within
    this feed only (empty when absent). ``revisions_available`` is
    the feed's own declaration; when false, results are flagged
    instead of presented as versioned evidence.
    """

    feed_id: str
    source: str
    license: str | None
    license_url: str | None
    revisions_available: bool
    origin: str

    def resolve(self, article_id: str) -> list[FeedArticleRow]: ...


class CallerFeedAdapter:
    """Caller-authorized licensed feed rows (source/license required)."""

    origin = "caller_authorized_feed_detail"

    def __init__(self, inputs: CallerFeedInputs) -> None:
        self.feed_id = inputs.feed_id
        self.source = inputs.source
        self.license: str | None = inputs.license
        self.license_url: str | None = inputs.license_url
        self.revisions_available = inputs.revisions_available
        self._rows = inputs.rows

    def resolve(self, article_id: str) -> list[FeedArticleRow]:
        return [row for row in self._rows if row.article_id == article_id]


class ProviderFeedAdapter:
    """Native provider IDs resolved inside that provider's news feed.

    Current providers are list/summary feeds, so this returns at
    most one metadata row with no revision, no body and no license
    terms; the caller flags that instead of implying detail.
    """

    origin = "provider_feed_metadata"
    license: str | None = None
    license_url: str | None = None
    revisions_available = False

    def __init__(
        self,
        client: OneFinanceClient,
        feed_id: str,
        symbol: str | None = None,
        no_cache: bool = False,
    ) -> None:
        self._client = client
        self.feed_id = feed_id
        self.source = feed_id
        self._symbol = symbol
        self._no_cache = no_cache

    def resolve(self, article_id: str) -> list[FeedArticleRow]:
        rows = self._client.get_news(
            self._symbol, limit=100, provider=self.feed_id, no_cache=self._no_cache
        )
        return [
            _row_from_article(article)
            for article in rows
            if article.provider_id == article_id and article.source == self.feed_id
        ]


def _row_from_article(article: NewsArticle) -> FeedArticleRow:
    assert article.provider_id is not None
    return FeedArticleRow(
        article_id=article.provider_id,
        feed_id=article.source,
        revision=None,
        version=None,
        published_at=article.published_at,
        updated_at=None,
        publisher=article.publisher,
        title=article.title,
        link=article.link,
        summary=article.summary,
        body=None,
        related_symbols=article.related_symbols,
    )


class ArticleVersion(FinanceModel):
    revision: str | None
    version: str | None
    published_at: datetime | None
    updated_at: datetime | None
    title: str


class LicenseBlock(FinanceModel):
    source: str
    terms: str | None
    url: str | None


class SeparationBlock(FinanceModel):
    r123_caller_extract_included: bool = False
    note: str


type DetailStatus = Literal[
    "resolved_versioned",
    "resolved_without_revisions",
    "metadata_only_revisions_unavailable",
    "not_found_in_feed",
    "feed_unavailable",
]
type EvidenceKind = Literal["versioned_detail", "detail_without_revisions", "metadata_only"]


class ArticleDetail(FinanceModel):
    # Top-level completeness (ok/partial/unavailable); the domain value
    # that used to live here is preserved as detail_status.
    status: DataStatusValue
    detail_status: DetailStatus
    feed: str
    article_id: str
    origin: str
    evidence_kind: EvidenceKind
    article: FeedArticleRow | None
    versions: list[ArticleVersion]
    revision_count: int
    revisions_available: bool
    license: LicenseBlock
    flags: list[str]
    missing_fields: list[str]
    separation: SeparationBlock
    error_code: str | None
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            rows=self.revision_count,
            data_quality="complete" if self.detail_status == "resolved_versioned" else "partial",
        )


def _parse_caller_feed(inputs: dict[str, Any]) -> CallerFeedInputs:
    # Caller feed rows require feed_id, source and license; R123 extract
    # fields (figures/quotes) do not belong here and are rejected as
    # unknown keys.
    return parse_inputs(CallerFeedInputs, inputs, label="article-detail feed inputs")


def _validate_request(feed: str, article_id: str) -> None:
    if not feed or not feed.strip():
        raise InvalidArgumentError("Supply the feed that issued the article ID.")
    if not article_id or not article_id.strip() or len(article_id) > 512:
        raise InvalidArgumentError("Supply the feed-native article ID.")
    if _R123_ID.fullmatch(article_id.strip()):
        raise InvalidArgumentError(
            "That is an R123 news article_id, not a feed-native provider ID. "
            "Use news --article-id for R123 evidence; article-detail resolves "
            "provider/feed IDs within their own feed."
        )


def resolve_article_detail(
    adapter: ArticleDetailFeed,
    article_id: str,
    *,
    fetched_at: datetime | None = None,
) -> ArticleDetail:
    """Resolve one ID through one feed adapter; never across feeds."""
    _validate_request(adapter.feed_id, article_id)
    flags: list[str] = []
    error_code: str | None = None
    try:
        rows = adapter.resolve(article_id)
    except FinanceError as exc:
        rows = []
        error_code = exc.effective_code
        flags.append("feed_unavailable")
    for row in rows:
        if row.feed_id is not None and row.feed_id != adapter.feed_id:
            raise InvalidArgumentError(
                f"Cross-feed article row rejected: row declares feed "
                f"{row.feed_id!r}, requested feed is {adapter.feed_id!r}."
            )
    # Oldest to newest; undated versions keep supplied order last.
    ordered = sorted(
        rows,
        key=lambda r: (r.updated_at is None, r.updated_at or r.published_at),
    )
    article = ordered[-1] if ordered else None
    has_revision = any(row.revision or row.version for row in rows)
    revisions_available = bool(adapter.revisions_available or has_revision)
    if article is not None and not revisions_available:
        flags.append("revisions_unavailable_from_publisher")
    if adapter.license is None:
        flags.append("license_terms_unavailable")
    if article is not None and article.body is None:
        flags.append("body_unavailable")
    if article is not None and article.updated_at is None:
        flags.append("updated_at_unavailable")
    seen_revisions: dict[str, FeedArticleRow] = {}
    for row in ordered:
        key = row.revision or row.version or ""
        if key and key in seen_revisions and seen_revisions[key] != row:
            flags.append("duplicate_revision_conflict")
            break
        seen_revisions[key] = row
    if error_code is not None:
        status: DetailStatus = "feed_unavailable"
    elif article is None:
        status = "not_found_in_feed"
    elif has_revision:
        status = "resolved_versioned"
    elif adapter.origin == "provider_feed_metadata":
        status = "metadata_only_revisions_unavailable"
    else:
        status = "resolved_without_revisions"
    evidence_kind: EvidenceKind = (
        "versioned_detail"
        if status == "resolved_versioned"
        else "metadata_only"
        if adapter.origin == "provider_feed_metadata"
        else "detail_without_revisions"
    )
    missing = (
        [
            name
            for name, value in (
                ("revision", article.revision or article.version),
                ("published_at", article.published_at),
                ("updated_at", article.updated_at),
                ("summary", article.summary),
                ("body", article.body),
                ("license_terms", adapter.license),
            )
            if not value
        ]
        if article is not None
        else ["article"]
    )
    return ArticleDetail(
        status=(
            "ok"
            if status == "resolved_versioned"
            else "unavailable"
            if status in {"not_found_in_feed", "feed_unavailable"}
            else "partial"
        ),
        detail_status=status,
        feed=adapter.feed_id,
        article_id=article_id,
        origin=adapter.origin,
        evidence_kind=evidence_kind,
        article=article,
        versions=[
            ArticleVersion(
                revision=row.revision,
                version=row.version,
                published_at=row.published_at,
                updated_at=row.updated_at,
                title=row.title,
            )
            for row in ordered
        ],
        revision_count=len(ordered),
        revisions_available=revisions_available,
        license=LicenseBlock(source=adapter.source, terms=adapter.license, url=adapter.license_url),
        flags=list(dict.fromkeys(flags)),
        missing_fields=missing,
        separation=SeparationBlock(
            note="R123 caller extracts are separate evidence bound to an "
            "observed link/revision via news --article-id "
            "--evidence-file; they are not included or merged here."
        ),
        error_code=error_code,
        sources=[adapter.source],
        fetched_at=fetched_at,
    )


def build_article_detail(
    client: OneFinanceClient,
    feed: str,
    article_id: str,
    *,
    symbol: str | None = None,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> ArticleDetail:
    """Resolve a feed-native article ID within its own feed only."""
    _validate_request(feed, article_id)
    if inputs is not None:
        parsed = _parse_caller_feed(inputs)
        if parsed.feed_id != feed:
            raise InvalidArgumentError(
                f"Cross-feed resolution rejected: inputs declare feed "
                f"{parsed.feed_id!r}, requested feed is {feed!r}. Article IDs "
                "resolve only within the feed that issued them."
            )
        for row in parsed.rows:
            if row.feed_id is not None and row.feed_id != feed:
                raise InvalidArgumentError(
                    f"Cross-feed article row rejected: row declares feed "
                    f"{row.feed_id!r}, requested feed is {feed!r}."
                )
        return resolve_article_detail(CallerFeedAdapter(parsed), article_id)
    if feed not in PROVIDER_FEEDS:
        raise InvalidArgumentError(
            "Unknown feed "
            f"{feed!r}. Provider feeds: {', '.join(PROVIDER_FEEDS)}; "
            "or supply caller-authorized feed rows with --inputs "
            "(feed_id, source, license, rows)."
        )
    adapter = ProviderFeedAdapter(client, feed, symbol=symbol, no_cache=no_cache)
    return resolve_article_detail(adapter, article_id)
