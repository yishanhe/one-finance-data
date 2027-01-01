"""Watchlist events with separate market context, dates and provider observations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime

from onefinance._clock import get_clock
from onefinance.core._symbols import normalize_symbol
from onefinance.core.earnings_versions import EarningsVersion, record_schedule
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import (
    CorporateAction,
    EarningsCalendarEntry,
    EconomicEvent,
    FinanceModel,
    IpoCalendarEntry,
    Quote,
    SplitCalendarEntry,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")
type Observation = (
    EarningsCalendarEntry
    | EconomicEvent
    | IpoCalendarEntry
    | SplitCalendarEntry
    | CorporateAction
    | Quote
)
type Row = dict[str, Any]


class Catalyst(FinanceModel):
    kind: Literal["earnings", "macro", "ipo", "split", "dividend"]
    symbol: str | None
    event_date: date
    event_time: str | None = None
    timezone: str | None = None
    timing: str | None = None
    confirmation: Literal["estimated", "confirmed", "unknown"] = "unknown"
    details: Row
    source: str
    fetched_at: AwareDatetime
    revisions: list[Row] = []


class CatalystCalendar(FinanceModel):
    symbols: list[str]
    start: date
    end: date
    country: str | None
    observed_at: AwareDatetime
    compared_at: AwareDatetime | None
    earnings_versions: list[EarningsVersion] = []
    past: list[Catalyst]
    today: list[Catalyst]
    upcoming: list[Catalyst]
    withdrawn: list[Catalyst]
    coverage: dict[str, Row]
    fetched_at: AwareDatetime | None

    def metadata(self) -> Row:
        sources = {s for feed in self.coverage.values() for s in feed["sources"]}
        return dict(
            sources=sorted(sources),
            partial=any(
                feed["status"] in {"unavailable", "empty", "conflict"}
                for feed in self.coverage.values()
            ),
            rows=sum(
                len(group) for group in (self.past, self.today, self.upcoming, self.withdrawn)
            ),
        )


def _event(row: Observation) -> Catalyst:
    details = row.model_dump(
        mode="json", exclude_none=True, exclude={"symbol", "source", "fetched_at"}
    )
    common: Row = dict(
        symbol=getattr(row, "symbol", None), source=row.source, fetched_at=row.fetched_at
    )
    if isinstance(row, EarningsCalendarEntry):
        flag = row.date_is_estimate
        details.pop("report_date")
        return Catalyst(
            **common,
            kind="earnings",
            event_date=row.report_date,
            timing=row.time_of_day,
            timezone=_ET.key if row.time_of_day else None,
            confirmation="unknown" if flag is None else "estimated" if flag else "confirmed",
            details=details,
        )
    if isinstance(row, EconomicEvent):
        day, clock = row.event_date, row.event_time
        zone = None
        # Only Yahoo's adapter explicitly converts an aware timestamp to UTC.
        if clock and row.source == "yfinance":
            details["timezone"] = "UTC"
            instant = datetime.combine(day, time.fromisoformat(clock), UTC).astimezone(_ET)
            day, clock, zone = instant.date(), instant.strftime("%H:%M"), _ET.key
        changes = []
        if row.previous_revised is not None:
            changes.append(
                dict(
                    field="previous",
                    before=row.previous_original,
                    after=row.previous_revised,
                    basis="provider",
                )
            )
        return Catalyst(
            **common,
            kind="macro",
            event_date=day,
            event_time=clock,
            timezone=zone,
            details=details,
            revisions=changes,
        )
    if isinstance(row, IpoCalendarEntry):
        details.pop("ipo_date")
        return Catalyst(**common, kind="ipo", event_date=row.ipo_date, details=details)
    if isinstance(row, SplitCalendarEntry):
        details.pop("split_date")
        return Catalyst(**common, kind="split", event_date=row.split_date, details=details)
    if isinstance(row, Quote):
        assert row.ex_dividend_date is not None
        return Catalyst(
            **common,
            kind="dividend",
            event_date=row.ex_dividend_date,
            details={"basis": "quote_ex_date"},
        )
    details.pop("date")
    return Catalyst(**common, kind=row.action_type, event_date=row.date, details=details)


def _key(e: Catalyst) -> tuple[Any, ...]:
    d = e.details
    if e.kind == "earnings":
        fiscal = d if d.get("quarter") else d.get("timing_evidence", {})
        if isinstance(fiscal, dict) and fiscal.get("year") and fiscal.get("quarter"):
            return e.kind, e.symbol, e.source, fiscal["year"], fiscal["quarter"]
    return (
        e.kind,
        e.symbol,
        e.source,
        e.event_date,
        d.get("event"),
        d.get("country"),
        d.get("reference_period"),
        d.get("company") if e.kind == "ipo" else None,
    )


def _origin(event: Catalyst, evidence: str | None) -> tuple[str, datetime]:
    if evidence and evidence in event.details:
        row = event.details[evidence]
        if evidence == "timing_evidence" or row.get("date_is_estimate") is not None:
            entry = EarningsCalendarEntry.model_validate(row)
            return entry.source, entry.fetched_at
    return event.source, event.fetched_at


def _compare(events: list[Catalyst], prior: CatalystCalendar) -> None:
    old = prior.past + prior.today + prior.upcoming + prior.withdrawn
    before = {_key(e): e for e in old}
    old_counts = Counter(_key(e) for e in old)
    counts = Counter(_key(e) for e in events)
    for index, current in enumerate(events):
        key = _key(current)
        if counts[key] != 1 or old_counts[key] != 1:
            continue
        previous = before[key]
        changes = list(current.revisions)
        for field in (
            "event_date",
            "event_time",
            "timing",
            "confirmation",
            "eps_estimate",
            "revenue_estimate",
            "status",
            "estimate",
            "actual",
            "amount",
            "split_ratio",
            "price",
        ):
            evidence = {"timing": "timing_evidence", "confirmation": "next_earnings"}.get(field)
            old_source, old_time = _origin(previous, evidence)
            source, observed = _origin(current, evidence)
            if old_source != source or observed <= old_time:
                continue
            a = getattr(previous, field, previous.details.get(field))
            b = getattr(current, field, current.details.get(field))
            if a is not None and b is not None and a != b:
                changes.append(
                    dict(
                        field=field,
                        before=a,
                        after=b,
                        basis="observation",
                        source=source,
                        previous_fetched_at=old_time,
                    )
                )
        events[index] = current.model_copy(update={"revisions": changes})


def _merge_next(
    events: list[Catalyst], item: EarningsCalendarEntry, feed: Row, today: date
) -> None:
    """A dated next report can confirm a calendar row, never a different date."""
    reports = [e for e in events if e.kind == "earnings" and e.symbol == item.symbol]
    matches = [e for e in reports if e.event_date == item.report_date]
    extra = _event(item)
    feed["matched"] = 1
    if len(matches) != 1:
        if any(e.event_date >= today for e in reports):
            feed["status"] = "conflict"
        events.append(extra)
        return
    original = matches[0]
    flag = original.confirmation if extra.confirmation == "unknown" else extra.confirmation
    if (
        "unknown" not in (original.confirmation, extra.confirmation)
        and original.confirmation != extra.confirmation
    ):
        feed["status"] = "conflict"
        flag = "unknown"
    timing = original.timing or extra.timing
    if original.timing and extra.timing and original.timing != extra.timing:
        feed["status"] = "conflict"
        timing = None
    details = dict(original.details, next_earnings=item.model_dump(mode="json", exclude_none=True))
    if not original.timing and extra.timing:
        details["timing_evidence"] = details["next_earnings"]
    events[events.index(original)] = original.model_copy(
        update=dict(
            confirmation=flag, timing=timing, timezone=_ET.key if timing else None, details=details
        )
    )


def build_calendar(
    client: OneFinanceClient,
    symbols: list[str],
    start: date | str | None,
    end: date | str | None,
    country: str | None,
    previous: Row | None,
    no_cache: bool,
) -> CatalystCalendar:
    now = get_clock().now()
    today = now.astimezone(_ET).date()
    if not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols):
        raise InvalidArgumentError("Supply a list of tickers.")
    names = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
    if not 1 <= len(names) <= 25:
        raise InvalidArgumentError("Supply 1–25 distinct tickers.")
    if country is not None:
        if not isinstance(country, str):
            raise InvalidArgumentError("Use a two-letter country code.")
        country = country.upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise InvalidArgumentError("Use a two-letter country code.")
    try:
        first = date.fromisoformat(str(start)) if start is not None else today
        last = date.fromisoformat(str(end)) if end is not None else first + timedelta(days=7)
        macro_end = last + timedelta(days=1)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use YYYY-MM-DD calendar dates.") from exc
    if not 0 <= (last - first).days < 31:
        raise InvalidArgumentError("Use a window of 1–31 calendar days inclusive.")
    prior = None
    if previous is not None:
        try:
            prior = CatalystCalendar.model_validate(previous)
            previous_times: dict[str, datetime] = {}
            for version in prior.earnings_versions:
                if (
                    version.symbol not in names
                    or version.known_at > prior.observed_at
                    or (
                        version.symbol in previous_times
                        and version.known_at <= previous_times[version.symbol]
                    )
                ):
                    raise ValueError("Inconsistent schedule history")
                previous_times[version.symbol] = version.known_at
            for old in prior.today + prior.past + prior.upcoming + prior.withdrawn:
                hash(_key(old))
                for field in ("next_earnings", "timing_evidence"):
                    if field in old.details:
                        entry = EarningsCalendarEntry.model_validate(old.details[field])
                        if (
                            entry.symbol != old.symbol
                            or entry.report_date != old.event_date
                            or entry.fetched_at.tzinfo is None
                        ):
                            raise ValueError("Inconsistent earnings evidence")
        except (ValueError, TypeError) as exc:
            raise InvalidArgumentError(
                "Supply the data object from a previous catalyst calendar."
            ) from exc
        if prior.observed_at >= now or set(prior.symbols) != set(names) or prior.country != country:
            raise InvalidArgumentError("Use an earlier calendar with the same tickers and country.")

    coverage: dict[str, Row] = {}
    stamps: list[datetime] = []
    events: list[Catalyst] = []

    def fetch[T: Observation](key: str, request: Callable[[], list[T]]) -> list[T]:
        try:
            rows = request()
        except FinanceError as exc:
            coverage[key] = dict(status="unavailable", error=exc.effective_code, sources=[], rows=0)
            return []
        sources = sorted({r.source for r in rows})
        stamp = min((r.fetched_at for r in rows), default=None)
        if stamp:
            stamps.append(stamp)
        coverage[key] = dict(
            status="returned" if rows else "empty",
            sources=sources,
            fetched_at=stamp,
            rows=len(rows),
            matched=0,
        )
        return rows

    def include(key: str, row: Observation) -> None:
        event = _event(row)
        if first <= event.event_date <= last:
            events.append(event)
            coverage[key]["matched"] += 1

    for entry in fetch(
        "earnings", lambda: client.get_earnings_calendar(first, last, no_cache=no_cache)
    ):
        if entry.symbol in names:
            include("earnings", entry)
    for release in fetch(
        "macro",
        lambda: client.get_economic_calendar(first, macro_end, country=country, no_cache=no_cache),
    ):
        include("macro", release)
    for ipo in fetch("ipo", lambda: client.get_ipo_calendar(first, last, no_cache=no_cache)):
        include("ipo", ipo)
    for split in fetch(
        "splits", lambda: client.get_splits_calendar(first, last, no_cache=no_cache)
    ):
        if split.symbol in names:
            include("splits", split)

    def next_report(symbol: str) -> list[EarningsCalendarEntry]:
        return [client.get_next_earnings(symbol, no_cache=no_cache)]

    schedules: dict[str, EarningsCalendarEntry] = {}
    for name in names:
        actions = f"actions.{name}"
        for action in fetch(
            actions, partial(client.get_corporate_actions, name, no_cache=no_cache)
        ):
            if (
                not first <= action.date <= last
                or action.symbol != name
                or action.action_type not in ("split", "dividend")
            ):
                continue
            if action.action_type == "split":
                for other in events.copy():
                    if (
                        other.kind != "split"
                        or other.symbol != name
                        or other.event_date != action.date
                    ):
                        continue
                    if other.details.get("split_ratio") == action.split_ratio:
                        events.remove(other)
                    else:
                        coverage[actions]["status"] = "conflict"
            include(actions, action)
        if last < today:
            continue
        key = f"next_earnings.{name}"
        for item in fetch(key, partial(next_report, name)):
            if item.symbol != name:
                coverage[key]["status"] = "conflict"
                continue
            schedules[name] = item
            if any(
                e.kind == "earnings"
                and e.symbol == name
                and today <= e.event_date < item.report_date
                for e in events
            ):
                coverage[key]["status"] = "conflict"
            if not first <= item.report_date <= last:
                continue
            _merge_next(events, item, coverage[key], today)
            if item.date_is_estimate is None:
                matched = [
                    e
                    for e in events
                    if e.kind == "earnings"
                    and e.symbol == name
                    and e.event_date == item.report_date
                ]
                if len(matched) == 1 and matched[0].confirmation != "unknown":
                    event = matched[0]
                    schedules[name] = item.model_copy(
                        update=dict(
                            date_is_estimate=event.confirmation == "estimated",
                            source=event.source,
                            fetched_at=event.fetched_at,
                        )
                    )
    # Market-wide FMP rows have no session timing. Keep the original estimates
    # and fill only a unique same-symbol, same-day observation.
    missing = [
        e
        for e in events
        if e.kind == "earnings"
        and not e.timing
        and e.source != "yfinance"
        and not e.details.get("time_of_day")
    ]
    if missing:
        dates = [e.event_date for e in missing]
        supplement = fetch(
            "earnings_timing",
            lambda: client.get_earnings_calendar(
                min(dates), max(dates), provider="yfinance", no_cache=no_cache
            ),
        )
        for event in missing:
            timed = [
                r
                for r in supplement
                if r.time_of_day and r.symbol == event.symbol and r.report_date == event.event_date
            ]
            if len(timed) == 1:
                row = timed[0]
                coverage["earnings_timing"]["matched"] += 1
                details = dict(
                    event.details, timing_evidence=row.model_dump(mode="json", exclude_none=True)
                )
                events[events.index(event)] = event.model_copy(
                    update=dict(timing=row.time_of_day, timezone=_ET.key, details=details)
                )
            elif len(timed) > 1:
                coverage["earnings_timing"]["status"] = "conflict"
    if last >= today:
        try:
            quotes = client.get_quotes(names, provider="yfinance", no_cache=no_cache)
        except FinanceError as exc:
            quotes = [exc] * len(names)
        for symbol, q in zip(names, quotes, strict=True):
            key = f"dividend_dates.{symbol}"
            if isinstance(q, FinanceError):
                coverage[key] = dict(
                    status="unavailable", error=q.effective_code, rows=0, sources=[]
                )
                continue
            if q.symbol != symbol:
                coverage[key] = dict(
                    status="conflict", error="SYMBOL_MISMATCH", rows=0, sources=[q.source]
                )
                continue
            stamps.append(q.fetched_at)
            coverage[key] = dict(
                status="returned" if q.ex_dividend_date else "empty",
                rows=int(q.ex_dividend_date is not None),
                matched=0,
                sources=[q.source],
                fetched_at=q.fetched_at,
            )
            if q.ex_dividend_date and not any(
                e.kind == "dividend" and e.symbol == symbol and e.event_date == q.ex_dividend_date
                for e in events
            ):
                include(key, q)
    events.sort(key=lambda e: (e.event_date, e.event_time or "99", e.kind, e.symbol or ""))
    if prior:
        _compare(events, prior)
    withdrawn = [
        e for e in events if e.kind == "ipo" and "withdraw" in str(e.details.get("status")).lower()
    ]
    active = [e for e in events if e not in withdrawn]
    observed = get_clock().now()
    versions = list(prior.earnings_versions) if prior else []
    if last >= today:
        for name in names:
            feed = coverage[f"next_earnings.{name}"]
            record_schedule(
                versions, name, observed, schedules.get(name), feed["status"] == "conflict"
            )
    return CatalystCalendar(
        symbols=names,
        earnings_versions=versions,
        start=first,
        end=last,
        country=country,
        observed_at=observed,
        compared_at=prior.observed_at if prior else None,
        past=[e for e in active if e.event_date < today],
        today=[e for e in active if e.event_date == today],
        upcoming=[e for e in active if e.event_date > today],
        withdrawn=withdrawn,
        coverage=coverage,
        fetched_at=min(stamps, default=None),
    )
