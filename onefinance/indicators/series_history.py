"""Dated indicator values and events on settled daily bars."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field

from onefinance.cache.manager import price_bar_is_settled
from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import FinanceModel, PriceBar
from onefinance.core.series import build_price_series
from onefinance.indicators.series import Path, Paths, Selection, SeriesOptions, calculate
from onefinance.indicators.series_calendar import local_coverage, series_sessions
from onefinance.indicators.structure import Pivot, pivots


class IndicatorDay(FinanceModel):
    date: date
    close: float
    source: str
    values: dict[str, float | None]
    missing: dict[str, str]
    reset: str | None


class Extremes(FinanceModel):
    valid: int
    minimum: float | None
    minimum_date: date | None
    maximum: float | None
    maximum_date: date | None


class Crossing(FinanceModel):
    date: date
    direction: Literal["above", "below"]
    left: str
    right: str | float
    prior_left: float
    prior_right: float
    current_left: float
    current_right: float


class Turn(FinanceModel):
    confirmed_on: date
    date: date
    value: float


class Divergence(FinanceModel):
    side: Literal["high", "low"]
    state: Literal["bearish", "bullish", "no_divergence", "insufficient_data"]
    reason: str | None = None
    price_pivots: list[Turn]
    indicator_pivots: list[Turn]
    confirmed_on: date | None = None


class IndicatorHistory(FinanceModel):
    symbol: str
    as_of: date
    fetched_at: datetime
    options: SeriesOptions
    warmup_bars: dict[str, int]
    rows: list[IndicatorDay]
    extrema: dict[str, Extremes]
    crossing_rules: list[tuple[str, str | float]]
    crossings: list[Crossing]
    divergences: dict[str, list[Divergence]]
    price_metadata: dict[str, Any] = Field(exclude=True)


def _extrema(rows: list[IndicatorDay], name: str) -> Extremes:
    points = [(v, row.date) for row in rows if (v := row.values[name]) is not None]
    lo = min(points, key=lambda p: p[0]) if points else None
    hi = max(points, key=lambda p: p[0]) if points else None
    return Extremes(
        valid=len(points),
        minimum=lo[0] if lo else None,
        minimum_date=lo[1] if lo else None,
        maximum=hi[0] if hi else None,
        maximum_date=hi[1] if hi else None,
    )


def _crossings(bars: list[PriceBar], paths: Paths, plan: Selection, start: int) -> list[Crossing]:
    result = []
    for i in range(max(start, 1), len(bars)):
        for left, right in plan.crossings:
            a, b = paths[left][i - 1 : i + 1]
            c, d = paths[right][i - 1 : i + 1] if isinstance(right, str) else (right, right)
            if a is None or b is None or c is None or d is None:
                continue
            if (a <= c and b > d) or (a >= c and b < d):
                result.append(
                    Crossing(
                        date=bars[i].date,
                        direction="above" if b > d else "below",
                        left=left,
                        right=right,
                        prior_left=a,
                        prior_right=c,
                        current_left=b,
                        current_right=d,
                    )
                )
    return result


def _divergence(
    bars: list[PriceBar], path: Path, points: list[Pivot], width: int, side: Literal["high", "low"]
) -> Divergence:
    """Pair the two latest price turns with independent, already confirmed turns.

    Match an oscillator turn on the price pivot date or up to width bars earlier.
    A later peak cannot retroactively change an earlier confirmation.
    """
    pair = [p for p in points if p.kind == side][-2:]
    prices = [Turn(date=p.date, confirmed_on=p.confirmed_on, value=p.price) for p in pair]
    indicators: list[Turn] = []

    def unknown(reason: str) -> Divergence:
        return Divergence(
            side=side,
            state="insufficient_data",
            reason=reason,
            price_pivots=prices,
            indicator_pivots=indicators,
        )

    if len(pair) < 2:
        return unknown("insufficient_price_pivots")
    sign = 1 if side == "high" else -1
    for p in pair:
        for i in range(p.index, max(width, p.index - width) - 1, -1):
            v = path[i]
            neighbors = path[i - width : i] + path[i + 1 : i + width + 1]
            if v is not None and all(x is not None and sign * (v - x) > 0 for x in neighbors):
                indicators.append(
                    Turn(date=bars[i].date, confirmed_on=bars[i + width].date, value=v)
                )
                break
        else:
            return unknown(
                "indicator_warmup"
                if path[p.index - width] is None
                else "no_matching_indicator_pivot"
            )
    found = (
        sign * (prices[1].value - prices[0].value) > 0
        and sign * (indicators[1].value - indicators[0].value) < 0
    )
    return Divergence(
        side=side,
        price_pivots=prices,
        indicator_pivots=indicators,
        state=("bearish" if side == "high" else "bullish") if found else "no_divergence",
        confirmed_on=prices[-1].confirmed_on,
    )


def _day(
    bars: list[PriceBar], i: int, paths: Paths, plan: Selection, reset: str | None
) -> IndicatorDay:
    values = {k: paths[k][i] for k in plan.fields}
    missing = {}
    for k, v in values.items():
        if v is not None:
            continue
        if i + 1 < plan.warmup[k]:
            missing[k] = "warmup"
        elif k.startswith(("mfi", "vwma", "pvo")) and any(
            b.volume == 0 for b in bars[i - plan.warmup[k] + 1 : i + 1]
        ):
            missing[k] = "missing_volume"
        else:
            missing[k] = "undefined"
    return IndicatorDay(
        date=bars[i].date,
        close=bars[i].close,
        source=bars[i].source,
        values=values,
        missing=missing,
        reset=reset if i == 0 else None,
    )


def history(
    symbol: str, raw: list[PriceBar], start: date, end: date, plan: Selection
) -> IndicatorHistory:
    candidates = [b for b in raw if start <= b.date <= end]
    name, sessions, closes = series_sessions(symbol, candidates, start, end)
    calendar = {d: i for i, d in enumerate(sessions or [])}
    bars = [
        b
        for b in candidates
        if (sessions is None or b.date in calendar)
        and (b.fetched_at >= closes[b.date] if closes else price_bar_is_settled(b))
    ]
    if not bars:
        raise InsufficientDataError("No completed sessions in the requested interval.")
    meta = build_price_series(symbol, bars, start, end).metadata
    if {"listing_mismatch", "duplicate_or_unordered_sessions", "mixed_quote_unit"} & set(
        meta["comparison_issues"]
    ):
        raise InsufficientDataError("Need one listing, quotation unit and ordered daily bars.")
    if name != "NYSE":
        local_coverage(meta, name, sessions, bars)
    if any(b.close <= 0 or b.low > b.close or b.high < b.close for b in bars):
        raise InsufficientDataError("Invalid close in indicator history.")
    # Match the snapshot's treatment of an unsafe split. Never form an event across it.
    cut = meta["unsafe_split_index"] or 0
    bars = bars[cut:]
    starts: dict[int, str | None] = {0: "unsafe_split" if cut else None}
    for i in range(1, len(bars)):
        prev, bar = bars[i - 1], bars[i]
        if calendar and calendar[bar.date] != calendar[prev.date] + 1:
            starts[i] = "missing_sessions"
        elif bar.split_adjusted != prev.split_adjusted:
            starts[i] = "split_basis_change"
    begin = max(0, len(bars) - (plan.options.window or len(bars)))
    rows: list[IndicatorDay] = []
    events = []
    turns: dict[str, list[Divergence]] = {}
    boundaries = [*starts, len(bars)]
    for a, b in zip(boundaries, boundaries[1:]):
        if b <= begin:
            continue
        chunk = bars[a:b]
        paths = calculate(chunk, plan)
        first = max(0, begin - a)
        rows.extend(_day(chunk, i, paths, plan, starts[a]) for i in range(first, len(chunk)))
        if sessions is not None:
            events.extend(_crossings(chunk, paths, plan, first))
        if b == len(bars):
            width = plan.options.pivot_width
            points = pivots(chunk, width)
            for key in plan.fields:
                if key in ("macd_dif", "macd_bar") or key.startswith("rsi"):
                    turns[key] = [
                        _divergence(chunk, paths[key], points, width, side)
                        if sessions is not None
                        else Divergence(
                            side=side,
                            state="insufficient_data",
                            reason="unknown_calendar",
                            price_pivots=[],
                            indicator_pivots=[],
                        )
                        for side in ("high", "low")
                    ]
    meta.update(
        rows=len(rows),
        bars_used=len(bars),
        runs=len(starts),
        sources=sorted({b.source for b in bars}),
        excluded_bars=len(raw) - len(bars),
        window_short=bool(plan.options.window and plan.options.window > len(bars)),
    )
    if (
        rows[-1].missing
        or meta["window_short"]
        or meta["split_adjusted"] is not True
        or len(starts) > 1
    ):
        meta["data_quality"] = "partial"
    return IndicatorHistory(
        symbol=symbol,
        as_of=bars[-1].date,
        fetched_at=min(b.fetched_at for b in bars),
        options=plan.options,
        warmup_bars=plan.warmup,
        rows=rows,
        extrema={k: _extrema(rows, k) for k in plan.fields},
        crossing_rules=plan.crossings,
        crossings=events,
        divergences=turns,
        price_metadata=meta,
    )
