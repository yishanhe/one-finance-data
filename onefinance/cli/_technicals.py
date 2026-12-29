"""Daily input validation and dispatch for CLI technical analysis."""

from __future__ import annotations

from datetime import date, timedelta
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import last_expected_session, uses_nyse_calendar
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.series import PriceSeries
from onefinance.indicators.patterns import ftd, vcp
from onefinance.indicators.structure import relative_strength, structure


def _validated(series: PriceSeries, end: date) -> None:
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


def analyze(
    client: OneFinanceClient,
    command: str,
    symbol: str,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    *,
    benchmark: str = "SPY",
    width: int = 3,
    minimum: int = 2,
    max_depth: float = 10,
    gain_pct: float = 1.25,
    first: int = 4,
    last: int = 10,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if width < 1 or width > 30 or minimum < 2 or not (0 < max_depth <= 100):
        raise InvalidArgumentError(
            "Use pivot width 1–30, at least two contractions and depth in (0, 100]."
        )
    if not isfinite(gain_pct) or gain_pct <= 0 or not 2 <= first <= last:
        raise InvalidArgumentError(
            "Use a positive gain and 2 <= first rally day <= last rally day."
        )
    try:
        cutoff = date.fromisoformat(as_of) if as_of else None
        end = last_expected_session(cutoff or date.max)
        start = end - timedelta(days=400)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use a supported ISO date for --as-of.") from exc
    if cutoff and cutoff > get_clock().now().astimezone(ZoneInfo("America/New_York")).date():
        raise InvalidArgumentError("--as-of cannot be in the future.")

    def fetch(name: str) -> PriceSeries:
        name = normalize_symbol(name)
        if not uses_nyse_calendar(name):
            raise InvalidArgumentError(f"{name} requires a different session calendar.")
        series = client.get_price_series(name, start, end, provider=provider, no_cache=no_cache)
        _validated(series, end)
        return series

    series = fetch(symbol)
    bars = series.bars
    warnings = []
    if any(not b.volume for b in bars):
        warnings.append(
            "Zero or missing volume prevents evaluation of affected volume comparisons."
        )
    if series.metadata["split_coverage"] == "unknown":
        warnings.append("Split-event coverage is incomplete.")
    if len({b.source for b in bars}) > 1:
        warnings.append("Mixed providers may report volume on different bases.")
    meta = dict(series.metadata)
    oldest = min(b.fetched_at for b in bars)
    params: dict[str, Any]
    if command in {"structure", "vcp"}:
        benchmark = normalize_symbol(benchmark)
        comparison = []
        try:
            ref = series if series.symbol == benchmark else fetch(benchmark)
            comparison = ref.bars
            oldest = min(oldest, min(b.fetched_at for b in comparison))
            meta["benchmark"] = dict(symbol=ref.symbol, **ref.metadata)
        except FinanceError as exc:
            meta["benchmark"] = dict(symbol=benchmark, error=exc.to_dict())
            warnings.append("Benchmark unavailable. Relative strength is unavailable.")
    if command == "structure":
        params = dict(benchmark=benchmark, pivot_width=width)
        result = structure(bars, comparison, width)
    elif command == "ftd":
        if len(bars) < last or not any(b.volume for b in bars):
            raise InsufficientDataError(
                "FTD needs volume and at least one full rally window of bars."
            )
        params = dict(
            gain_pct=gain_pct,
            first_day=first,
            last_day=last,
            correction_pct=3,
            min_down_days=3,
            correction_lookback=40,
        )
        result = ftd(bars, gain_pct, first, last)
    else:
        if len(bars) < 2 * width + 1:
            raise InsufficientDataError("VCP needs enough bars to confirm at least one swing.")
        params = dict(
            benchmark=benchmark,
            pivot_width=width,
            min_contractions=minimum,
            max_final_depth_pct=max_depth,
        )
        result = vcp(bars, width, minimum, max_depth)
        rs = relative_strength(bars, comparison)
        result["relative_strength"] = {k: v for k, v in rs.items() if k != "line"}
    result.update(
        symbol=series.symbol, as_of=end, bars_used=len(bars), params=params, warnings=warnings
    )
    meta.update(
        fetched_at=oldest.isoformat(), age_seconds=(get_clock().now() - oldest).total_seconds()
    )
    return result, meta
