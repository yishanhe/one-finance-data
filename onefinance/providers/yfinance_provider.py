"""YFinance provider adapter.

Wraps the ``yfinance`` library to provide ``get_price_history`` and
``get_info`` endpoints.  yfinance is an unofficial Yahoo Finance
scraper — it's free and unlimited but can break without notice,
so it's always the last-resort tier.

M1 scope: price_history + info only.
"""

from __future__ import annotations

import functools
import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from onefinance.cache.manager import _has_trading_days_in_gap, _is_trading_day
from onefinance.core.errors import NotSupportedError, ProviderError, RateLimitError
from onefinance.core.models import (
    AnalystData,
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    CorporateAction,
    EarningsCalendarEntry,
    EarningsRecord,
    EconomicEvent,
    FinancialRatios,
    ForwardEstimates,
    FundHolding,
    FundSectorWeight,
    IncomeStatement,
    InsiderTrade,
    InstitutionalHolder,
    IpoCalendarEntry,
    MarketStatus,
    NewsArticle,
    OptionChain,
    OptionContract,
    PriceBar,
    Quote,
    RatingChange,
    ScreenerResult,
    SecFiling,
    SectorInfo,
    ShortInterest,
    SplitCalendarEntry,
    SymbolMatch,
    option_quote_quality,
)
from onefinance.core.quality import normalize_ratios
from onefinance.providers._consensus import breadth, covered
from onefinance.providers._statements import FieldMap, statement_fields
from onefinance.providers._utils import (
    LazyModule,
    _safe_float,
    _safe_int,
    change_pct_from_prev_close,
    format_period,
    news_epoch,
    news_timestamp,
    normalize_symbol,
    quarter_from_date,
    screen_params,
    utc_now,
)
from onefinance.providers.base import BaseProvider

logger = logging.getLogger(__name__)

# yfinance and pandas cost ~250 ms to import. Load them on first use, so a
# process that never calls Yahoo (cache hit, another provider) does not pay.
pd: Any = LazyModule("pandas")
yf: Any = LazyModule("yfinance")

_INCOME_FIELDS: FieldMap = {
    "revenue": "Total Revenue",
    "cost_of_revenue": "Cost Of Revenue",
    "gross_profit": "Gross Profit",
    "operating_income": "Operating Income",
    "net_income": "Net Income",
    "eps_basic": "Basic EPS",
    "eps_diluted": "Diluted EPS",
    "ebitda": "EBITDA",
    "normalized_ebitda": "Normalized EBITDA",
    "normalized_income": "Normalized Income",
    "unusual_items": "Total Unusual Items",
    "unusual_tax_effect": "Tax Effect Of Unusual Items",
    "intangible_amortization": "Amortization Of Intangibles Income Statement",
    "research_and_development": "Research And Development",
    "sga_expenses": ("Selling General And Administration", "Selling General Administrative"),
    "pretax_income": "Pretax Income",
    "income_tax_expense": "Tax Provision",
    "interest_income": "Interest Income",
    "interest_expense": "Interest Expense",
    "net_interest_income": "Net Interest Income",
    "operating_expenses": "Operating Expense",
    "other_nonoperating_income": "Other Non Operating Income Expenses",
    "preferred_dividends": "Preferred Stock Dividends",
    "ebit": "EBIT",
    "net_income_attributable": (
        "Net Income",
        "Net Income From Continuing Operation Net Minority Interest",
    ),
    "net_income_common": ("Net Income Common Stockholders", "Diluted NI Availto Com Stockholders"),
    "weighted_avg_shares_basic": "Basic Average Shares",
    "weighted_avg_shares_diluted": "Diluted Average Shares",
}

_BALANCE_FIELDS: FieldMap = {
    "accounts_receivable": "Accounts Receivable",
    "net_receivables": "Receivables",
    "accounts_payable": "Accounts Payable",
    "total_payables": "Payables",
    "net_ppe": "Net PPE",
    "gross_ppe": "Gross PPE",
    "intangible_assets": "Other Intangible Assets",
    "current_deferred_revenue": "Current Deferred Revenue",
    "noncurrent_deferred_revenue": "Non Current Deferred Revenue",
    "noncurrent_deferred_tax_assets": "Non Current Deferred Taxes Assets",
    "noncurrent_deferred_tax_liabilities": "Non Current Deferred Taxes Liabilities",
    "income_tax_payable": "Income Tax Payable",
    "tax_payables": "Total Tax Payable",
    "retained_earnings": "Retained Earnings",
    "preferred_equity": "Preferred Stock Equity",
    "minority_interest": "Minority Interest",
    "total_assets": "Total Assets",
    "total_liabilities": "Total Liabilities Net Minority Interest",
    "total_equity": "Stockholders Equity",
    "consolidated_equity": "Total Equity Gross Minority Interest",
    "cash_and_equivalents": "Cash And Cash Equivalents",
    "total_debt": "Total Debt",
    "short_term_investments": "Short Term Investments",
    "total_current_assets": "Current Assets",
    "total_current_liabilities": "Current Liabilities",
    "net_debt": "Net Debt",
    "goodwill": "Goodwill",
    "inventory": "Inventory",
}

