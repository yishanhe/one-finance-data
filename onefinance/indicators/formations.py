"""Daily price formations with evidence available at the requested close."""

from __future__ import annotations

from datetime import date
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import change, pivots, volume_ratio


def _event(bars: list[PriceBar], i: int) -> dict[str, Any]:
    bar = bars[i]
    return dict(
        date=bar.date,
        close=bar.close,
        volume_to_prior_20=volume_ratio([bar], bars[i - 20 : i]) if i >= 20 else None,
    )


def breakout(bars: list[PriceBar]) -> dict[str, Any]:
    """Keep the original 20-session resistance fixed during a breakout run."""
    if len(bars) < 21:
        return dict(state="insufficient_data", required_bars=21)
    result: dict[str, Any] = dict(state="no_pattern")
    level = None
    origin = -1
    retest = failure = None
    expires = -1
    for i in range(20, len(bars)):
        b = bars[i]
        if i == expires:
            level = None
            result = dict(state="no_pattern")
        if level is None:
            prior = max(p.high for p in bars[i - 20 : i])
            if b.close > prior:
                origin = i
                retest = failure = None
                expires = i + 21
                level = prior
                result = dict(
                    state="broken_out",
                    pivot_price=level,
                    breakout=_event(bars, i),
                    retest=None,
                    failure=None,
                )
        elif b.close < level:
            failure = i
            result.update(state="failed_breakout", failure=_event(bars, i))
            level = None
        elif b.low <= level and result["retest"] is None:
            retest = i
            result.update(state="retested", retest=_event(bars, i))
    if "breakout" not in result:
        prior_high = max(p.high for p in bars[-21:-1])
        result["diagnostics"] = dict(
            prior_20_high=prior_high,
            close=bars[-1].close,
            from_prior_high_pct=change(bars[-1].close, prior_high),
            volume_to_prior_20=volume_ratio(bars[-1:], bars[-21:-1]),
        )
    if "breakout" in result:
        trigger = bars[origin]
        pivot = result["pivot_price"]
        end = failure if failure is not None else len(bars) - 1
        span = trigger.high - trigger.low
        ratio = result["breakout"]["volume_to_prior_20"]
        result["quality"] = dict(
            through=bars[end].date,
            bars_observed=end - origin,
            trigger_extension_pct=change(trigger.close, pivot),
            close_location_pct=100 * (trigger.close - trigger.low) / span if span else None,
            volume_to_prior_20=ratio,
            volume_expansion=ratio >= 1.5 if ratio is not None else None,
            end_extension_pct=change(bars[end].close, pivot),
            peak_extension_pct=change(max(b.high for b in bars[origin : end + 1]), pivot),
            bars_to_retest=retest - origin if retest is not None else None,
            retest_low_vs_pivot_pct=change(bars[retest].low, pivot) if retest is not None else None,
            retest_volume_to_trigger=volume_ratio([bars[retest]], [trigger])
            if retest is not None
            else None,
            bars_to_failure=failure - origin if failure is not None else None,
        )
    return result


def undercut_rally(bars: list[PriceBar]) -> dict[str, Any]:
    """Most recent breach of a prior 20-session low, with five bars to reclaim."""
    if len(bars) < 21:
        return dict(state="insufficient_data", required_bars=21)
    bars_checked = 0
    closest_margin_pct: float | None = None
    for i in range(len(bars) - 1, max(19, len(bars) - 6), -1):
        support = min(bars[i - 20 : i], key=lambda b: b.low)
        bars_checked += 1
        margin = change(bars[i].low, support.low)
        if closest_margin_pct is None or margin < closest_margin_pct:
            closest_margin_pct = margin
        if bars[i].low >= support.low:
            continue
        reclaimed = next((j for j in range(i, len(bars)) if bars[j].close > support.low), None)
        failed = None
        if reclaimed is not None:
            failed = next(
                (j for j in range(reclaimed + 1, len(bars)) if bars[j].close < support.low), None
            )
        return dict(
            state="invalidated" if failed else "reclaimed" if reclaimed else "undercut",
            support_date=support.date,
            support=support.low,
            undercut_date=bars[i].date,
            low=bars[i].low,
            reclaim=_event(bars, reclaimed) if reclaimed else None,
            invalidated_on=bars[failed].date if failed else None,
        )
    return dict(
        state="no_pattern",
        diagnostics=dict(
            bars_checked=bars_checked,
            closest_margin_pct=closest_margin_pct,
            prior_20_low=min(b.low for b in bars[-21:-1]),
            close=bars[-1].close,
        ),
    )


