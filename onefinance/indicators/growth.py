"""Daily growth-stock setups and volume events. Thresholds are screening heuristics."""

from __future__ import annotations

from dataclasses import asdict
from statistics import fmean
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.continuation import completed_weeks
from onefinance.indicators.formations import breakout
from onefinance.indicators.structure import change, pivots, volume_ratio

GROWTH = (
    "three-weeks-tight",
    "tight-closes",
    "ascending-base",
    "base-on-base",
    "buyable-gap-up",
    "climax-top",
    "late-stage-failure",
    "distribution-cluster",
)
_MINIMUM = {
    "three-weeks-tight": 1,
    "tight-closes": 5,
    "base-on-base": 31,
    "buyable-gap-up": 21,
    "climax-top": 21,
    "late-stage-failure": 51,
    "distribution-cluster": 11,
    "volume-climax": 21,
}


def _signal(match: bool, **facts: Any) -> dict[str, Any]:
    return dict(state="matched" if match else "no_pattern", **facts)


def _stacked(bars: list[PriceBar]) -> dict[str, Any]:
    # Reconstruct the initial range before the break, then test the higher shelf.
    candidates_tested = 0
    prior_base_breakouts = 0
    failed_shelf = 0
    min_shelf_depth_pct: float | None = None
    min_extension_pct: float | None = None
    for i in range(len(bars) - 11, max(19, len(bars) - 32), -1):
        candidates_tested += 1
        prior = bars[i - 20 : i]
        level = max(b.high for b in prior)
        if bars[i].close <= level or min(b.low for b in prior) < level * 0.85:
            continue
        prior_base_breakouts += 1
        shelf = bars[i + 1 :]
        high = max(b.high for b in shelf)
        low = min(b.low for b in shelf)
        depth = -change(low, high)
        ext = change(max(high, bars[i].high), level)
        if min_shelf_depth_pct is None or depth < min_shelf_depth_pct:
            min_shelf_depth_pct = depth
        if min_extension_pct is None or ext < min_extension_pct:
            min_extension_pct = ext
        if (
            low >= level
            and high <= level * 1.2
            and low >= high * 0.9
            and bars[i].high <= level * 1.2
        ):
            return _signal(
                True,
                breakout_date=bars[i].date,
                level=level,
                high=high,
                low=low,
                sessions=len(shelf),
            )
        failed_shelf += 1
    return _signal(
        False,
        diagnostics=dict(
            candidates_tested=candidates_tested,
            prior_base_breakouts=prior_base_breakouts,
            failed_shelf=failed_shelf,
            min_shelf_depth_pct=min_shelf_depth_pct,
            min_extension_pct=min_extension_pct,
        ),
    )


def _gap(bars: list[PriceBar]) -> dict[str, Any]:
    unknown = False
    bars_checked = 0
    max_gap_pct: float | None = None
    gaps_over_5pct = 0
    max_gap_volume_ratio: float | None = None
    for i in range(len(bars) - 1, max(19, len(bars) - 22), -1):
        b = bars[i]
        gap = change(b.open, bars[i - 1].close)
        bars_checked += 1
        if max_gap_pct is None or gap > max_gap_pct:
            max_gap_pct = gap
        if gap < 5:
            continue
        gaps_over_5pct += 1
        ratio = volume_ratio([b], bars[i - 20 : i])
        if ratio is None:
            unknown = True
            continue
        if max_gap_volume_ratio is None or ratio > max_gap_volume_ratio:
            max_gap_volume_ratio = ratio
        if ratio >= 1.5:
            if unknown:
                break
            lost = next((x.date for x in bars[i + 1 :] if x.low < b.low), None)
            return dict(
                state="invalidated" if lost else "holding",
                date=b.date,
                gap_pct=gap,
                volume_to_prior_20=ratio,
                low=b.low,
                undercut_on=lost,
            )
    if unknown:
        return dict(state="insufficient_data", reason="missing_volume")
    return _signal(
        False,
        diagnostics=dict(
            bars_checked=bars_checked,
            max_gap_pct=max_gap_pct,
            gaps_over_5pct=gaps_over_5pct,
            max_gap_volume_ratio=max_gap_volume_ratio,
        ),
    )