_CASHFLOW_FIELDS: FieldMap = {
    "operating_cash_flow": "Operating Cash Flow",
    "capital_expenditure": "Capital Expenditure",
    "free_cash_flow": "Free Cash Flow",
    "cash_beginning": "Beginning Cash Position",
    "cash_ending": "End Cash Position",
    "investing_cash_flow": "Investing Cash Flow",
    "financing_cash_flow": "Financing Cash Flow",
    "fx_effect_on_cash": "Effect Of Exchange Rate Changes",
    "acquisitions_net": "Net Business Purchase And Sale",
    "business_purchases": "Purchase Of Business",
    "business_disposals": "Sale Of Business",
    "investment_purchases": "Purchase Of Investment",
    "investment_sales_and_maturities": "Sale Of Investment",
    "debt_issued": "Issuance Of Debt",
    "debt_repaid": "Repayment Of Debt",
    "net_short_term_debt_issuance": "Net Short Term Debt Issuance",
    "net_long_term_debt_issuance": "Net Long Term Debt Issuance",
    "net_debt_issuance": "Net Issuance Payments Of Debt",
    "common_stock_issued": "Common Stock Issuance",
    "common_stock_repurchased": "Common Stock Payments",
    "change_in_working_capital": "Change In Working Capital",
    "stock_based_compensation": "Stock Based Compensation",
    "dividends_paid": "Common Stock Dividend Paid",
    "depreciation_and_amortization": "Depreciation And Amortization",
}

_STATEMENTS: dict[str, tuple[type[IncomeStatement | BalanceSheet | CashFlow], FieldMap]] = {
    "income": (IncomeStatement, _INCOME_FIELDS),
    "balance": (BalanceSheet, _BALANCE_FIELDS),
    "cashflow": (CashFlow, _CASHFLOW_FIELDS),
}

_SOURCE = "yfinance"


def _ohlc_all_missing(row: Any) -> bool:
    """True when a history row has no open, high, low or close (a keepna placeholder)."""
    return all(_safe_float(row.get(column)) is None for column in ("Open", "High", "Low", "Close"))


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


def _text(value: Any) -> str | None:
    """A non-empty string from a Yahoo field; Yahoo uses False for some absent ones."""
    return value if isinstance(value, str) and value else None


def _epoch(value: Any) -> datetime | None:
    """Yahoo epoch seconds to an aware UTC datetime."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _epoch_date(value: Any) -> date | None:
    moment = _epoch(value)
    return moment.date() if moment else None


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


def _calendar_frames(fetch_page: Any, label: str, *, warn: bool = True) -> tuple[list[Any], bool]:
    """Collect every page of a ``yf.Calendars`` query.

    *fetch_page* takes ``(limit, offset)`` and returns one DataFrame page.
    Returns the pages and whether they are complete (``False`` when the page
    cap stopped the query; the newest rows are then missing).
    """
    frames: list[Any] = []
    for page in range(_CALENDAR_MAX_PAGES):
        df = fetch_page(_CALENDAR_PAGE_SIZE, page * _CALENDAR_PAGE_SIZE)
        if df is None or df.empty:
            return frames, True
        frames.append(df)
        if len(df) < _CALENDAR_PAGE_SIZE:
            return frames, True
    if warn:
        logger.warning(
            "yfinance %s truncated at %d rows", label, _CALENDAR_PAGE_SIZE * _CALENDAR_MAX_PAGES
        )
    return frames, False


def _calendar_chunks(
    fetch_page: Any, label: str, start: date, end: date, depth: int = 0
) -> list[tuple[date, date, list[Any]]]:
    """Fetch a ``yf.Calendars`` query for ``[start, end]`` as ``(start, end, pages)`` chunks.

    *fetch_page* takes ``(calendars, limit, offset)`` and returns one page.
    A busy range exceeds the page cap (about two months of earnings reports).
    Then the range is split in half and each half is fetched, so no rows are
    silently dropped. Each chunk's rows must be filtered to its own dates:
    Yahoo's query runs one day past ``end``.
    """
    cal = yf.Calendars(start=start, end=end + timedelta(days=1))
    at_limit = start >= end or depth >= _CALENDAR_MAX_SPLIT_DEPTH
    frames, complete = _calendar_frames(
        lambda limit, offset: fetch_page(cal, limit, offset),
        f"{label} {start}..{end}",
        warn=at_limit,
    )
    if complete or at_limit:
        return [(start, end, frames)]
    middle = start + (end - start) // 2
    return _calendar_chunks(fetch_page, label, start, middle, depth + 1) + _calendar_chunks(
        fetch_page, label, middle + timedelta(days=1), end, depth + 1
    )


def _cell_date(value: Any) -> date | None:
    """Return the date of a pandas timestamp cell, or None for NaT/blank."""
    if value is None or pd.isna(value):
        return None
    day: date = pd.Timestamp(value).date()
    return day


def _cell_str(value: Any) -> str | None:
    """Return a stripped string, or None for NaN/blank cells."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    text = str(value).strip()
    return text or None


def _pct(fraction: Any) -> float | None:
    """Convert a Yahoo fraction (0.0815) to a percent (8.15)."""
    value = _safe_float(fraction)
    return None if value is None else value * 100


def _holders_from_df(df: Any, sym: str, now: datetime) -> list[InstitutionalHolder]:
    """Map a Yahoo holders table (institutional or mutual fund) to models."""
    holders: list[InstitutionalHolder] = []
    for _, row in df.iterrows():
        try:
            holders.append(
                InstitutionalHolder(
                    symbol=sym,
                    holder_name=str(row.get("Holder", "")),
                    shares=int(row.get("Shares", 0)),
                    value=float(row.get("Value", 0)),
                    # Yahoo reports only the fractional change, not a share count.
                    change_pct=_pct(row.get("pctChange")),
                    source=_SOURCE,
                    fetched_at=now,
                )
            )
        except Exception as exc:
            logger.warning("Failed to parse holder for %s: %s", sym, exc)
    return holders