def _neckline(
    bars: list[PriceBar], confirmed: int, pivot: float, floor: float, *, top: bool = False
) -> dict[str, Any]:
    result: dict[str, Any] = dict(
        state="forming",
        confirmed_on=bars[confirmed].date,
        pivot_price=pivot,
        **({"high": floor} if top else {"low": floor}),
        breakout=None,
        invalidated_on=None,
    )
    direction = -1 if top else 1
    for j in range(confirmed, len(bars)):
        if direction * (bars[j].close - floor) < 0:
            result.update(state="invalidated", invalidated_on=bars[j].date)
            break
        if direction * (bars[j].close - pivot) > 0 and result["breakout"] is None:
            result.update(state="broken_out", breakout=_event(bars, j))
    return result


def double_bottom(bars: list[PriceBar], width: int, *, top: bool = False) -> dict[str, Any]:
    required = 2 * width + 11
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    kind = "high" if top else "low"
    points = [p for p in pivots(bars, width) if p.kind == kind]
    tally: dict[str, Any] = dict(candidates_tested=0, failed_level=0, failed_middle=0)

    def fail(gate: str) -> None:
        tally[gate] = tally.get(gate, 0) + 1

    for second in reversed(points):
        if len(bars) - 1 - second.index - width > 20:
            break
        for first in reversed(points):
            gap = second.index - first.index
            if gap > 65:
                break
            if gap < 10:
                continue
            tally["candidates_tested"] += 1
            level_diff = abs(change(second.price, first.price))
            if tally.get("closest_level_pct") is None or level_diff < tally["closest_level_pct"]:
                tally["closest_level_pct"] = level_diff
            if level_diff > 5:
                fail("failed_level")
                continue
            middle = bars[first.index + 1 : second.index]
            if top:
                ceiling = max(first.price, second.price)
                if max(b.high for b in middle) > ceiling:
                    fail("failed_middle")
                    continue
                trough = min(middle, key=lambda b: b.low)
                move = -change(trough.low, min(first.price, second.price))
                if tally.get("best_neckline_pct") is None or move > tally["best_neckline_pct"]:
                    tally["best_neckline_pct"] = move
                if move < 10:
                    fail("failed_neckline")
                    continue
                return dict(
                    **_neckline(bars, second.index + width, trough.low, ceiling, top=True),
                    first_high=first.price,
                    first_date=first.date,
                    second_high=second.price,
                    second_date=second.date,
                    neckline_date=trough.date,
                )
            if min(b.low for b in middle) < min(first.price, second.price):
                fail("failed_middle")
                continue
            neck = max(middle, key=lambda b: b.high)
            move = change(neck.high, max(first.price, second.price))
            if tally.get("best_neckline_pct") is None or move > tally["best_neckline_pct"]:
                tally["best_neckline_pct"] = move
            if move < 10:
                fail("failed_neckline")
                continue
            return dict(
                **_neckline(bars, second.index + width, neck.high, min(first.price, second.price)),
                first_low=first.price,
                first_date=first.date,
                second_low=second.price,
                second_date=second.date,
                neckline_date=neck.date,
            )
    return dict(state="no_pattern", diagnostics=tally)


