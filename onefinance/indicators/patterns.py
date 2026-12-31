"""Replayable follow-through and volatility contraction evidence."""

from __future__ import annotations

from statistics import fmean
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import (
    Pivot,
    change,
    pivots,
    pocket_pivot_volume,
    tightness_pct,
    trend,
    volume_ratio,
)


def distribution_pressure(bars: list[PriceBar], events: list[dict[str, Any]]) -> dict[str, Any]:
    """Age zero is today. The inclusive age-25 bucket needs 27 closes."""
    counts = {}
    for age in (5, 15, 25):
        window = bars[-age - 2 :]
        complete = len(window) == age + 2 and all(b.volume for b in window)
        counts[f"d{age}_count"] = (
            sum(e["age_sessions"] <= age and e["active"] for e in events) if complete else None
        )
    return dict(events=events, **counts)


def ftd(bars: list[PriceBar], gain_pct: float, first: int, last: int) -> dict[str, Any]:
    correction: PriceBar | None = None
    day1: int | None = None
    active: dict[str, Any] | None = None
    events: list[dict[str, Any]] = []
    active_index = 0
    distribution = []
    aged_events = []
    stalling = []
    state = "no_signal"
    for i in range(1, len(bars)):
        prev, b = bars[i - 1 : i + 1]
        gain = change(b.close, prev.close)
        ratio = volume_ratio([b], [prev])
        age = len(bars) - 1 - i
        if age <= 25 and b.close <= prev.close * 0.998 and ratio and ratio > 1:
            event = dict(date=b.date, gain_pct=gain, volume_ratio=ratio)
            if age < 25:
                distribution.append(event)
            recovered = next(
                (later.date for later in bars[i + 1 :] if later.close >= b.close * 1.05), None
            )
            aged_events.append(
                dict(
                    **event,
                    close=b.close,
                    age_sessions=age,
                    recovered_on=recovered,
                    active=recovered is None,
                )
            )
        if (
            i >= len(bars) - 25
            and 0 <= gain <= 0.4
            and ratio
            and ratio > 1
            and b.high > b.low
            and b.close <= (b.high + b.low) / 2
        ):
            stalling.append(dict(date=b.date, gain_pct=gain, volume_ratio=ratio))
        start = max(active_index, i - 40)
        peak = max(range(start, i), key=lambda j: bars[j].close)
        is_correction = (
            b.close <= prev.close
            and change(b.close, bars[peak].close) <= -3
            and sum(bars[j].close < bars[j - 1].close for j in range(peak + 1, i + 1)) >= 3
        )
        if active is not None:
            if b.close < active["low"]:
                active["invalidated_on"] = b.date
            elif is_correction:
                active["superseded_on"] = b.date
            else:
                continue
            active = None
            correction = None
            day1 = None
            state = "invalidated"
        if day1 is not None:
            day = i - day1 + 1
            if b.close < bars[day1].low or day > last:
                state = "failed" if day <= last else "expired"
                correction = None
                day1 = None
            elif day >= first:
                state = "ftd_window"
                if gain >= gain_pct and ratio and ratio > 1:
                    active_index = i
                    active = dict(
                        date=b.date,
                        low=b.low,
                        rally_day=day,
                        gain_pct=gain,
                        volume_ratio=ratio,
                        source=b.source,
                        previous_source=prev.source,
                        rally_start=bars[day1].date,
                        invalidated_on=None,
                        superseded_on=None,
                        volume_to_prior_50=volume_ratio([b], bars[i - 50 : i]) if i >= 50 else None,
                    )
                    events.append(active)
                    state = "confirmed"
                continue
            else:
                continue
        if correction is not None:
            if b.close < correction.close:
                correction = b
            elif b.close > prev.close or (b.high > b.low and b.close >= (b.high + b.low) / 2):
                day1 = i
                state = "rally_attempt"
            continue
        if is_correction:
            correction = b
            state = "correction"
    return dict(
        state=state,
        rally_day=len(bars) - day1 if day1 is not None else None,
        rally_low=bars[day1].low if day1 is not None else None,
        rally_start=bars[day1].date if day1 is not None else None,
        events=events,
        distribution_days_25=distribution,
        distribution_pressure=distribution_pressure(bars, aged_events),
        stalling_candidates_25=stalling,
    )


