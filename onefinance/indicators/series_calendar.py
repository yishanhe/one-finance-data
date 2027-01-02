"""Local session boundaries for daily indicator history only."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from onefinance._clock import get_clock
from onefinance.cache.manager import completed_sessions, expected_sessions, uses_nyse_calendar
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import daily_window

# A suffix can plan the fetch. Confirm the returned symbol, exchange and
# timezone on every Yahoo bar before using the schedule for signal detection.
_LISTINGS = {
    "T": ("JPX", "XTKS"),
    "HK": ("HKG", "XHKG"),
    "SS": ("SHH", "XSHG"),
    "L": ("LSE", "XLON"),
    "TO": ("TOR", "XTSE"),
    "DE": ("GER", "XETR"),
    "AX": ("ASX", "XASX"),
    "KS": ("KSC", "XKRX"),
    "PA": ("PAR", "XPAR"),
    "TW": ("TAI", "XTAI"),
}


# The regular close precedes the closing auction on these venues. Allow
# for the scheduled auction or close extension, including on shortened days.
_AUCTION_MINUTES = {"XHKG": 10, "XLON": 10, "XTSE": 10, "XETR": 10, "XASX": 11, "XPAR": 10}


def _exchange(symbol: str) -> tuple[str, Any] | None:
    if "." not in symbol or symbol.startswith("^"):
        return None
    listing = _LISTINGS.get(symbol.rsplit(".", 1)[1])
    if not listing:
        return None
    import exchange_calendars as xc  # type: ignore[import-untyped]

    exchange, code = listing
    return exchange, xc.get_calendar(code)


def indicator_dates(
    symbol: str,
    start: str | date | None,
    end: str | date | None,
    days: int = 180,
    sessions: int | None = None,
) -> tuple[date, date]:
    """Select the input window separately for each listing, including dry runs."""
    try:
        cutoff = date.fromisoformat(end) if isinstance(end, str) else end
        first = date.fromisoformat(start) if isinstance(start, str) else start
        listing = _exchange(symbol)
        if listing is None and not uses_nyse_calendar(symbol):
            if sessions:
                raise InvalidArgumentError(
                    "Use explicit dates or a calendar-day range for this listing."
                )
            today = get_clock().now().date()
            last = cutoff or today
            if last > today:
                raise InvalidArgumentError("End cannot be in the future.")
            default = last - timedelta(days=days)
        elif listing is None:
            if sessions:
                dates = completed_sessions(sessions + 1)
                return dates[0], dates[-1]
            default, last = daily_window(cutoff.isoformat() if cutoff else None, days)
        else:
            _, cal = listing
            now = get_clock().now()
            today = now.astimezone(cal.tz).date()
            last = cutoff or today
            if last > today:
                raise InvalidArgumentError("End cannot be in the future.")
            if cal.first_session.date() <= last <= cal.last_session.date():
                closes = cal.closes.loc[: last.isoformat()]
                closed = closes[
                    closes <= now - timedelta(minutes=_AUCTION_MINUTES.get(cal.name, 0))
                ]
                if len(closed) <= (sessions or 0):
                    raise InvalidArgumentError("Insufficient completed exchange sessions.")
                last = closed.index[-1].date()
                if sessions:
                    return closed.index[-1 - sessions].date(), last
            elif sessions:
                raise InvalidArgumentError("Session range outside the exchange calendar.")
            default = last - timedelta(days=days)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use supported ISO dates for start and end.") from exc
    if first and first > last:
        raise InvalidArgumentError("Start cannot follow the last completed session.")
    return first or default, last


def series_sessions(
    symbol: str, bars: list[PriceBar], start: date, end: date
) -> tuple[str | None, list[date] | None, dict[date, datetime]]:
    """Return the calendar, completed dates and local exchange close instants."""
    listing = _exchange(symbol)
    if listing:
        exchange, cal = listing
        if (
            cal.first_session.date() <= start <= end <= cal.last_session.date()
            and bars
            and all(
                bar.source == "yfinance"
                and bar.provider_symbol == symbol
                and bar.exchange == exchange
                and bar.exchange_timezone == str(cal.tz)
                for bar in bars
            )
        ):
            now = get_clock().now()
            auction = timedelta(minutes=_AUCTION_MINUTES.get(cal.name, 0))
            closes = {
                day.date(): instant.to_pydatetime() + auction
                for day, instant in cal.closes.loc[start.isoformat() : end.isoformat()].items()
                if instant + auction <= now
            }
            return cal.name, list(closes), closes
    elif uses_nyse_calendar(symbol) and all(
        b.exchange_timezone in (None, "America/New_York") for b in bars
    ):
        dates = expected_sessions(symbol, start, end)
        if dates is not None:
            return "NYSE", dates, {}
    return None, None, {}


def local_coverage(
    meta: dict[str, Any], name: str | None, sessions: list[date] | None, bars: list[PriceBar]
) -> None:
    """Replace the generic US coverage checks with this listing's evidence."""
    days = {b.date for b in bars}
    missing = [d for d in sessions or [] if d not in days]
    leading = [d.isoformat() for d in missing if d < bars[0].date]
    gaps = [d.isoformat() for d in missing if bars[0].date < d < bars[-1].date]
    trailing = [d.isoformat() for d in missing if d > bars[-1].date]
    flags = [
        flag
        for flag in meta["comparison_issues"]
        if flag not in ("unknown_calendar", "incomplete_or_unexpected_sessions", "unsettled_bars")
    ]
    if sessions is None:
        flags.append("unknown_calendar")
    elif missing:
        flags.append("incomplete_or_unexpected_sessions")
    meta.update(
        session_calendar=name,
        closing_buffer_minutes=_AUCTION_MINUTES.get(name, 0) if name else None,
        expected_last_session=sessions[-1].isoformat() if sessions else None,
        last_bar_final=True if name else None,
        missing_leading_sessions=leading if name else None,
        missing_sessions=gaps if name else None,
        missing_trailing_sessions=trailing if name else None,
        stale=bool(trailing) if name else None,
        unsettled_bars=[],
        comparison_issues=flags,
        data_quality=("partial" if missing else "complete") if name else "unknown",
    )
