"""Observed versions of the next scheduled earnings date, without eventual actuals."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError, model_validator

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import EarningsCalendarEntry, FinanceModel, Symbol

_ET = ZoneInfo("America/New_York")


class EarningsVersion(FinanceModel):
    symbol: Symbol
    known_at: AwareDatetime
    report_date: date | None
    confirmation: Literal["estimated", "confirmed", "unknown", "conflict", "unavailable"]
    source: str | None = Field(default=None, min_length=1)
    fetched_at: AwareDatetime | None = None
    changes: list[str] = []

    @model_validator(mode="after")
    def valid_schedule(self) -> EarningsVersion:
        if self.fetched_at and self.fetched_at > self.known_at:
            raise ValueError("The capture precedes the observation.")
        scheduled = self.confirmation not in ("unavailable", "conflict")
        if scheduled != (self.report_date is not None):
            raise ValueError(
                "A scheduled date is required except for unavailable or conflicting evidence."
            )
        if self.report_date and (
            not self.source or self.report_date < self.known_at.astimezone(_ET).date()
        ):
            raise ValueError("Supply a source and a current or future next report date.")
        return self


def record_schedule(
    versions: list[EarningsVersion],
    symbol: str,
    observed: datetime,
    entry: EarningsCalendarEntry | None,
    conflict: bool,
) -> None:
    """Carry forward each transition, including data gaps. Never backdate a cached date."""
    prior = next((v for v in reversed(versions) if v.symbol == symbol), None)
    if conflict:
        flag = "conflict"
    elif (
        not entry
        or entry.report_date < observed.astimezone(_ET).date()
        or not entry.fetched_at.tzinfo
        or entry.fetched_at > observed
    ):
        flag = "unavailable"
    else:
        flag = (
            "unknown"
            if entry.date_is_estimate is None
            else "estimated"
            if entry.date_is_estimate
            else "confirmed"
        )
    available = flag not in ("conflict", "unavailable")
    current = EarningsVersion(
        symbol=symbol,
        known_at=observed,
        report_date=entry.report_date if entry and available else None,
        confirmation=flag,
        source=entry.source if entry else None,
        fetched_at=entry.fetched_at if entry and available else None,
    )
    changes = []
    if prior is None:
        changes.append("first_observed")
    else:
        for field in ("report_date", "confirmation", "source"):
            if getattr(current, field) != getattr(prior, field):
                changes.append(field)
    if changes:
        versions.append(current.model_copy(update={"changes": changes}))


class ScheduleHistory:
    def __init__(self, rows: list[dict[str, Any]]):
        try:
            records = TypeAdapter(list[EarningsVersion]).validate_python(rows)
        except ValidationError as exc:
            raise InvalidArgumentError(
                "Supply symbol, aware known_at, report_date, confirmation and source."
            ) from exc
        self.history: dict[str, list[EarningsVersion]] = {}
        for v in records:
            self.history.setdefault(v.symbol, []).append(v)
        for versions in self.history.values():
            versions.sort(key=lambda v: v.known_at)
            if len({v.known_at for v in versions}) != len(versions):
                raise InvalidArgumentError("Supply one schedule per symbol and known_at.")
        self.unknown: set[str] = set()
        self.sources: set[str] = set()

    def check(self, symbol: str, day: date, days: int) -> tuple[dict[str, Any], bool | None]:
        cutoff = datetime.combine(day, time(16), _ET)
        versions = self.history.get(symbol, [])
        i = bisect_right(versions, cutoff, key=lambda v: v.known_at)
        if i == 0:
            evidence = dict(report_date=None, reason="not_observed")
        else:
            row = versions[i - 1]
            evidence = row.model_dump(mode="json")
            if row.source:
                self.sources.add(row.source)
            if row.report_date and row.report_date >= day:
                return evidence, (row.report_date - day).days > days
            if row.report_date:
                evidence.update(
                    reason="expired", expired_date=evidence["report_date"], report_date=None
                )
            else:
                evidence["reason"] = row.confirmation
        self.unknown.add(symbol)
        return evidence, None