def trend_checks(values: dict[str, float | None]) -> dict[str, bool | None]:
    """Six price-only trend checks shared by VCP and stage analysis."""
    close = values["close"]
    assert close is not None
    ma50, ma150, ma200 = values["ma50"], values["ma150"], values["ma200"]
    slope, year_high, year_low = (
        values["ma200_change_20_pct"],
        values["high_252"],
        values["low_252"],
    )
    return dict(
        close_above_ma50=close > ma50 if ma50 else None,
        ma50_above_ma150=ma50 > ma150 if ma50 and ma150 else None,
        ma150_above_ma200=ma150 > ma200 if ma150 and ma200 else None,
        ma200_rising=slope > 0 if slope is not None else None,
        within_25pct_of_high=close >= year_high * 0.75 if year_high else None,
        above_low_by_30pct=close >= year_low * 1.3 if year_low else None,
    )


def vcp(
    bars: list[PriceBar], width: int, minimum: int, max_depth: float, pivot_basis: str = "last"
) -> dict[str, Any]:
    # Normalize successive extrema of the same kind to one swing.
    swings: list[Pivot] = []
    for p in pivots(bars, width):
        if not swings or p.kind != swings[-1].kind:
            swings.append(p)
        elif p.price >= swings[-1].price if p.kind == "high" else p.price <= swings[-1].price:
            swings[-1] = p
    legs: list[dict[str, Any]] = []
    for high, low in zip(swings, swings[1:], strict=False):
        if high.kind != "high":
            continue
        depth = -change(low.price, high.price)
        if depth <= 0:
            legs.clear()
            continue
        if legs and (depth >= legs[-1]["depth_pct"] or low.price <= legs[-1]["low"]):
            legs.clear()
        baseline = bars[high.index - 50 : high.index] if high.index >= 50 else []
        segment = bars[high.index : low.index + 1]
        mean = fmean(b.volume for b in segment) if all(b.volume for b in segment) else None
        previous = legs[-1]["avg_volume"] if legs else None
        dry_up = None
        if high.index >= 20 and mean and all(b.volume for b in bars[high.index - 20 : high.index]):
            dry_up = min(b.volume for b in segment) < min(
                b.volume for b in bars[high.index - 20 : high.index]
            )
        legs.append(
            dict(
                high_date=high.date,
                high=high.price,
                low_date=low.date,
                low=low.price,
                confirmed_on=low.confirmed_on,
                depth_pct=depth,
                duration_sessions=low.index - high.index,
                volume_below_prior_20_min=dry_up,
                avg_volume=mean,
                volume_to_previous_leg=mean / previous if mean and previous else None,
                avg_volume_ratio=volume_ratio(segment, baseline),
            )
        )
    range_high = None
    if legs:
        range_high = max(
            b.high for b in bars if legs[0]["high_date"] <= b.date <= legs[-1]["low_date"]
        )
    pivot = legs[-1]["high"] if legs and pivot_basis == "last" else range_high
    ratios = [leg["volume_to_previous_leg"] for leg in legs[1:]]
    declining = all(r < 1 for r in ratios) if ratios and None not in ratios else None
    breakout = None
    latest = bars[-1]
    state = "no_pattern"
    if pivot is not None and len(legs) >= minimum and legs[-1]["depth_pct"] <= max_depth:
        subsequent = [b for b in bars if b.date > legs[-1]["low_date"]]
        if any(b.low < legs[-1]["low"] for b in subsequent):
            state = "invalidated"
        else:
            state = "contracting"
            for i, bar in enumerate(bars):
                if bar.date < legs[-1]["confirmed_on"] or bar.close <= pivot:
                    continue
                state = "broken_out"
                breakout = dict(
                    date=bar.date,
                    close=bar.close,
                    volume_to_prior_20=volume_ratio([bar], bars[i - 20 : i]) if i >= 20 else None,
                    close_location_pct=100 * (bar.close - bar.low) / (bar.high - bar.low)
                    if bar.high > bar.low
                    else None,
                    next_close=bars[i + 1].close if i + 1 < len(bars) else None,
                )
                break
    values = trend(bars)
    return dict(
        trend_checks=trend_checks(values),
        state=state,
        contractions=legs,
        pivot_price=pivot,
        range_high=range_high,
        declining_leg_volume=declining,
        pocket_pivot_volume=pocket_pivot_volume(bars),
        breakout=breakout,
        from_pivot_pct=change(latest.close, pivot) if pivot else None,
        tightness_pct=tightness_pct(bars),
        volume_5_to_prior_50=volume_ratio(bars[-5:], bars[-55:-5]) if len(bars) >= 55 else None,
        trend=values,
    )
