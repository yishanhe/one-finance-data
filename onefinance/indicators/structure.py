"""Daily price structure computed on chronological, contiguous OHLCV bars."""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass
from statistics import fmean
from typing import Any, Literal

from onefinance.core.models import PriceBar
from onefinance.indicators.core import _ema_series, _sma, _true_range, _wilder_smooth


def change(value: float, base: float) -> float:
    return (value - base) * 100 / base


def volume_ratio(recent: list[PriceBar], baseline: list[PriceBar]) -> float | None:
    if not recent or not baseline or any(b.volume == 0 for b in recent + baseline):
        return None
    return fmean(b.volume for b in recent) / fmean(b.volume for b in baseline)


@dataclass(frozen=True)
class Pivot:
    index: int
    date: datetime.date
    confirmed_on: datetime.date
    kind: Literal["high", "low"]
    price: float


def pivots(bars: list[PriceBar], width: int) -> list[Pivot]:
    """Strict extrema on both sides. Outside bars give no ordered swing."""
    found = []
    for i in range(width, len(bars) - width):
        b = bars[i]
        neighbors = bars[i - width : i] + bars[i + 1 : i + width + 1]
        high = all(b.high > other.high for other in neighbors)
        low = all(b.low < other.low for other in neighbors)
        if high != low:
            found.append(
                Pivot(
                    i,
                    b.date,
                    bars[i + width].date,
                    "high" if high else "low",
                    b.high if high else b.low,
                )
            )
    return found


def open_gaps(bars: list[PriceBar]) -> list[dict[str, Any]]:
    gaps = []
    for i in range(1, len(bars)):
        prev, bar = bars[i - 1 : i + 1]
        if bar.low > prev.high and min(b.low for b in bars[i:]) > prev.high:
            gaps.append(dict(date=bar.date, direction="up", lower=prev.high, upper=bar.low))
        if bar.high < prev.low and max(b.high for b in bars[i:]) < prev.low:
            gaps.append(dict(date=bar.date, direction="down", lower=bar.high, upper=prev.low))
    return gaps


def tightness_pct(bars: list[PriceBar]) -> dict[str, float | None]:
    return {
        str(n): change(max(b.high for b in bars[-n:]), min(b.low for b in bars[-n:]))
        if len(bars) >= n
        else None
        for n in (5, 10)
    }


def prior_channels(bars: list[PriceBar]) -> dict[str, Any]:
    """Compare the settled close with the previous N sessions' high and low."""
    channels: dict[str, dict[str, float] | None] = {}
    for n in (20, 55):
        window = bars[-n - 1 : -1]
        if len(window) < n:
            channels[str(n)] = None
            continue
        high = max(b.high for b in window)
        low = min(b.low for b in window)
        channels[str(n)] = dict(
            high=high,
            low=low,
            undercut_reclaimed=bars[-1].low < low < bars[-1].close,
            from_high_pct=change(bars[-1].close, high),
            from_low_pct=change(bars[-1].close, low),
        )
    return channels


def recent_patterns(bars: list[PriceBar]) -> dict[str, Any]:
    """Evaluate each close against only the bars available at that session."""
    channels = []
    engulfing = []
    for i in range(max(1, len(bars) - 20), len(bars)):
        prev, bar = bars[i - 1], bars[i]
        bullish = prev.close < prev.open and bar.close > bar.open
        bearish = prev.close > prev.open and bar.close < bar.open
        if (bullish and bar.open <= prev.close and bar.close >= prev.open) or (
            bearish and bar.open >= prev.close and bar.close <= prev.open
        ):
            engulfing.append(dict(date=bar.date, direction="bullish" if bullish else "bearish"))
        for window in (20, 55):
            if i < window:
                continue
            prior = bars[i - window : i]
            high = max(b.high for b in prior)
            low = min(b.low for b in prior)
            if low <= bar.close <= high:
                continue
            up = bar.close > high
            level = high if up else low
            channels.append(
                dict(
                    date=bar.date,
                    window=window,
                    direction="up" if up else "down",
                    level=level,
                    close=bar.close,
                    distance_pct=change(bar.close, level),
                    volume_to_prior_20=volume_ratio([bar], bars[i - 20 : i]),
                )
            )
    return dict(
        channel_breaks=channels,
        body_engulfing=engulfing,
        sessions_evaluated={str(n): max(0, min(20, len(bars) - n)) for n in (1, 20, 55)},
    )


