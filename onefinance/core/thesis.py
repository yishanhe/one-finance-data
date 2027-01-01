"""Compare dated snapshot observations against a caller's saved expectations."""

from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
from math import isclose
from typing import TYPE_CHECKING, Any, Literal

from pydantic import AwareDatetime, Field, FiniteFloat, ValidationError, model_validator

from onefinance._clock import get_clock
from onefinance.cache.manager import price_bar_is_settled
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.evidence import _FIELDS, Observation, SnapshotEvidence
from onefinance.core.models import Currency, FinanceModel, Symbol

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Expectation(FinanceModel):
    name: str = Field(min_length=1)
    metric: Literal[
        "close",
        "revenue",
        "operating_income",
        "net_income",
        "operating_cash_flow",
        "capital_expenditure",
    ]
    basis: Literal["session_close", "quarterly", "annual"]
    currency: Currency
    direction: Literal["at_least", "at_most"]
    target: FiniteFloat = Field(strict=True)
    invalidate: FiniteFloat = Field(strict=True)

    @model_validator(mode="after")
    def compatible(self) -> Expectation:
        if (self.metric == "close") != (self.basis == "session_close"):
            raise ValueError("Only a close uses session_close.")
        if (self.direction == "at_least" and self.invalidate > self.target) or (
            self.direction == "at_most" and self.invalidate < self.target
        ):
            raise ValueError("The invalidation boundary overlaps the target.")
        return self


