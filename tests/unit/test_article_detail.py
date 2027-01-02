"""Provider article detail (R153): feed-scoped, versioned, R123-separate."""

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from onefinance.core.article_detail import build_article_detail
from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.models import NewsArticle

NOW = datetime(2027, 1, 2, tzinfo=UTC)

FEED: dict[str, Any] = {
    "feed_id": "licensed-wire",
    "source": "caller licensed feed export",
    "license": "internal research use, no redistribution",
    "license_url": "https://example.com/license",
    "revisions_available": True,
    "rows": [
        {
            "article_id": "wire-1",
            "revision": "r1",
            "published_at": "2027-01-01T10:00:00Z",
            "updated_at": "2027-01-01T10:00:00Z",
            "publisher": "Wire",
            "title": "First version",
            "link": "https://example.com/wire-1",
            "summary": "s1",
            "body": "body v1",
        },
        {
            "article_id": "wire-1",
            "revision": "r2",
            "published_at": "2027-01-01T10:00:00Z",
            "updated_at": "2027-01-01T12:30:00Z",
            "publisher": "Wire",
            "title": "Corrected version",
            "link": "https://example.com/wire-1",
            "summary": "s2",
            "body": "body v2",
            "related_symbols": ["AAPL"],
        },
        {
            "article_id": "wire-2",
            "published_at": "2027-01-01T11:00:00Z",
            "publisher": "Wire",
            "title": "Unversioned",
            "link": "https://example.com/wire-2",
        },
    ],
}


def build(feed: str, article_id: str, inputs: Any = FEED, client: Any = None) -> Any:
    return build_article_detail(
        cast(Any, client if client is not None else object()),
        feed,
        article_id,
        inputs=inputs,
    )


def test_caller_feed_versioned_evidence_latest_wins() -> None:
    r = build("licensed-wire", "wire-1")
    assert r.detail_status == "resolved_versioned" and r.status == "ok"
    assert r.evidence_kind == "versioned_detail"
    assert r.origin == "caller_authorized_feed_detail"
    assert r.article.title == "Corrected version"
    assert r.article.revision == "r2"
    assert r.revision_count == 2
    assert [v.revision for v in r.versions] == ["r1", "r2"]
    assert r.revisions_available is True
    assert r.license.terms == "internal research use, no redistribution"
    assert r.flags == []
    assert r.separation.r123_caller_extract_included is False


def test_revisions_unavailable_flagged_not_versioned() -> None:
    feed = {**FEED, "revisions_available": False}
    r = build("licensed-wire", "wire-2", inputs=feed)
    assert r.detail_status == "resolved_without_revisions" and r.status == "partial"
    assert r.evidence_kind == "detail_without_revisions"
    assert "revisions_unavailable_from_publisher" in r.flags
    assert "body_unavailable" in r.flags
    assert "revision" in r.missing_fields
    assert r.article.revision is None


def test_not_found_in_feed() -> None:
    r = build("licensed-wire", "wire-99")
    assert r.detail_status == "not_found_in_feed" and r.status == "unavailable"
    assert r.article is None
    assert r.revision_count == 0


def test_cross_feed_rejected() -> None:
    with pytest.raises(InvalidArgumentError, match="Cross-feed"):
        build("other-feed", "wire-1")
    rows = [{**FEED["rows"][0], "feed_id": "other-feed"}]
    with pytest.raises(InvalidArgumentError, match="Cross-feed"):
        build("licensed-wire", "wire-1", inputs={**FEED, "rows": rows})


def test_r123_id_and_extract_fields_rejected() -> None:
    with pytest.raises(InvalidArgumentError, match="R123"):
        build("licensed-wire", "url_" + "a" * 32)
    rows = [{**FEED["rows"][0], "figures": [{"label": "x"}]}]
    with pytest.raises(InvalidArgumentError, match="figures"):
        build("licensed-wire", "wire-1", inputs={**FEED, "rows": rows})


def test_source_and_license_required() -> None:
    for key in ("source", "license", "feed_id"):
        feed = {k: v for k, v in FEED.items() if k != key}
        with pytest.raises(InvalidArgumentError):
            build("licensed-wire", "wire-1", inputs=feed)


def test_duplicate_revision_conflict_flagged() -> None:
    rows = [FEED["rows"][0], {**FEED["rows"][0], "title": "Conflicting"}]
    r = build("licensed-wire", "wire-1", inputs={**FEED, "rows": rows})
    assert "duplicate_revision_conflict" in r.flags


class FakeNewsClient:
    def __init__(self, rows: list[NewsArticle] | Exception) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    def get_news(self, symbol: Any, **kwargs: Any) -> Any:
        self.calls.append({"symbol": symbol, **kwargs})
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows


def article(provider_id: str, source: str = "nasdaq") -> NewsArticle:
    return NewsArticle(
        symbol="AAPL",
        provider_id=provider_id,
        title="Headline",
        publisher="Wire",
        link="https://example.com/a",
        published_at=NOW,
        summary="summary",
        source=source,
        fetched_at=NOW,
    )


def test_provider_feed_metadata_only_flagged() -> None:
    client = FakeNewsClient([article("native-1"), article("native-2")])
    r = build("nasdaq", "native-1", inputs=None, client=client)
    assert client.calls[0]["provider"] == "nasdaq"
    assert r.detail_status == "metadata_only_revisions_unavailable" and r.status == "partial"
    assert r.evidence_kind == "metadata_only"
    assert r.origin == "provider_feed_metadata"
    assert r.article.revision is None
    assert "revisions_unavailable_from_publisher" in r.flags
    assert "license_terms_unavailable" in r.flags
    assert "body_unavailable" in r.flags
    assert r.license.terms is None


def test_provider_id_from_other_feed_not_resolved() -> None:
    # Same native ID present only under a different source: no match.
    client = FakeNewsClient([article("native-1", source="yfinance")])
    r = build("nasdaq", "native-1", inputs=None, client=client)
    assert r.detail_status == "not_found_in_feed" and r.status == "unavailable"


def test_provider_feed_unavailable_status() -> None:
    client = FakeNewsClient(ProviderError("NETWORK_ERROR", "offline", provider="nasdaq"))
    r = build("nasdaq", "native-1", inputs=None, client=client)
    assert r.detail_status == "feed_unavailable" and r.status == "unavailable"
    assert r.error_code is not None
    assert "feed_unavailable" in r.flags


def test_unknown_feed_without_inputs_rejected() -> None:
    with pytest.raises(InvalidArgumentError, match="Unknown feed"):
        build("licensed-wire", "wire-1", inputs=None)
