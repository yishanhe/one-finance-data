"""Ticker snapshot — one call that gathers the main facts about a symbol.

Each part comes from an existing client endpoint (so the cache and fallback
rules apply) and keeps its own ``source`` and ``fetched_at``. A part that
fails is ``None`` and its error is in ``errors[part]``; the other parts still
return.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from onefinance.core.errors import FinanceError, InsufficientDataError
from onefinance.core.models import (
    AnalystData,
    CompanyInfo,
    EarningsCalendarEntry,
    FinancialRatios,
    Quote,
    ShortInterest,
)
from onefinance.indicators.core import TechnicalIndicators

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class OptionsSummary(BaseModel):
    """Dealer gamma exposure and max pain, without the per-strike rows."""

    spot_price: float
    total_gamma_exposure: float
    gamma_flip: float | None
    gamma_source: Literal["provider", "black_scholes", "mixed"]
    expirations_used: int
    max_pain_expiration: date | None = None
    max_pain_strike: float | None = None  # None when the chain has no open interest
    source: str
    fetched_at: datetime


class PartError(BaseModel):
    code: str
    message: str


class TickerSnapshot(BaseModel):
    symbol: str
    quote: Quote | None = None
    company: CompanyInfo | None = None
    indicators: TechnicalIndicators | None = None
    ratios: FinancialRatios | None = None
    analyst: AnalystData | None = None
    short_interest: ShortInterest | None = None
    next_earnings: EarningsCalendarEntry | None = None
    options: OptionsSummary | None = None
    errors: dict[str, PartError] = {}


def build_snapshot(
    client: OneFinanceClient, symbol: str, *, include_options: bool = True
) -> TickerSnapshot:
    """Fetch every part concurrently; record a part's ``FinanceError`` in ``errors``."""
    parts: dict[str, Callable[[], Any]] = {
        "quote": lambda: client.get_quote(symbol),
        "company": lambda: client.get_info(symbol).model_copy(update={"description": None}),
        "indicators": lambda: client.get_indicators(symbol),
        "ratios": lambda: _first(client.get_ratios(symbol)),
        "analyst": lambda: client.get_analyst_data(symbol),
        "short_interest": lambda: client.get_short_interest(symbol),
        "next_earnings": lambda: client.get_next_earnings(symbol),
    }
    if include_options:
        parts["options"] = lambda: _options_summary(client, symbol)

    values: dict[str, Any] = {}
    errors: dict[str, PartError] = {}
    with ThreadPoolExecutor(max_workers=len(parts)) as executor:
        # Each part runs in a copy of this context, so request-scoped observers
        # (cache-activity capture for envelope metadata) still see its calls.
        futures = {
            name: executor.submit(contextvars.copy_context().run, fn) for name, fn in parts.items()
        }
        for name, future in futures.items():
            try:
                values[name] = future.result()
            except FinanceError as exc:
                errors[name] = PartError(code=exc.code, message=exc.message)
    return TickerSnapshot(symbol=symbol.strip().upper(), errors=errors, **values)


def _first(rows: list[Any]) -> Any | None:
    return rows[0] if rows else None


def _options_summary(client: OneFinanceClient, symbol: str) -> OptionsSummary:
    gex = client.get_gex(symbol)
    expirations = client.get_options_expirations(symbol)
    nearest = min(expirations) if expirations else None
    max_pain = None
    if nearest is not None:
        try:
            max_pain = client.get_max_pain(symbol, nearest)
        except InsufficientDataError:
            pass  # e.g. no open interest yet; max_pain_strike stays None
    return OptionsSummary(
        spot_price=gex.spot_price,
        total_gamma_exposure=gex.total_gamma_exposure,
        gamma_flip=gex.gamma_flip,
        gamma_source=gex.gamma_source,
        expirations_used=gex.expirations_used,
        max_pain_expiration=nearest,
        max_pain_strike=max_pain.max_pain_strike if max_pain else None,
        source=gex.source,
        fetched_at=gex.fetched_at,
    )
