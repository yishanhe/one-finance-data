"""Daily tests of fixed levels, confirmed horizontal zones and unfilled gaps."""

from __future__ import annotations

from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import change, open_gaps, pivots, volume_ratio

HORIZONTAL = ("support-bounce", "resistance-rejection", "sr-flip")
LEVELS = (*HORIZONTAL, "breakdown", "breakdown-retest", "gap-fill", "gap-support")
Result = dict[str, Any]


def _horizontal(bars: list[PriceBar], width: int, level: float | None, name: str) -> Result:
    # A level must be known before the retest. Use the second pivot's
    # confirmation date as the earliest possible breakout date.
    prior = bars[:-1]
    today = bars[-1]
    required = 3 if name == "sr-flip" else 2
    if level is None:
        required = max(required, 3 * width + 3)
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    candidates: list[tuple[float, int, str, list[int]]] = []
    if level is not None:
        candidates = [(level, 1, kind, []) for kind in ("low", "high")]
    else:
        swings = pivots(prior, width)
        for i, p in enumerate(swings):
            touches = [
                q.index
                for q in swings[: i + 1]
                if q.kind == p.kind and abs(change(q.price, p.price)) <= 1
            ]
            if len(touches) >= 2:
                candidates.append((p.price, p.index + width, p.kind, touches))
    for price, known, kind, indices in reversed(candidates):
        flip = name == "sr-flip"
        support = (kind == "low") != flip
        if not flip and support != (name == "support-bounce"):
            continue
        if support:
            if not (prior[-1].close > price and today.low <= price * 1.01 and today.close > price):
                continue
        elif not (prior[-1].close < price and today.high >= price * 0.99 and today.close < price):
            continue
        evidence: Result = dict(
            level=price,
            touches=[bars[j].date for j in indices],
            close=today.close,
            low=today.low,
            high=today.high,
        )
        if flip:
            sign = 1 if support else -1
            cross = next(
                (
                    j
                    for j in range(len(prior) - 1, max(known, len(prior) - 20) - 1, -1)
                    if sign * (prior[j - 1].close - price) <= 0 < sign * (prior[j].close - price)
                ),
                None,
            )
            if cross is None:
                continue
            evidence["crossed_on"] = prior[cross].date
        return dict(state="held_support" if support else "rejected_resistance", **evidence)
    return dict(state="no_pattern")


def _breakdown(bars: list[PriceBar], level: float | None, retest: bool) -> Result:
    start = 20 if level is None else 1
    required = start + 1 + int(retest)
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    event: Result = {}
    expires = 0
    for i in range(start, len(bars)):
        b = bars[i]
        if i >= expires:
            support = level if level is not None else min(x.low for x in bars[i - 20 : i])
            if b.close < support <= bars[i - 1].close:
                event = dict(
                    state="broken_down",
                    level=support,
                    breakdown_date=b.date,
                    breakdown_close=b.close,
                    volume_to_prior_20=volume_ratio([b], bars[i - 20 : i]) if i >= 20 else None,
                    retest_date=None,
                )
                expires = i + 21
            else:
                event = {}
        elif b.close >= event["level"]:
            event.update(state="invalidated", recovered_on=b.date)
            expires = i + 1
        elif b.high >= event["level"] and event["retest_date"] is None:
            event.update(state="retested", retest_date=b.date)
    if not event or (retest and event["retest_date"] != bars[-1].date):
        return dict(state="no_pattern")
    return event


def _gaps(bars: list[PriceBar], support: bool) -> Result:
    if len(bars) < 3:
        return dict(state="insufficient_data", required_bars=3)
    today = bars[-1]
    events = []
    for gap in open_gaps(bars[:-1]):
        up = gap["direction"] == "up"
        lo, hi = gap["lower"], gap["upper"]
        if support:
            if up and lo < today.low <= hi and today.close > hi and bars[-2].close >= hi:
                events.append(dict(**gap, state="held_support"))
            continue
        if today.low <= lo if up else today.high >= hi:
            events.append(dict(**gap, state="filled"))
        elif today.low < hi if up else today.high > lo:
            intervening = [b for b in bars[:-1] if b.date > gap["date"]]
            if not any((b.low < hi if up else b.high > lo) for b in intervening):
                events.append(dict(**gap, state="partial"))
    if not events:
        return dict(state="no_pattern")
    return dict(state=events[-1]["state"], events=events, close=today.close)


def scan_levels(
    bars: list[PriceBar], selected: list[str], width: int, level: float | None
) -> dict[str, Result]:
    results = {}
    for name in selected:
        if name in HORIZONTAL:
            results[name] = _horizontal(bars, width, level, name)
        elif name in ("breakdown", "breakdown-retest"):
            results[name] = _breakdown(bars, level, name == "breakdown-retest")
        elif name in ("gap-fill", "gap-support"):
            results[name] = _gaps(bars, name == "gap-support")
        elif name == "level-hold":
            assert level is not None
            sign = 1 if bars[-1].close > level else -1
            count = 0
            for b in reversed(bars):
                if sign * (b.close - level) <= 0:
                    break
                count += 1
            state = "above" if sign > 0 else "below"
            results[name] = dict(
                state="insufficient_data"
                if len(bars) < 3
                else state
                if count >= 3
                else "no_pattern",
                level=level,
                sessions=count,
                close=bars[-1].close,
            )
    return results
