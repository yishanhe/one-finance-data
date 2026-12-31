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
