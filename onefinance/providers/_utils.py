from __future__ import annotations

import importlib
import math
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qsl

from onefinance._clock import get_clock


class LazyModule:
    """Stand-in for a module that is imported on first attribute access."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str) -> Any:
        return getattr(importlib.import_module(self._name), attr)


def _safe_float(value: Any) -> float | None:
    """Convert to float, returning None on failure or None input."""
    if value is None:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _safe_int(value: Any) -> int | None:
    """Convert to int, returning None on failure or None input."""
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def parse_price_range(raw: Any) -> tuple[float | None, float | None, float | None]:
    """Split an IPO price ("10.00" or "9.00-11.00") into ``(low, high, price)``."""
    text = str(raw or "").strip()
    if "-" in text:
        low, _, high = text.partition("-")
        return _safe_float(low), _safe_float(high), None
    return None, None, _safe_float(text) if text else None


def normalize_symbol(symbol: str) -> str:
    """Canonical ticker form: stripped and upper-cased."""
    return symbol.strip().upper()


def parse_iso_date(value: str) -> date:
    """Parse a bare ISO date (``YYYY-MM-DD``).

    If a full datetime is passed in, the date portion is returned.
    """
    if len(value) > 10:
        return parse_iso_datetime_utc(value).date()
    return date.fromisoformat(value)


def parse_iso_datetime_utc(value: str) -> datetime:
    """Parse an ISO 8601 datetime into a UTC-aware ``datetime``.

    Accepts trailing ``Z``, explicit offsets, or naive datetimes (which are
    interpreted as UTC).
    """
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def news_epoch(value: object) -> datetime | None:
    """Zero and invalid Unix timestamps do not establish publication."""
    if not isinstance(value, (float, int)) or isinstance(value, bool) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, UTC)
    except (ValueError, OSError, OverflowError):
        return None


def news_timestamp(value: object, *, assume_utc: bool = False) -> datetime | None:
    """Accept compact or extended ISO times, never a date alone."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC) if assume_utc else None
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def quarter_from_date(d: date) -> int:
    """Return the calendar quarter (1–4), independent of the issuer fiscal year."""
    return (d.month - 1) // 3 + 1


def format_period(year: int | str, quarter: int | str | None = None) -> str:
    """Format a fiscal period label.

    ``format_period(2024)`` → ``"2024"``;
    ``format_period(2024, 3)`` → ``"2024-Q3"``;
    ``format_period(2024, "Q3")`` → ``"2024-Q3"``;
    ``format_period(2024, "FY")`` → ``"2024-FY"``.
    """
    if quarter is None or quarter == "":
        return str(year)
    if isinstance(quarter, int):
        return f"{year}-Q{quarter}"
    return f"{year}-{quarter}"


def utc_now() -> datetime:
    """UTC-aware ``datetime`` for the active :class:`Clock`."""
    return get_clock().now()


def change_pct_from_prev_close(price: float, prev_close: float | None) -> float | None:
    """Percent change vs *prev_close*, or ``None`` if unavailable.

    Derived directly from ``price``/``prev_close`` rather than trusting a
    provider's own change-percent field, so every provider reports it the
    same way regardless of raw field naming/rounding quirks.
    """
    if prev_close is None or prev_close <= 0:
        return None
    return round((price - prev_close) / prev_close * 100, 4)


def screen_params(query: str) -> dict[str, str]:
    """Parse a screener query string. Without ``country`` or ``exchange``, use US listings.

    Yahoo and FMP otherwise mix in foreign listings with market caps in local
    currency, which rank above US companies. ``country=all`` searches every market.
    An empty query stays empty: it has no filter to scope.
    """
    params = dict(parse_qsl(query))
    country = params.get("country", "").strip()
    if country.lower() == "all":
        del params["country"]
    elif params and not country and "exchange" not in params:
        params["country"] = "US"
    return params
