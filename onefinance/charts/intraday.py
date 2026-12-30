"""Optional regular-session daily candle and a separate volume projection."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import fmean, median
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import is_market_open_now
from onefinance.charts.forecast import TRAIN_SESSIONS, project, recent_volume
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError
from onefinance.core.models import PriceBar
from onefinance.indicators.core import price_metadata

_ET = ZoneInfo("America/New_York")
_STEP = timedelta(minutes=5)


@dataclass(frozen=True)
class Snapshot:
    fetched_at: datetime
    session_close: datetime
    estimated_volume: int | None
    method: str | None
    volume_fraction: float | None
    sample_sessions: int
    estimated_rvol20: float | None = None
    volume_interval_80: tuple[int, int] | None = None
    calibration_sessions: int = 0
    recent_volume_60m: int | None = None


def _hours(day: date) -> tuple[datetime, datetime]:
    # Forecast only to the actual bell, including shortened sessions. The
    # repository's separate 16:00 settlement rule still applies to daily history.
    import exchange_calendars as xc  # type: ignore[import-untyped]

    calendar = xc.get_calendar("XNYS")
    start: datetime = calendar.session_open(day.isoformat()).to_pydatetime()
    end: datetime = calendar.session_close(day.isoformat()).to_pydatetime()
    return start.astimezone(_ET), end.astimezone(_ET)


def regular_session() -> tuple[datetime, datetime] | None:
    """Use the actual bell for the chart, while preserving the daily settlement policy."""
    if not is_market_open_now():
        return None
    now = get_clock().now().astimezone(_ET)
    start, end = _hours(now.date())
    return (start, end) if start <= now < end else None


def _fractions(
    bars: list[PriceBar], sessions: set[date], elapsed: timedelta, duration: timedelta
) -> list[float]:
    """Interpolate within the same five-minute bucket on each complete prior day."""
    grouped: dict[date, list[PriceBar]] = defaultdict(list)
    for bar in bars:
        if bar.date in sessions and bar.timestamp and bar.timestamp.utcoffset() is not None:
            grouped[bar.date].append(bar)
    samples = []
    bucket, remainder = divmod(elapsed, _STEP)
    for day, rows in grouped.items():
        start, end = _hours(day)
        if end - start != duration:
            continue
        volumes = [
            (b.timestamp.astimezone(_ET), b.volume)
            for b in rows
            if b.timestamp and start <= b.timestamp < end
        ]
        volumes.sort()
        if len(volumes) != duration // _STEP or any(
            ts != start + i * _STEP for i, (ts, _) in enumerate(volumes)
        ):
            continue
        total = sum(v for _, v in volumes)
        part = sum(v for _, v in volumes[:bucket]) + volumes[bucket][1] * (remainder / _STEP)
        if 0 < part <= total:
            samples.append(part / total)
    return samples


def snapshot(
    client: OneFinanceClient,
    history: list[PriceBar],
    session: tuple[datetime, datetime],
    provider: str | None,
    no_cache: bool,
    warnings: list[str],
) -> tuple[PriceBar | None, Snapshot | None]:
    """Keep today's OHLCV together in a fresh daily snapshot. Never project prices."""
    start, end = session
    today = start.date()
    prior = history[-1]
    if prior.date >= today:
        warnings.append("Skipping a duplicate session.")
        return None, None
    if prior.splits_after:
        warnings.append("Intraday omitted due to a split after the last close.")
        return None, None
    try:
        rows = client.get_price_history(
            prior.symbol, today, today, provider=provider, no_cache=True
        )
    except FinanceError as exc:
        warnings.append(f"Intraday OHLCV unavailable ({exc.effective_code}).")
        return None, None
    if len(rows) != 1 or rows[0].date != today or rows[0].symbol != prior.symbol:
        warnings.append("No matching daily candle for the current session.")
        return None, None
    bar = rows[0]
    fetched = bar.fetched_at.astimezone(_ET)
    if (
        not start <= fetched < end
        or not 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
        or price_metadata([prior, bar])["unsafe_split_index"] is not None
    ):
        warnings.append("Intraday candle has an invalid time, price range or split basis.")
        return None, None
    warnings.append("The last candle is provisional. Snapshot fetch time may lag trading.")
    elapsed, duration = fetched - start, end - start
    if not bar.volume or elapsed < _STEP:
        warnings.append("Volume projection requires positive volume and five minutes of trading.")
        return bar, Snapshot(fetched, end, None, None, None, 0)
    recent = history[-20:]
    dynamic = (
        duration == timedelta(minutes=390)
        and elapsed >= timedelta(hours=1)
        and len(history) >= TRAIN_SESSIONS + 20
        and bar.source == prior.source
        and bar.split_ratio in (None, 0, 1)
    )
    try:
        profile = client.get_price_history(
            prior.symbol,
            recent[0].date,
            today if dynamic else prior.date,
            interval="5m",
            provider=provider,
            no_cache=dynamic or no_cache,
        )
    except FinanceError as exc:
        warnings.append(f"Five-minute history unavailable ({exc.effective_code}).")
        profile = []
    projection = None
    if dynamic:
        pace = recent_volume(profile, bar, start, elapsed)
        if pace is not None:
            try:
                hourly = client.get_price_history(
                    prior.symbol,
                    history[-150:][0].date,
                    prior.date,
                    interval="60m",
                    provider=provider,
                    no_cache=no_cache,
                )
                projection = project(history, hourly, elapsed, bar.volume, pace)
            except FinanceError as exc:
                warnings.append(f"Hourly history unavailable ({exc.effective_code}).")
        if projection is None:
            warnings.append("Insufficient reliable hourly or recent volume. Using fallback.")
    interval = None
    fraction: float | None = None
    if projection:
        method = "remaining_pace"
        estimate = projection.total
        count = TRAIN_SESSIONS
        if projection.lower is not None and projection.upper is not None:
            interval = (projection.lower, projection.upper)
        else:
            warnings.append("Fewer than 20 rolling errors. Prediction interval omitted.")
    else:
        # Ignore intervals where a feed reset or duplicate volume could distort the curve.
        invalid = {b.date for b in profile if b.volume == 0 or b.symbol != prior.symbol}
        samples = _fractions(profile, {b.date for b in recent} - invalid, elapsed, duration)
        count = len(samples)
        if count >= 5:
            fraction = median(samples)
            method = "median_5m"
        else:
            fraction = elapsed / duration
            method = "linear"
            warnings.append("Fewer than five matching volume profiles. Using linear extrapolation.")
        estimate = round(bar.volume / fraction)
    # Use the same 20 completed daily bars as RVOL, even when only a subset
    # has usable intraday profiles. Today's partial volume never enters the base.
    baseline = [b.volume for b in recent]
    ratio = estimate / fmean(baseline) if len(baseline) == 20 and all(baseline) else None
    if ratio is None:
        warnings.append("Estimated RVOL requires 20 prior sessions with positive volume.")
    return bar, Snapshot(
        fetched,
        end,
        estimate,
        method,
        fraction,
        count,
        ratio,
        volume_interval_80=interval,
        calibration_sessions=projection.calibration_sessions if projection else 0,
        recent_volume_60m=projection.recent_volume if projection else None,
    )