class Plan(FinanceModel):
    symbol: Symbol
    session: date
    rules: list[Expectation] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique(self) -> Plan:
        if len({r.name for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate rule names.")
        return self


class Origin(FinanceModel):
    plan: Plan
    captured_at: AwareDatetime
    cutoff: AwareDatetime
    cik: str | None
    exchange: str | None
    observations: list[Observation]

    def digest(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class Assessment(FinanceModel):
    name: str
    prior: float | None
    prior_id: str | None
    latest: float | None
    evidence_id: str | None
    event: Literal["close", "filing"] | None
    available_at: datetime | None
    source: str | None
    known_at_capture: bool | None = None
    trend: Literal["up", "down", "flat"] | None = None
    relation: Literal["supports", "conflicts", "unknown"] = "unknown"
    breached: bool | None = None
    reason: str | None = None


class ThesisReview(FinanceModel):
    original: Origin
    sha256: str
    checks: list[Assessment]


def read_thesis(packet: dict[str, Any], symbol: str) -> Plan | Origin:
    """Accept a fresh plan or the original input from a prior snapshot."""
    if not isinstance(packet, dict):
        raise InvalidArgumentError("Supply a thesis object.")
    try:
        if packet.get("command") == "snapshot":
            packet = packet["data"]["thesis"]
        if "original" in packet:
            saved = ThesisReview.model_validate(packet)
            original = saved.original
            if original.digest() != saved.sha256:
                raise InvalidArgumentError("Saved thesis inputs changed.")
            plan = original.plan
            if original.cutoff.date() != plan.session or original.cutoff > original.captured_at:
                raise InvalidArgumentError("Invalid original cutoff.")
            if plan.symbol != symbol:
                raise InvalidArgumentError("Thesis symbol mismatch.")
            return original
        plan = Plan.model_validate(packet)
    except (KeyError, TypeError, ValidationError) as exc:
        raise InvalidArgumentError(
            "Supply symbol, session and distinct valid rules, or a saved thesis snapshot."
        ) from exc
    if plan.symbol != symbol:
        raise InvalidArgumentError("Thesis symbol mismatch.")
    return plan


def _latest(rows: list[Observation], rule: Expectation) -> Observation | None:
    # When a newer statement omits the requested cell, don't reuse the older amount.
    fields = next((group for group in _FIELDS.values() if rule.metric in group), ("close",))
    peers = [o for o in rows if o.basis == rule.basis and o.metric in fields]
    last = max((o.effective_date for o in peers), default=None)
    return next((o for o in peers if o.metric == rule.metric and o.effective_date == last), None)


def _issue(row: Observation | None, rule: Expectation, cutoff: datetime) -> str | None:
    if row is None:
        return "missing_observation"
    if row.issues:
        return row.issues[0]
    if (
        not row.available_at
        or not row.available_at.tzinfo
        or row.available_at > cutoff
        or row.effective_date > cutoff.date()
    ):
        return "unverified_availability"
    if row.currency != rule.currency:
        return "currency_mismatch"
    if row.metric == "close":
        if row.split_adjusted is not True or row.effective_date != cutoff.date():
            return "unverified_close"
    else:
        low, high = (75, 105) if rule.basis == "quarterly" else (350, 380)
        if (
            not row.period_start
            or not low <= (row.effective_date - row.period_start).days + 1 <= high
        ):
            return "irregular_period"
    return None


def _check_price_basis(
    client: OneFinanceClient, original: Origin, current: Observation, no_cache: bool
) -> str | None:
    """A later split or price correction can invalidate the saved nominal threshold."""
    price = next((r for r in original.observations if r.metric == "close"), None)
    if price is None or price.issues or price.source != current.source:
        return "unverified_price_basis"
    try:
        bars = client.get_price_history(
            original.plan.symbol,
            original.plan.session,
            original.plan.session,
            provider=current.source,
            no_cache=no_cache,
        )
    except FinanceError as exc:
        return exc.effective_code
    matching = [
        b
        for b in bars
        if b.date == original.plan.session
        and b.symbol == original.plan.symbol
        and b.source == current.source
    ]
    if (
        len(matching) != 1
        or matching[0].split_adjusted is not True
        or not price_bar_is_settled(matching[0])
    ):
        return "unverified_price_basis"
    if not isclose(matching[0].close, price.value, rel_tol=1e-7):
        return "changed_price_basis"
    return None


def assess(
    client: OneFinanceClient, submitted: Plan | Origin, evidence: SnapshotEvidence, no_cache: bool
) -> ThesisReview:
    listing = evidence.listing
    followup = isinstance(submitted, Origin)
    if isinstance(submitted, Plan):
        if submitted.session != evidence.session:
            raise InvalidArgumentError("Create a plan on its original completed session.")
        baseline = {
            row.evidence_id: row
            for rule in submitted.rules
            if (row := _latest(evidence.observations, rule)) is not None
        }
        original = Origin(
            plan=submitted,
            captured_at=get_clock().now(),
            cutoff=evidence.cutoff,
            cik=listing.cik,
            exchange=listing.exchange,
            observations=list(baseline.values()),
        )
    else:
        original = submitted
        if original.cutoff >= evidence.cutoff:
            raise InvalidArgumentError("Use a later completed session for the review.")
    issue = None
    if not original.cik or not original.exchange or not listing.currency:
        issue = "unresolved_identity"
    elif (
        original.cik != listing.cik
        or original.exchange != listing.exchange
        or listing.symbol != original.plan.symbol
    ):
        issue = "listing_mismatch"
    price_issue = None
    if followup and not issue:
        close = next((o for o in evidence.observations if o.metric == "close"), None)
        if close and not close.issues and any(r.metric == "close" for r in original.plan.rules):
            price_issue = _check_price_basis(client, original, close, no_cache)
    checks = []
    for rule in original.plan.rules:
        current = _latest(evidence.observations, rule)
        prior = _latest(original.observations, rule) if followup else None
        reason = issue or _issue(current, rule, evidence.cutoff)
        if followup:
            reason = reason or _issue(prior, rule, original.cutoff)
            if current and prior and current.effective_date <= prior.effective_date:
                reason = reason or "no_new_period"
            if (
                current
                and current.available_at
                and current.available_at.tzinfo
                and current.available_at <= original.cutoff
            ):
                reason = reason or "already_known"
            if rule.metric == "close":
                reason = reason or price_issue
        result = Assessment(
            name=rule.name,
            prior=prior.value if prior else None,
            prior_id=prior.evidence_id if prior else None,
            latest=current.value if current else None,
            evidence_id=current.evidence_id if current else None,
            event=("close" if rule.metric == "close" else "filing") if current else None,
            source=current.source if current else None,
            available_at=current.available_at if current else None,
            reason=reason,
        )
        if not reason and current:
            value = current.value
            higher = rule.direction == "at_least"
            met = value >= rule.target if higher else value <= rule.target
            breached = value < rule.invalidate if higher else value > rule.invalidate
            trend = None
            if prior:
                trend = "up" if value > prior.value else "down" if value < prior.value else "flat"
            result = result.model_copy(
                update=dict(
                    relation="supports" if met else "conflicts",
                    breached=breached,
                    trend=trend,
                    known_at_capture=(
                        current.available_at <= original.captured_at
                        if followup and current.available_at
                        else None
                    ),
                )
            )
        checks.append(result)
    return ThesisReview(original=original, sha256=original.digest(), checks=checks)
