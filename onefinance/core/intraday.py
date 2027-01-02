"""Backwards pages of regular-session intraday prices, aligned to the XNYS bell."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import uses_nyse_calendar
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries, _listing_matches

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")
_STEPS = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1)}
_YAHOO_DAYS = {"15m": 60, "1h": 730}


class IntradayBar(PriceBar):
    end_utc: datetime
    complete_at_fetch: bool
    revision: str


@dataclass(frozen=True)
class Window:
    interval: str
    provider: str
    slots: dict[datetime, datetime]
    next_before: str | None
    history_floor: date | None
    reasons: list[str]

    @property
    def fetch_dates(self) -> tuple[date, date] | None:
        if not self.slots:
            return None
        return next(iter(self.slots)).date(), next(reversed(self.slots)).date()


def market_date() -> date:
    return get_clock().now().astimezone(_ET).date()


def plan_window(
    symbol: str,
    start: date,
    end: date,
    interval: str,
    provider: str | None,
    before: str | datetime | None,
    limit: int | None,
) -> Window:
    """Select expected starts, including gaps. A page cursor never depends on a data row."""
    import exchange_calendars as xc  # type: ignore[import-untyped]

    if provider is None:
        provider = "yfinance"
    if interval not in _STEPS or provider not in {"yfinance", "twelve_data"}:
        raise InvalidArgumentError(
            "Use 15m or 1h with yfinance or twelve_data for intraday series."
        )
    if not uses_nyse_calendar(symbol):
        raise InvalidArgumentError("Intraday series require a US regular-session listing.")
    limit = 200 if limit is None else limit
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise InvalidArgumentError("Intraday limit must be an integer from 1 to 1000.")
    now = get_clock().now().astimezone(UTC)
    today = now.astimezone(_ET).date()
    if start > end or end > today:
        raise InvalidArgumentError("Require start <= end <= today in New York.")
    try:
        cutoff = datetime.fromisoformat(before) if isinstance(before, str) else before
    except ValueError as exc:
        raise InvalidArgumentError("before must be an ISO timestamp with an offset.") from exc
    if cutoff is not None and (not isinstance(cutoff, datetime) or cutoff.utcoffset() is None):
        raise InvalidArgumentError("before requires a timestamp with an explicit offset.")
    reasons = []
    floor = None
    if provider == "yfinance":
        # Yahoo checks the midnight start of the request against a rolling lookback.
        floor = (now - timedelta(days=_YAHOO_DAYS[interval])).astimezone(_ET).date() + timedelta(
            days=1
        )
        if start < floor:
            reasons.append("provider_history_limit")
            start = floor
    cal = xc.get_calendar("XNYS")
    if start < cal.first_session.date() or end > cal.last_session.date():
        raise InvalidArgumentError("Dates outside the supported XNYS calendar.")
    slots: dict[datetime, datetime] = {}
    step = _STEPS[interval]
    # Walk scheduled starts backwards. The final hour can be shorter than 60 minutes.
    schedule = cal.schedule.loc[start.isoformat() : end.isoformat()]
    for session in schedule.iloc[::-1].itertuples():
        opening = session.open.to_pydatetime()
        close = session.close.to_pydatetime()
        minutes = int((close - opening).total_seconds() // 60)
        for offset in reversed(range(0, minutes, int(step.total_seconds() // 60))):
            stamp = opening + timedelta(minutes=offset)
            if stamp > now or (cutoff is not None and stamp >= cutoff):
                continue
            if len(slots) == limit:
                cursor = next(reversed(slots)).isoformat()
                reasons.append("page_limit")
                return Window(
                    interval, provider, dict(reversed(slots.items())), cursor, floor, reasons
                )
            slots[stamp] = min(stamp + step, close)

    return Window(interval, provider, dict(reversed(slots.items())), None, floor, reasons)


def intraday_series(
    client: OneFinanceClient,
    symbol: str,
    start: date,
    end: date,
    window: Window,
    *,
    ttl: int | None,
    no_cache: bool,
) -> PriceSeries:
    dates = window.fetch_dates
    rows: dict[datetime, PriceBar] = {}
    if dates:
        first, last = dates
        bars = client.get_price_history(
            symbol,
            first,
            last,
            interval=window.interval,
            provider=window.provider,
            ttl=60 if ttl is None and last == market_date() else ttl,
            no_cache=no_cache,
        )
        for bar in bars:
            if (
                bar.source != window.provider
                or bar.symbol != symbol
                or _listing_matches(bar) is not True
                or bar.exchange_timezone != _ET.key
                or bar.timestamp is None
                or bar.timestamp.utcoffset() is None
                or bar.fetched_at.utcoffset() is None
            ):
                raise InsufficientDataError(
                    "Cannot verify intraday listing, timestamp or exchange timezone."
                )
            stamp = bar.timestamp.astimezone(UTC)
            if stamp not in window.slots:
                continue
            if stamp in rows:
                raise InsufficientDataError(f"Duplicate intraday bar at {stamp.isoformat()}.")
            stop = window.slots[stamp]
            # A new observation of identical prices must retain the same revision.
            content = bar.model_dump(mode="json", exclude={"timestamp", "fetched_at"})
            content.update(interval=window.interval, timestamp=stamp.isoformat())
            revision = hashlib.sha256(
                json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            rows[stamp] = IntradayBar(
                **{**bar.model_dump(), "timestamp": stamp, "date": stamp.astimezone(_ET).date()},
                end_utc=stop,
                complete_at_fetch=bar.fetched_at >= stop,
                revision=revision,
            )
    missing = [s.isoformat() for s in window.slots if s not in rows]
    ordered = [rows[s] for s in window.slots if s in rows]
    provisional = [s.isoformat() for s, b in rows.items() if b.fetched_at < window.slots[s]]
    partial = missing or provisional or "provider_history_limit" in window.reasons
    return PriceSeries(
        symbol=symbol,
        start=start,
        end=end,
        bars=ordered,
        metadata=dict(
            interval=window.interval,
            source=window.provider,
            session_calendar="XNYS",
            start=start.isoformat(),
            end=end.isoformat(),
            history_start=window.history_floor.isoformat() if window.history_floor else None,
            page_start_utc=next(iter(window.slots)).isoformat() if window.slots else None,
            page_end_utc=next(reversed(window.slots.values())).isoformat()
            if window.slots
            else None,
            next_before=window.next_before,
            truncation_reasons=window.reasons,
            bars=len(rows),
            expected_bars=len(window.slots),
            missing_starts_utc=missing,
            provisional_starts_utc=provisional,
            data_quality="partial" if partial else "complete" if rows else "empty",
        ),
    )
