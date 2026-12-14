"""YFinance provider adapter.

Wraps the ``yfinance`` library to provide ``get_price_history`` and
``get_info`` endpoints.  yfinance is an unofficial Yahoo Finance
scraper — it's free and unlimited but can break without notice,
so it's always the last-resort tier.

M1 scope: price_history + info only.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

import pandas as pd  # type: ignore[import-untyped]
import yfinance as yf  # type: ignore[import-untyped]
from yfinance.const import EQUITY_SCREENER_EQ_MAP  # type: ignore[import-untyped]

from onefinance.cache.manager import _has_trading_days_in_gap
from onefinance.core.errors import NotSupportedError, ProviderError, RateLimitError
from onefinance.core.models import (
    AnalystData,
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    CorporateAction,
    EarningsCalendarEntry,
    EarningsRecord,
    FinancialRatios,
    ForwardEstimates,
    IncomeStatement,
    InsiderTrade,
    InstitutionalHolder,
    NewsArticle,
    OptionChain,
    OptionContract,
    PriceBar,
    Quote,
    ScreenerResult,
    SectorInfo,
    ShortInterest,
)
from onefinance.core.quality import normalize_ratios
from onefinance.providers._utils import (
    _safe_float,
    _safe_int,
    change_pct_from_prev_close,
    format_period,
    normalize_symbol,
    quarter_from_date,
    utc_now,
)
from onefinance.providers.base import BaseProvider

logger = logging.getLogger(__name__)

_SOURCE = "yfinance"


def _yahoo_error(exc: Exception, operation: str) -> ProviderError:
    message = str(exc).lower()
    if (
        type(exc).__name__ == "YFRateLimitError"
        or "429" in message
        or "too many requests" in message
    ):
        return RateLimitError(
            _SOURCE, f"Yahoo rate limit during {operation}", retry_after_seconds=300
        )
    code = "NETWORK_ERROR"
    if "currently down" in message:
        code = "PROVIDER_DOWN"
    elif isinstance(exc, TimeoutError) or "timeout" in message or "timed out" in message:
        code = "TIMEOUT"
    return ProviderError(
        code, f"yfinance {operation} failed: {exc}", provider=_SOURCE, retry_safe=True
    )


def _market_time(info: dict[str, Any], fallback: datetime) -> datetime:
    """Return the exchange's last-trade time from a yfinance ``.info`` dict.

    Yahoo reports ``regularMarketTime`` as epoch seconds. Using the fetch time
    instead makes every quote look freshly traded — a quote pulled on Sunday
    would report an age of ~0s when the price is two days old — so any consumer
    branching on ``price_age_seconds`` is misled. Falls back to ``fallback``
    only when Yahoo omits the field (rare; some indices and delisted symbols).
    """
    raw = info.get("regularMarketTime")
    if isinstance(raw, (int, float)) and raw > 0:
        try:
            return datetime.fromtimestamp(float(raw), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return fallback
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    return fallback


def _df_get(df: Any, key: str, col: Any) -> float | None:
    """Return optional float from yfinance financial DataFrame cell."""
    try:
        val = df.at[key, col]
        return _safe_float(val) if pd.notna(val) else None
    except (KeyError, TypeError, ValueError):
        return None


def _cell_float(val: Any) -> float | None:
    """Return a DataFrame cell as float, mapping NaN/missing to None."""
    return None if val is None or pd.isna(val) else _safe_float(val)


def _yf_period_label(fiscal_date: date, quarterly: bool) -> str:
    year = fiscal_date.year
    if not quarterly:
        return f"{year}-FY"
    q = (fiscal_date.month - 1) // 3 + 1
    return f"{year}-Q{q}"


# Bare index names → Yahoo's caret form. Yahoo only serves these with the
# ``^`` prefix; the bare forms are not listed equities, so the mapping is
# unambiguous. Users habitually type the bare form (audit log showed repeated
# failed lookups for VIX/SOX across several days).
_INDEX_ALIASES = {
    "VIX": "^VIX",
    "VIX3M": "^VIX3M",
    "VXN": "^VXN",
    "RVX": "^RVX",
    "SOX": "^SOX",
    "SPX": "^SPX",
    "NDX": "^NDX",
    "DJI": "^DJI",
    "RUT": "^RUT",
}


def _yf_symbol(symbol: str) -> str:
    """Normalized symbol in the form Yahoo expects (maps bare index names)."""
    sym = normalize_symbol(symbol)
    return _INDEX_ALIASES.get(sym, sym)


# FMP-style screener params → Yahoo screener fields. ``<prefix>MoreThan`` maps
# to ``gt`` and ``<prefix>LowerThan`` to ``lt``.
_SCREEN_RANGE_FIELDS = {
    "marketCap": "intradaymarketcap",
    "price": "intradayprice",
    "volume": "dayvolume",
    "beta": "beta",
}
_SCREEN_SECTORS = {s.lower(): s for s in EQUITY_SCREENER_EQ_MAP["sector"]}
_SCREEN_INDUSTRIES = {
    i.lower(): i for inds in EQUITY_SCREENER_EQ_MAP["industry"].values() for i in inds
}
_SCREEN_REGIONS = set(EQUITY_SCREENER_EQ_MAP["region"])
_SCREEN_EXCHANGE_CODES = {c for codes in EQUITY_SCREENER_EQ_MAP["exchange"].values() for c in codes}
# FMP exchange names → Yahoo exchange codes (NASDAQ spans three market tiers).
_SCREEN_EXCHANGE_ALIASES = {
    "NASDAQ": ["NMS", "NGM", "NCM"],
    "NYSE": ["NYQ"],
    "AMEX": ["ASE"],
}
_SCREEN_DEFAULT_LIMIT = 50
_SCREEN_MAX_LIMIT = 250  # Yahoo caps a screener page at 250 rows

_CALENDAR_PAGE_SIZE = 100  # Yahoo caps a calendar page at 100 rows
_CALENDAR_MAX_PAGES = 20
_CALENDAR_TIMING = {"BMO": "bmo", "AMC": "amc"}
_FISCAL_PERIOD_RE = re.compile(r"\b(?:Q([1-4])|H[12])\s+(\d{4})\b")


def _screen_operands(params: dict[str, str]) -> tuple[list[Any], int] | None:
    """Translate FMP-style screener params into Yahoo ``EquityQuery`` operands.

    Returns ``None`` when any param has no faithful Yahoo equivalent — the
    caller must not run a query that silently drops a filter.
    """
    operands: list[Any] = []
    limit = _SCREEN_DEFAULT_LIMIT
    for key, raw in params.items():
        value = raw.strip()
        if key == "sector":
            if value.lower() not in _SCREEN_SECTORS:
                return None
            operands.append(yf.EquityQuery("eq", ["sector", _SCREEN_SECTORS[value.lower()]]))
        elif key == "industry":
            if value.lower() not in _SCREEN_INDUSTRIES:
                return None
            operands.append(yf.EquityQuery("eq", ["industry", _SCREEN_INDUSTRIES[value.lower()]]))
        elif key == "country":
            if value.lower() not in _SCREEN_REGIONS:
                return None
            operands.append(yf.EquityQuery("eq", ["region", value.lower()]))
        elif key == "exchange":
            codes = _SCREEN_EXCHANGE_ALIASES.get(value.upper())
            if codes is None:
                if value.upper() not in _SCREEN_EXCHANGE_CODES:
                    return None
                codes = [value.upper()]
            operands.append(yf.EquityQuery("is-in", ["exchange", *codes]))
        elif key == "limit":
            parsed = _safe_int(value)
            if parsed is None or parsed < 1:
                return None
            limit = min(parsed, _SCREEN_MAX_LIMIT)
        elif key.endswith(("MoreThan", "LowerThan")):
            op = "gt" if key.endswith("MoreThan") else "lt"
            field = _SCREEN_RANGE_FIELDS.get(key.removesuffix("MoreThan").removesuffix("LowerThan"))
            number = _safe_float(value)
            if field is None or number is None:
                return None
            operands.append(yf.EquityQuery(op, [field, number]))
        else:
            return None
    return operands, limit


class YFinanceProvider(BaseProvider):
    """Provider adapter for yfinance (unofficial Yahoo Finance scraper)."""

    name = _SOURCE

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout

    # -------------------------------------------------------------------
    # get_price_history — Type A (historical)
    # -------------------------------------------------------------------

    def get_price_history(
        self,
        symbol: str,
        start: date,
        end: date,
        interval: str = "1d",
    ) -> list[PriceBar]:
        """Fetch OHLCV bars via yfinance.

        Parameters
        ----------
        symbol : str
            Ticker symbol (e.g. ``"AAPL"``).
        start, end : date
            Inclusive date range.
        interval : str
            Bar interval — ``"1d"``, ``"1wk"``, ``"1mo"`` etc.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        # Fetch under Yahoo's alias (e.g. SOX → ^SOX); returned bars keep the
        # requested symbol so cache keys and models stay consistent.
        ticker = yf.Ticker(_yf_symbol(symbol))

        try:
            df = ticker.history(
                start=start.isoformat(),
                # Our public range is inclusive; Yahoo's end is exclusive.
                end=(end + timedelta(days=1)).isoformat(),
                interval=interval,
                auto_adjust=False,
                # The per-call switch avoids changing yfinance's global debug
                # settings for unrelated threads. See the pinned 1.7 transport test.
                raise_errors=True,
                keepna=True,
                timeout=self.timeout,
            )
        except Exception as exc:
            if type(exc).__name__ not in {"YFPricesMissingError", "YFTzMissingError"}:
                raise _yahoo_error(exc, f"price history for {sym}") from exc
            if type(exc).__name__ == "YFTzMissingError":
                raise ProviderError(
                    "DATA_NOT_FOUND",
                    f"Missing timezone for {sym}",
                    provider=self.name,
                    retry_safe=True,
                ) from exc
            df = None

        if df is None or df.empty:
            if not _has_trading_days_in_gap(start - timedelta(days=1), end):
                return []
            raise ProviderError(
                "DATA_NOT_FOUND",
                f"No Yahoo price data for {sym} in {start}..{end}",
                provider=self.name,
                retry_safe=True,
            )

        bars: list[PriceBar] = []
        for idx, row in df.iterrows():
            try:
                # idx is a pandas Timestamp. If tz-aware, it has intraday time.
                bar_date = idx.date() if hasattr(idx, "date") else idx
                if not start <= bar_date <= end:
                    continue
                bar_ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else None
                bars.append(
                    PriceBar(
                        symbol=sym,
                        date=bar_date,
                        timestamp=bar_ts,
                        split_ratio=_safe_float(row.get("Stock Splits")),
                        split_adjusted=True,
                        open=float(row["Open"]),
                        high=float(row["High"]),
                        low=float(row["Low"]),
                        close=float(row["Close"]),
                        # yfinance may not have Adj Close in newer versions;
                        # fall back to Close.
                        adj_close=float(row.get("Adj Close", row.get("Close", row["Close"]))),
                        volume=int(row["Volume"]),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                raise ProviderError(
                    "INVALID_PRICE_BAR",
                    f"Invalid OHLCV for {sym} on {idx}",
                    provider=self.name,
                    retry_safe=True,
                ) from exc

        return bars

    # -------------------------------------------------------------------
    # get_quote — Type B (live-ish)
    # -------------------------------------------------------------------

    def get_quote(self, symbol: str) -> Quote:
        """Fetch current quote snapshot via yf.Ticker.info."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        # Fetch under Yahoo's alias (e.g. SOX → ^SOX); the returned Quote
        # keeps the requested symbol so cache keys and models stay consistent.
        ticker = yf.Ticker(_yf_symbol(symbol))

        try:
            info = ticker.info or {}
        except Exception as exc:
            raise _yahoo_error(exc, f"quote for {sym}") from exc

        if not info or info.get("quoteType") is None:
            # Some 404s become a PEG-only stub. Confirm the miss independently.
            try:
                search = yf.Search(_yf_symbol(sym), news_count=0, timeout=self.timeout)
            except Exception as exc:
                raise _yahoo_error(exc, f"symbol lookup for {sym}") from exc
            confirmed = search.response.get("quotes") == [] and "error" not in search.response
            raise ProviderError(
                "SYMBOL_NOT_FOUND" if confirmed else "DATA_NOT_FOUND",
                f"No quote found for symbol '{symbol}' via yfinance",
                provider=self.name,
                retry_safe=not confirmed,
            )

        price = _safe_float(info.get("currentPrice"))
        if price is None:
            price = _safe_float(info.get("regularMarketPrice"))
        if price is None:
            raise ProviderError(
                "DATA_NOT_FOUND", f"No price for {sym}", provider=self.name, retry_safe=True
            )
        prev_close = _safe_float(
            info.get("previousClose") or info.get("regularMarketPreviousClose")
        )

        return Quote(
            symbol=sym,
            timestamp=_market_time(info, now),
            price=price,
            bid=_safe_float(info.get("bid")),
            ask=_safe_float(info.get("ask")),
            volume=_safe_int(info.get("volume") or info.get("regularMarketVolume") or 0),
            prev_close=prev_close,
            change_pct=change_pct_from_prev_close(price, prev_close),
            nav=_safe_float(info.get("navPrice")),
            market_cap=_safe_float(info.get("marketCap")),
            source=_SOURCE,
            fetched_at=now,
        )

    # -------------------------------------------------------------------
    # get_info — Type A (slow-changing)
    # -------------------------------------------------------------------

    def get_info(self, symbol: str) -> CompanyInfo:
        """Fetch company profile via yfinance's ``.info`` dict."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            info: dict[str, Any] = ticker.info or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance .info failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if not info or info.get("quoteType") is None:
            raise ProviderError(
                code="SYMBOL_NOT_FOUND",
                message=f"No info found for symbol '{symbol}' via yfinance",
                provider=self.name,
                retry_safe=False,
            )

        # Normalise currency — yfinance returns e.g. "USD", sometimes None
        raw_currency = info.get("currency")
        currency: str | None = None
        if raw_currency and isinstance(raw_currency, str) and len(raw_currency) == 3:
            currency = raw_currency.upper()

        return CompanyInfo(
            symbol=sym,
            name=info.get("longName") or info.get("shortName") or symbol,
            exchange=info.get("exchange"),
            sector=info.get("sector"),
            industry=info.get("industry"),
            country=info.get("country"),
            market_cap=_safe_float(info.get("marketCap")),
            beta=_safe_float(info.get("beta")),
            shares_outstanding=_safe_int(info.get("sharesOutstanding")),
            description=info.get("longBusinessSummary"),
            website=info.get("website"),
            employees=_safe_int(info.get("fullTimeEmployees")),
            currency=currency,
            source=_SOURCE,
            fetched_at=now,
        )

    # -------------------------------------------------------------------
    # Alternative Data Endpoints
    # -------------------------------------------------------------------

    def get_news(self, symbol: str, limit: int = 20) -> list[NewsArticle]:
        """Fetch news from yfinance."""
        from onefinance.core.models import NewsArticle

        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        search_fallback = False
        error: ProviderError | None = None
        try:
            raw_news = ticker.news or []
        except Exception as exc:
            error = _yahoo_error(exc, f"news for {sym}")
            if error.code != "PROVIDER_DOWN":
                raise error from exc
            raw_news = []
        if not raw_news:
            # Yahoo's search feed is independent of the ticker news endpoint.
            # Search can be fuzzy, so require an exact related ticker.
            try:
                items = yf.Search(sym, max_results=0, news_count=limit, timeout=self.timeout).news
            except Exception as search_error:
                raise _yahoo_error(search_error, f"news search for {sym}") from search_error
            raw_news = [
                item
                for item in items
                if isinstance(item, dict)
                and isinstance(item.get("relatedTickers"), list)
                and sym in item["relatedTickers"]
            ]
            if not raw_news:
                if error is not None:
                    raise error
                # yfinance can turn malformed JSON into an empty list. This is
                # inconclusive and must not overwrite the last known good feed.
                raise ProviderError(
                    "DATA_NOT_FOUND",
                    f"No Yahoo news for {sym}",
                    provider=self.name,
                    retry_safe=True,
                )
            search_fallback = True

        articles = []
        for n in raw_news[:limit]:
            try:
                # yfinance ≥0.2.54 nests article data under a "content" key;
                # older releases used flat top-level keys — handle both.
                c = n.get("content") or n
                title = c.get("title", "").strip()
                if not title:
                    continue
                summary = c.get("summary") or c.get("description")
                link = (
                    (c.get("canonicalUrl") or {}).get("url")
                    or (c.get("clickThroughUrl") or {}).get("url")
                    or n.get("link", "")
                )
                publisher = (c.get("provider") or {}).get("displayName") or n.get("publisher", "")
                pub_str = c.get("pubDate") or c.get("displayTime")
                if pub_str:
                    published_at = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
                else:
                    published_at = datetime.fromtimestamp(n.get("providerPublishTime", 0), UTC)
                articles.append(
                    NewsArticle(
                        symbol=sym,
                        title=title,
                        publisher=publisher,
                        link=link,
                        published_at=published_at,
                        summary=summary,
                        via_search=search_fallback,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to parse news for %s: %s", symbol, exc)
                continue

        if not articles and raw_news:
            raise ProviderError(
                code="INVALID_RESPONSE",
                message=(
                    f"yfinance returned {len(raw_news)} news items for {symbol} "
                    "but none could be parsed"
                ),
                provider=self.name,
                retry_safe=True,
            )
        return articles

    def get_corporate_actions(self, symbol: str) -> list[CorporateAction]:
        """Fetch dividends and splits from yfinance."""
        from onefinance.core.models import CorporateAction

        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            divs = ticker.dividends
            splits = ticker.splits
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance corporate actions failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        actions = []
        if divs is not None and not divs.empty:
            for dt, val in divs.items():
                date_val = dt.date() if hasattr(dt, "date") else dt
                actions.append(
                    CorporateAction(
                        symbol=sym,
                        date=date_val,
                        action_type="dividend",
                        amount=float(val),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )

        if splits is not None and not splits.empty:
            for dt, val in splits.items():
                date_val = dt.date() if hasattr(dt, "date") else dt
                actions.append(
                    CorporateAction(
                        symbol=sym,
                        date=date_val,
                        action_type="split",
                        split_ratio=float(val),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )

        # Sort by date descending
        return sorted(actions, key=lambda a: a.date, reverse=True)

    def get_institutional_holders(self, symbol: str) -> list[InstitutionalHolder]:
        """Fetch institutional holders from yfinance."""
        from onefinance.core.models import InstitutionalHolder

        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            df = ticker.institutional_holders
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance institutional holders failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        holders = []
        for _, row in df.iterrows():
            try:
                holders.append(
                    InstitutionalHolder(
                        symbol=sym,
                        holder_name=str(row.get("Holder", "")),
                        shares=int(row.get("Shares", 0)),
                        value=float(row.get("Value", 0)),
                        change=int(row.get("Date Reported", 0))
                        if "Date Reported" in row
                        else None,  # yfinance often lacks exact changes here
                        change_pct=float(row.get("% Out", 0)) if "% Out" in row else None,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to parse holder for %s: %s", symbol, exc)
                continue

        return holders

    def get_analyst_data(self, symbol: str) -> AnalystData:
        """Fetch analyst ratings from yfinance info."""
        from onefinance.core.models import AnalystData

        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            info = ticker.info or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance analyst info failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        return AnalystData(
            symbol=sym,
            target_high=_safe_float(info.get("targetHighPrice")),
            target_low=_safe_float(info.get("targetLowPrice")),
            target_mean=_safe_float(info.get("targetMeanPrice")),
            target_median=_safe_float(info.get("targetMedianPrice")),
            rating_buy=_safe_int(
                info.get("numberOfAnalystOpinions")
            ),  # yfinance doesn't break out strong buy etc reliably in .info
            source=_SOURCE,
            fetched_at=now,
        )

    def get_options_expirations(self, symbol: str) -> list[date]:
        """Fetch available option expiration dates from yfinance."""
        ticker = yf.Ticker(symbol)
        try:
            dates = ticker.options
            return [date.fromisoformat(d) for d in dates]
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance options failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

    def get_option_chain(self, symbol: str, expiration: date) -> OptionChain:
        """Fetch the option chain for a specific expiration date."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)
        date_str = expiration.isoformat()

        try:
            chain = ticker.option_chain(date_str)
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance option chain failed for {symbol} on {date_str}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        def _parse_contract(row: Any) -> OptionContract:
            return OptionContract(
                contract_symbol=str(row.get("contractSymbol", "")),
                strike=float(row.get("strike", 0.0)),
                last_price=_safe_float(row.get("lastPrice")),
                bid=_safe_float(row.get("bid")),
                ask=_safe_float(row.get("ask")),
                volume=_safe_int(row.get("volume")),
                open_interest=_safe_int(row.get("openInterest")),
                implied_volatility=_safe_float(row.get("impliedVolatility")),
                in_the_money=bool(row.get("inTheMoney")) if "inTheMoney" in row else None,
            )

        calls = (
            [_parse_contract(row) for _, row in chain.calls.iterrows()]
            if not chain.calls.empty
            else []
        )
        puts = (
            [_parse_contract(row) for _, row in chain.puts.iterrows()]
            if not chain.puts.empty
            else []
        )

        # yfinance returns empty DataFrames on weekends / when data is unavailable.
        # An empty chain is not cacheable — raise so the router tries the next provider.
        if not calls and not puts:
            raise ProviderError(
                code="EMPTY_RESPONSE",
                message=f"yfinance returned empty option chain for {symbol} on {date_str}",
                provider=self.name,
                retry_safe=True,
            )

        return OptionChain(
            symbol=sym,
            expiration_date=expiration,
            calls=calls,
            puts=puts,
            source=_SOURCE,
            fetched_at=now,
        )

    def get_sector_overview(self, sector: str) -> SectorInfo:
        """Fetch sector overview using yf.Sector."""
        now = utc_now()

        try:
            sec = yf.Sector(sector.lower())
            overview = sec.overview or {}
            top_df = sec.top_companies
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance sector failed for {sector}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        top_companies = []
        if top_df is not None and not top_df.empty:
            top_companies = top_df.index.tolist()[:20]

        return SectorInfo(
            name=sector.title(),
            market_weight=_safe_float(overview.get("market_weight")),
            ytd_return=None,  # Not provided in overview directly
            top_companies=top_companies,
            source=_SOURCE,
            fetched_at=now,
        )

    def get_forward_estimates(self, symbol: str) -> list[ForwardEstimates]:
        """Fetch analyst estimates from yfinance."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            # yfinance returns DataFrames for these
            rev_est = ticker.revenue_estimate
            eps_est = ticker.earnings_estimate
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance estimates failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        _PERIOD_LABEL_MAP = {
            "0q": "current_Q",
            "+1q": "next_Q",
            "+2q": "Q+2",
            "-1q": "prev_Q",
            "0y": "current_FY",
            "+1y": "next_FY",
            "+2y": "FY+2",
            "-1y": "prev_FY",
        }

        results = []
        # revenue_estimate typically has index like ['0q', '+1q', '0y', '+1y']
        # Columns like ['avg', 'low', 'high', 'year_ago_rev', 'growth']
        if rev_est is not None and not rev_est.empty:
            for period_label, row in rev_est.iterrows():
                eps_val = None
                if eps_est is not None and period_label in eps_est.index:
                    eps_val = _safe_float(eps_est.loc[period_label, "avg"])

                readable_period = _PERIOD_LABEL_MAP.get(str(period_label), str(period_label))
                results.append(
                    ForwardEstimates(
                        symbol=sym,
                        period=readable_period,
                        fiscal_date=None,
                        eps_estimate=eps_val,
                        revenue_estimate=_safe_float(row.get("avg")),
                        revenue_growth=_safe_float(row.get("growth")),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )

        return results

    # -------------------------------------------------------------------
    # get_financials — Type A
    # -------------------------------------------------------------------

    def get_financials(
        self,
        symbol: str,
        statement: str,
        period: str,
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        """Fetch financial statements from yfinance DataFrames.

        Parameters
        ----------
        statement : str
            One of ``"income"``, ``"balance"``, ``"cashflow"``.
        period : str
            ``"annual"`` or ``"quarterly"``.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)
        is_quarterly = period == "quarterly"

        try:
            if statement == "income":
                df = ticker.quarterly_income_stmt if is_quarterly else ticker.income_stmt
            elif statement == "balance":
                df = ticker.quarterly_balance_sheet if is_quarterly else ticker.balance_sheet
            elif statement == "cashflow":
                df = ticker.quarterly_cashflow if is_quarterly else ticker.cashflow
            else:
                raise ProviderError(
                    code="INVALID_ARGUMENT",
                    message=(
                        f"Unknown statement type: '{statement}'. "
                        "Use 'income', 'balance', or 'cashflow'."
                    ),
                    provider=self.name,
                    retry_safe=False,
                )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance financials failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        # Currency: yfinance DataFrames don't carry currency; default to USD.
        try:
            raw = (ticker.info or {}).get("currency") or "USD"
            currency = raw.upper()[:3]
        except Exception:
            currency = "USD"

        results: list[IncomeStatement | BalanceSheet | CashFlow] = []
        for col in df.columns:
            col_date: date = col.date() if hasattr(col, "date") else col
            period_str = _yf_period_label(col_date, is_quarterly)
            try:
                if statement == "income":
                    results.append(
                        IncomeStatement(
                            symbol=sym,
                            period=period_str,
                            fiscal_date=col_date,
                            revenue=_df_get(df, "Total Revenue", col),
                            cost_of_revenue=_df_get(df, "Cost Of Revenue", col),
                            gross_profit=_df_get(df, "Gross Profit", col),
                            operating_income=_df_get(df, "Operating Income", col),
                            net_income=_df_get(df, "Net Income", col),
                            eps_basic=_df_get(df, "Basic EPS", col),
                            eps_diluted=_df_get(df, "Diluted EPS", col),
                            currency=currency,
                            source=_SOURCE,
                            fetched_at=now,
                            ebitda=_df_get(df, "EBITDA", col),
                            research_and_development=_df_get(df, "Research And Development", col),
                            sga_expenses=_df_get(
                                df,
                                "Selling General And Administration"
                                if "Selling General And Administration" in df.index
                                else "Selling General Administrative",
                                col,
                            ),
                        )
                    )
                elif statement == "balance":
                    results.append(
                        BalanceSheet(
                            symbol=sym,
                            period=period_str,
                            fiscal_date=col_date,
                            total_assets=_df_get(df, "Total Assets", col),
                            total_liabilities=_df_get(
                                df, "Total Liabilities Net Minority Interest", col
                            ),
                            total_equity=_df_get(df, "Total Equity Gross Minority Interest", col),
                            cash_and_equivalents=_df_get(df, "Cash And Cash Equivalents", col),
                            total_debt=_df_get(df, "Total Debt", col),
                            currency=currency,
                            source=_SOURCE,
                            fetched_at=now,
                            short_term_investments=_df_get(df, "Short Term Investments", col),
                            total_current_assets=_df_get(df, "Current Assets", col),
                            total_current_liabilities=_df_get(df, "Current Liabilities", col),
                            net_debt=_df_get(df, "Net Debt", col),
                            goodwill=_df_get(df, "Goodwill", col),
                            inventory=_df_get(df, "Inventory", col),
                        )
                    )
                else:
                    results.append(
                        CashFlow(
                            symbol=sym,
                            period=period_str,
                            fiscal_date=col_date,
                            operating_cash_flow=_df_get(df, "Operating Cash Flow", col),
                            capital_expenditure=_df_get(df, "Capital Expenditure", col),
                            free_cash_flow=_df_get(df, "Free Cash Flow", col),
                            dividends_paid=_df_get(df, "Common Stock Dividend Paid", col),
                            currency=currency,
                            source=_SOURCE,
                            fetched_at=now,
                            depreciation_and_amortization=_df_get(
                                df, "Depreciation And Amortization", col
                            ),
                        )
                    )
            except Exception as exc:
                logger.warning("Skipping %s row for %s at %s: %s", statement, symbol, col_date, exc)
                continue

        return results

    # -------------------------------------------------------------------
    # get_ratios — Type A (TTM snapshot from info)
    # -------------------------------------------------------------------

    def get_ratios(self, symbol: str, period: str) -> list[FinancialRatios]:
        """Fetch current TTM ratios from yfinance .info.

        yfinance only provides a live snapshot; *period* is accepted for
        interface compatibility but always yields a single ``"TTM"`` record.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            info = ticker.info or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance ratios failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if not info or info.get("quoteType") is None:
            raise ProviderError(
                code="SYMBOL_NOT_FOUND",
                message=f"No data found for '{symbol}' via yfinance",
                provider=self.name,
                retry_safe=False,
            )

        return [
            FinancialRatios(
                symbol=sym,
                period="TTM",
                fiscal_date=now.date(),
                **normalize_ratios(_SOURCE, info),
                source=_SOURCE,
                fetched_at=now,
            )
        ]

    # -------------------------------------------------------------------
    # get_earnings — Type C
    # -------------------------------------------------------------------

    def get_earnings(self, symbol: str) -> list[EarningsRecord]:
        """Fetch quarterly earnings history from yfinance earnings_history DataFrame.

        Revenue fields are not available via this source and will be ``None``.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            df = ticker.earnings_history
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance earnings failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        results: list[EarningsRecord] = []
        for idx, row in df.iterrows():
            try:
                q_date: date = idx.date() if hasattr(idx, "date") else idx
                period_str = format_period(q_date.year, quarter_from_date(q_date))
                results.append(
                    EarningsRecord(
                        symbol=sym,
                        period=period_str,
                        fiscal_date=q_date,
                        eps_actual=_safe_float(row.get("epsActual")),
                        eps_estimate=_safe_float(row.get("epsEstimate")),
                        eps_surprise=_safe_float(row.get("epsDifference")),
                        revenue_actual=None,
                        revenue_estimate=None,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping earnings row for %s at %s: %s", symbol, idx, exc)
                continue

        return results

    # -------------------------------------------------------------------
    # get_insider_trades — Type A
    # -------------------------------------------------------------------

    def get_insider_trades(
        self,
        symbol: str,
        since: date | None = None,
    ) -> list[InsiderTrade]:
        """Fetch insider transactions from yfinance insider_transactions DataFrame."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            df = ticker.insider_transactions
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance insider trades failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        results: list[InsiderTrade] = []
        for _, row in df.iterrows():
            try:
                raw_date = row.get("Start Date")
                if raw_date is None:
                    continue
                if isinstance(raw_date, str):
                    trade_d = date.fromisoformat(raw_date)
                elif hasattr(raw_date, "date"):
                    trade_d = raw_date.date()
                else:
                    trade_d = raw_date

                if since and trade_d < since:
                    continue

                text = str(row.get("Text") or "").lower()
                if "sale" in text:
                    trade_type = "sell"
                elif "purchase" in text or "buy" in text:
                    trade_type = "buy"
                elif "exercise" in text:
                    trade_type = "exercise"
                elif "gift" in text:
                    trade_type = "gift"
                else:
                    trade_type = "unknown"

                shares = abs(float(row.get("Shares") or 0))
                value = _safe_float(row.get("Value"))
                price_per_share = (value / shares) if (shares > 0 and value is not None) else None

                results.append(
                    InsiderTrade(
                        symbol=sym,
                        filing_date=trade_d,
                        trade_date=trade_d,
                        insider_name=str(row.get("Insider") or "Unknown"),
                        insider_title=str(row.get("Position")) or None,
                        trade_type=trade_type,
                        shares=shares,
                        price_per_share=price_per_share,
                        total_value=value,
                        shares_owned_after=None,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping insider row for %s: %s", symbol, exc)
                continue

        return results

    def get_short_interest(self, symbol: str) -> ShortInterest:
        """Fetch short interest data from yfinance ticker.info."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(sym)

        try:
            info: dict[str, Any] = ticker.info or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance .info failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        raw_float_pct = _safe_float(info.get("shortPercentOfFloat"))
        short_float_pct = round(raw_float_pct * 100, 4) if raw_float_pct is not None else None

        settlement_date = None
        raw_date = info.get("dateShortInterest")
        if raw_date:
            try:
                settlement_date = datetime.fromtimestamp(raw_date, tz=UTC).date()
            except (TypeError, ValueError, OSError):
                pass

        return ShortInterest(
            symbol=sym,
            short_interest=_safe_int(info.get("sharesShort")),
            short_float_pct=short_float_pct,
            days_to_cover=_safe_float(info.get("shortRatio")),
            settlement_date=settlement_date,
            source=_SOURCE,
            fetched_at=now,
        )

    def screen_stocks(self, query: str) -> list[ScreenerResult]:
        """Screen equities via ``yf.screen`` with an FMP-style query string.

        Supported params: ``sector``, ``industry``, ``exchange`` (FMP names
        NASDAQ/NYSE/AMEX or Yahoo codes), ``country`` (Yahoo region code, e.g.
        ``us``), ``limit``, and ``{marketCap,price,volume,beta}{MoreThan,LowerThan}``.
        Any other param raises ``NotSupportedError`` rather than being dropped,
        so the result never claims a filter it didn't apply.
        """
        now = utc_now()
        translated = _screen_operands(dict(parse_qsl(query)))
        if translated is None or not translated[0]:
            logger.debug("yfinance screener cannot express query %r", query)
            raise NotSupportedError(self.name, "screen_stocks")
        operands, limit = translated
        eq_query = operands[0] if len(operands) == 1 else yf.EquityQuery("and", operands)

        try:
            data = yf.screen(eq_query, size=limit, sortField="intradaymarketcap", sortAsc=False)
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance screen failed for {query!r}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        params = dict(parse_qsl(query))
        sector = _SCREEN_SECTORS.get(params.get("sector", "").strip().lower())
        industry = _SCREEN_INDUSTRIES.get(params.get("industry", "").strip().lower())

        results: list[ScreenerResult] = []
        for item in (data or {}).get("quotes") or []:
            try:
                results.append(
                    ScreenerResult(
                        symbol=item.get("symbol", ""),
                        company_name=item.get("longName") or item.get("shortName"),
                        market_cap=_safe_float(item.get("marketCap")),
                        # Yahoo's screener rows carry no sector/industry; an
                        # eq filter pins them for every row.
                        sector=sector,
                        industry=industry,
                        price=_safe_float(item.get("regularMarketPrice")),
                        volume=_safe_int(item.get("regularMarketVolume")),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping yfinance screener row: %s", exc)
                continue

        return results

    def get_earnings_calendar(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[EarningsCalendarEntry]:
        """Fetch scheduled earnings via ``yf.Calendars``, paging through every row.

        Yahoo's upper bound compares ``startdatetime <= end`` at midnight, which
        would drop the end date's events, so the query runs to ``end + 1`` and
        rows past ``end`` are filtered out here.
        """
        now = utc_now()
        start_d = start or date.today()
        end_d = end or start_d + timedelta(days=7)

        try:
            cal = yf.Calendars(start=start_d, end=end_d + timedelta(days=1))
            frames: list[pd.DataFrame] = []
            for page in range(_CALENDAR_MAX_PAGES):
                df = cal.get_earnings_calendar(
                    limit=_CALENDAR_PAGE_SIZE,
                    offset=page * _CALENDAR_PAGE_SIZE,
                    filter_most_active=False,
                    force=True,
                )
                if df is None or df.empty:
                    break
                frames.append(df)
                if len(df) < _CALENDAR_PAGE_SIZE:
                    break
            else:
                logger.warning(
                    "yfinance earnings calendar truncated at %d rows for %s..%s",
                    _CALENDAR_PAGE_SIZE * _CALENDAR_MAX_PAGES,
                    start_d,
                    end_d,
                )
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance earnings calendar failed for {start_d}..{end_d}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[EarningsCalendarEntry] = []
        for df in frames:
            for sym, row in df.iterrows():
                try:
                    ts = row.get("Event Start Date")
                    if ts is None or pd.isna(ts):
                        continue
                    report_d = ts.date()
                    if not start_d <= report_d <= end_d:
                        continue
                    period = _FISCAL_PERIOD_RE.search(str(row.get("Event Name") or ""))
                    results.append(
                        EarningsCalendarEntry(
                            symbol=str(sym).strip().upper(),
                            report_date=report_d,
                            year=int(period.group(2)) if period else report_d.year,
                            quarter=int(period.group(1)) if period and period.group(1) else None,
                            eps_estimate=_cell_float(row.get("EPS Estimate")),
                            eps_actual=_cell_float(row.get("Reported EPS")),
                            time_of_day=_CALENDAR_TIMING.get(str(row.get("Timing") or "")),
                            source=_SOURCE,
                            fetched_at=now,
                        )
                    )
                except Exception as exc:
                    logger.warning("Skipping yfinance earnings calendar row %s: %s", sym, exc)
                    continue

        return results

    # -------------------------------------------------------------------
    # Rate-limit detection
    # -------------------------------------------------------------------

    def is_rate_limited(self, response: Any) -> bool:
        """yfinance signals rate limits via empty responses or exceptions.

        Since yfinance is an unofficial scraper, rate limits manifest as
        empty DataFrames, HTTP 429 buried in exceptions, or
        ``YFRateLimitError`` (added in newer yfinance versions).
        """
        if response is None:
            return True
        # Check for yfinance-specific rate limit errors
        if isinstance(response, Exception):
            err_str = str(response).lower()
            return "rate" in err_str or "429" in err_str or "too many" in err_str
        return False

    def cooldown_for(self, response: Any) -> float:
        """yfinance cooldown: 5 minutes (per design doc §7)."""
        return 300.0
