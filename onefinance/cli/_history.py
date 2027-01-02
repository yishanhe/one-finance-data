"""Shared single and bounded multi-symbol modes for price and indicators."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any, Literal

from onefinance.audit._capture import capture_cache_activity
from onefinance.cache.keys import make_key
from onefinance.cache.manager import CacheManager, price_bar_is_settled
from onefinance.cli.format import make_batch_error, make_dry_run_envelope, make_envelope
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.router import respect_cooldowns
from onefinance.core.series import build_price_series, require_comparable


def history_response(
    client: OneFinanceClient,
    command: Literal["price", "indicators"],
    symbol: str,
    dates: tuple[date, date] | Callable[[str], tuple[date, date]],
    *,
    no_cache: bool,
    provider: str | None,
    ttl: int | None,
    max_workers: int,
    dry_run: bool,
    adjusted: bool = False,
    adjusted_ohlc: bool = False,
    strict: bool = False,
    cross_check: bool = False,
    membership: dict[str, Any] | None = None,
    interval: str = "1d",
    before: str | None = None,
    limit: int | None = None,
    with_quote: bool = True,
    indicator_series: str | None = None,
    series_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run each distinct ticker once, preserving first-seen order and partial results."""
    batch = "," in symbol
    symbols = list(dict.fromkeys(part.strip().upper() for part in symbol.split(",")))
    from onefinance.core.membership import Membership
    from onefinance.core.price_listing import check_listings

    roster = Membership.parse(membership) if membership is not None else None
    intraday = interval != "1d"
    if intraday and (adjusted or adjusted_ohlc or strict or cross_check):
        raise InvalidArgumentError("Adjustment, strict and cross-check require daily prices.")
    if not intraday and (limit is not None or before is not None):
        raise InvalidArgumentError("before and limit require 15m or 1h prices.")
    if (strict or intraday) and provider is None:
        provider = "yfinance"
    settings = series_options or {}
    if indicator_series is not None:
        from onefinance.indicators.series import select

        select(
            indicator_series,
            settings.get("cross"),
            {k: v for k, v in settings.items() if k != "cross"},
        )
    if dry_run:
        plans = []
        for sym in symbols:
            normalize_symbol(sym)
            start, end = dates(sym) if callable(dates) else dates
            if intraday:
                from onefinance.core.intraday import plan_window

                window = plan_window(sym, start, end, interval, provider, before, limit)
                if not window.fetch_dates:
                    plans.append(
                        dict(
                            symbol=sym,
                            cache_key=None,
                            cache_hit_predicted=False,
                            would_fetch=False,
                            would_fetch_history=False,
                            would_fetch_quote=False,
                            truncation_reasons=window.reasons,
                        )
                    )
                    continue
                start, end = window.fetch_dates
            scope = CacheManager.price_scope(
                interval,
                {} if intraday else client.cache.price_splits(sym, persist=False),
                provider,
            )
            key = make_key("price_history", symbol=sym, start=start, end=end, interval=scope)
            bars = None if no_cache else client.cache.get(key)
            if not intraday and bars is None and not no_cache:
                bars = client.cache.find_covering_price_range(sym, scope, start, end)
            need_quote = (
                command == "indicators"
                and with_quote
                and (
                    not isinstance(bars, list)
                    or any(isinstance(b, PriceBar) and price_bar_is_settled(b) for b in bars)
                )
            )
            quote_miss = need_quote and (
                no_cache
                or (
                    client.cache.get(make_key("quote", symbol=sym)) is None
                    and client._compatible_quote(sym, True) is None
                )
            )
            hit = bars is not None and not quote_miss
            plans.append(
                {
                    "symbol": sym,
                    "cache_key": key,
                    "cache_hit_predicted": hit,
                    "would_fetch": not hit,
                    "would_fetch_history": bars is None,
                    "would_fetch_quote": quote_miss,
                }
            )
        return make_dry_run_envelope(command, {"symbols": plans} if batch else plans[0])

    def fetch(sym: str) -> tuple[Any, dict[str, Any]]:
        sym = normalize_symbol(sym)
        start, end = dates(sym) if callable(dates) else dates
        if intraday:
            page = client.get_price_series(
                sym,
                start,
                end,
                interval=interval,
                before=before,
                limit=limit,
                no_cache=no_cache,
                provider=provider,
                ttl=ttl,
            )
            if roster:
                page = check_listings(page, roster)
            return page.records(), {"rows": len(page.bars), **page.metadata}
        if command == "price":
            bars = client.get_price_history(
                sym, start=start, end=end, no_cache=no_cache, provider=provider, ttl=ttl
            )
            reference = (
                client.get_reference_price_history(
                    sym, start, end, exclude={b.source for b in bars}, no_cache=no_cache
                )
                if cross_check and bars
                else None
            )
            series = build_price_series(
                sym,
                bars,
                start,
                end,
                adjusted=adjusted,
                adjusted_ohlc=adjusted_ohlc,
                reference=reference,
            )
            if roster:
                series = check_listings(series, roster)
            if strict:
                require_comparable(series, provider or "yfinance")
            if batch and not series.bars:
                raise FinanceError("DATA_NOT_FOUND", f"No price bars for {sym} in this window")
            rows = series.records()
            return rows, {"rows": len(rows), **series.metadata}
        if indicator_series is not None:
            output = client.get_indicator_series(
                sym,
                indicator_series,
                start,
                end,
                provider=provider,
                ttl=ttl,
                no_cache=no_cache,
                **settings,
            )
            return output.model_dump(mode="json"), output.price_metadata
        try:
            ind = client.get_indicators(
                sym,
                start=start,
                end=end,
                no_cache=no_cache,
                provider=provider,
                ttl=ttl,
                with_quote=with_quote,
            )
        except FinanceError:
            raise
        except ValueError as exc:
            raise InvalidArgumentError(str(exc)) from exc
        return {"symbol": sym, **ind.model_dump(mode="json")}, ind.price_metadata

    if not batch:
        data, metadata = fetch(symbols[0])
        return make_envelope(command, data, metadata)

    def one(sym: str) -> dict[str, Any]:
        with respect_cooldowns(), capture_cache_activity() as activity:
            try:
                result, meta = fetch(sym)
            except FinanceError as exc:
                return {
                    "symbol": sym,
                    "status": "error",
                    "data": None,
                    "error": exc.to_dict(),
                    "metadata": activity.metadata,
                }
            return {
                "symbol": sym,
                "status": "success",
                "data": result,
                "error": None,
                "metadata": {**activity.metadata, **meta},
            }

    results = client.batch(one, symbols, max_workers=max_workers)
    ordered = [results[sym] for sym in symbols]
    failed = sum(row["status"] == "error" for row in ordered)
    summary = {
        "rows": len(ordered),
        "failed": failed,
        "all_failed": failed == len(ordered),
        "provider_calls": sum(row["metadata"]["provider_calls"] for row in ordered),
        "cache_hits": sum(row["metadata"]["cache_hit"] for row in ordered),
    }
    if failed == len(ordered):
        errors = {row["symbol"]: row["error"] for row in ordered}
        return make_batch_error(command, errors, summary)
    if strict and failed:
        rejected = [row["symbol"] for row in ordered if row["status"] == "error"]
        raise InsufficientDataError("Strict comparison failed for " + ", ".join(rejected))
    return make_envelope(command, ordered, summary)