def _yf_earnings_announcements(
    ticker: Any, symbol: str
) -> list[tuple[date, float | None, float | None, datetime | None]]:
    """Return Yahoo announcement dates oldest first, or [] when unavailable."""
    try:
        dates_df = ticker.earnings_dates
    except Exception as exc:
        logger.warning("yfinance earnings dates failed for %s: %s", symbol, exc)
        return []
    if not isinstance(dates_df, pd.DataFrame) or dates_df.empty:
        return []
    rows: list[tuple[date, float | None, float | None, datetime | None]] = []
    for idx, row in dates_df.iterrows():
        stamp = None
        if isinstance(idx, datetime) and idx.tzinfo is not None:
            stamp = idx.astimezone(ZoneInfo("America/New_York"))
        report_date = stamp.date() if stamp else _cell_date(idx)
        if report_date is None:
            continue
        rows.append(
            (
                report_date,
                _safe_float(row.get("Reported EPS")),
                _safe_float(row.get("EPS Estimate")),
                stamp,
            )
        )
    rows.sort(key=lambda item: item[0])
    return rows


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


@functools.cache
def _screen_sectors() -> dict[str, str]:
    return {s.lower(): s for s in yf.const.EQUITY_SCREENER_EQ_MAP["sector"]}


@functools.cache
def _screen_industries() -> dict[str, str]:
    industries = yf.const.EQUITY_SCREENER_EQ_MAP["industry"]
    return {i.lower(): i for inds in industries.values() for i in inds}


@functools.cache
def _screen_regions() -> frozenset[str]:
    return frozenset(yf.const.EQUITY_SCREENER_EQ_MAP["region"])