def cup_handle(bars: list[PriceBar], width: int) -> dict[str, Any]:
    """Require a recovery on both sides of a broad trough and a shallow handle."""
    required = width + max(29, width + 1) + max(width, 5) + 1
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    highs = [p for p in pivots(bars, width) if p.kind == "high"]
    tally: dict[str, Any] = dict(
        candidates_tested=0, failed_level=0, failed_bowl=0, failed_trough=0
    )

    def fail(gate: str) -> None:
        tally[gate] = tally.get(gate, 0) + 1

    for rim in reversed(highs):
        age = len(bars) - 1 - rim.index
        if age > max(5, width) + 20:
            break
        if age < 5:
            continue
        for left in reversed(highs):
            span = rim.index - left.index
            if span < 29:
                continue
            tally["candidates_tested"] += 1
            level_diff = abs(change(rim.price, left.price))
            if tally.get("closest_level_pct") is None or level_diff < tally["closest_level_pct"]:
                tally["closest_level_pct"] = level_diff
            if level_diff > 5:
                fail("failed_level")
                continue
            bowl = bars[left.index : rim.index + 1]
            bottom = min(bowl, key=lambda b: b.low)
            depth = -change(bottom.low, left.price)
            distance = 0.0 if 12 <= depth <= 35 else min(abs(depth - 12), abs(depth - 35))
            if (
                tally.get("closest_depth_distance_pct") is None
                or distance < (tally["closest_depth_distance_pct"])
            ):
                tally["closest_depth_distance_pct"] = distance
                tally["closest_depth_pct"] = depth
            contained = max(b.high for b in bowl) <= max(left.price, rim.price)
            if not contained:
                fail("failed_containment")
            if not 12 <= depth <= 35 or not contained:
                fail("failed_bowl")
                continue
            trough = [
                i
                for i, b in enumerate(bowl)
                if b.low <= bottom.low + (left.price - bottom.low) * 0.2
            ]
            if trough[-1] - trough[0] < 5 or not 0.25 <= bowl.index(bottom) / span <= 0.75:
                fail("failed_trough")
                continue
            confirmed = rim.index + max(width, 5)
            handle = bars[rim.index + 1 : confirmed + 1]
            floor = min(b.low for b in handle)
            pullback = -change(floor, rim.price)
            limit = min(12, depth / 3)
            if (
                tally.get("min_handle_pullback_pct") is None
                or pullback < (tally["min_handle_pullback_pct"])
            ):
                tally["min_handle_pullback_pct"] = pullback
                tally["min_handle_limit_pct"] = limit
            if not 0 < pullback <= limit or any(b.close > rim.price for b in handle[:-1]):
                fail("failed_handle")
                continue
            return dict(
                **_neckline(bars, confirmed, rim.price, floor),
                left_date=left.date,
                left_high=left.price,
                bottom_date=bottom.date,
                bottom=bottom.low,
                rim_date=rim.date,
                cup_depth_pct=depth,
                handle_depth_pct=pullback,
            )
    return dict(state="no_pattern", diagnostics=tally)


def earnings_gap(bars: list[PriceBar], session: date) -> dict[str, Any]:
    i = next((j for j, b in enumerate(bars) if b.date == session), None)
    if i is None or i == 0:
        return dict(state="insufficient_data", reaction_session=session)
    bar = bars[i]
    gap = change(bar.open, bars[i - 1].close)
    return dict(
        state="gap_up" if gap > 0 else "gap_down" if gap < 0 else "flat",
        reaction=_event(bars, i),
        gap_pct=gap,
        prior_close=bars[i - 1].close,
        open=bar.open,
        sessions_since=len(bars) - 1 - i,
        drift_pct=change(bars[-1].close, bar.close),
        forward_returns_pct={
            str(n): change(bars[i + n].close, bar.close) if i + n < len(bars) else None
            for n in (1, 5, 10, 20)
        },
    )


DAILY_PATTERNS = ("breakout", "undercut-rally", "double-bottom", "cup-with-handle")
