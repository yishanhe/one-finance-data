"""Event-market expectations enriching the catalyst calendar (R125).

No prediction-market or event-contract feed is connected, and none is
scraped: contracts are caller-authorized rows only, each with a
required ``source`` and ``license`` (a row missing either is
rejected, so unlicensed or illiquid venues cannot be passed off as
data). Resolution terms are preserved verbatim, with observation
time, bid/ask/last, volume and open interest (null when the caller
does not supply them, never zero-filled).

Implied odds are labelled market-implied, not true probabilities:
the mid (or last, when no two-sided quote exists) is shown as an
implied probability with decimal/American odds and the spread, and
for a caller-declared mutually exclusive ``group_id`` the overround
(vig) and vig-normalized probabilities are computed. Without a
declared group, no vig is invented.

Point-in-time discipline: quotes observed after the ``as_of`` cutoff
are excluded and counted (ids and times listed, prices withheld), so
current quotes never backfill a past cutoff. Quotes older than
``stale_after_hours`` at the cutoff are flagged stale.

Matching to the R066 catalyst calendar is explicit: a contract
matches a catalyst only on the same event date and either a symbol
match (earnings/IPO/split/dividend) or a normalized event-name token
overlap (Jaccard >= 0.5 or containment) for macro events. Ambiguous
or unmatched contracts are listed separately with the reason; they
are never force-matched. The calendar is fetched live when symbols
are supplied, or taken from a caller-supplied catalyst calendar
object. No investment conclusion is made.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from onefinance.core.catalysts import Catalyst, CatalystCalendar
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Amount = Annotated[float, Field(allow_inf_nan=False)]
_STOPWORDS = {"the", "a", "an", "of", "for", "in", "on", "at", "to", "us", "u.s."}


class EventContractInput(FinanceModel):
    contract_id: str = Field(min_length=1)
    event_name: str = Field(min_length=1)
    event_date: date
    outcome: str = Field(min_length=1)
    resolution_terms: str = Field(min_length=1)  # preserved verbatim
    resolution_source: str | None = None
    observation_time: AwareDatetime
    bid: Amount | None = None
    ask: Amount | None = None
    last: Amount | None = None
    quote_basis: Literal["probability_0_1", "percent_0_100", "cents_0_100"] = "probability_0_1"
    volume: Amount | None = Field(default=None, ge=0)
    open_interest: Amount | None = Field(default=None, ge=0)
    currency: str | None = None
    venue: str | None = None
    group_id: str | None = None  # caller-declared mutually exclusive set
    symbol: str | None = None
    country: str | None = None
    source: str = Field(min_length=1)
    license: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> EventContractInput:
        scale = 1.0 if self.quote_basis == "probability_0_1" else 100.0
        for name in ("bid", "ask", "last"):
            value = getattr(self, name)
            if value is not None and not 0.0 <= value <= scale:
                raise ValueError(f"{name} must be within 0..{scale:g} for {self.quote_basis}")
        if self.bid is not None and self.ask is not None and self.bid > self.ask:
            raise ValueError("bid must not exceed ask")
        if self.bid is None and self.ask is None and self.last is None:
            raise ValueError("supply at least one of bid, ask, last")
        return self

    def normalized(self, value: float | None) -> float | None:
        if value is None:
            return None
        return value if self.quote_basis == "probability_0_1" else value / 100.0


class EventExpectationsInputs(FinanceModel):
    contracts: list[EventContractInput] = Field(min_length=1)
    as_of: AwareDatetime | None = None  # cutoff; later quotes excluded
    stale_after_hours: float = Field(default=24.0, gt=0, le=24 * 365)
    symbols: list[str] = []  # fetch the R066 calendar for these tickers
    start: date | None = None
    end: date | None = None
    country: str | None = None
    calendar: dict[str, Any] | None = None  # caller catalyst calendar object
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> EventExpectationsInputs:
        if len(self.contracts) > 500:
            raise ValueError("at most 500 contracts")
        ids = [c.contract_id for c in self.contracts]
        if len(ids) != len(set(ids)):
            raise ValueError("contract_id values must be unique")
        if self.calendar is not None and self.symbols:
            raise ValueError("supply symbols to fetch a calendar or a calendar object, not both")
        return self


class ContractExpectation(FinanceModel):
    contract_id: str
    event_name: str
    event_date: date
    outcome: str
    resolution_terms: str
    resolution_source: str | None
    observation_time: datetime
    bid: float | None  # normalized 0..1
    ask: float | None
    last: float | None
    quote_basis: str
    mid: float | None
    implied_probability_pct: float | None  # market-implied, not a true probability
    implied_basis: Literal["mid", "last", "bid", "ask"] | None
    decimal_odds: float | None
    american_odds: float | None
    spread_pp: float | None
    volume: float | None
    open_interest: float | None
    liquidity_known: bool
    currency: str | None
    venue: str | None
    group_id: str | None
    symbol: str | None
    country: str | None
    source: str
    license: str
    stale: bool
    age_hours_at_cutoff: float
    vig_normalized_probability_pct: float | None


class GroupSummary(FinanceModel):
    group_id: str
    outcomes: int
    sum_implied_probability_pct: float | None
    overround_pct: float | None  # vig: sum of implied probabilities minus 100
    note: str


class EnrichedEvent(FinanceModel):
    kind: str
    symbol: str | None
    event_date: date
    event_time: str | None
    name: str | None
    source: str
    match_basis: str
    contracts: list[ContractExpectation]


class UnmatchedContract(FinanceModel):
    contract: ContractExpectation
    reason: str


class ExcludedQuote(FinanceModel):
    contract_id: str
    observation_time: datetime
    reason: str  # price withheld: current quotes never backfill a past cutoff


class EventExpectationsReport(FinanceModel):
    status: Literal["ok", "partial"]
    as_of: datetime
    contracts_supplied: int
    contracts_included: int
    excluded_after_cutoff: list[ExcludedQuote]
    enriched_events: list[EnrichedEvent]
    unmatched: list[UnmatchedContract]
    groups: list[GroupSummary]
    calendar_basis: str
    calendar_events_considered: int
    illustrative: bool
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = {c.source for event in self.enriched_events for c in event.contracts} | {
            u.contract.source for u in self.unmatched
        }
        return dict(
            sources=sorted(sources),
            rows=self.contracts_included,
            partial=self.status != "ok",
        )


def _tokens(name: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    return {w for w in words if w not in _STOPWORDS}


def _name_match(contract_name: str, catalyst_name: str | None) -> float:
    if not catalyst_name:
        return 0.0
    a, b = _tokens(contract_name), _tokens(catalyst_name)
    if not a or not b:
        return 0.0
    if a <= b or b <= a:
        return 1.0
    return len(a & b) / len(a | b)


def _catalyst_name(event: Catalyst) -> str | None:
    for key in ("event", "company", "name"):
        value = event.details.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _expectation(
    contract: EventContractInput, as_of: datetime, stale_after_hours: float
) -> ContractExpectation:
    bid = contract.normalized(contract.bid)
    ask = contract.normalized(contract.ask)
    last = contract.normalized(contract.last)
    mid = (bid + ask) / 2 if bid is not None and ask is not None else None
    implied: float | None
    basis: Literal["mid", "last", "bid", "ask"] | None
    if mid is not None:
        implied, basis = mid, "mid"
    elif last is not None:
        implied, basis = last, "last"
    elif bid is not None:
        implied, basis = bid, "bid"
    else:
        implied, basis = ask, "ask"
    decimal_odds = 1.0 / implied if implied and 0 < implied < 1 else None
    american = None
    if implied and 0 < implied < 1:
        american = (
            -100.0 * implied / (1 - implied) if implied >= 0.5 else 100.0 * (1 - implied) / implied
        )
    age_hours = (as_of - contract.observation_time).total_seconds() / 3600.0
    return ContractExpectation(
        contract_id=contract.contract_id,
        event_name=contract.event_name,
        event_date=contract.event_date,
        outcome=contract.outcome,
        resolution_terms=contract.resolution_terms,
        resolution_source=contract.resolution_source,
        observation_time=contract.observation_time,
        bid=bid,
        ask=ask,
        last=last,
        quote_basis=contract.quote_basis,
        mid=mid,
        implied_probability_pct=100.0 * implied if implied is not None else None,
        implied_basis=basis,
        decimal_odds=decimal_odds,
        american_odds=american,
        spread_pp=100.0 * (ask - bid) if bid is not None and ask is not None else None,
        volume=contract.volume,
        open_interest=contract.open_interest,
        liquidity_known=contract.volume is not None or contract.open_interest is not None,
        currency=contract.currency,
        venue=contract.venue,
        group_id=contract.group_id,
        symbol=contract.symbol.upper() if contract.symbol else None,
        country=contract.country.upper() if contract.country else None,
        source=contract.source,
        license=contract.license,
        stale=age_hours > stale_after_hours,
        age_hours_at_cutoff=age_hours,
        vig_normalized_probability_pct=None,
    )


def build_event_expectations(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None,
    *,
    no_cache: bool = False,
) -> EventExpectationsReport:
    try:
        parsed = EventExpectationsInputs.model_validate(inputs or {})
    except ValidationError as exc:
        raise InvalidArgumentError(
            f"Invalid event-expectations inputs: {exc.errors()[0]['msg']}"
        ) from exc
    as_of = parsed.as_of or datetime.now(UTC)
    missing: list[str] = []
    disclosures: list[str] = [
        "Contracts are caller-authorized rows only; no prediction-market "
        "feed is connected or scraped, and each row's source and license "
        "are preserved. Resolution terms are verbatim caller text.",
        "Implied probabilities and odds are market-implied from the "
        "quoted prices, not estimates of the true probability. Vig is "
        "computed only for caller-declared mutually exclusive groups.",
        "Quotes observed after the as_of cutoff are excluded (counted, "
        "prices withheld) so current quotes never backfill a past "
        "cutoff. Liquidity fields stay null when not supplied.",
        "Matching requires the same event date plus a symbol match or "
        "normalized event-name token overlap (Jaccard >= 0.5 or "
        "containment); ambiguous and unmatched contracts are listed, "
        "never force-matched.",
    ]
    if parsed.illustrative:
        disclosures.append("illustrative: caller contracts are not live market quotes.")

    included: list[ContractExpectation] = []
    excluded: list[ExcludedQuote] = []
    for contract in parsed.contracts:
        if contract.observation_time > as_of:
            excluded.append(
                ExcludedQuote(
                    contract_id=contract.contract_id,
                    observation_time=contract.observation_time,
                    reason="observed_after_as_of_cutoff",
                )
            )
            continue
        included.append(_expectation(contract, as_of, parsed.stale_after_hours))
    if excluded:
        disclosures.append(f"{len(excluded)} quote(s) observed after the cutoff were excluded.")
    stale = [c for c in included if c.stale]
    if stale:
        disclosures.append(
            f"{len(stale)} included quote(s) are stale at the cutoff "
            f"(older than {parsed.stale_after_hours:g}h)."
        )
    if any(not c.liquidity_known for c in included):
        missing.append("liquidity_for_some_contracts")

    # Vig / overround per caller-declared mutually exclusive group.
    groups: list[GroupSummary] = []
    by_group: dict[str, list[ContractExpectation]] = {}
    for expectation in included:
        if expectation.group_id:
            by_group.setdefault(expectation.group_id, []).append(expectation)
    normalized_pct: dict[str, float] = {}
    for group_id, members in sorted(by_group.items()):
        probs = [m.implied_probability_pct for m in members]
        if len(members) >= 2 and all(p is not None for p in probs):
            total = sum(p for p in probs if p is not None)
            groups.append(
                GroupSummary(
                    group_id=group_id,
                    outcomes=len(members),
                    sum_implied_probability_pct=total,
                    overround_pct=total - 100.0,
                    note="overround (vig) over caller-declared mutually exclusive outcomes",
                )
            )
            if total > 0:
                for member in members:
                    if member.implied_probability_pct is not None:
                        normalized_pct[member.contract_id] = (
                            100.0 * member.implied_probability_pct / total
                        )
        else:
            groups.append(
                GroupSummary(
                    group_id=group_id,
                    outcomes=len(members),
                    sum_implied_probability_pct=None,
                    overround_pct=None,
                    note="vig not computed: fewer than two priced outcomes in the group",
                )
            )
    if normalized_pct:
        included = [
            c.model_copy(
                update={"vig_normalized_probability_pct": normalized_pct.get(c.contract_id)}
            )
            for c in included
        ]

    # Catalyst calendar: fetched, caller-supplied, or none.
    events: list[Catalyst] = []
    calendar_basis = "none"
    if parsed.calendar is not None:
        try:
            calendar = CatalystCalendar.model_validate(parsed.calendar)
        except ValidationError as exc:
            raise InvalidArgumentError("Supply the data object from a catalyst calendar.") from exc
        events = calendar.past + calendar.today + calendar.upcoming
        calendar_basis = "caller_supplied_catalyst_calendar"
    elif parsed.symbols:
        if client is None:
            missing.append("catalyst_calendar")
            calendar_basis = "fetch_requested_no_client"
        else:
            try:
                calendar = client.get_catalyst_calendar(
                    parsed.symbols,
                    parsed.start,
                    parsed.end,
                    country=parsed.country,
                    no_cache=no_cache,
                )
                events = calendar.past + calendar.today + calendar.upcoming
                calendar_basis = "fetched_r066_catalyst_calendar"
            except FinanceError:
                missing.append("catalyst_calendar")
                calendar_basis = "fetch_failed"

    enriched: dict[int, EnrichedEvent] = {}
    unmatched: list[UnmatchedContract] = []
    for expectation in included:
        candidates: list[tuple[float, str, int, Catalyst]] = []
        for index, event in enumerate(events):
            if event.event_date != expectation.event_date:
                continue
            if expectation.symbol and event.symbol == expectation.symbol:
                candidates.append((1.0, "same_date_and_symbol", index, event))
                continue
            score = _name_match(expectation.event_name, _catalyst_name(event))
            if score >= 0.5:
                if expectation.country and event.details.get("country") not in (
                    None,
                    expectation.country,
                ):
                    continue
                candidates.append((score, "same_date_and_event_name", index, event))
        if not candidates:
            reason = (
                "no_catalyst_calendar"
                if not events
                else "no_same_date_catalyst_with_matching_name_or_symbol"
            )
            unmatched.append(UnmatchedContract(contract=expectation, reason=reason))
            continue
        candidates.sort(key=lambda item: item[0], reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            unmatched.append(
                UnmatchedContract(contract=expectation, reason="ambiguous_multiple_catalysts")
            )
            continue
        _, basis, index, event = candidates[0]
        if index not in enriched:
            enriched[index] = EnrichedEvent(
                kind=event.kind,
                symbol=event.symbol,
                event_date=event.event_date,
                event_time=event.event_time,
                name=_catalyst_name(event),
                source=event.source,
                match_basis=basis,
                contracts=[],
            )
        enriched[index].contracts.append(expectation)

    status: Literal["ok", "partial"] = "partial" if missing else "ok"
    return EventExpectationsReport(
        status=status,
        as_of=as_of,
        contracts_supplied=len(parsed.contracts),
        contracts_included=len(included),
        excluded_after_cutoff=excluded,
        enriched_events=[enriched[i] for i in sorted(enriched)],
        unmatched=unmatched,
        groups=groups,
        calendar_basis=calendar_basis,
        calendar_events_considered=len(events),
        illustrative=parsed.illustrative,
        missing=sorted(set(missing)),
        disclosures=disclosures,
    )
