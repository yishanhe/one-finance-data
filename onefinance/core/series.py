"""Daily price series with per-bar quality annotations, for distribution and backtest work."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from onefinance._clock import get_clock
from onefinance.cache.manager import (
    last_expected_session,
    price_bar_is_settled,
    trailing_missing_sessions,
    uses_nyse_calendar,
)
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.indicators.core import price_metadata

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

# Two independent feeds of the same split-adjusted close agree to well under
# 0.01% (yfinance vs Nasdaq, 2 years, 5 symbols). 0.1% leaves room for rounding.
CROSS_CHECK_TOLERANCE = 0.001


@dataclass(frozen=True)
class PriceReference:
    """Bars of the same window from a second provider, for the close cross-check.

    ``source`` is None when no other provider answered; ``failures`` lists the
    providers tried, with their error codes.
    """

    source: str | None
    bars: list[PriceBar] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)


class PriceSeries(BaseModel):
    """Daily bars plus the facts needed to use them safely.

    ``metadata`` is ``price_metadata`` (split basis, interior gaps, data_quality)
    plus ``missing_trailing_sessions``, ``unsettled_bars``, ``stale`` and
    ``cross_check`` (None unless requested).
    ``records()`` repeats the per-bar facts on each row, so a CSV keeps them
    (``onefinance.pandas.series_to_df`` gives a DataFrame):

    - ``missing_before``: NYSE sessions missing between the previous bar and this bar
      (None off the NYSE calendar).
    - ``stale``: the bar was fetched before its session closed, or it is the last
      bar and completed sessions after it are missing (None when unknown).
    - ``split_safe``: False for bars before an unverified split (``unsafe_split_index``);
      they are on a different price basis than the last bar.
    - ``close_basis``: ``adj_close`` when ``close`` holds the adjusted close.
    - ``cross_check``: ``match`` / ``mismatch`` against a second provider's close,
      ``missing`` when the reference has no bar for that date, None when not checked
      (not requested, no reference, outside its range, or a bar not yet settled).
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    start: date
    end: date
    adjusted: bool = False
    bars: list[PriceBar]
    metadata: dict[str, Any]

    def records(self, mode: Literal["json", "python"] = "json") -> list[dict[str, Any]]:
        """One dict per bar: the bar fields plus the per-bar annotations."""
        meta = self.metadata
        gaps = meta["missing_sessions"]
        gap_dates = [date.fromisoformat(d) for d in gaps] if gaps is not None else None
        trailing = meta["missing_trailing_sessions"]
        unsafe = meta["unsafe_split_index"]
        check = meta.get("cross_check")
        rows = []
        for i, bar in enumerate(self.bars):
            row = bar.model_dump(mode=mode)
            if self.adjusted:
                row["close"] = row["adj_close"]
            missing_before: int | None = None
            if gap_dates is not None:
                missing_before = 0
                if i:
                    prev = self.bars[i - 1].date
                    missing_before = bisect_left(gap_dates, bar.date) - bisect_left(gap_dates, prev)
            stale: bool | None = not price_bar_is_settled(bar)
            if not stale and i == len(self.bars) - 1:
                stale = bool(trailing) if trailing is not None else None
            row.update(
                missing_before=missing_before,
                stale=stale,
                split_safe=unsafe is None or i >= unsafe,
                close_basis=meta["close_field"],
                cross_check=_row_check(check, bar),
            )
            rows.append(row)
        return rows


def build_price_series(
    symbol: str,
    bars: list[PriceBar],
    start: date,
    end: date,
    *,
    adjusted: bool = False,
    reference: PriceReference | None = None,
) -> PriceSeries:
    """Annotate daily *bars* requested for ``[start, end]``."""
    metadata = price_metadata(bars, adjusted=adjusted)
    trailing = trailing_missing_sessions(bars, end)
    unsettled = [b.date.isoformat() for b in bars if not price_bar_is_settled(b)]
    metadata.update(
        missing_trailing_sessions=[d.isoformat() for d in trailing]
        if trailing is not None
        else None,
        unsettled_bars=unsettled,
        stale=True if unsettled or trailing else None if trailing is None else False,
        cross_check=cross_check_closes(bars, reference) if reference is not None else None,
    )
    if trailing:
        # A completed session the window asks for has no bar: the series is
        # truncated, not complete. Holidays and an open session never count.
        metadata["data_quality"] = "partial"
    return PriceSeries(
        symbol=symbol, start=start, end=end, adjusted=adjusted, bars=bars, metadata=metadata
    )


