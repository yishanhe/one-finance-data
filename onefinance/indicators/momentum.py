"""Price and volume screens evaluated at the latest completed session."""

from __future__ import annotations

from statistics import fmean
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import (
    candle_geometry,
    change,
    pocket_pivot_volume,
    volume_ratio,
)

MOMENTUM = ("pocket-pivot", "momentum-burst", "52-week-high", "gap-and-go", "breakaway-gap")
REVERSALS = (
    "spring",
    "upthrust",
    "bull-trap",
    "bear-trap",
    "failed-breakdown",
    "exhaustion-hammer",
)


def _result(matched: bool, **facts: Any) -> dict[str, Any]:
    return dict(state="matched" if matched else "no_pattern", **facts)


def _range_reversal(bars: list[PriceBar], spring: bool) -> dict[str, Any]:
    """One-sided intraday sweep of a repeatedly tested 20-session range."""
    prior = bars[-21:-1]
    today = bars[-1]
    high = max(b.high for b in prior)
    low = min(b.low for b in prior)
    level = low if spring else high
    touches = [
        i for i, b in enumerate(prior) if abs(change(b.low if spring else b.high, level)) <= 1
    ]
    sweep = (
        today.low < low and today.high <= high if spring else today.high > high and today.low >= low
    )
    location = (
        (today.close - today.low) / (today.high - today.low) if today.high > today.low else None
    )
    return _result(
        sweep
        and low < today.close < high
        and touches[-1] - touches[0] >= 3
        and location is not None
        and (location >= 0.5 if spring else location <= 0.5),
        date=today.date,
        level=level,
        prior_low=low,
        prior_high=high,
        first_touch=prior[touches[0]].date,
        last_touch=prior[touches[-1]].date,
        touch_span=touches[-1] - touches[0],
        sweep=sweep,
        extreme=today.low if spring else today.high,
        close=today.close,
        close_location=location,
        volume_to_prior_20=volume_ratio([today], prior),
    )


def _trap(bars: list[PriceBar], name: str) -> dict[str, Any]:
    """Freeze the channel at the breach and require the first reversal today."""
    up = name == "bull-trap"
    direction = 1 if up else -1
    limit = 5 if name == "failed-breakdown" else 3
    breaches_found = 0
    earlier_reversals = 0
    for i in range(max(20, len(bars) - 1 - limit), len(bars) - 1):
        prior = bars[i - 20 : i]
        level = max(b.high for b in prior) if up else min(b.low for b in prior)
        if direction * (bars[i].close - level) <= 0:
            continue
        breaches_found += 1
        if direction * (bars[-1].close - level) >= 0:
            continue
        if any(direction * (b.close - level) < 0 for b in bars[i + 1 : -1]):
            earlier_reversals += 1
            continue
        return _result(
            True,
            level=level,
            breach_date=bars[i].date,
            breach_close=bars[i].close,
            reversal_date=bars[-1].date,
            close=bars[-1].close,
            sessions=len(bars) - 1 - i,
        )
    return _result(
        False,
        diagnostics=dict(
            window_bars=limit,
            breaches_found=breaches_found,
            earlier_reversals=earlier_reversals,
            close=bars[-1].close,
        ),
    )


def _pocket(bars: list[PriceBar]) -> dict[str, Any]:
    volume = pocket_pivot_volume(bars)
    if volume["passed"] is None:
        return dict(state="insufficient_data", reason="no_usable_down_volume", **volume)
    prior = bars[-11:-1]
    depth = -change(min(b.low for b in prior), max(b.high for b in prior))
    ma10 = fmean(b.close for b in bars[-10:])
    ma50 = fmean(b.close for b in bars[-50:])
    last = bars[-1]
    return _result(
        volume["passed"]
        and depth <= 15
        and last.close > ma50
        and ma10 <= last.close <= 1.05 * ma10,
        **volume,
        prior_depth_pct=depth,
        ma10=ma10,
        ma50=ma50,
        volume=last.volume,
        close=last.close,
    )


def _volume_move(bars: list[PriceBar], name: str) -> dict[str, Any]:
    last, prev = bars[-1], bars[-2]
    prior = bars[-21:-1]
    volume = volume_ratio([last], prior)
    if volume is None:
        return dict(state="insufficient_data", reason="missing_volume")
    span = last.high - last.low
    location = 100 * (last.close - last.low) / span if span else None
    evidence = dict(volume_to_prior_20=volume, close_location_pct=location)
    if name == "exhaustion-hammer":
        geometry = candle_geometry(last)
        lower = geometry["lower_wick_pct"]
        upper = geometry["upper_wick_pct"]
        decline = change(prev.close, bars[-7].close)
        return _result(
            decline <= -5
            and lower is not None
            and lower >= 60
            and upper is not None
            and upper <= 15
            and volume >= 1.5,
            prior_5_pct=decline,
            **geometry,
            **evidence,
        )
    if name == "momentum-burst":
        gain = change(last.close, prev.close)
        baseline = fmean(b.high - b.low for b in prior)
        if not baseline:
            return dict(state="insufficient_data", reason="zero_prior_range")
        return _result(
            gain >= 4 and span >= 1.5 * baseline and volume >= 1.5,
            gain_pct=gain,
            range_to_prior_20=span / baseline,
            **evidence,
        )
    gap = change(last.open, prev.close)
    if name == "gap-and-go":
        return _result(
            gap >= 2
            and last.close > last.open
            and location is not None
            and location >= 75
            and volume >= 1.5,
            gap_pct=gap,
            open=last.open,
            close=last.close,
            **evidence,
        )
    high = max(b.high for b in prior)
    low = min(b.low for b in prior)
    depth = -change(low, high)
    return _result(
        depth <= 15 and last.low > high and volume >= 1.5,
        gap_pct=gap,
        prior_high=high,
        prior_depth_pct=depth,
        low=last.low,
        **evidence,
    )


def scan_momentum(
    bars: list[PriceBar], selected: list[str], *, weekly: bool = False
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for name in selected:
        if name not in MOMENTUM and name not in REVERSALS:
            continue
        needed = {
            "52-week-high": 53 if weekly else 253,
            "pocket-pivot": 50,
            "bull-trap": 22,
            "bear-trap": 22,
            "failed-breakdown": 22,
        }.get(name, 21)
        if len(bars) < needed:
            results[name] = dict(state="insufficient_data", required_bars=needed)
        elif name == "52-week-high":
            peak = max(bars[-needed:-1], key=lambda b: b.high)
            results[name] = _result(
                bars[-1].close > peak.high,
                prior_high=peak.high,
                high_date=peak.date,
                close=bars[-1].close,
                distance_pct=change(bars[-1].close, peak.high),
            )
        elif name in ("spring", "upthrust"):
            results[name] = _range_reversal(bars, name == "spring")
        elif name == "pocket-pivot":
            results[name] = _pocket(bars)
        elif name in ("bull-trap", "bear-trap", "failed-breakdown"):
            results[name] = _trap(bars, name)
        else:
            results[name] = _volume_move(bars, name)
    return results
