"""Deterministic daily chart geometry. All x coordinates count trading sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from itertools import combinations
from statistics import median
from typing import Literal

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.indicators.core import _ema_series, _sma, _true_range, _wilder_smooth
from onefinance.indicators.structure import Pivot, pivots


@dataclass(frozen=True)
class Level:
    kind: str
    price: float
    anchors: tuple[Pivot, ...] = ()
    ratio: float | None = None
    oi: int | None = None


type Direction = Literal["ascending", "descending", "rebound"]
type Anchors = tuple[str, str]


@dataclass(frozen=True)
class Trend:
    kind: Direction
    start: Pivot
    end: Pivot
    slope: float
    through: int
    broken_on: date | None
    parallel: Pivot | None = None
    channel_breakout: date | None = None
    manual: bool = False
    tolerance: float = 0
    projected_price: float = 0
    beyond_now: bool = False

    def at(self, index: int, *, parallel: bool = False) -> float:
        anchor = self.parallel if parallel and self.parallel else self.start
        return anchor.price + self.slope * (index - anchor.index)


@dataclass(frozen=True)
class Geometry:
    pivots: list[Pivot]
    swing: tuple[Pivot, Pivot] | None
    levels: list[Level]
    trendlines: list[Trend]


def averages(history: list[PriceBar], window: int) -> dict[str, list[float | None]]:
    """Warm up on the entire fetched series. Suppress values before the first span."""
    closes = [b.close for b in history]
    result: dict[str, list[float | None]] = {}
    for span in (9, 21, 50):
        result[f"ema{span}"] = [
            value if i >= span else None for i, value in enumerate(_ema_series(closes, span), 1)
        ][-window:]
    for period in (20, 200):
        result[f"ma{period}"] = [
            _sma(closes[max(0, i - period) : i], period)
            for i in range(max(1, len(closes) - window + 1), len(closes) + 1)
        ]
    return result


def atr14(bars: list[PriceBar]) -> float | None:
    ranges = _true_range([b.high for b in bars], [b.low for b in bars], [b.close for b in bars])
    return _wilder_smooth(ranges, 14)


def _swing(bars: list[PriceBar], points: list[Pivot]) -> tuple[Pivot, Pivot] | None:
    """Largest confirmed move bounded by its endpoints, most recent on ties."""
    candidates = []
    for a, b in combinations(points, 2):
        if a.kind == b.kind:
            continue
        low, high = (a, b) if a.kind == "low" else (b, a)
        if low.price < high.price and all(
            low.price <= bar.low and bar.high <= high.price for bar in bars[a.index : b.index + 1]
        ):
            candidates.append((a, b))
    return max(candidates, key=lambda p: (abs(p[1].price - p[0].price), p[1].index), default=None)


def _levels(points: list[Pivot], close: float, tolerance: float) -> list[Level]:
    levels: list[Level] = []
    for kind in ("support", "resistance"):
        candidates = [
            p
            for p in reversed(points)
            if (p.kind == "low" and p.price < close and kind == "support")
            or (p.kind == "high" and p.price > close and kind == "resistance")
        ]
        clusters: list[list[Pivot]] = []
        for point in candidates:
            for group in clusters:
                if abs(point.price - group[0].price) <= tolerance:
                    group.append(point)
                    break
            else:
                clusters.append([point])
        # Always keep the nearest level. Rank the other by retests, then distance.
        if clusters:
            nearest = min(clusters, key=lambda g: abs(close - g[0].price))
            clusters.remove(nearest)
            levels.append(Level(kind, nearest[0].price, tuple(nearest)))
        clusters.sort(key=lambda g: (-len(g), abs(close - g[0].price), -g[0].index))
        levels.extend(Level(kind, g[0].price, tuple(g)) for g in clusters[:1])
    return levels


def _trend(
    bars: list[PriceBar],
    points: list[Pivot],
    direction: Direction,
    swing: tuple[Pivot, Pivot] | None,
    atr: float,
    noise: float,
    anchors: Anchors | None,
    provisional: bool,
) -> Trend | None:
    """Start major lines at the swing, reserve the latest rising pair for a rebound."""
    sign = -1 if direction == "descending" else 1
    kind = "high" if sign < 0 else "low"
    side = [p for p in points if p.kind == kind]
    tolerance = 0.2 * atr if len(bars) >= 20 else 0.0
    if anchors:
        by_date = {p.date.isoformat(): p for p in side}
        if any(d not in by_date for d in anchors) or anchors[0] >= anchors[1]:
            raise InvalidArgumentError(
                f"--{direction} needs two ordered, confirmed {kind} dates in the chart window."
            )
        pairs = [(by_date[anchors[0]], by_date[anchors[1]])]
    elif direction == "rebound":
        recent = [p for p in side if p.index >= len(bars) - 25]
        pairs = [(recent[-2], recent[-1])] if len(recent) >= 2 else []
    elif swing:
        origin = next(p for p in swing if p.kind == kind)
        pairs = [(origin, p) for p in side if p.index > origin.index]
    else:
        pairs = []

    best_score = None
    best = None
    for a, b in pairs:
        span = b.index - a.index
        if sign * (b.price - a.price) <= (0 if anchors else noise) or (not anchors and span < 5):
            continue
        slope = (b.price - a.price) / span
        distances = [
            sign * (bar.close - (a.price + (i - a.index) * slope))
            for i, bar in enumerate(bars[a.index :], a.index)
        ]
        if min(distances[: span + 1]) < -tolerance and not anchors:
            continue
        # Prefer an early significant reversal within the main leg. A large
        # recovery from the previous ten sessions outranks a minor local pivot.
        prior = bars[max(a.index, b.index - 10) : b.index]
        reversal = (
            max(x.high for x in prior) - b.price
            if sign > 0
            else b.price - min(x.low for x in prior)
        )
        inside = bool(swing and b.index <= swing[1].index)
        score = (inside, reversal >= 3 * atr, -b.index)
        if best_score is not None and score <= best_score:
            continue
        best_score = score
        settled = distances[:-1] if provisional else distances
        breach = next((a.index + i for i, d in enumerate(settled) if i > span and d < 0), None)
        through = breach if breach is not None else len(bars) - 1
        parallel = None
        channel_breakout = None
        if direction == "ascending":
            offsets = [
                (p.price - (a.price + (p.index - a.index) * slope), p.index, p)
                for p in points
                if p.kind == "high" and a.index < p.index < b.index
            ]
            if offsets:
                height, _, top = max(offsets)
                if height > 0 and max(distances[: span + 1]) <= height:
                    parallel = top
                    channel_breakout = next(
                        (
                            bars[i].date
                            for i in range(b.index + 1, min(through + 1, a.index + len(settled)))
                            if distances[i - a.index] > height
                        ),
                        None,
                    )
        best = Trend(
            direction,
            a,
            b,
            slope,
            through,
            bars[through].date if breach is not None else None,
            parallel,
            channel_breakout,
            bool(anchors),
            tolerance,
            a.price + (len(bars) - 1 - a.index) * slope,
            distances[-1] < 0,
        )
    if anchors and best is None:
        raise InvalidArgumentError(f"Price direction is inconsistent with --{direction}.")
    return best


def analyze(
    bars: list[PriceBar],
    *,
    provisional: bool = False,
    atr: float | None = None,
    ascending: Anchors | None = None,
    descending: Anchors | None = None,
    rebound: Anchors | None = None,
) -> Geometry:
    settled = bars[:-1] if provisional else bars
    points = pivots(settled, width=3)
    tolerance = median(b.high - b.low for b in settled) * 0.3
    swing = _swing(bars, points)
    levels = _levels(points, bars[-1].close, tolerance)
    if swing:
        a, b = swing
        for ratio in (0.382, 0.5, 0.618):
            levels.append(Level("fib", b.price + ratio * (a.price - b.price), ratio=ratio))
    lines: list[Trend] = []
    directions: dict[Direction, Anchors | None] = {
        "ascending": ascending,
        "descending": descending,
        "rebound": rebound,
    }
    volatility = atr if atr is not None else atr14(bars) or 0
    for direction, anchors in directions.items():
        line = _trend(bars, points, direction, swing, volatility, tolerance, anchors, provisional)
        if line and not any((line.start, line.end) == (other.start, other.end) for other in lines):
            lines.append(line)
    return Geometry(points, swing, levels, lines)


def anchored_vwap(
    bars: list[PriceBar], swing: tuple[Pivot, Pivot] | None, anchor: str
) -> tuple[int | None, list[float | None]]:
    """Daily HLC3 × volume estimate, inclusive of the anchor session.

    Missing volume invalidates the whole cumulative path. Do not bridge an
    unknown session or restart partway through the requested interval.
    """
    empty: list[float | None] = [None] * len(bars)
    if anchor == "start":
        start = 0
    elif anchor in ("swing", "high", "low"):
        if not swing:
            return None, empty
        pivot = swing[1] if anchor == "swing" else next(p for p in swing if p.kind == anchor)
        start = pivot.index
    else:
        by_date = {bar.date.isoformat(): i for i, bar in enumerate(bars)}
        if anchor not in by_date:
            raise InvalidArgumentError(
                "Use swing, high, low, start or a displayed session YYYY-MM-DD for --vwap-anchor."
            )
        start = by_date[anchor]
    values = empty.copy()
    amount = 0.0
    shares = 0
    for i, bar in enumerate(bars[start:], start):
        if not bar.volume:
            return start, empty
        amount += (bar.high + bar.low + bar.close) / 3 * bar.volume
        shares += bar.volume
        values[i] = amount / shares
    return start, values
