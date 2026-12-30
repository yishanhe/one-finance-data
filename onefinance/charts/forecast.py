"""Per-symbol, same-time forecast of remaining regular-session volume."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import exp, isfinite, log
from statistics import fmean, median, pstdev, quantiles
from zoneinfo import ZoneInfo

from onefinance.core.models import PriceBar

_ET = ZoneInfo("America/New_York")
_HOUR = timedelta(hours=1)
_STEP = timedelta(minutes=5)
_FULL = timedelta(minutes=390)
TRAIN_SESSIONS = 60
_CALIBRATE = 60


@dataclass(frozen=True)
class Projection:
    total: int
    lower: int | None
    upper: int | None
    calibration_sessions: int
    recent_volume: int


@dataclass(frozen=True)
class _Observation:
    base: float
    cumulative: float
    recent: float
    final: int


def _predict(history: list[_Observation], base: float, cumulative: float, recent: float) -> int:
    """Log ridge with standardized columns and unit penalty, as in backtest_volume.py."""
    y = [log((r.final - r.cumulative) / r.base) for r in history]
    xs = [log(r.cumulative / r.base) for r in history]
    zs = [log(r.recent / r.base) for r in history]
    # At the one-hour mark the two features coincide. Use a single column.
    x_mean, z_mean = fmean(xs), fmean(zs)
    sx, sz = pstdev(xs), pstdev(zs) if xs != zs else 0.0
    x = [(v - x_mean) / sx if sx > 1e-9 else 0.0 for v in xs]
    z = [(v - z_mean) / sz if sz > 1e-9 else 0.0 for v in zs]

    def dot(a: list[float], b: list[float]) -> float:
        return sum(u * v for u, v in zip(a, b, strict=True))

    # Solve (X'X + I) beta = X'y for the two columns. The intercept is unpenalized.
    xx, zz, xz = dot(x, x) + 1, dot(z, z) + 1, dot(x, z)
    det = xx * zz - xz * xz
    mu = fmean(y)
    centered = [v - mu for v in y]
    xy, zy = dot(x, centered), dot(z, centered)
    if sx > 1e-9:
        mu += (log(cumulative / base) - x_mean) / sx * (zz * xy - xz * zy) / det
    if sz > 1e-9:
        mu += (log(recent / base) - z_mean) / sz * (xx * zy - xz * xy) / det
    return round(cumulative + base * exp(mu))


def _at(volumes: list[int], elapsed: timedelta) -> float:
    # Hourly history ends with the 30-minute closing bucket.
    n, rest = divmod(elapsed, _HOUR)
    partial = rest / min(_HOUR, _FULL - n * _HOUR)
    return sum(volumes[:n]) + (volumes[n] * partial if rest else 0.0)


def _observations(
    daily: list[PriceBar],
    hourly: list[PriceBar],
    elapsed: timedelta,
) -> list[_Observation]:
    """Calculate each historical row with its own trailing 20-session scale."""
    grouped: dict[date, list[tuple[datetime, int]]] = defaultdict(list)
    for bar in hourly:
        if bar.symbol != daily[-1].symbol or not bar.timestamp or bar.timestamp.utcoffset() is None:
            continue
        stamp = bar.timestamp.astimezone(_ET)
        if stamp.date() == bar.date and bar.source == daily[-1].source:
            grouped[bar.date].append((stamp, bar.volume))
    rows = []
    units = 1.0
    for i in range(len(daily) - 1, 19, -1):
        day = daily[i]
        parts = sorted(grouped.get(day.date, []))
        if len(parts) == 7 and day.volume and day.source == daily[-1].source:
            start = datetime.combine(day.date, time(9, 30), tzinfo=_ET)
            volumes = [v for _, v in parts]
            baseline = [r.volume for r in daily[i - 20 : i]]
            if all(baseline) and all(
                v > 0 and ts == start + j * _HOUR for j, (ts, v) in enumerate(parts)
            ):
                total = sum(volumes) * units
                cumulative = _at(volumes, elapsed) * units
                recent = cumulative - _at(volumes, elapsed - _HOUR) * units
                # A reset in the source feed can double count cumulative volume.
                if total <= day.volume and 0 < recent <= cumulative < day.volume:
                    rows.append(_Observation(median(baseline), cumulative, recent, day.volume))
        # Yahoo hourly volume before a split uses pre-split share units.
        if day.split_ratio not in (0, 1, None):
            if day.source != "yfinance" or day.split_adjusted is not True:
                break
            units *= day.split_ratio or 1
        if len(rows) == TRAIN_SESSIONS + _CALIBRATE:
            break
    return rows[::-1]


def recent_volume(
    bars: list[PriceBar], current: PriceBar, start: datetime, elapsed: timedelta
) -> int | None:
    """Require a contiguous hour of closed five-minute bars ending at the last boundary."""
    stop = start + (elapsed // _STEP) * _STEP
    parts = sorted(
        (b.timestamp.astimezone(_ET), b.volume)
        for b in bars
        if b.symbol == current.symbol
        and b.date == current.date
        and b.source == current.source
        and b.timestamp
        and b.timestamp.utcoffset() is not None
        and stop - _HOUR <= b.timestamp < stop
    )
    if len(parts) != 12 or any(
        v <= 0 or ts != stop - _HOUR + i * _STEP for i, (ts, v) in enumerate(parts)
    ):
        return None
    total = sum(v for _, v in parts)
    return total if total <= current.volume else None


def project(
    daily: list[PriceBar],
    hourly: list[PriceBar],
    elapsed: timedelta,
    cumulative: int,
    recent: int,
) -> Projection | None:
    """Predict with the last 60 usable sessions. Calibrate on earlier rolling fits."""
    if (
        not _HOUR <= elapsed < _FULL
        or not 0 < recent <= cumulative
        or len(daily) < TRAIN_SESSIONS + 20
    ):
        return None
    baseline = [r.volume for r in daily[-20:]]
    if not all(baseline):
        return None
    rows = _observations(daily, hourly, elapsed)
    if len(rows) < TRAIN_SESSIONS:
        return None
    try:
        total = _predict(rows[-TRAIN_SESSIONS:], median(baseline), cumulative, recent)
        errors = []
        for i in range(TRAIN_SESSIONS, len(rows)):
            test = rows[i]
            fitted = _predict(rows[i - TRAIN_SESSIONS : i], test.base, test.cumulative, test.recent)
            errors.append(test.final / fitted)
    except (OverflowError, ValueError):
        return None
    low = high = None
    if len(errors) >= 20 and all(isfinite(x) for x in errors):
        deciles = quantiles(errors, n=10, method="inclusive")
        low = max(cumulative, round(total * deciles[0]))
        high = max(cumulative, round(total * deciles[-1]))
    return Projection(total, low, high, len(errors), recent)
