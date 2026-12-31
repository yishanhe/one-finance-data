"""Daily candlestick geometry, with trend and volume as separate evidence."""

from __future__ import annotations

from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.structure import change, volume_ratio

CANDLES = (
    "engulfing",
    "hammer",
    "shooting-star",
    "morning-star",
    "evening-star",
    "outside-reversal",
    "key-reversal",
    "island-reversal",
)


def _shape(b: PriceBar) -> dict[str, Any]:
    span = b.high - b.low
    return dict(
        date=b.date,
        open=b.open,
        close=b.close,
        high=b.high,
        low=b.low,
        body_ratio=abs(b.close - b.open) / span if span else None,
        upper_ratio=(b.high - max(b.open, b.close)) / span if span else None,
        lower_ratio=(min(b.open, b.close) - b.low) / span if span else None,
    )


def _island(bars: list[PriceBar]) -> tuple[str, int]:
    for n in range(1, min(10, len(bars) - 2) + 1):
        before = bars[-n - 2]
        group = bars[-n - 1 : -1]
        if max(b.high for b in group) < min(before.low, bars[-1].low):
            return "bullish", n + 2
        if min(b.low for b in group) > max(before.high, bars[-1].high):
            return "bearish", n + 2
    return "no_pattern", 3


def _detect(bars: list[PriceBar], name: str) -> dict[str, Any]:
    n = {
        "hammer": 1,
        "shooting-star": 1,
        "morning-star": 3,
        "evening-star": 3,
        "island-reversal": 3,
        "key-reversal": 21,
    }.get(name, 2)
    if len(bars) < n:
        return dict(state="insufficient_data", required_bars=n)
    b = bars[-1]
    state = "no_pattern"
    prior_low: float | None = None
    prior_high: float | None = None
    if name in ("hammer", "shooting-star"):
        shape = _shape(b)
        body = shape["body_ratio"]
        if body is not None and 0 < body <= 0.3:
            if (
                name == "hammer"
                and shape["lower_ratio"] >= 2 * body
                and shape["upper_ratio"] <= 0.1
            ):
                state = "bullish"
            if (
                name == "shooting-star"
                and shape["upper_ratio"] >= 2 * body
                and shape["lower_ratio"] <= 0.1
            ):
                state = "bearish"
    elif name == "island-reversal":
        state, n = _island(bars)
    elif name in ("morning-star", "evening-star"):
        first, middle = bars[-3:-1]
        sign = 1 if name == "morning-star" else -1
        size = sign * (first.open - first.close)
        if (
            size > 0
            and size >= 0.5 * (first.high - first.low)
            and abs(middle.open - middle.close) <= size / 3
            and max(sign * middle.open, sign * middle.close) <= sign * first.close
            and sign * (b.close - b.open) > 0
            and sign * (b.close - (first.open + first.close) / 2) > 0
        ):
            state = "bullish" if sign == 1 else "bearish"
    else:
        prev = bars[-2]
        if name == "engulfing":
            if (
                b.open <= prev.close < prev.open <= b.close
                and b.close - b.open > prev.open - prev.close
            ):
                state = "bullish"
            elif (
                b.close <= prev.open < prev.close <= b.open
                and b.open - b.close > prev.close - prev.open
            ):
                state = "bearish"
        elif name == "outside-reversal":
            if b.low < prev.low and b.high > prev.high:
                if b.close > prev.high:
                    state = "bullish"
                elif b.close < prev.low:
                    state = "bearish"
        elif name == "key-reversal":
            prior_low = min(x.low for x in bars[-21:-1])
            prior_high = max(x.high for x in bars[-21:-1])
            if b.low < prior_low and b.close > prev.close:
                state = "bullish"
            elif b.high > prior_high and b.close < prev.close:
                state = "bearish"
            n = 1
    if state == "no_pattern":
        diagnostics: dict[str, Any]
        if name in ("hammer", "shooting-star"):
            diagnostics = dict(candle=_shape(b))
        elif name in ("morning-star", "evening-star"):
            diagnostics = dict(candles=[_shape(x) for x in bars[-3:]])
        elif name in ("engulfing", "outside-reversal"):
            diagnostics = dict(candles=[_shape(bars[-2]), _shape(b)])
        elif name == "key-reversal":
            diagnostics = dict(
                candle=_shape(b),
                previous_close=bars[-2].close,
                prior_20_low=prior_low,
                prior_20_high=prior_high,
            )
        else:
            diagnostics = dict(
                windows_tested=min(10, len(bars) - 2),
                gap_today_up=b.low > bars[-2].high,
                gap_today_down=b.high < bars[-2].low,
                close=b.close,
            )
        return dict(state=state, diagnostics=diagnostics)
    extra: dict[str, Any] = {}
    if name == "key-reversal":
        extra = dict(
            prior_20_low=prior_low,
            prior_20_high=prior_high,
            previous_close=bars[-2].close,
        )
    return dict(
        state=state,
        candles=[_shape(x) for x in bars[-n:]],
        prior_change_5_pct=change(bars[-n - 1].close, bars[-n - 6].close)
        if len(bars) >= n + 6
        else None,
        volume_to_prior_20=volume_ratio([b], bars[-21:-1]) if len(bars) >= 21 else None,
        **extra,
    )


def scan_candles(bars: list[PriceBar], selected: list[str]) -> dict[str, dict[str, Any]]:
    return {name: _detect(bars, name) for name in selected if name in CANDLES}
