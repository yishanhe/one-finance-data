"""Trailing daily consolidations. All windows count completed sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import change, volume_ratio


@dataclass(frozen=True)
class BaseRule:
    min_sessions: int
    max_sessions: int
    max_depth_pct: float | None
    min_pole_sessions: int = 0
    max_pole_sessions: int = 0
    min_gain_pct: float = 0
    max_retracement_pct: float | None = None
    bearish: bool = False


BASE_RULES = {
    "flat-base": BaseRule(25, 50, 15),
    "bear-flag": BaseRule(5, 25, None, 1, 20, 25, 50, bearish=True),
    "bull-flag": BaseRule(5, 25, None, 1, 20, 25, 50),
    "high-tight-flag": BaseRule(5, 20, 25, 20, 40, 100),
}


def _pole(bars: list[PriceBar], peak: int, rule: BaseRule) -> dict[str, Any] | None:
    """Measure the signed move to the closing extreme anchoring the flag."""
    start = max(0, peak - rule.max_pole_sessions)
    end = peak - rule.min_pole_sessions
    if end < start:
        return None
    sign = -1 if rule.bearish else 1
    base = min(range(start, end + 1), key=lambda i: sign * bars[i].close)
    top = bars[peak]
    if any(sign * b.close > sign * top.close for b in bars[base:peak]):
        return None
    gain = change(top.close, bars[base].close)
    if sign * gain < rule.min_gain_pct:
        return None
    return dict(
        start=bars[base].date,
        end=top.date,
        start_close=bars[base].close,
        end_close=top.close,
        gain_pct=gain,
        sessions=peak - base,
    )


def _setup(
    bars: list[PriceBar], rule: BaseRule, tally: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    # Prefer the longest valid trailing range so short subranges don't
    # repeatedly replace an established pivot.
    def fail(gate: str) -> None:
        if tally is not None:
            tally[gate] = tally.get(gate, 0) + 1

    for length in range(min(rule.max_sessions, len(bars)), rule.min_sessions - 1, -1):
        window = bars[-length:]
        high = max(b.high for b in window)
        low = min(b.low for b in window)
        depth = -change(low, high)
        if tally is not None:
            tally["windows_tested"] = tally.get("windows_tested", 0) + 1
            if tally.get("min_depth_pct") is None or depth < tally["min_depth_pct"]:
                tally["min_depth_pct"] = depth
        if rule.max_depth_pct is not None and depth > rule.max_depth_pct:
            fail("failed_depth")
            continue
        pole = None
        retracement = None
        if rule.min_pole_sessions:
            peak = len(bars) - length
            sign = -1 if rule.bearish else 1
            if any(sign * b.close > sign * window[0].close for b in window[1:]):
                fail("failed_flag_below_peak")
                continue
            pole = _pole(bars, peak, rule)
            if pole is None:
                fail("failed_pole")
                continue
            if tally is not None and (
                tally.get("best_pole_gain_pct") is None
                or abs(pole["gain_pct"]) > abs(tally["best_pole_gain_pct"])
            ):
                tally["best_pole_gain_pct"] = pole["gain_pct"]
            extreme = (
                max(b.high for b in window[1:]) if rule.bearish else min(b.low for b in window[1:])
            )
            retracement = (
                100 * (pole["end_close"] - extreme) / (pole["end_close"] - pole["start_close"])
            )
            if tally is not None and (
                tally.get("min_retracement_pct") is None
                or retracement < tally["min_retracement_pct"]
            ):
                tally["min_retracement_pct"] = retracement
            if rule.max_retracement_pct is not None and retracement > rule.max_retracement_pct:
                fail("failed_retracement")
                continue
        half = length // 2
        if pole is None:
            early, late = window[:half], window[-half:]
            # Require overlap in both directions to exclude one-way moves.
            if (
                high == low
                or min(b.low for b in late) > max(b.high for b in early)
                or max(b.high for b in late) < min(b.low for b in early)
            ):
                fail("failed_overlap")
                continue
        return dict(
            start=window[0].date,
            end=window[-1].date,
            sessions=length,
            pivot_price=low if rule.bearish else high,
            high=high,
            low=low,
            depth_pct=depth,
            pole=pole,
            retracement_pct=retracement,
            late_to_early_volume=volume_ratio(window[-half:], window[:half]),
        )
    return None


def scan_base(bars: list[PriceBar], rule: BaseRule) -> dict[str, Any]:
    """Test today's close against yesterday's setup before extending the range."""
    required = rule.min_sessions + rule.min_pole_sessions
    if len(bars) < required:
        return dict(state="insufficient_data", required_bars=required)
    prior = _setup(bars[:-1], rule)
    latest = bars[-1]
    if prior and not prior["low"] <= latest.close <= prior["high"]:
        up = latest.close > prior["high"]
        return dict(
            **prior,
            state="broken_out" if up != rule.bearish else "invalidated",
            direction="up" if up else "down",
            event=dict(
                date=latest.date,
                close=latest.close,
                volume_to_prior_20=volume_ratio([latest], bars[-21:-1])
                if len(bars) >= 21
                else None,
            ),
        )
    tally: dict[str, Any] = {}
    current = _setup(bars, rule, tally)
    if current is None:
        return dict(state="no_pattern", diagnostics=tally)
    return dict(**current, state="consolidating", event=None)
