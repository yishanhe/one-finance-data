"""Complete US exchange weeks, labelled with the actual final session."""

from datetime import date, timedelta

from onefinance.cache.manager import _calendar_covers, _is_trading_day
from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import PriceBar
from onefinance.indicators.continuation import completed_weeks

WEEK_COUNT = 260


def week_end(cutoff: date) -> date:
    """Find the last complete week, allowing for a Friday exchange closure."""
    monday = cutoff - timedelta(days=cutoff.weekday())
    for offset in (0, 7):
        friday = monday + timedelta(days=4 - offset)
        if not _calendar_covers(friday - timedelta(days=4), friday):
            raise InsufficientDataError("Weekly scans require NYSE calendar coverage.")
        for i in range(5):
            day = friday - timedelta(days=i)
            if _is_trading_day(day):
                if day <= cutoff:
                    return day
                break
    raise InsufficientDataError("No completed trading week.")


def weekly_bars(bars: list[PriceBar], count: int) -> list[PriceBar]:
    """Keep volume unknown if even one contributing session lacks it."""
    if not _calendar_covers(bars[0].date, bars[-1].date):
        raise InsufficientDataError("Weekly scans require NYSE calendar coverage.")
    result = []
    for week in reversed(completed_weeks(bars, count)):
        result.append(
            week[-1].model_copy(
                update=dict(
                    open=week[0].open,
                    high=max(b.high for b in week),
                    low=min(b.low for b in week),
                    volume=sum(b.volume for b in week) if all(b.volume for b in week) else 0,
                    fetched_at=min(b.fetched_at for b in week),
                    source=week[-1].source if len({b.source for b in week}) == 1 else "mixed",
                )
            )
        )
    if not result:
        raise InsufficientDataError("No complete NYSE week in the price history.")
    return result
