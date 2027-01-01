"""Read-only market and watchlist observations at one US session boundary."""

from __future__ import annotations

from datetime import datetime, time
from typing import TYPE_CHECKING, Any

from onefinance._clock import get_clock
from onefinance.cache.manager import last_expected_session
from onefinance.core._symbols import normalize_symbol
from onefinance.core.brief_events import calendar_view, issuer_events, news_view
from onefinance.core.brief_market import (
    BASKETS,
    ET,
    RANKINGS,
    performance,
    quote_views,
    rates,
    session_at,
)
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Row = dict[str, Any]

MARKET = ("indices", "sectors", "volatility", "rates", "macro")
WATCHLIST = (
    "quotes",
    "breadth",
    "gainers",
    "losers",
    "most_active",
    "news",
    "ratings",
    "filings",
    "earnings",
    "performance",
)
VIEWS = (*MARKET, *WATCHLIST, "credit", "fx", "commodities", "crypto", "macro_series")


class MorningBrief(FinanceModel):
    symbols: list[str]
    as_of: datetime
    session: str
    timezone: str
    last_close: datetime
    views: dict[str, Row]
    coverage: dict[str, Row]
    interpretation: str = "Observed changes and co-movement only. Causation is unverified."

    def metadata(self) -> Row:
        oldest = min(
            (v["oldest_fetch"] for v in self.coverage.values() if v.get("oldest_fetch")),
            default=None,
        )
        return dict(
            fetched_at=oldest.isoformat() if oldest else None,
            sources=sorted({s for view in self.coverage.values() for s in view["sources"]}),
            partial=any(view["status"] != "available" for view in self.coverage.values()),
            unavailable_views=[k for k, v in self.coverage.items() if v["status"] == "unavailable"],
        )


def _coverage(view: str, data: Row) -> Row:
    sources: set[str] = set()
    stamps: list[datetime] = []

    def record(item: Any) -> None:
        if isinstance(item, FinanceModel):
            record(item.model_dump())
        elif isinstance(item, dict):
            for key, value in item.items():
                if key in ("source", "real_source") and isinstance(value, str) and value != "none":
                    sources.add(value)
                elif key == "sources":
                    sources.update(value)
                elif key == "fetched_at" and isinstance(value, datetime):
                    stamps.append(value)
                else:
                    record(value)
        elif isinstance(item, list):
            for entry in item:
                record(entry)

    record(data)
    status = "available"
    if data.get("errors") or view in ("news", "ratings"):
        status = "partial"
    if view in RANKINGS and not data["eligible"]:
        status = "unavailable"
    elif view in BASKETS or view == "quotes":
        if not data["rows"]:
            status = "unavailable"
        elif any(
            r.get("exclusion") and (view == "quotes" or r["exclusion"] != "no_extended_print")
            for r in data["rows"]
        ):
            status = "partial"
    elif view in ("earnings", "macro") and not data["rows"]:
        status = "empty"
    elif view in {"ratings", "filings", "news"} and not any(data["by_symbol"].values()):
        status = "unavailable"
    elif view == "filings" and any(r["date_only"] for r in data["by_symbol"].values()):
        status = "partial"
    elif view == "rates" and not data["periods"]:
        status = "unavailable"
    elif view == "performance" and not data["evidence"]:
        status = "unavailable"
    return dict(status=status, sources=sorted(sources), oldest_fetch=min(stamps, default=None))


def build_brief(
    client: OneFinanceClient,
    symbols: list[str] | None,
    views: str | None,
    benchmark: str,
    sector: str | None,
    limit: int,
    no_cache: bool,
) -> MorningBrief:
    if symbols is not None and (
        not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols)
    ):
        raise InvalidArgumentError("Supply a list of watchlist symbols.")
    names = list(dict.fromkeys(normalize_symbol(s) for s in symbols or []))
    if views is not None and not isinstance(views, str):
        raise InvalidArgumentError("Supply views as a comma-separated string.")
    if len(names) > 25 or type(limit) is not int or not 1 <= limit <= 100:
        raise InvalidArgumentError("Use up to 25 symbols and a news limit of 1–100.")
    order = (
        list(dict.fromkeys(v.strip().lower() for v in views.split(",")))
        if views is not None
        else [*MARKET, *(WATCHLIST if names else ())]
    )
    if set(order) - set(VIEWS):
        raise InvalidArgumentError("Choose comma-separated views from " + ", ".join(VIEWS) + ".")
    if not names and set(order).intersection(WATCHLIST):
        raise InvalidArgumentError("Watchlist views require tickers or --watchlist.")
    benchmark = normalize_symbol(benchmark)
    sector = normalize_symbol(sector) if sector is not None else None
    if sector and "performance" not in order:
        raise InvalidArgumentError("Use a sector ETF with the performance view.")
    now = get_clock().now().astimezone(ET)
    close = datetime.combine(last_expected_session(now.date()), time(16), ET)
    until = now
    if session_at(now) == "regular":
        until = datetime.combine(now.date(), time(9, 30), ET)
    quotes = quote_views(client, names, set(order), close, now, no_cache)
    result = {}
    coverage = {}
    for view in order:
        try:
            if view in quotes:
                data = quotes[view]
            elif view == "news":
                data = news_view(client, names, close, until, limit, no_cache)
            elif view in {"ratings", "filings"}:
                data = issuer_events(client, names, view, close, now, no_cache)
            elif view in {"earnings", "macro"}:
                data = calendar_view(client, names, view, now, no_cache)
            elif view == "rates":
                data = rates(client, close.date(), no_cache)
            elif view == "performance":
                data = performance(client, names, benchmark, sector, close.date(), no_cache)
            else:
                coverage[view] = dict(
                    status="unavailable", sources=[], reason="NO_MACRO_SERIES_PROVIDER"
                )
                continue
        except FinanceError as exc:
            coverage[view] = dict(status="unavailable", sources=[], reason=exc.effective_code)
            continue
        result[view] = data
        coverage[view] = _coverage(view, data)
    return MorningBrief(
        symbols=names,
        as_of=now,
        session=session_at(now),
        timezone=ET.key,
        last_close=close,
        views=result,
        coverage=coverage,
    )
