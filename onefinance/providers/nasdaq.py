"""Nasdaq provider: keyless per-symbol news from Nasdaq's public RSS feed.

The feed answers every symbol, even an unknown one, with general market
news. Each item carries a ``nasdaq:tickers`` list, so only items tagged with
the requested symbol are returned. Nasdaq stalls requests that carry a
generic client User-Agent (``python-httpx``, ``curl``), so a named one is sent.
"""

from __future__ import annotations

import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from onefinance import __version__
from onefinance.core.errors import ProviderError
from onefinance.core.models import NewsArticle
from onefinance.providers._http import HttpProviderMixin
from onefinance.providers._utils import normalize_symbol, utc_now
from onefinance.providers.base import BaseProvider

_SOURCE = "nasdaq"
_RSS_URL = "https://www.nasdaq.com/feed/rssoutbound"
_DC_CREATOR = "{http://purl.org/dc/elements/1.1/}creator"
_TICKERS = "{http://nasdaq.com/reference/feeds/1.0}tickers"
_SPACES = re.compile(r"\s+")
_HEADERS = {"User-Agent": f"onefinance/{__version__}"}


class NasdaqProvider(HttpProviderMixin, BaseProvider):
    """Provider adapter for Nasdaq's per-symbol news RSS feed."""

    name = _SOURCE
    _default_rate_limit_cooldown_s = 60.0

    def __init__(
        self,
        *,
        timeout: float = 10.0,
        http_client: httpx.Client | None = None,
        rss_url: str = _RSS_URL,
    ) -> None:
        super().__init__(timeout=timeout, http_client=http_client)
        self._rss_url = rss_url

    def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
        """Fetch recent news tagged with *symbol*, newest first."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        response = self._request("GET", self._rss_url, params={"symbol": sym}, headers=_HEADERS)
        self._raise_for_status(response)
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError as exc:
            raise ProviderError(
                code="PROVIDER_ERROR",
                message=f"Nasdaq returned invalid RSS: {exc}",
                provider=self.name,
                retry_safe=True,
                http_status=response.status_code,
            ) from exc

        articles: list[NewsArticle] = []
        for item in root.iter("item"):
            tickers = {t.strip().upper() for t in (item.findtext(_TICKERS) or "").split(",")}
            article = _article(item, sym, now) if sym in tickers else None
            if article is not None:
                articles.append(article)
        articles.sort(key=lambda a: a.published_at, reverse=True)
        return articles[:limit]

    def is_rate_limited(self, response: Any) -> bool:
        return isinstance(response, httpx.Response) and response.status_code == 429

    def cooldown_for(self, response: Any) -> float:
        return 60.0


def _article(item: ElementTree.Element, symbol: str, now: datetime) -> NewsArticle | None:
    title = _text(item.findtext("title"))
    link = _text(item.findtext("link"))
    published = item.findtext("pubDate")
    if not title or not link or not published:
        return None
    try:
        published_at = parsedate_to_datetime(published)
    except (TypeError, ValueError):
        return None
    return NewsArticle(
        symbol=symbol,
        title=title,
        publisher=_text(item.findtext(_DC_CREATOR)) or "Nasdaq",
        link=link,
        published_at=published_at,
        summary=_text(item.findtext("description")) or None,
        source=_SOURCE,
        fetched_at=now,
    )


def _text(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()
