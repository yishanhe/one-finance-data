"""Nasdaq provider: keyless news (RSS), daily price history and the
settlement-dated short-interest table (nasdaq.com API, Nasdaq-listed only).

Both hosts stall plain HTTP clients (httpx, curl) whatever the User-Agent, so
every request goes through ``curl_cffi`` with a browser TLS profile (the same
transport yfinance uses for Yahoo), one session per call for thread safety.

News: the feed answers every symbol, even an unknown one, with general market
news. Each item carries a ``nasdaq:tickers`` list, so only items tagged with
the requested symbol are returned.

Daily history: ``api.nasdaq.com/api/quote/{symbol}/historical``. Observed behavior:

- ``fromdate`` is honored only when ``todate`` is today; older windows can come
  back empty or cut. The provider asks through today and filters locally.
- At most the last 10 years are served; older bars are absent.
- Closes are split-adjusted, not dividend-adjusted (Yahoo's ``Close`` basis),
  so ``adj_close`` equals ``close``.
- Stocks and ETFs need different ``assetclass`` values; an unknown symbol
  answers ``Symbol not exists.`` (code 1001). Class shares use a dot (BRK.B).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from onefinance.core.errors import NotSupportedError, ProviderError, RateLimitError
from onefinance.core.models import NewsArticle, PriceBar, ShortInterest
from onefinance.providers._utils import normalize_symbol, utc_now
from onefinance.providers.base import BaseProvider

_SOURCE = "nasdaq"
_RSS_URL = "https://www.nasdaq.com/feed/rssoutbound"
_DC_CREATOR = "{http://purl.org/dc/elements/1.1/}creator"
_TICKERS = "{http://nasdaq.com/reference/feeds/1.0}tickers"
_SPACES = re.compile(r"\s+")
_HISTORY_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical"
_SHORT_INTEREST_URL = "https://api.nasdaq.com/api/quote/{symbol}/short-interest"
_ASSET_CLASSES = ("stocks", "etf")
_SYMBOL_NOT_FOUND = 1001
_CLASS_SHARE = re.compile(r"([A-Z]+)[-.]([A-Z])")
_EASTERN = ZoneInfo("America/New_York")
_RATE_LIMIT_COOLDOWN_S = 60
# Nasdaq writes 9,999,999 in place of a real volume (SPY on 2026-04-17; the
# true volume was 70.7M). Treat it as unknown, like "N/A".
_VOLUME_SENTINEL = 9_999_999

logger = logging.getLogger(__name__)

Get = Callable[..., Any]


def _curl_get(url: str, *, params: dict[str, Any], timeout: float) -> Any:
    # Lazy import: curl_cffi loads native code. One session per call keeps
    # concurrent batch fetches thread-safe.
    from curl_cffi import requests

    return requests.get(url, params=params, timeout=timeout, impersonate="chrome")


class NasdaqProvider(BaseProvider):
    """Provider adapter for Nasdaq's news RSS feed and daily price history."""

    name = _SOURCE

    def __init__(
        self, *, timeout: float = 10.0, rss_url: str = _RSS_URL, get: Get | None = None
    ) -> None:
        super().__init__()
        self._rss_url = rss_url
        self._timeout = timeout
        self._get_fn = get or _curl_get
        self._asset_class: dict[str, str] = {}

    def _get(self, url: str, params: dict[str, Any]) -> Any:
        """One GET with uniform error mapping; returns a 200 response."""
        try:
            response = self._get_fn(url, params=params, timeout=self._timeout)
        except Exception as exc:  # curl_cffi raises its own RequestException tree
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"nasdaq request failed: {type(exc).__name__}",
                provider=self.name,
                retry_safe=True,
            ) from exc
        status = response.status_code
        if status == 429:
            raise RateLimitError(
                self.name,
                "Nasdaq rate limit",
                retry_after_seconds=_RATE_LIMIT_COOLDOWN_S,
                http_status=status,
            )
        if status != 200:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"nasdaq HTTP {status}",
                provider=self.name,
                retry_safe=status >= 500,
                http_status=status,
            )
        return response

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        """Daily bars for *symbol* in ``[start, end]``, oldest first."""
        if interval != "1d":
            raise NotSupportedError(self.name, "price_history")
        sym = normalize_symbol(symbol)
        nasdaq_symbol = _nasdaq_symbol(sym)
        if nasdaq_symbol is None:
            raise NotSupportedError(self.name, "price_history")
        today = datetime.now(_EASTERN).date()
        known = self._asset_class.get(sym)
        for asset_class in (known,) if known else _ASSET_CLASSES:
            payload = self._history_payload(nasdaq_symbol, asset_class, start, today)
            codes = {m.get("code") for m in (payload.get("status") or {}).get("bCodeMessage") or []}
            if _SYMBOL_NOT_FOUND in codes:
                continue
            if codes:
                raise ProviderError(
                    code="PROVIDER_ERROR",
                    message=f"Nasdaq history error for {sym}: {_messages(payload)}",
                    provider=self.name,
                    retry_safe=False,
                )
            self._asset_class[sym] = asset_class
            return _bars(sym, payload, start, end, utc_now())
        raise ProviderError(
            code="SYMBOL_NOT_FOUND",
            message=f"Nasdaq has no stock or ETF named {sym}",
            provider=self.name,
            retry_safe=False,
        )

    def _history_payload(
        self, symbol: str, asset_class: str, start: date, today: date
    ) -> dict[str, Any]:
        params = {
            "assetclass": asset_class,
            "fromdate": start.isoformat(),
            "todate": today.isoformat(),
            "limit": 9999,
        }
        response = self._get(_HISTORY_URL.format(symbol=symbol), params)
        status = response.status_code
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(
                code="PROVIDER_ERROR",
                message="Nasdaq returned invalid JSON",
                provider=self.name,
                retry_safe=True,
                http_status=status,
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderError(
                code="PROVIDER_ERROR",
                message="Nasdaq returned an unexpected payload",
                provider=self.name,
                retry_safe=True,
                http_status=status,
            )
        return payload

    def get_short_interest_history(self, symbol: str) -> list[ShortInterest]:
        """Settlement-dated short interest, oldest first (~25 dates).

        Nasdaq publishes the table only for Nasdaq-listed symbols; any
        other listing answers ``data: null`` with an explanatory
        message, mapped to NotSupported so the router falls through.
        """
        sym = normalize_symbol(symbol)
        nasdaq_symbol = _nasdaq_symbol(sym)
        if nasdaq_symbol is None:
            raise NotSupportedError(self.name, "short_interest_history")
        response = self._get(
            _SHORT_INTEREST_URL.format(symbol=nasdaq_symbol), {"assetClass": "stocks"}
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(
                code="PROVIDER_ERROR",
                message="Nasdaq returned invalid JSON",
                provider=self.name,
                retry_safe=True,
                http_status=response.status_code,
            ) from exc
        rows = _short_interest_rows(sym, payload, utc_now())
        if rows is None:
            raise NotSupportedError(self.name, "short_interest_history")
        return rows

    def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
        """Fetch recent news tagged with *symbol*, newest first."""
        return self.query_news(symbol, limit)

    def query_news(
        self,
        symbol: str | None,
        limit: int,
        *,
        start: datetime | None = None,
        stop: datetime | None = None,
    ) -> list[NewsArticle]:
        if start or stop:
            raise NotSupportedError(self.name, "news")
        now = utc_now()
        sym = normalize_symbol(symbol) if symbol else None
        response = self._get(self._rss_url, {"symbol": sym} if sym else {})
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError as exc:
            raise ProviderError(
                code="PROVIDER_ERROR",
                message=f"Nasdaq returned invalid RSS: {exc}",
                provider=self.name,
                retry_safe=True,
                http_status=200,
            ) from exc

        articles: list[NewsArticle] = []
        for item in root.iter("item"):
            tickers = {t.strip().upper() for t in (item.findtext(_TICKERS) or "").split(",")}
            article = (
                _article(item, sym, now, sorted(tickers - {""}))
                if not sym or sym in tickers
                else None
            )
            if article is not None:
                articles.append(article)
        articles.sort(
            key=lambda a: a.published_at.timestamp() if a.published_at else float("-inf"),
            reverse=True,
        )
        return articles[:limit]

    def is_rate_limited(self, response: Any) -> bool:
        return getattr(response, "status_code", None) == 429

    def cooldown_for(self, response: Any) -> float:
        return float(_RATE_LIMIT_COOLDOWN_S)


def _nasdaq_symbol(symbol: str) -> str | None:
    """Nasdaq's name for *symbol*, or None for symbols it does not list here.

    Indices (``^``), futures and FX (``=``), crypto pairs and exchange-suffixed
    listings are not served. A class share (BRK-B or BRK.B) becomes BRK.B.
    """
    if symbol.startswith("^") or "=" in symbol:
        return None
    if match := _CLASS_SHARE.fullmatch(symbol):
        return f"{match[1]}.{match[2]}"
    if "." in symbol or "-" in symbol:
        return None
    return symbol


def _messages(payload: dict[str, Any]) -> str:
    messages = (payload.get("status") or {}).get("bCodeMessage") or []
    return "; ".join(str(m.get("errorMessage")) for m in messages)


def _number(value: Any) -> float | None:
    text = str(value or "").replace("$", "").replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _short_interest_rows(symbol: str, payload: Any, now: datetime) -> list[ShortInterest] | None:
    """Parse the short-interest table; None when Nasdaq does not serve it."""
    if not isinstance(payload, dict):
        return None
    table = (payload.get("data") or {}).get("shortInterestTable") or {}
    raw_rows = table.get("rows")
    if not isinstance(raw_rows, list):
        return None
    rows: list[ShortInterest] = []
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        try:
            settlement = datetime.strptime(str(raw.get("settlementDate")), "%m/%d/%Y").date()
        except ValueError:
            continue
        interest = _number(raw.get("interest"))
        volume = _number(raw.get("avgDailyShareVolume"))
        rows.append(
            ShortInterest(
                symbol=symbol,
                short_interest=int(interest) if interest is not None else None,
                days_to_cover=_number(raw.get("daysToCover")),
                avg_daily_volume=int(volume) if volume is not None else None,
                settlement_date=settlement,
                source=_SOURCE,
                fetched_at=now,
            )
        )
    rows.sort(key=lambda r: r.settlement_date or date.min)
    return rows


def _bars(
    symbol: str, payload: dict[str, Any], start: date, end: date, now: datetime
) -> list[PriceBar]:
    table = (payload.get("data") or {}).get("tradesTable") or {}
    bars: list[PriceBar] = []
    skipped: list[str] = []
    placeholders: list[str] = []
    for row in table.get("rows") or []:
        try:
            day = datetime.strptime(str(row.get("date")), "%m/%d/%Y").date()
        except ValueError:
            skipped.append(str(row.get("date")))
            continue
        if not start <= day <= end:
            continue
        prices = [_number(row.get(k)) for k in ("open", "high", "low", "close")]
        if any(p is None or p <= 0 for p in prices):
            skipped.append(day.isoformat())
            continue
        open_, high, low, close = (float(p) for p in prices if p is not None)
        volume = _number(row.get("volume"))
        if volume is None and open_ == high == low == close:
            # A placeholder, not a session: no volume and a flat bar at the
            # previous close (SPY 2026-04-20 repeated 04-17's 710.14; the real
            # close was 708.72). Keeping it would report a false close.
            placeholders.append(day.isoformat())
            continue
        if volume == _VOLUME_SENTINEL:
            volume = None
        bars.append(
            PriceBar(
                symbol=symbol,
                date=day,
                split_ratio=None,  # no event feed: split coverage is unknown
                split_adjusted=True,
                open=open_,
                high=high,
                low=low,
                close=close,
                adj_close=close,
                volume=int(volume) if volume is not None and volume >= 0 else 0,
                source=_SOURCE,
                fetched_at=now,
            )
        )
    if skipped:
        logger.warning("Nasdaq: skipped %d invalid rows for %s: %s", len(skipped), symbol, skipped)
    if placeholders:
        logger.warning(
            "Nasdaq: skipped %d placeholder rows for %s: %s",
            len(placeholders),
            symbol,
            placeholders,
        )
    bars.sort(key=lambda b: b.date)
    return bars


def _article(
    item: ElementTree.Element, symbol: str | None, now: datetime, tickers: list[str]
) -> NewsArticle | None:
    title = _text(item.findtext("title"))
    link = _text(item.findtext("link"))
    published = item.findtext("pubDate")
    if not title or not link or not published:
        return None
    try:
        published_at = parsedate_to_datetime(published)
        if published_at.tzinfo is None:
            return None
    except (TypeError, ValueError):
        return None
    return NewsArticle(
        symbol=symbol,
        provider_id=_text(item.findtext("guid")) or None,
        related_symbols=tickers,
        category=_text(item.findtext("category")) or None,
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
