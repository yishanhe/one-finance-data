"""Daily evidence paired with completed NYSE weeks at each historical cutoff."""

from __future__ import annotations

from statistics import fmean
from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import PriceBar
from onefinance.indicators.bases import BASE_RULES, scan_base
from onefinance.indicators.structure import change, pivots
from onefinance.indicators.weekly import weekly_bars

CONFLUENCE = (
    "trend-alignment",
    "trend-conflict",
    "weekly-base-daily-breakout",
    "weekly-uptrend-daily-pullback",
    "multi-timeframe-compression",
    "multi-timeframe-rs",
    "support-confluence",
    "resistance-confluence",
)


def _trend(rows: list[PriceBar]) -> str:
    fast = fmean(b.close for b in rows[-10:])
    slow = fmean(b.close for b in rows[-30:])
    return (
        "up"
        if rows[-1].close > fast > slow
        else "down"
        if rows[-1].close < fast < slow
        else "mixed"
    )


def _evaluate(
    name: str, daily: list[PriceBar], weeks: list[PriceBar], ref: list[PriceBar], width: int
) -> dict[str, Any]:
    required = {
        "weekly-base-daily-breakout": 25,
        "multi-timeframe-compression": 20,
        "multi-timeframe-rs": 14,
        "support-confluence": 2 * width + 1,
        "resistance-confluence": 2 * width + 1,
    }.get(name, 30)
    if len(weeks) < required:
        return dict(state="insufficient_data", required_weeks=required)
    last = daily[-1]
    evidence: dict[str, Any] = {}
    if name in ("trend-alignment", "trend-conflict", "weekly-uptrend-daily-pullback"):
        d, w = _trend(daily), _trend(weeks)
        evidence.update(daily=d, weekly=w)
        if name == "weekly-uptrend-daily-pullback":
            ma = fmean(b.close for b in daily[-20:])
            match = w == "up" and last.low <= ma < last.close and last.close < daily[-2].close
            evidence.update(
                sma20=ma, low=last.low, close=last.close, previous_close=daily[-2].close
            )
        else:
            match = "mixed" not in (d, w) and ((d == w) == (name == "trend-alignment"))
    elif name == "weekly-base-daily-breakout":
        prior = weeks[:-1] if weeks[-1].date == last.date else weeks
        if len(prior) < 25:
            return dict(state="insufficient_data", required_prior_weeks=25)
        base = scan_base(prior, BASE_RULES["flat-base"])
        pivot = base.get("pivot_price")
        match = (
            pivot is not None
            and base["state"] == "consolidating"
            and daily[-2].close <= pivot < last.close
        )
        evidence.update(date=last.date, base=base, close=last.close, previous_close=daily[-2].close)
    elif name == "multi-timeframe-compression":
        for key, rows in (("daily", daily), ("weekly", weeks)):
            ranges = [b.high - b.low for b in rows[-20:]]
            baseline = fmean(ranges[:-5])
            if not baseline:
                return dict(state="insufficient_data", reason="zero_range")
            evidence[key] = fmean(ranges[-5:]) / baseline
        match = max(evidence.values()) <= 0.75
    elif name == "multi-timeframe-rs":
        prices = {b.date: b.close for b in ref}
        for key, rows, n in (("daily", daily, 20), ("weekly", weeks, 13)):
            first, end = rows[-n - 1], rows[-1]
            if first.date not in prices or end.date not in prices:
                return dict(state="insufficient_data", reason="unaligned_benchmark")
            evidence[key] = change(end.close / prices[end.date], first.close / prices[first.date])
        match = min(evidence.values()) > 0 or max(evidence.values()) < 0
    else:
        support = name == "support-confluence"
        found: dict[str, dict[str, Any] | None] = {}
        for key, rows in (("daily", daily), ("weekly", weeks)):
            points = [
                p
                for p in pivots(rows, width)
                if p.kind == ("low" if support else "high")
                and (p.price < last.close if support else p.price > last.close)
            ]
            if not points:
                found[key] = None
                continue
            point = min(points, key=lambda p: abs(p.price - last.close))
            found[key] = dict(date=point.date, price=point.price, confirmed_on=point.confirmed_on)
        daily_pivot, weekly_pivot = found["daily"], found["weekly"]
        if daily_pivot is None or weekly_pivot is None:
            return dict(
                state="no_pattern",
                diagnostics=dict(
                    daily_pivot=daily_pivot,
                    weekly_pivot=weekly_pivot,
                    close=last.close,
                ),
            )
        evidence.update(daily=daily_pivot, weekly=weekly_pivot)
        evidence["distance_pct"] = abs(change(daily_pivot["price"], weekly_pivot["price"]))
        match = evidence["distance_pct"] <= 1
    return dict(state="matched" if match else "no_pattern", **evidence)


def scan_confluence(
    daily: list[PriceBar], ref: list[PriceBar], names: list[str], width: int
) -> dict[str, Any]:
    try:
        weeks = weekly_bars(daily, 60)
    except InsufficientDataError:
        return {n: dict(state="insufficient_data", reason="no_complete_week") for n in names}
    return {
        n: dict(**_evaluate(n, daily, weeks, ref, width), weekly_as_of=weeks[-1].date)
        for n in names
    }
