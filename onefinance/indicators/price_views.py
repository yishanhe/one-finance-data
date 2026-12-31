"""Price-derived views using only settled sessions."""

from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import PriceBar


def profile(bars: list[PriceBar], bins: int, value_area: float) -> dict[str, Any]:
    """Allocate volume uniformly over the bar range, keeping flat bars in one bin."""
    if not bars or any(b.volume <= 0 for b in bars):
        raise InsufficientDataError("Volume profile requires positive volume on every session.")
    low = min(b.low for b in bars)
    high = max(b.high for b in bars)
    if high == low:
        bins = 1
    width = (high - low) / bins
    edges = [low + i * width for i in range(bins)] + [high]
    values = [0.0] * bins
    for b in bars:
        if b.high == b.low:
            index = min(bins - 1, int((b.low - low) / width)) if width else 0
            values[index] += b.volume
        else:
            for i in range(bins):
                overlap = max(0.0, min(b.high, edges[i + 1]) - max(b.low, edges[i]))
                values[i] += b.volume * overlap / (b.high - b.low)
    total = sum(b.volume for b in bars)
    peak = max(range(bins), key=lambda i: values[i])
    left = right = peak
    covered = values[peak]
    while covered < total * value_area / 100 and (left or right < bins - 1):
        if left and (right == bins - 1 or values[left - 1] >= values[right + 1]):
            left -= 1
            covered += values[left]
        else:
            right += 1
            covered += values[right]
    return dict(
        symbol=bars[-1].symbol,
        as_of=bars[-1].date,
        method="uniform_daily_range",
        bars_used=len(bars),
        total_volume=total,
        poc=(edges[peak] + edges[peak + 1]) / 2,
        val=edges[left],
        vah=edges[right + 1],
        value_area_pct=value_area,
        covered_pct=100 * covered / total,
        bins=[dict(low=edges[i], high=edges[i + 1], volume=v) for i, v in enumerate(values)],
    )


def _months(bars: list[PriceBar]) -> list[PriceBar]:
    from calendar import monthrange
    from datetime import date
    from itertools import groupby

    from onefinance.cache.manager import _calendar_covers, _is_trading_day

    result = []
    for (year, month), group in groupby(bars, key=lambda b: (b.date.year, b.date.month)):
        last = monthrange(year, month)[1]
        if not _calendar_covers(date(year, month, 1), date(year, month, last)):
            continue
        expected = [
            date(year, month, i)
            for i in range(1, last + 1)
            if _is_trading_day(date(year, month, i))
        ]
        rows = list(group)
        if [b.date for b in rows] != expected:
            continue
        result.append(
            rows[-1].model_copy(
                update=dict(
                    open=rows[0].open,
                    high=max(b.high for b in rows),
                    low=min(b.low for b in rows),
                    volume=sum(b.volume for b in rows) if all(b.volume for b in rows) else 0,
                )
            )
        )
    return result


def frames(bars: list[PriceBar]) -> dict[str, Any]:
    from datetime import timedelta
    from statistics import fmean

    from onefinance.indicators.formations import breakout
    from onefinance.indicators.patterns import vcp
    from onefinance.indicators.weekly import WEEK_COUNT, weekly_bars

    try:
        weeks = weekly_bars(bars, WEEK_COUNT)
    except InsufficientDataError:
        weeks = []
    data: dict[str, Any] = {}
    daily = [b for b in bars if b.date >= bars[-1].date - timedelta(days=400)]
    for key, rows in (("daily", daily), ("weekly", weeks), ("monthly", _months(bars))):
        label = "unknown"
        ma = prior = None
        if len(rows) >= 25:
            ma = fmean(b.close for b in rows[-20:])
            prior = fmean(b.close for b in rows[-25:-5])
            label = (
                "up"
                if rows[-1].close > ma > prior
                else "down"
                if rows[-1].close < ma < prior
                else "mixed"
            )
        data[key] = dict(
            as_of=rows[-1].date if rows else None,
            bars=len(rows),
            trend=label,
            ma20=ma,
            prior_ma20=prior,
            breakout=breakout(rows),
            vcp=vcp(rows, 3, 2, 10) if len(rows) >= 7 else dict(state="insufficient_data"),
        )
    labels = {v["trend"] for v in data.values()}
    alignment = (
        "unknown" if "unknown" in labels else next(iter(labels)) if len(labels) == 1 else "mixed"
    )
    aligned = [
        p
        for p in ("breakout", "vcp")
        if all(
            row[p]["state"] in ("broken_out", "retested", "contracting") for row in data.values()
        )
    ]
    return dict(
        symbol=bars[-1].symbol,
        as_of=bars[-1].date,
        frames=data,
        trend_alignment=alignment,
        aligned_patterns=aligned,
    )
