"""Caller-supplied membership, with separate effective and disclosure dates."""

from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import BeforeValidator, Field, ValidationError, field_validator, model_validator

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel, Symbol

Label = Annotated[str, Field(min_length=1)]


def _calendar_day(value: Any) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value)
    raise ValueError("Use a YYYY-MM-DD calendar date.")


Day = Annotated[date, BeforeValidator(_calendar_day)]


class Settlement(FinanceModel):
    """Documented final proceeds per old share on the supplied price basis."""

    source: Label
    known_from: Day
    settled_on: Day
    currency: Literal["USD"]
    cash_per_share: float = Field(strict=True, ge=0, allow_inf_nan=False)
    successor: Symbol | None = None
    successor_exchange: Label | None = None
    conversion_ratio: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_exchange(self) -> Self:
        stock = (self.successor, self.successor_exchange, self.conversion_ratio)
        if any(stock) and not all(stock):
            raise ValueError("Supply successor, successor_exchange and conversion_ratio together.")
        return self


class Interval(FinanceModel):
    issuer_id: Label
    symbol: Symbol
    cik: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    exchange: Label | None = None
    sector: Label | None = None
    industry: Label | None = None
    effective_from: Day
    known_from: Day
    effective_to: Day | None = None
    known_to: Day | None = None
    exit_reason: Literal["removed", "ticker_change", "exchange_change", "delisted"] | None = None
    settlement: Settlement | None = None

    @field_validator("symbol", mode="before")
    @classmethod
    def uppercase(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        exit_fields = (self.effective_to, self.known_to, self.exit_reason)
        if any(exit_fields) and not all(exit_fields):
            raise ValueError("Supply effective_to, known_to and exit_reason together.")
        if self.effective_to and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must follow effective_from.")
        if terms := self.settlement:
            if self.exit_reason not in ("ticker_change", "delisted"):
                raise ValueError("Settlement requires a ticker change or delisting.")
            assert self.effective_to and self.known_to
            if terms.settled_on < self.effective_to or terms.known_from < self.known_to:
                raise ValueError("Settlement cannot precede the exit or its disclosure.")
            if terms.successor == self.symbol:
                raise ValueError("The successor must be a different listing.")
            if self.exit_reason == "ticker_change" and not terms.successor:
                raise ValueError("A ticker change requires successor shares.")
        return self

    def active(self, effective: date, known_at: date) -> bool:
        return (
            self.effective_from <= effective
            and self.known_from <= known_at
            and (
                self.effective_to is None
                or effective < self.effective_to
                or (self.known_to is not None and known_at < self.known_to)
            )
        )


class Membership(FinanceModel):
    source: Label
    coverage_start: Day
    coverage_end: Day
    coverage: Literal["complete", "partial"] = "partial"
    intervals: list[Interval] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_history(self) -> Self:
        if self.coverage_end < self.coverage_start:
            raise ValueError("coverage_end precedes coverage_start.")
        owners: dict[str, str] = {}
        previous: dict[str, Interval] = {}
        for row in sorted(self.intervals, key=lambda r: r.effective_from):
            if owners.setdefault(row.symbol, row.issuer_id) != row.issuer_id:
                raise ValueError("A ticker cannot identify multiple issuers.")
            prior = previous.get(row.issuer_id)
            if prior and (
                prior.effective_to is None
                or prior.effective_to > row.effective_from
                or prior.known_to is None
                or prior.known_to > max(row.known_from, row.effective_from)
            ):
                raise ValueError("Overlapping issuer intervals or ambiguous announcement dates.")
            previous[row.issuer_id] = row
        starts = {(r.symbol, r.issuer_id, r.effective_from): r for r in self.intervals}
        for row in self.intervals:
            if row.exit_reason == "exchange_change":
                assert row.effective_to
                following = starts.get((row.symbol, row.issuer_id, row.effective_to))
                if not (
                    row.exchange
                    and following
                    and following.exchange
                    and following.exchange != row.exchange
                ):
                    raise ValueError("Supply consecutive venues for the same ticker and issuer.")
            if row.exit_reason == "ticker_change" and row.settlement:
                if (row.settlement.successor, row.issuer_id, row.effective_to) not in starts:
                    raise ValueError("A rename must match the next listing of the same issuer.")
        return self

    @classmethod
    def parse(cls, value: dict[str, Any]) -> Self:
        try:
            return cls.model_validate(value)
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            path = ".".join(map(str, ("membership", *error["loc"])))
            raise InvalidArgumentError(f"{path}: {error['msg']}") from exc

    def members_on(self, effective: date, known_at: date) -> dict[str, Interval]:
        if not self.coverage_start <= effective <= self.coverage_end:
            raise InvalidArgumentError(f"Membership coverage does not include {effective}.")
        return {r.symbol: r for r in self.intervals if r.active(effective, known_at)}

    def history(self, known_at: date) -> dict[str, Any]:
        """Omit changes not yet announced, including future exits of current members."""
        result = self.model_dump(exclude={"intervals"})
        result["known_at"] = known_at
        result["intervals"] = [
            row.model_dump(
                exclude={"effective_to", "known_to", "exit_reason", "settlement"}
                if row.known_to and row.known_to > known_at
                else {"settlement"}
                if row.settlement and row.settlement.known_from > known_at
                else set(),
                exclude_none=True,
            )
            for row in self.intervals
            if row.known_from <= known_at
        ]
        return result
