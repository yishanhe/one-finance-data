"""Daily pullbacks, moving-average events and range compression."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from onefinance.cache.manager import _is_trading_day
from onefinance.core.models import PriceBar
from onefinance.indicators.core import _bollinger_bands, _ema_series, _true_range, _wilder_smooth
from onefinance.indicators.formations import breakout
from onefinance.indicators.structure import change, volume_ratio

PULLBACKS = ("ema-pullback", "ma50-bounce", "ma-reclaim", "volume-dry-up", "first-pullback")
TREND_EVENTS = ("power-trend", "ma-cross")
COMPRESSION = (
    "nr4",
    "nr7",
    "inside-day",
    "inside-week",
    "bb-squeeze",
    "ttm-squeeze",
    "atr-contraction",
    "volatility-expansion",
)


def _ema(closes: list[float], span: int) -> list[float]:
    return _ema_series([sum(closes[:span]) / span, *closes[span:]], span)


def _mean(closes: list[float], span: int, ago: int = 0) -> float:
    end = len(closes) - ago
    return sum(closes[end - span : end]) / span


def _signal(matched: bool, **facts: Any) -> dict[str, Any]:
    return dict(state="matched" if matched else "no_pattern", **facts)


def _inside(current: list[PriceBar], prior: list[PriceBar]) -> dict[str, Any]:
    high = max(b.high for b in current)
    low = min(b.low for b in current)
    prev_high = max(b.high for b in prior)
    prev_low = min(b.low for b in prior)
    return _signal(
        high < prev_high and low > prev_low,
        end=current[-1].date,
        prior_end=prior[-1].date,
        high=high,
        low=low,
        prior_high=prev_high,
        prior_low=prev_low,
    )


def completed_weeks(bars: list[PriceBar], count: int) -> list[list[PriceBar]]:
    by_date = {b.date: b for b in bars[-(count + 1) * 5 :]}
    last = bars[-1].date
    monday = last - timedelta(days=last.weekday())
    weeks = []
    for offset in range(0, (count + 1) * 7, 7):
        days = [monday + timedelta(days=i - offset) for i in range(5)]
        sessions = [d for d in days if _is_trading_day(d)]
        if not sessions or sessions[-1] > last:
            continue
        if any(d not in by_date for d in sessions):
            break
        weeks.append([by_date[d] for d in sessions])
        if len(weeks) == count:
            break
    return weeks


def _inside_week(bars: list[PriceBar]) -> dict[str, Any]:
    weeks = completed_weeks(bars, 2)
    if len(weeks) == 2:
        return _inside(weeks[0], weeks[1])
    return dict(state="insufficient_data", required_weeks=2)


def _pullback(name: str, bars: list[PriceBar], closes: list[float]) -> dict[str, Any]:
    last = bars[-1]
    if name == "first-pullback":
        setup = breakout(bars)
        retest = setup.get("retest")
        ratio = None
        if retest and retest["date"] == last.date:
            trigger = next(b for b in bars if b.date == setup["breakout"]["date"])
            ratio = volume_ratio([last], [trigger])
            if ratio is None:
                return dict(state="insufficient_data", reason="missing_volume")
        return _signal(
            ratio is not None and ratio < 1,
            date=last.date,
            volume_to_breakout=ratio,
            pivot_price=setup.get("pivot_price"),
            breakout=setup.get("breakout"),
            retest=retest,
        )
    if name == "volume-dry-up":
        ratio = volume_ratio(bars[-5:], bars[-25:-5])
        if ratio is None:
            return dict(state="insufficient_data", reason="missing_volume")
        move = change(last.close, closes[-6])
        return _signal(move < 0 and ratio < 0.75, change_5_pct=move, volume_5_to_prior_20=ratio)
    if name == "ema-pullback":
        touched = []
        emas = {}
        for span, line in [(10, _ema(closes, 10)), (21, _ema(closes, 21))]:
            rising = line[-1] > line[-6]
            prior_above = closes[-2] > line[-2]
            emas[f"ema{span}"] = dict(
                value=line[-1], rising=rising, previous_close_above=prior_above
            )
            if rising and prior_above and last.low <= line[-1] < last.close:
                touched.append(span)
        return _signal(
            bool(touched), ema_periods=touched, emas=emas, low=last.low, close=last.close
        )
    ma50 = _mean(closes, 50)
    if name == "ma-cross":
        ma200 = _mean(closes, 200)
        prior = _mean(closes, 50, 1) - _mean(closes, 200, 1)
        state = "no_pattern"
        if prior <= 0 and ma50 > ma200:
            state = "golden_cross"
        elif prior >= 0 and ma50 < ma200:
            state = "death_cross"
        return dict(state=state, ma50=ma50, ma200=ma200, previous_spread=prior)
    if name == "ma50-bounce":
        held = sum(bars[-1 - i].low > _mean(closes, 50, i) for i in range(1, 11))
        return _signal(
            held == 10 and last.low <= ma50 < last.close,
            ma50=ma50,
            prior_10_above=held == 10,
            prior_10_above_count=held,
            low=last.low,
            close=last.close,
        )
    ema21 = _ema(closes, 21)
    if name == "power-trend":
        rising = ma50 > _mean(closes, 50, 5)
        streak = 0
        for ago in range(len(closes) - 54):
            prior_ma = _mean(closes, 50, ago)
            if not closes[-1 - ago] > ema21[-1 - ago] > prior_ma > _mean(closes, 50, ago + 5):
                break
            streak += 1
        return _signal(
            streak > 0,
            sessions=streak,
            close=last.close,
            ema21=ema21[-1],
            ma50=ma50,
            ma50_rising=rising,
        )
    levels = {
        "ema21": ema21[-2:],
        "ma50": [_mean(closes, 50, 1), ma50],
        "ma200": [_mean(closes, 200, 1), _mean(closes, 200)],
    }
    reclaimed = [
        key for key, (prev, now) in levels.items() if closes[-2] <= prev and last.close > now
    ]
    return _signal(
        bool(reclaimed),
        reclaimed=reclaimed,
        close=last.close,
        previous_close=closes[-2],
        levels={key: dict(previous=prev, current=now) for key, (prev, now) in levels.items()},
    )


def _bandwidth(closes: list[float]) -> float:
    bands = _bollinger_bands(closes)
    assert bands is not None
    upper, lower = bands
    return 200 * (upper - lower) / (upper + lower)


def _compression(
    name: str, bars: list[PriceBar], closes: list[float], tr: list[float]
) -> dict[str, Any]:
    if name == "inside-week":
        return _inside_week(bars)
    if name == "inside-day":
        return _inside(bars[-1:], bars[-2:-1])
    if name in ("nr4", "nr7"):
        n = int(name[-1])
        ranges = [b.high - b.low for b in bars[-n:]]
        return _signal(
            ranges[-1] < min(ranges[:-1]), daily_range=ranges[-1], previous_min=min(ranges[:-1])
        )
    if name == "bb-squeeze":
        width = _bandwidth(closes)
        prior = [_bandwidth(closes[-i - 20 : -i]) for i in range(1, 127)]
        percentile = 100 * sum(w <= width for w in prior) / len(prior)
        return _signal(percentile <= 10, bandwidth_pct=width, percentile=percentile)
    if name == "ttm-squeeze":
        bands = _bollinger_bands(closes)
        atr = _wilder_smooth(tr, 20)
        assert bands is not None and atr is not None
        center = _ema(closes, 20)[-1]
        upper, lower = center + 1.5 * atr, center - 1.5 * atr
        return _signal(
            bands[0] < upper and bands[1] > lower,
            bb_upper=bands[0],
            bb_lower=bands[1],
            kc_upper=upper,
            kc_lower=lower,
        )
    sample = tr[:-1] if name == "volatility-expansion" else tr
    fast = _wilder_smooth(sample, 5)
    slow = _wilder_smooth(sample, 20)
    assert fast is not None and slow is not None
    if slow == 0:
        return dict(state="insufficient_data", reason="zero_atr")
    if name == "volatility-expansion":
        return _signal(
            fast / slow <= 0.8 and tr[-1] >= 1.5 * slow,
            prior_atr_ratio=fast / slow,
            true_range_to_prior_atr=tr[-1] / slow,
        )
    return _signal(fast / slow <= 0.8, atr5=fast, atr20=slow, ratio=fast / slow)


_REQUIRED = {
    "ema-pullback": 26,
    "ma50-bounce": 60,
    "ma-reclaim": 201,
    "volume-dry-up": 25,
    "first-pullback": 22,
    "power-trend": 55,
    "ma-cross": 201,
    "nr4": 4,
    "nr7": 7,
    "inside-day": 2,
    "inside-week": 1,
    "bb-squeeze": 146,
    "ttm-squeeze": 21,
    "atr-contraction": 21,
    "volatility-expansion": 22,
}


def scan_continuation(
    bars: list[PriceBar], selected: list[str], *, weekly: bool = False
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    closes = [b.close for b in bars]
    tr = _true_range([b.high for b in bars], [b.low for b in bars], closes)
    for name in selected:
        if name not in _REQUIRED:
            continue
        if weekly and name == "inside-week":
            results[name] = (
                _inside(bars[-1:], bars[-2:-1])
                if len(bars) >= 2
                else dict(state="insufficient_data", required_weeks=2)
            )
            continue
        needed = _REQUIRED[name]
        if len(bars) < needed:
            results[name] = dict(state="insufficient_data", required_bars=needed)
        elif name in COMPRESSION:
            results[name] = _compression(name, bars, closes, tr)
        else:
            results[name] = _pullback(name, bars, closes)
    return results
