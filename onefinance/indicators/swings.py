"""Daily patterns derived from confirmed swing points and closing prices."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.core import _ema_series, _rsi_series
from onefinance.indicators.structure import Pivot, change, pivots, volume_ratio

CHANNELS = ("price-channel", "channel-breakout", "rectangle")
TRIPLES = ("triple-top", "triple-bottom")
SWING_PATTERNS = (
    *CHANNELS,
    *TRIPLES,
    "obv-divergence",
    "swing-structure",
    "trendline-breakout",
    "triangle",
    "rising-wedge",
    "falling-wedge",
    "head-and-shoulders",
    "rsi-divergence",
    "macd-divergence",
)


def _level(a: Pivot, b: Pivot, index: int) -> float:
    return b.price + (index - b.index) * (b.price - a.price) / (b.index - a.index)


def _cross(bars: list[PriceBar], i: int, level: float, direction: str) -> dict[str, Any]:
    return dict(
        date=bars[i].date,
        direction=direction,
        level=level,
        close=bars[i].close,
        volume_to_prior_20=volume_ratio([bars[i]], bars[i - 20 : i]) if i >= 20 else None,
    )


def _structure(highs: list[Pivot], lows: list[Pivot]) -> dict[str, Any]:
    if len(highs) < 2 or len(lows) < 2:
        return dict(state="no_pattern")
    h1, h2 = highs[-2:]
    l1, l2 = lows[-2:]
    high = "HH" if h2.price > h1.price else "LH" if h2.price < h1.price else "EH"
    low = "HL" if l2.price > l1.price else "LL" if l2.price < l1.price else "EL"
    state = {("HH", "HL"): "uptrend", ("LH", "LL"): "downtrend"}.get((high, low), "mixed")
    return dict(
        state=state,
        high=high,
        low=low,
        confirmed_on=max(h2.confirmed_on, l2.confirmed_on),
        highs=[asdict(h1), asdict(h2)],
        lows=[asdict(l1), asdict(l2)],
    )


def _trendline(bars: list[PriceBar], highs: list[Pivot], lows: list[Pivot]) -> dict[str, Any]:
    lines = []
    for points, direction in ((highs, "up"), (lows, "down")):
        if len(points) < 2:
            continue
        a, b = points[-2:]
        sign = 1 if direction == "up" else -1
        if sign * (b.price - a.price) >= 0:
            continue
        if any(sign * (bars[i].close - _level(a, b, i)) > 0 for i in range(a.index + 1, b.index)):
            continue
        # Reject crossings before confirmation instead of backdating them.
        event = None
        for i in range(b.index + 1, len(bars)):
            level = _level(a, b, i)
            if sign * (bars[i].close - level) > 0:
                if bars[i].date >= b.confirmed_on and level > 0:
                    event = _cross(bars, i, level, direction)
                break
        if event:
            lines.append(dict(state="broken_out", anchors=[asdict(a), asdict(b)], event=event))
    return max(lines, key=lambda line: line["event"]["date"]) if lines else dict(state="no_pattern")


def _convergence(
    bars: list[PriceBar], points: list[Pivot], width: int, name: str
) -> dict[str, Any]:
    four = points[-4:]
    if len(four) < 4 or any(a.kind == b.kind for a, b in zip(four, four[1:], strict=False)):
        return dict(state="no_pattern")
    h1, h2 = [p for p in four if p.kind == "high"]
    l1, l2 = [p for p in four if p.kind == "low"]
    upper = change(h2.price, h1.price)
    lower = change(l2.price, l1.price)
    if name == "rising-wedge":
        if upper <= 0 or lower <= 0:
            return dict(state="no_pattern")
        kind = "rising"
    elif name == "falling-wedge":
        if upper >= 0 or lower >= 0:
            return dict(state="no_pattern")
        kind = "falling"
    elif abs(upper) <= 1 and lower > 1:
        kind = "ascending"
    elif abs(lower) <= 1 and upper < -1:
        kind = "descending"
    elif upper < -1 and lower > 1:
        kind = "symmetrical"
    else:
        return dict(state="no_pattern")
    start = four[0].index
    confirmed = four[-1].index + width
    initial = _level(h1, h2, start) - _level(l1, l2, start)
    gap = _level(h1, h2, confirmed) - _level(l1, l2, confirmed)
    if not 0 < gap < initial:
        return dict(state="no_pattern")
    result: dict[str, Any] = dict(
        state="forming",
        kind=kind,
        anchors=[asdict(p) for p in four],
        confirmed_on=bars[confirmed].date,
    )
    for i in range(four[-1].index + 1, len(bars)):
        top, bottom = _level(h1, h2, i), _level(l1, l2, i)
        if top <= bottom:
            return dict(state="no_pattern")
        if not bottom <= bars[i].close <= top:
            if i < confirmed:
                return dict(state="no_pattern")
            up = bars[i].close > top
            result.update(
                state="broken_out",
                event=_cross(bars, i, top if up else bottom, "up" if up else "down"),
            )
            break
    return result


def _shoulders(bars: list[PriceBar], points: list[Pivot], width: int) -> dict[str, Any]:
    five = points[-5:]
    if len(five) < 5 or any(a.kind == b.kind for a, b in zip(five, five[1:], strict=False)):
        return dict(state="no_pattern")
    left, a, head, b, right = five
    inverse = head.kind == "low"
    sign = -1 if inverse else 1
    if (
        abs(change(right.price, left.price)) > 5
        or min(sign * change(head.price, p.price) for p in (left, right)) < 3
    ):
        return dict(state="no_pattern")
    if any(sign * (p.price - _level(a, b, p.index)) <= 0 for p in (left, head, right)):
        return dict(state="no_pattern")
    result: dict[str, Any] = dict(
        state="forming",
        kind="bottom" if inverse else "top",
        confirmed_on=right.confirmed_on,
        anchors=[asdict(p) for p in five],
    )
    for i in range(right.index + 1, len(bars)):
        neck = _level(a, b, i)
        if i < right.index + width and sign * (bars[i].close - neck) < 0:
            return dict(state="no_pattern")
        if sign * (bars[i].close - head.price) > 0:
            result.update(state="invalidated", invalidated_on=bars[i].date)
            break
        if sign * (bars[i].close - neck) < 0:
            result.update(
                state="broken_out", event=_cross(bars, i, neck, "up" if inverse else "down")
            )
            break
    return result


def _divergence(
    bars: list[PriceBar], highs: list[Pivot], lows: list[Pivot], name: str
) -> dict[str, Any]:
    closes = [b.close for b in bars]
    if name == "obv-divergence":
        if any(not b.volume for b in bars[1:]):
            return dict(state="insufficient_data", reason="missing_volume")
        values = [0.0]
        for prev, bar in zip(bars, bars[1:], strict=False):
            values.append(
                values[-1] + bar.volume * ((bar.close > prev.close) - (bar.close < prev.close))
            )
        offset = 0
    elif name == "rsi-divergence":
        values = _rsi_series(closes)
        offset = 14
    else:
        values = [
            fast - slow
            for fast, slow in zip(_ema_series(closes, 12), _ema_series(closes, 26), strict=True)
        ][25:]
        offset = 25
    matches = []
    for points, side in ((highs, 1), (lows, -1)):
        if len(points) < 2:
            continue
        a, b = points[-2:]
        if a.index < offset or side * (b.price - a.price) <= 0:
            continue
        first, second = values[a.index - offset], values[b.index - offset]
        if side * (second - first) < 0:
            matches.append(
                dict(
                    state="bearish" if side == 1 else "bullish",
                    confirmed_on=b.confirmed_on,
                    first=dict(**asdict(a), oscillator=first),
                    second=dict(**asdict(b), oscillator=second),
                )
            )
    return max(matches, key=lambda m: m["confirmed_on"]) if matches else dict(state="no_pattern")


def scan_swings(bars: list[PriceBar], width: int, selected: list[str]) -> dict[str, Any]:
    points = pivots(bars, width)
    highs = [p for p in points if p.kind == "high"]
    lows = [p for p in points if p.kind == "low"]
    results: dict[str, Any] = {}
    for name in selected:
        if name not in SWING_PATTERNS:
            continue
        offset = {"rsi-divergence": 14, "macd-divergence": 25}.get(name, 0)
        required = max(width, offset) + 2 * width + 2
        if name in (
            "swing-structure",
            "triangle",
            "rising-wedge",
            "falling-wedge",
            "head-and-shoulders",
        ):
            required = max(required, 2 * width + (5 if name == "head-and-shoulders" else 4))
        if name in (*CHANNELS, *TRIPLES):
            required = max(
                required, 2 * width + 5, 4 * width + 3 if name in TRIPLES else 3 * width + 4
            )
        if len(bars) < required:
            results[name] = dict(state="insufficient_data", required_bars=required)
        elif name in CHANNELS:
            results[name] = _channel(bars, points, name)
        elif name in TRIPLES:
            results[name] = _triple(bars, points, name == "triple-top", width)
        elif name == "swing-structure":
            results[name] = _structure(highs, lows)
        elif name == "trendline-breakout":
            results[name] = _trendline(bars, highs, lows)
        elif name in ("triangle", "rising-wedge", "falling-wedge"):
            # A reversal can confirm a new swing and break yesterday's wedge
            # on the same bar. Evaluate the existing lines before replacing them.
            if name != "triangle" and points and points[-1].confirmed_on == bars[-1].date:
                prior = _convergence(bars, points[:-1], width, name)
                if prior.get("event", {}).get("date") == bars[-1].date:
                    results[name] = prior
                    continue
            results[name] = _convergence(bars, points, width, name)
        elif name == "head-and-shoulders":
            results[name] = _shoulders(bars, points, width)
        else:
            results[name] = _divergence(bars, highs, lows, name)
    return results


def _channel(bars: list[PriceBar], points: list[Pivot], name: str) -> dict[str, Any]:
    # Freeze the rails at yesterday's close, even when a swing confirms today.
    group = [p for p in points if p.confirmed_on < bars[-1].date][-4:]
    if len(group) < 4 or any(a.kind == b.kind for a, b in zip(group, group[1:], strict=False)):
        return dict(state="no_pattern")
    h1, h2 = [p for p in group if p.kind == "high"]
    l1, l2 = [p for p in group if p.kind == "low"]
    end = len(bars) - 1
    flat = abs(change(h2.price, h1.price)) <= 1 and abs(change(l2.price, l1.price)) <= 1
    if flat:
        direction = "horizontal"
        ceiling = max(h1.price, h2.price)
        floor = min(l1.price, l2.price)
        rails = [(ceiling, floor)] * (end - group[0].index + 1)
    else:
        if name == "rectangle" or (h2.price - h1.price) * (l2.price - l1.price) <= 0:
            return dict(state="no_pattern")
        direction = "rising" if h2.price > h1.price else "falling"
        rails = [(_level(h1, h2, j), _level(l1, l2, j)) for j in range(group[0].index, end + 1)]
    spread = rails[0][0] - rails[0][1]
    upper, lower = rails[-1]
    if spread <= 0 or lower <= 0 or not 0.8 * spread <= upper - lower <= 1.2 * spread:
        return dict(state="no_pattern")
    if any(
        not low <= b.close <= high
        for b, (high, low) in zip(bars[group[0].index : -1], rails[:-1], strict=True)
    ):
        return dict(state="no_pattern")
    facts = dict(direction=direction, upper=upper, lower=lower, swings=[asdict(p) for p in group])
    if bars[-1].close > upper or bars[-1].close < lower:
        up = bars[-1].close > upper
        return dict(
            state="broken_out" if up else "broken_down",
            **facts,
            event=_cross(bars, end, upper if up else lower, "up" if up else "down"),
        )
    return dict(state="no_pattern" if name == "channel-breakout" else "consolidating", **facts)


def _triple(bars: list[PriceBar], points: list[Pivot], top: bool, width: int) -> dict[str, Any]:
    group = points[-5:]
    kind = "high" if top else "low"
    if len(group) < 5 or any((p.kind == kind) != (i % 2 == 0) for i, p in enumerate(group)):
        return dict(state="no_pattern")
    tests = [p.price for p in group[::2]]
    neck = max(p.price for p in group[1::2]) if not top else min(p.price for p in group[1::2])
    if change(max(tests), min(tests)) > 3 or any(
        (1 if top else -1) * change(p.price, tests[i]) > -5 for i, p in enumerate(group[1::2])
    ):
        return dict(state="no_pattern")
    facts = dict(neckline=neck, swings=[asdict(p) for p in group])
    for i in range(group[-1].index + width, len(bars)):
        close = bars[i].close
        if close < neck if top else close > neck:
            return dict(
                state="broken_down" if top else "broken_out",
                **facts,
                event=_cross(bars, i, neck, "down" if top else "up"),
            )
        if close > max(tests) if top else close < min(tests):
            return dict(state="invalidated", **facts)
    return dict(state="forming", **facts)