def cross_check_closes(
    bars: list[PriceBar], reference: PriceReference, tolerance: float = CROSS_CHECK_TOLERANCE
) -> dict[str, Any]:
    """Compare each settled close with the reference provider's close for the same date.

    Only bars inside the reference's date range and settled on both sides are
    compared; the rest are counted as ``unchecked``. ``status`` is ``agree``,
    ``disagree`` (at least one close differs by more than *tolerance*), or
    ``unavailable`` (nothing could be compared).
    """
    ref = {b.date: b for b in reference.bars if price_bar_is_settled(b)}
    first, last = (min(ref), max(ref)) if ref else (None, None)
    matched = 0
    mismatches: list[dict[str, Any]] = []
    missing: list[str] = []
    unchecked = 0
    for bar in bars:
        if first is None or last is None or not first <= bar.date <= last:
            unchecked += 1
            continue
        if not price_bar_is_settled(bar):
            unchecked += 1
            continue
        other = ref.get(bar.date)
        if other is None:
            missing.append(bar.date.isoformat())
            continue
        diff = abs(bar.close - other.close) / other.close if other.close else float("inf")
        if diff > tolerance:
            mismatches.append(
                {
                    "date": bar.date.isoformat(),
                    "close": bar.close,
                    "reference_close": other.close,
                    "diff_pct": round(diff * 100, 4),
                }
            )
        else:
            matched += 1
    compared = matched + len(mismatches)
    return {
        "status": "disagree" if mismatches else "agree" if compared else "unavailable",
        "reference_source": reference.source,
        "tolerance_pct": tolerance * 100,
        "reference_range": {"start": first.isoformat(), "end": last.isoformat()}
        if first is not None and last is not None
        else None,
        "compared": compared,
        "matched": matched,
        "mismatches": mismatches,
        "missing_in_reference": missing,
        "unchecked": unchecked,
        "reference_failures": reference.failures,
    }


def _row_check(result: dict[str, Any] | None, bar: PriceBar) -> str | None:
    if not result or not result["reference_range"] or not price_bar_is_settled(bar):
        return None
    day = bar.date.isoformat()
    if not result["reference_range"]["start"] <= day <= result["reference_range"]["end"]:
        return None
    if day in result["missing_in_reference"]:
        return "missing"
    if any(m["date"] == day for m in result["mismatches"]):
        return "mismatch"
    return "match"


def daily_prices(
    client: OneFinanceClient,
    symbol: str,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    days: int = 400,
) -> PriceSeries:
    """Fetch a contiguous, split-safe window ending on a completed NYSE session."""
    symbol = normalize_symbol(symbol)
    if not uses_nyse_calendar(symbol):
        raise InvalidArgumentError(f"{symbol} requires a different session calendar.")
    start, end = daily_window(as_of, days)
    series = client.get_price_series(symbol, start, end, provider=provider, no_cache=no_cache)
    _validate_daily_series(series, end)
    return series


def daily_window(as_of: str | None, days: int) -> tuple[date, date]:
    """Pin a single cutoff for all members of a batch."""
    today = get_clock().now().astimezone(ZoneInfo("America/New_York")).date()
    try:
        cutoff = date.fromisoformat(as_of) if as_of else today
        end = last_expected_session(cutoff)
        start = end - timedelta(days=days)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use a supported ISO date for --as-of.") from exc
    if cutoff > today:
        raise InvalidArgumentError("--as-of cannot be in the future.")
    return start, end


def _validate_daily_series(series: PriceSeries, end: date) -> None:
    meta = series.metadata
    if not series.bars or series.bars[-1].date != end:
        raise InsufficientDataError(f"{series.symbol} has no bar for {end}")
    if (
        meta["missing_sessions"] != []
        or meta["unsettled_bars"]
        or meta["unsafe_split_index"] is not None
    ):
        raise InsufficientDataError(
            f"{series.symbol} requires contiguous settled bars on a consistent split basis"
        )
    if any(a.date >= b.date for a, b in zip(series.bars, series.bars[1:], strict=False)):
        raise InsufficientDataError(f"{series.symbol} has duplicate or unordered daily bars")
    if any(
        not (0 < b.low <= min(b.close, b.open) <= max(b.close, b.open) <= b.high)
        for b in series.bars
    ):
        raise InsufficientDataError(f"{series.symbol} has invalid OHLC values")
