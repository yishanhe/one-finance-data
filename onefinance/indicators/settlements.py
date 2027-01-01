"""Revalue an existing holding across documented changes of listing."""

from collections.abc import Callable
from datetime import date, timedelta
from math import isfinite
from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.membership import Interval
from onefinance.core.series import PriceSeries, build_price_series, require_comparable


def _price(series: PriceSeries | None, day: date, exchange: str | None = None) -> float | None:
    """Verify the actual traded listing and USD share basis at the valuation date."""
    if series is None:
        return None
    bars = [b for b in series.bars if b.date == day]
    if len(bars) != 1 or (exchange and bars[0].exchange != exchange):
        return None
    try:
        require_comparable(build_price_series(series.symbol, bars, day, day), bars[0].source)
    except InsufficientDataError:
        return None
    return bars[0].close


def listing_return(
    symbol: str,
    entry: date,
    end: date,
    exits: dict[str, Interval],
    histories: dict[str, PriceSeries],
    dividends: Callable[[str], list[tuple[date, float]]],
    dividend_errors: dict[str, Any],
) -> dict[str, Any]:
    """Use only proceeds settled and disclosed by this holding's exit close."""
    events: list[dict[str, Any]] = []
    result: dict[str, Any] = dict(events=events, return_pct=None)
    start = _price(histories.get(symbol), entry)
    if start is None:
        return dict(result, issue="unverified_entry")
    result["entry_close"] = start
    shares = 1.0
    cash = income = 0.0
    exchange = None
    entitled = entry + timedelta(days=1)
    while True:
        row = exits.get(symbol)
        if not row or not row.effective_to or row.effective_to > end:
            break
        if (
            not row.known_to
            or row.known_to > end
            or row.effective_to <= entry
            or (exchange and row.effective_to <= entitled)
        ):
            return dict(result, issue="unverified_listing")
        if exchange:
            # A second event must not bypass verification of the intermediate listing.
            interim = histories.get(symbol)
            if not interim or not any(
                entitled <= b.date < row.effective_to
                and _price(interim, b.date, exchange) is not None
                for b in reversed(interim.bars)
            ):
                return dict(result, issue="unverified_successor")
        terms = row.settlement
        if not terms or terms.known_from > end:
            return dict(result, issue="unknown_proceeds")
        events.append(
            dict(
                symbol=symbol, effective_to=row.effective_to, **terms.model_dump(exclude_none=True)
            )
        )
        if terms.settled_on > end:
            return dict(result, issue="pending_settlement")
        income += shares * sum(
            amount for day, amount in dividends(symbol) if entitled <= day < row.effective_to
        )
        if symbol in dividend_errors:
            return dict(result, issue="unknown_dividends")
        cash += shares * terms.cash_per_share
        if not terms.successor:
            shares = 0.0
            break
        assert terms.conversion_ratio and terms.successor_exchange
        shares *= terms.conversion_ratio
        symbol = terms.successor
        exchange = terms.successor_exchange
        entitled = row.effective_to
    stock = 0.0
    if shares:
        finish = _price(histories.get(symbol), end, exchange)
        if finish is None:
            return dict(result, issue="unverified_successor")
        result["exit_close"] = finish
        stock = shares * finish
        income += shares * sum(
            amount for day, amount in dividends(symbol) if entitled <= day <= end
        )
        if symbol in dividend_errors:
            return dict(result, issue="unknown_dividends")
    gain = 100 * ((cash + stock + income) / start - 1)
    if not isfinite(gain):
        return dict(result, issue="numeric_range")
    return dict(
        result,
        ending_symbol=symbol if shares else None,
        shares=shares,
        cash=cash,
        dividends=income,
        stock_value=stock,
        return_pct=gain,
    )