@functools.cache
def _screen_exchange_codes() -> frozenset[str]:
    exchanges = yf.const.EQUITY_SCREENER_EQ_MAP["exchange"]
    return frozenset(c for codes in exchanges.values() for c in codes)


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
_CALENDAR_MAX_SPLIT_DEPTH = 5  # at most 32 chunks for one earnings-calendar range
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
            if value.lower() not in _screen_sectors():
                return None
            operands.append(yf.EquityQuery("eq", ["sector", _screen_sectors()[value.lower()]]))
        elif key == "industry":
            if value.lower() not in _screen_industries():
                return None
            operands.append(yf.EquityQuery("eq", ["industry", _screen_industries()[value.lower()]]))
        elif key == "country":
            if value.lower() not in _screen_regions():
                return None
            operands.append(yf.EquityQuery("eq", ["region", value.lower()]))
        elif key == "exchange":
            codes = _SCREEN_EXCHANGE_ALIASES.get(value.upper())
            if codes is None:
                if value.upper() not in _screen_exchange_codes():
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

        # Read the chart response after history(). Missing metadata is not
        # evidence of a USD listing. Never infer units from the ticker text.
        try:
            chart = ticker.history_metadata
        except Exception:
            chart = {}

        def label(key: str) -> str | None:
            value = chart.get(key) if hasattr(chart, "get") else None
            return value.strip() if isinstance(value, str) and value.strip() else None

        listing = label("symbol")
        exchange = label("exchangeName")
        timezone = label("exchangeTimezoneName")
        unit = label("currency")
        basis = "split_dividend" if "Adj Close" in df.columns else "close_fallback"

        bars: list[PriceBar] = []
        skipped: list[str] = []
        for idx, row in df.iterrows():
            # idx is a pandas Timestamp. If tz-aware, it has intraday time.
            bar_date = idx.date() if hasattr(idx, "date") else idx
            if not start <= bar_date <= end:
                continue
            if interval == "1d" and not _is_trading_day(bar_date) and _ohlc_all_missing(row):
                # keepna=True leaves an empty placeholder for an exchange
                # closure (e.g. ^VIX on Christmas). No session, so no bar.
                continue
            try:
                bar_ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else None
                bars.append(
                    PriceBar(
                        symbol=sym,
                        date=bar_date,
                        timestamp=bar_ts,
                        split_ratio=_safe_float(row.get("Stock Splits")),
                        cash_dividend=_safe_float(row.get("Dividends"))
                        if interval == "1d"
                        else None,
                        split_adjusted=True,
                        provider_symbol=listing,
                        exchange=exchange,
                        exchange_timezone=timezone,
                        quote_unit=unit,
                        adj_close_basis=basis,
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
            except Exception:
                # Never interpolate. The gap stays visible as a missing session
                # in price metadata and keeps the cache entry short-lived.
                fields = ["Open", "High", "Low", "Close", "Volume"]
                if "Adj Close" in row:
                    fields.append("Adj Close")
                missing = [k for k in fields if _safe_float(row.get(k)) is None]
                detail = f" (invalid: {', '.join(missing)})" if missing else ""
                skipped.append(f"{bar_date}{detail}")

        if skipped:
            if not bars:
                raise ProviderError(
                    "INVALID_PRICE_BAR",
                    f"Invalid OHLCV for {sym} on every row: {', '.join(skipped)}",
                    provider=self.name,
                    retry_safe=True,
                )
            logger.warning("Skipped invalid Yahoo bars for %s: %s", sym, ", ".join(skipped))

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
            quote_type=_text(info.get("quoteType")),
            market_state=_text(info.get("marketState")),
            exchange_timezone=_text(info.get("exchangeTimezoneName")),
            data_delay_minutes=_safe_int(info.get("exchangeDataDelayedBy")),
            pre_market_price=_safe_float(info.get("preMarketPrice")),
            pre_market_time=_epoch(info.get("preMarketTime")),
            post_market_price=_safe_float(info.get("postMarketPrice")),
            post_market_time=_epoch(info.get("postMarketTime")),
            ex_dividend_date=_epoch_date(info.get("exDividendDate")),
            contract_expiry=_epoch_date(info.get("expireDate"))
            if info.get("quoteType") == "FUTURE"
            else None,
            underlying_contract=_text(info.get("underlyingSymbol"))
            if info.get("quoteType") == "FUTURE"
            else None,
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
                finance = c.get("finance")
                tickers = finance.get("stockTickers") if isinstance(finance, dict) else None
                summary = c.get("summary") or c.get("description")
                link = (
                    (c.get("canonicalUrl") or {}).get("url")
                    or (c.get("clickThroughUrl") or {}).get("url")
                    or n.get("link", "")
                )
                publisher = (c.get("provider") or {}).get("displayName") or n.get("publisher", "")
                published_at = news_timestamp(c.get("pubDate")) or news_epoch(
                    n.get("providerPublishTime")
                )
                articles.append(
                    NewsArticle(
                        symbol=sym,
                        title=title,
                        publisher=publisher,
                        link=link,
                        published_at=published_at,
                        summary=summary,
                        listed_at=news_timestamp(c.get("displayTime")),
                        via_search=search_fallback,
                        provider_id=c.get("id") or n.get("uuid") or n.get("id"),
                        related_symbols=n.get("relatedTickers")
                        or [
                            entry["symbol"]
                            for entry in (tickers or [])
                            if isinstance(entry, dict) and entry.get("symbol")
                        ],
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

        return _holders_from_df(df, sym, now)

    def get_mutual_fund_holders(self, symbol: str) -> list[InstitutionalHolder]:
        """Fetch the top mutual-fund holders via ``Ticker.mutualfund_holders``."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            df = yf.Ticker(_yf_symbol(sym)).mutualfund_holders
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance mutual fund holders failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc
        if df is None or df.empty:
            return []
        return _holders_from_df(df, sym, now)

    def get_sec_filings(self, symbol: str) -> list[SecFiling]:
        """Fetch recent SEC filings via ``Ticker.sec_filings``."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            raw = yf.Ticker(_yf_symbol(sym)).sec_filings or []
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance SEC filings failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[SecFiling] = []
        for item in raw:
            try:
                results.append(
                    SecFiling(
                        symbol=sym,
                        filing_date=item["date"],
                        form_type=str(item["type"]),
                        description=item.get("title") or None,
                        url=item.get("edgarUrl") or None,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping yfinance SEC filing for %s: %s", symbol, exc)
        return results

    def get_analyst_data(self, symbol: str) -> AnalystData:
        """Fetch analyst ratings from yfinance info."""
        from onefinance.core.models import AnalystData

        now = utc_now()
        sym = normalize_symbol(symbol)
        ticker = yf.Ticker(_yf_symbol(sym))

        target_error = rating_error = None
        try:
            info = ticker.info or {}
        except Exception:
            info = {}
            target_error = "NETWORK_ERROR"
        try:
            recs = ticker.recommendations
        except Exception:
            rating_error = "NETWORK_ERROR"
            recs = None
        # The "0m" row is the current month's rating breakdown.
        current: dict[str, Any] = {}
        if recs is not None and not recs.empty and "period" in recs.columns:
            rows = recs[recs["period"] == "0m"]
            if not rows.empty:
                current = rows.iloc[0].to_dict()

        if not current and not any(
            _safe_float(info.get(f"target{k}Price")) is not None
            for k in ("Low", "Mean", "Median", "High")
        ):
            if not target_error and not rating_error:
                raise NotSupportedError(self.name, "analyst_data")
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"No Yahoo targets or ratings available for {sym}.",
                provider=self.name,
                retry_safe=True,
            )
        raw_opinions = _safe_int(info.get("numberOfAnalystOpinions"))
        return AnalystData(
            symbol=sym,
            target_error=target_error,
            target_high=_safe_float(info.get("targetHighPrice")),
            target_low=_safe_float(info.get("targetLowPrice")),
            target_mean=_safe_float(info.get("targetMeanPrice")),
            target_median=_safe_float(info.get("targetMedianPrice")),
            target_analyst_count=(
                raw_opinions if raw_opinions is not None and raw_opinions >= 0 else None
            ),
            reference_unit=_cell_str(info.get("currency")),
            reference_price=_safe_float(info.get("regularMarketPrice")),
            reference_at=_epoch(info.get("regularMarketTime")),
            rating_error=rating_error,
            rating_strong_buy=_safe_int(current.get("strongBuy")),
            rating_buy=_safe_int(current.get("buy")),
            rating_hold=_safe_int(current.get("hold")),
            rating_sell=_safe_int(current.get("sell")),
            rating_strong_sell=_safe_int(current.get("strongSell")),
            source=_SOURCE,
            fetched_at=now,
        )

    def get_rating_changes(self, symbol: str) -> list[RatingChange]:
        """Fetch analyst rating actions from ``Ticker.upgrades_downgrades``."""
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            df = yf.Ticker(_yf_symbol(sym)).upgrades_downgrades
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance rating changes failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        results: list[RatingChange] = []
        for graded_at, row in df.iterrows():
            try:
                ts = pd.Timestamp(graded_at)
                if pd.isna(ts):
                    continue
                graded_utc = (
                    ts.tz_convert(UTC).to_pydatetime()
                    if ts.tzinfo is not None
                    else ts.tz_localize(UTC).to_pydatetime()
                )
                current_pt = _safe_float(row.get("currentPriceTarget"))
                prior_pt = _safe_float(row.get("priorPriceTarget"))
                results.append(
                    RatingChange(
                        symbol=sym,
                        date=graded_utc.date(),
                        graded_at=graded_utc,
                        firm=str(row.get("Firm") or "").strip(),
                        to_grade=row.get("ToGrade") or None,
                        from_grade=row.get("FromGrade") or None,
                        action=row.get("Action") or None,
                        price_target_action=_cell_str(row.get("priceTargetAction")),
                        # Yahoo writes 0.0 when a firm publishes no target.
                        price_target=current_pt
                        if current_pt is not None and current_pt > 0
                        else None,
                        prior_price_target=prior_pt
                        if prior_pt is not None and prior_pt > 0
                        else None,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping yfinance rating change for %s: %s", symbol, exc)
        return results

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
            bid, ask = _safe_float(row.get("bid")), _safe_float(row.get("ask"))
            quality, mid = option_quote_quality(bid, ask)
            traded = row.get("lastTradeDate")
            traded_at = traded.to_pydatetime() if hasattr(traded, "to_pydatetime") else None
            return OptionContract(
                contract_symbol=str(row.get("contractSymbol", "")),
                strike=float(row.get("strike", 0.0)),
                last_price=_safe_float(row.get("lastPrice")),
                bid=bid,
                ask=ask,
                volume=_safe_int(row.get("volume")),
                open_interest=_safe_int(row.get("openInterest")),
                implied_volatility=_safe_float(row.get("impliedVolatility")),
                in_the_money=bool(row.get("inTheMoney")) if "inTheMoney" in row else None,
                last_trade_time=traded_at,
                # Yahoo marks standard contracts REGULAR; it does not publish
                # the deliverable of an adjusted contract.
                multiplier=100 if row.get("contractSize") == "REGULAR" else None,
                quote_quality=quality,
                mid=mid,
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

    def search_symbols(self, query: str, limit: int = 10) -> list[SymbolMatch]:
        """Search Yahoo's symbol index via ``yf.Search`` (ranked by relevance)."""
        now = utc_now()
        try:
            quotes = yf.Search(query, max_results=limit, news_count=0).quotes or []
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance search failed for {query!r}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[SymbolMatch] = []
        for item in quotes[:limit]:
            try:
                results.append(
                    SymbolMatch(
                        symbol=str(item.get("symbol") or "").upper(),
                        name=item.get("longname") or item.get("shortname"),
                        exchange=item.get("exchDisp") or item.get("exchange"),
                        asset_type=item.get("typeDisp") or item.get("quoteType"),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping yfinance search result %s: %s", item, exc)
        return results

    def get_fund_holdings(self, symbol: str) -> list[FundHolding]:
        """Fetch an ETF's or fund's top positions via ``Ticker.funds_data``.

        Yahoo publishes only the largest positions (usually the top 10).
        A non-fund symbol has no fund data, so it raises ``NotSupportedError``.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            df = yf.Ticker(_yf_symbol(sym)).funds_data.top_holdings
        except Exception as exc:
            if "no fund data" in str(exc).lower():
                raise NotSupportedError(self.name, "fund_holdings") from exc
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance fund holdings failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        if df is None or df.empty:
            return []

        results: list[FundHolding] = []
        for held_symbol, row in df.iterrows():
            try:
                results.append(
                    FundHolding(
                        fund_symbol=sym,
                        symbol=str(held_symbol).strip() or None,
                        name=row.get("Name") or None,
                        weight_pct=_pct(row.get("Holding Percent")),
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            except Exception as exc:
                logger.warning("Skipping yfinance fund holding for %s: %s", symbol, exc)
        return results

    def get_fund_sector_weights(self, symbol: str) -> list[FundSectorWeight]:
        """Fetch a fund's sector breakdown via ``Ticker.funds_data``.

        Yahoo keys are its own taxonomy (``technology``,
        ``communication_services``, ...), fractions of net assets, with no
        as-of date. A non-fund symbol raises ``NotSupportedError``.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            weights = yf.Ticker(_yf_symbol(sym)).funds_data.sector_weightings
        except Exception as exc:
            if "no fund data" in str(exc).lower():
                raise NotSupportedError(self.name, "fund_sector_weights") from exc
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance fund sector weights failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc
        if not weights:
            return []
        return [
            FundSectorWeight(
                fund_symbol=sym,
                sector=str(sector),
                weight_pct=_pct(weight),
                source=_SOURCE,
                fetched_at=now,
            )
            for sector, weight in weights.items()
        ]

    def get_economic_calendar(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[EconomicEvent]:
        """Fetch macro events via ``yf.Calendars.get_economic_events_calendar``.

        ``event_date``, ``event_time`` and ``scheduled_at`` are converted to UTC
        by this adapter (``timezone="UTC"``, ``timezone_basis="adapter_utc"``).
        Per ``yfinance.calendars``, ``Last`` is ``prior_release_actual``
        ("Prior to This") and ``Revised`` is ``originally_reported_actual``
        ("Revised from"). When both are present, ``previous_original`` is
        ``Revised`` while ``previous_revised`` and ``previous`` are ``Last``.
        When only ``Last`` is present, revision evidence stays unknown. When
        only ``Revised`` is present, ``previous_original`` is preserved and
        ``previous`` stays ``None`` so an obsolete original never feeds
        ``actual_minus_prior``. Yahoo provides no unit column, so ``unit`` stays
        ``None`` (``unit_basis="unknown"``). Upstream ``yfinance`` replaces
        ``0.0`` with ``NaN`` in calendar value columns.
        """
        now = utc_now()
        start_d = start or date.today()
        end_d = end or start_d + timedelta(days=7)
        try:
            chunks = _calendar_chunks(
                lambda cal, limit, offset: cal.get_economic_events_calendar(
                    limit=limit, offset=offset, force=True
                ),
                "economic calendar",
                start_d,
                end_d,
            )
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance economic calendar failed for {start_d}..{end_d}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[EconomicEvent] = []
        for chunk_start, chunk_end, frames in chunks:
            for df in frames:
                for name, row in df.iterrows():
                    try:
                        ts = row.get("Event Time")
                        event = _cell_str(name)
                        if event is None or ts is None or pd.isna(ts):
                            continue
                        moment = pd.Timestamp(ts).tz_convert("UTC")
                        if not chunk_start <= moment.date() <= chunk_end:
                            continue
                        last = _cell_float(row.get("Last"))
                        revised_from = _cell_float(row.get("Revised"))
                        has_both = last is not None and revised_from is not None
                        results.append(
                            EconomicEvent(
                                event=event,
                                event_date=moment.date(),
                                event_time=moment.strftime("%H:%M"),
                                timezone="UTC",
                                timezone_basis="adapter_utc",
                                country=_cell_str(row.get("Region")),
                                actual=_cell_float(row.get("Actual")),
                                estimate=_cell_float(row.get("Expected")),
                                previous=last,
                                previous_original=revised_from,
                                previous_revised=last if has_both else None,
                                reference_period=_cell_str(row.get("For")),
                                source=_SOURCE,
                                fetched_at=now,
                            )
                        )
                    except Exception as exc:
                        logger.warning("Skipping yfinance economic event %s: %s", name, exc)
        results.sort(key=lambda e: (e.event_date, e.event_time or ""))
        return results

    def get_ipo_calendar(self, start: date, end: date) -> list[IpoCalendarEntry]:
        """Fetch IPOs via ``yf.Calendars.get_ipo_info_calendar``."""
        now = utc_now()
        try:
            cal = yf.Calendars(start=start, end=end + timedelta(days=1))
            frames, _ = _calendar_frames(
                lambda limit, offset: cal.get_ipo_info_calendar(
                    limit=limit, offset=offset, force=True
                ),
                f"IPO calendar {start}..{end}",
            )
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance IPO calendar failed for {start}..{end}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[IpoCalendarEntry] = []
        for df in frames:
            for sym, row in df.iterrows():
                try:
                    ipo_d = _cell_date(row.get("Date"))
                    if ipo_d is None or not start <= ipo_d <= end:
                        continue
                    results.append(
                        IpoCalendarEntry(
                            company=str(row.get("Company") or "").strip(),
                            ipo_date=ipo_d,
                            symbol=_cell_str(sym),
                            exchange=_cell_str(row.get("Exchange")),
                            price_low=_cell_float(row.get("Price From")),
                            price_high=_cell_float(row.get("Price To")),
                            price=_cell_float(row.get("Price")),
                            shares=_safe_int(_cell_float(row.get("Shares"))),
                            status=_cell_str(row.get("Action")),
                            source=_SOURCE,
                            fetched_at=now,
                        )
                    )
                except Exception as exc:
                    logger.warning("Skipping yfinance IPO row %s: %s", sym, exc)
        return results

    def get_splits_calendar(self, start: date, end: date) -> list[SplitCalendarEntry]:
        """Fetch stock splits via ``yf.Calendars.get_splits_calendar``."""
        now = utc_now()
        try:
            cal = yf.Calendars(start=start, end=end + timedelta(days=1))
            frames, _ = _calendar_frames(
                lambda limit, offset: cal.get_splits_calendar(
                    limit=limit, offset=offset, force=True
                ),
                f"splits calendar {start}..{end}",
            )
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance splits calendar failed for {start}..{end}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        results: list[SplitCalendarEntry] = []
        for df in frames:
            for sym, row in df.iterrows():
                try:
                    split_d = _cell_date(row.get("Payable On"))
                    new_shares = _cell_float(row.get("Share Worth"))
                    old_shares = _cell_float(row.get("Old Share Worth"))
                    if split_d is None or not start <= split_d <= end:
                        continue
                    if not new_shares or not old_shares:
                        continue
                    results.append(
                        SplitCalendarEntry(
                            symbol=str(sym).strip().upper(),
                            split_date=split_d,
                            split_ratio=new_shares / old_shares,
                            company=_cell_str(row.get("Company")),
                            source=_SOURCE,
                            fetched_at=now,
                        )
                    )
                except Exception as exc:
                    logger.warning("Skipping yfinance split row %s: %s", sym, exc)
        return results

    def get_market_status(self, market: str) -> MarketStatus:
        """Fetch market hours and open state via ``yf.Market(...).status``."""
        now = utc_now()
        try:
            status = yf.Market(market.upper()).status or {}
        except ValueError as exc:  # yfinance rejects unknown market keys
            raise NotSupportedError(self.name, "market_status") from exc
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance market status failed for {market}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc
        state = str(status.get("status") or "").strip().lower()
        if not state:
            raise NotSupportedError(self.name, "market_status")
        tz = status.get("timezone")
        return MarketStatus(
            market=market.upper(),
            is_open=state == "open",
            session=state,
            open_time=status.get("open"),
            close_time=status.get("close"),
            timezone=tz.get("$text") if isinstance(tz, dict) else None,
            source=_SOURCE,
            fetched_at=now,
        )

    def get_industry_overview(self, industry: str) -> SectorInfo:
        """Fetch an industry overview via ``yf.Industry`` (key like ``semiconductors``)."""
        now = utc_now()
        key = industry.strip().lower().replace(" ", "-")
        try:
            ind = yf.Industry(key)
            overview = ind.overview or {}
            top_df = ind.top_companies
            name = ind.name
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance industry failed for {industry}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc
        if not overview and (top_df is None or top_df.empty):
            raise NotSupportedError(self.name, "industry_overview")
        return SectorInfo(
            name=name or industry.title(),
            market_weight=_safe_float(overview.get("market_weight")),
            top_companies=[] if top_df is None else top_df.index.tolist()[:20],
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

        # Keep each horizon once in source order, including EPS-only coverage.
        revenues = dict(rev_est.iterrows()) if rev_est is not None else {}
        earnings = dict(eps_est.iterrows()) if eps_est is not None else {}
        results = []
        for label in dict.fromkeys([*revenues, *earnings]):
            revenue = revenues.get(label, {})
            eps = earnings.get(label, {})
            horizon = str(label)
            unit = re.fullmatch(r"[+-]?\d+([qy])", horizon)
            results.append(
                ForwardEstimates(
                    symbol=sym,
                    period=_PERIOD_LABEL_MAP.get(horizon, horizon),
                    horizon=horizon,
                    frequency=("quarterly" if unit[1] == "q" else "annual") if unit else None,
                    consensus=covered(
                        **{
                            key: breadth(
                                r.get("avg"),
                                r.get("low"),
                                r.get("high"),
                                r.get("numberOfAnalysts"),
                                r.get("median"),
                            )
                            for key, r in (("eps", eps), ("revenue", revenue))
                        }
                    ),
                    eps_basis=_cell_str(eps.get("methodology")),
                    eps_currency=_cell_str(eps.get("currency")),
                    revenue_currency=_cell_str(revenue.get("currency")),
                    eps_estimate=_safe_float(eps.get("avg")),
                    revenue_estimate=_safe_float(revenue.get("avg")),
                    revenue_growth=_safe_float(revenue.get("growth")),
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

        # An ADR can trade in a currency different from its financial statements.
        try:
            info = ticker.info or {}
            reported = info.get("financialCurrency")
            currency = (reported or info.get("currency") or "USD").upper()[:3]
        except Exception:
            reported, currency = None, "USD"

        results: list[IncomeStatement | BalanceSheet | CashFlow] = []
        for col in df.columns:
            col_date: date = col.date() if hasattr(col, "date") else col
            period_str = _yf_period_label(col_date, is_quarterly)
            try:

                def lookup(key: str, column: Any = col) -> float | None:
                    return _df_get(df, key, column)

                model, fields = _STATEMENTS[statement]
                results.append(
                    model(
                        symbol=sym,
                        period=period_str,
                        period_basis="calendar",
                        period_kind="instant"
                        if statement == "balance"
                        else "quarterly"
                        if is_quarterly
                        else "annual",
                        fiscal_date=col_date,
                        currency=currency,
                        currency_confirmed=bool(reported),
                        source=_SOURCE,
                        fetched_at=now,
                        **statement_fields(
                            fields,
                            lookup,
                            currency=currency,
                            end=col_date,
                            signed_capex=True,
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
                # TTM fundamentals end at the latest reported quarter.
                fiscal_date=_epoch_date(info.get("mostRecentQuarter")),
                enterprise_value_currency=info.get("currency")
                if (
                    info.get("enterpriseValue") is not None
                    and info.get("currency") == info.get("financialCurrency")
                    and isinstance(info.get("currency"), str)
                    and len(info["currency"]) == 3
                    and info["currency"].isupper()
                    and info["currency"].isalpha()
                )
                else None,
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

        ``fiscal_date`` is the quarter-end index. ``report_date`` comes from
        ``earnings_dates`` when a later announcement matches that quarter.
        Unmatched announcement dates, including the next estimate, are appended
        with ``fiscal_date`` unset. Revenue fields are not available and stay
        ``None``.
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

        announcements = _yf_earnings_announcements(ticker, symbol)
        unused = list(announcements)
        results: list[EarningsRecord] = []
        for idx, row in df.iterrows():
            try:
                q_date: date = idx.date() if hasattr(idx, "date") else idx
                period_str = format_period(q_date.year, quarter_from_date(q_date))
                report_date = report_at = None
                for i, announced in enumerate(unused):
                    if 0 <= (announced[0] - q_date).days < 90:
                        report_date = announced[0]
                        report_at = announced[3]
                        unused.pop(i)
                        break
                results.append(
                    EarningsRecord(
                        symbol=sym,
                        period=period_str,
                        fiscal_date=q_date,
                        period_basis="calendar",
                        report_date=report_date,
                        report_at=report_at,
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

        for report_date, eps_actual, eps_estimate, report_at in unused:
            results.append(
                EarningsRecord(
                    symbol=sym,
                    period="unknown",
                    fiscal_date=None,
                    report_date=report_date,
                    report_at=report_at,
                    eps_actual=eps_actual,
                    eps_estimate=eps_estimate,
                    source=_SOURCE,
                    fetched_at=now,
                )
            )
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

    def get_next_earnings(self, symbol: str) -> EarningsCalendarEntry:
        """Next earnings date and estimates from ``Ticker.calendar`` (one request).

        Yahoo gives one date, or two when the date is an estimated window; the
        earliest date from today on is used. No announced date (ETFs, funds, a
        new listing before its first date) raises ``DATA_NOT_FOUND``: Yahoo
        covers the symbol, but has no date yet.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            calendar: dict[str, Any] = yf.Ticker(sym).calendar or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance calendar failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        today = now.date()
        raw_dates = calendar.get("Earnings Date") or []
        upcoming = sorted(
            d for d in (_cell_date(v) for v in raw_dates) if d is not None and d >= today
        )
        if not upcoming:
            raise ProviderError(
                "DATA_NOT_FOUND",
                f"No upcoming earnings date announced for {sym}",
                provider=self.name,
                retry_safe=False,
            )
        is_estimate = calendar.get("Is Earnings Date Estimate")
        return EarningsCalendarEntry(
            symbol=sym,
            report_date=upcoming[0],
            date_is_estimate=is_estimate if isinstance(is_estimate, bool) else None,
            eps_estimate=_safe_float(calendar.get("Earnings Average")),
            revenue_estimate=_safe_float(calendar.get("Revenue Average")),
            source=_SOURCE,
            fetched_at=now,
        )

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

    def get_short_interest_history(self, symbol: str) -> list[ShortInterest]:
        """Current and prior-month short interest from ticker.info.

        Yahoo carries two settlement points: ``sharesShort`` at
        ``dateShortInterest`` and ``sharesShortPriorMonth`` at
        ``sharesShortPreviousMonthDate``. Short % of float and days to
        cover describe only the current point, so the prior row leaves
        them null rather than borrowing the current values.
        """
        now = utc_now()
        sym = normalize_symbol(symbol)
        try:
            info: dict[str, Any] = yf.Ticker(sym).info or {}
        except Exception as exc:
            raise ProviderError(
                code="NETWORK_ERROR",
                message=f"yfinance .info failed for {symbol}: {exc}",
                provider=self.name,
                retry_safe=True,
            ) from exc

        def _day(key: str) -> date | None:
            raw = info.get(key)
            if not raw:
                return None
            try:
                return datetime.fromtimestamp(raw, tz=UTC).date()
            except (TypeError, ValueError, OSError):
                return None

        raw_pct = _safe_float(info.get("shortPercentOfFloat"))
        rows = []
        prior_day, prior_shares = (
            _day("sharesShortPreviousMonthDate"),
            _safe_int(info.get("sharesShortPriorMonth")),
        )
        if prior_day is not None and prior_shares is not None:
            rows.append(
                ShortInterest(
                    symbol=sym,
                    short_interest=prior_shares,
                    settlement_date=prior_day,
                    source=_SOURCE,
                    fetched_at=now,
                )
            )
        day, shares = _day("dateShortInterest"), _safe_int(info.get("sharesShort"))
        if day is not None and shares is not None:
            rows.append(
                ShortInterest(
                    symbol=sym,
                    short_interest=shares,
                    short_float_pct=round(raw_pct * 100, 4) if raw_pct is not None else None,
                    days_to_cover=_safe_float(info.get("shortRatio")),
                    settlement_date=day,
                    source=_SOURCE,
                    fetched_at=now,
                )
            )
        if not rows:
            raise NotSupportedError(self.name, "short_interest_history")
        rows.sort(key=lambda r: r.settlement_date or date.min)
        return rows

    def screen_stocks(self, query: str) -> list[ScreenerResult]:
        """Screen equities via ``yf.screen`` with an FMP-style query string.

        Supported params: ``sector``, ``industry``, ``exchange`` (FMP names
        NASDAQ/NYSE/AMEX or Yahoo codes), ``country`` (Yahoo region code, e.g.
        ``us``), ``limit``, and ``{marketCap,price,volume,beta}{MoreThan,LowerThan}``.
        Any other param raises ``NotSupportedError`` rather than being dropped,
        so the result never claims a filter it didn't apply.
        """
        now = utc_now()
        params = screen_params(query)
        translated = _screen_operands(params)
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

        sector = _screen_sectors().get(params.get("sector", "").strip().lower())
        industry = _screen_industries().get(params.get("industry", "").strip().lower())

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
            chunks = _calendar_chunks(
                lambda cal, limit, offset: cal.get_earnings_calendar(
                    limit=limit, offset=offset, filter_most_active=False, force=True
                ),
                "earnings calendar",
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
        rows = (
            (chunk, sym, row) for chunk in chunks for df in chunk[2] for sym, row in df.iterrows()
        )
        for (chunk_start, chunk_end, _), sym, row in rows:
            try:
                ts = row.get("Event Start Date")
                if ts is None or pd.isna(ts):
                    continue
                report_d = ts.date()
                if not chunk_start <= report_d <= chunk_end:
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