def _failure(bars: list[PriceBar]) -> dict[str, Any]:
    event = breakout(bars)
    if event["state"] != "failed_breakout" or event["failure"]["date"] != bars[-1].date:
        return _signal(
            False,
            diagnostics=dict(
                breakout_state=event["state"],
                failure_date=(event.get("failure") or {}).get("date"),
                date=bars[-1].date,
            ),
        )
    i = next(j for j, b in enumerate(bars) if b.date == event["breakout"]["date"])
    if i < 50:
        return dict(state="insufficient_data", required_bars=50 + len(bars) - i)
    rise = change(bars[i].close, min(b.low for b in bars[i - 50 : i]))
    ma = fmean(b.close for b in bars[-50:])
    return _signal(
        rise >= 30 and bars[-1].close < ma,
        advance_pct=rise,
        sma50=ma,
        breakout=event["breakout"],
        pivot=event["pivot_price"],
        failure=event["failure"],
    )


def _scan(bars: list[PriceBar], name: str, width: int, weekly: bool) -> dict[str, Any]:
    required = _MINIMUM.get(name, 4 * width + 3)
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    if name == "three-weeks-tight":
        ends = bars[-3:] if weekly else [w[-1] for w in reversed(completed_weeks(bars, 3))]
        if len(ends) < 3:
            return dict(state="insufficient_data", required_weeks=3)
        moves = [change(b.close, a.close) for a, b in zip(ends, ends[1:], strict=False)]
        return _signal(
            all(abs(v) <= 1.5 for v in moves),
            week_ends=[b.date for b in ends],
            closes=[b.close for b in ends],
            changes_pct=moves,
        )
    if name == "tight-closes":
        closes = [b.close for b in bars[-5:]]
        spread = change(max(closes), min(closes))
        return _signal(spread <= 2, spread_pct=spread, closes=closes)
    if name == "ascending-base":
        points = pivots(bars, width)[-6:]
        if [p.kind for p in points] != ["high", "low"] * 3:
            return _signal(False, diagnostics=dict(pivot_kinds=[p.kind for p in points]))
        depths = [-change(b.price, a.price) for a, b in zip(points[::2], points[1::2], strict=True)]
        match = all(5 <= d <= 20 for d in depths) and all(
            points[i].price > points[i - 2].price for i in range(2, 6)
        )
        return _signal(
            match and bars[-1].close >= points[-1].price,
            swings=[asdict(p) for p in points],
            depths_pct=depths,
            close=bars[-1].close,
        )
    if name == "base-on-base":
        return _stacked(bars)
    if name == "buyable-gap-up":
        return _gap(bars)
    if name == "late-stage-failure":
        return _failure(bars)
    if name == "distribution-cluster":
        if any(not b.volume for b in bars[-11:]):
            return dict(state="insufficient_data", reason="missing_volume")
        days = [
            b.date
            for a, b in zip(bars[-11:-1], bars[-10:], strict=True)
            if b.close <= a.close * 0.998 and b.volume > a.volume
        ]
        return _signal(len(days) >= 3, dates=days, count=len(days))
    last = bars[-1]
    prior = bars[-21:-1]
    ratio = volume_ratio([last], prior)
    if ratio is None:
        return dict(state="insufficient_data", reason="missing_volume")
    if name == "volume-climax":
        return _signal(
            ratio >= 3, volume_to_prior_20=ratio, change_pct=change(last.close, prior[-1].close)
        )
    rise = change(last.close, prior[0].close)
    recent = change(last.close, bars[-6].close)
    baseline = fmean(b.high - b.low for b in prior)
    if not baseline:
        return dict(state="insufficient_data", reason="zero_range")
    expansion = (last.high - last.low) / baseline
    prior_5 = change(bars[-6].close, bars[-11].close)
    prior_high = max(b.high for b in prior)
    return _signal(
        rise >= 25
        and recent >= 10
        and recent > prior_5
        and ratio >= 2
        and expansion >= 2
        and last.high > prior_high,
        gain_20_pct=rise,
        gain_5_pct=recent,
        prior_5_pct=prior_5,
        high=last.high,
        prior_20_high=prior_high,
        range_ratio=expansion,
        volume_to_prior_20=ratio,
    )


def scan_growth(
    bars: list[PriceBar], selected: list[str], width: int, *, weekly: bool = False
) -> dict[str, Any]:
    return {
        name: _scan(bars, name, width, weekly)
        for name in selected
        if name in (*GROWTH, "volume-climax")
    }