def trend(bars: list[PriceBar]) -> dict[str, float | None]:
    closes = [b.close for b in bars]
    ma200 = _sma(closes, 200)
    prior = _sma(closes[:-20], 200)
    year = bars[-252:]
    high = max(b.high for b in year) if len(year) == 252 else None
    low = min(b.low for b in year) if len(year) == 252 else None
    averages = {f"ma{n}": _sma(closes, n) for n in (20, 50, 150)}
    averages["ma200"] = ma200
    for span in (21, 50):
        seed = _sma(closes[:span], span)
        averages[f"ema{span}"] = _ema_series([seed, *closes[span:]], span)[-1] if seed else None
    prior50 = _sma(closes[:-5], 50)
    ma50 = averages["ma50"]
    distances = {
        f"from_{name}_pct": change(closes[-1], value) if value else None
        for name, value in averages.items()
    }
    return dict(
        close=closes[-1],
        **averages,
        **distances,
        ma50_change_5_pct=change(ma50, prior50) if ma50 and prior50 else None,
        ma200_change_20_pct=change(ma200, prior) if ma200 and prior else None,
        high_252=high,
        low_252=low,
        from_high_pct=change(closes[-1], high) if high else None,
        from_low_pct=change(closes[-1], low) if low else None,
    )


def relative_strength(bars: list[PriceBar], benchmark: list[PriceBar]) -> dict[str, Any]:
    prices = {b.date: b.close for b in benchmark}
    ratios = [b.close / prices[b.date] if b.date in prices else None for b in bars]
    latest = ratios[-1]
    changes = {}
    excess: dict[str, float | None] = {}
    for n in (63, 126, 252):
        prior = ratios[-n - 1] if len(ratios) > n else None
        if latest and prior:
            start = bars[-n - 1]
            excess[str(n)] = change(bars[-1].close, start.close) - change(
                prices[bars[-1].date], prices[start.date]
            )
        else:
            excess[str(n)] = None
        changes[str(n)] = change(latest, prior) if latest and prior else None
    window = ratios[-252:]
    complete = len(window) == 252 and all(r is not None for r in window)
    return dict(
        ratio=latest,
        ratio_change_pct=changes,
        excess_return_pp=excess,
        new_252_high=latest > max(r for r in window[:-1] if r is not None)
        if latest and complete
        else None,
        line=[dict(date=b.date, ratio=r) for b, r in zip(bars[-252:], window, strict=True)],
    )


def pocket_pivot_volume(bars: list[PriceBar]) -> dict[str, Any]:
    """Volume condition alone, without judging the surrounding base."""
    maximum = None
    if len(bars) >= 12:
        down = [
            b.volume for a, b in zip(bars[-12:-2], bars[-11:-1], strict=True) if b.close < a.close
        ]
        if down and all(down):
            maximum = max(down)
    latest = bars[-1]
    passed = None
    if maximum and latest.volume:
        passed = latest.close > bars[-2].close and latest.volume > maximum
    return dict(prior_10_max_down_volume=maximum, passed=passed)


def candle_geometry(bar: PriceBar) -> dict[str, float | None]:
    span = bar.high - bar.low
    return {
        name: size * 100 / span if span else None
        for name, size in (
            ("body_pct", abs(bar.close - bar.open)),
            ("upper_wick_pct", bar.high - max(bar.open, bar.close)),
            ("lower_wick_pct", min(bar.open, bar.close) - bar.low),
        )
    }


def structure(bars: list[PriceBar], benchmark: list[PriceBar], width: int) -> dict[str, Any]:
    latest = bars[-1]
    prev = bars[-2] if len(bars) >= 2 else None
    true_ranges = _true_range(
        [b.high for b in bars], [b.low for b in bars], [b.close for b in bars]
    )
    atr = _wilder_smooth(true_ranges, 14)
    up_down = None
    if len(bars) >= 51 and all(b.volume for b in bars[-50:]):
        pairs = list(zip(bars[-51:-1], bars[-50:], strict=True))
        down = sum(b.volume for a, b in pairs if b.close < a.close)
        if down:
            up_down = sum(b.volume for a, b in pairs if b.close > a.close) / down
    return dict(
        trend=trend(bars),
        pocket_pivot_volume=pocket_pivot_volume(bars),
        avg_dollar_volume_20=fmean(b.close * b.volume for b in bars[-20:])
        if len(bars) >= 20 and all(b.volume for b in bars[-20:])
        else None,
        session=dict(
            **candle_geometry(latest),
            open_gap_pct=change(latest.open, prev.close) if prev else None,
            close_change_pct=change(latest.close, prev.close) if prev else None,
            close_location_pct=100 * (latest.close - latest.low) / (latest.high - latest.low)
            if latest.high > latest.low
            else None,
        ),
        atr14_pct=100 * atr / latest.close if atr is not None else None,
        tightness_pct=tightness_pct(bars),
        prior_channels=prior_channels(bars),
        recent_patterns=recent_patterns(bars),
        volume_to_prior_mean={
            str(n): volume_ratio([latest], bars[-n - 1 : -1]) if len(bars) > n else None
            for n in (5, 20, 50)
        },
        adr20_pct=fmean(change(b.high, b.low) for b in bars[-20:]) if len(bars) >= 20 else None,
        up_down_volume_50=up_down,
        volume_5_to_prior_50=volume_ratio(bars[-5:], bars[-55:-5]) if len(bars) >= 55 else None,
        relative_strength=relative_strength(bars, benchmark),
        pivots=[asdict(p) for p in pivots(bars, width)],
        open_gaps=open_gaps(bars),
    )
