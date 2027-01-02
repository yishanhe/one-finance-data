"""Futures contract reference, roll identity and settlement basis.

Provider facts (price, timestamps, delay, expiry, current underlying
contract) come from the quote. Contract specifications the provider does
not publish -- multiplier, tick, settlement type, deliverable -- are
caller-supplied and kept with their source; a field nobody supplied stays
null and is listed as unknown, never filled from memory of an exchange
rulebook. A continuous series (``ES=F``) is identified by its roll logic:
the front-month switch rule and the price adjustment method. Series whose
roll logic differs, or is unknown on either side, are incompatible and
must not be spliced or compared as one history.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from itertools import combinations
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
type Positive = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]

# CME-style month codes: F Jan, G Feb, H Mar, J Apr, K May, M Jun,
# N Jul, Q Aug, U Sep, V Oct, X Nov, Z Dec.
MONTH_CODES = dict(zip("FGHJKMNQUVXZ", range(1, 13), strict=True))
_DATED = re.compile(r"^([A-Z0-9]{1,6}?)([FGHJKMNQUVXZ])(\d{2})(?:\.[A-Z]{2,6})?$")
_CONTINUOUS = re.compile(r"^([A-Z0-9]{1,6})=F$")

AdjustmentMethod = Literal["none", "backward", "forward", "ratio", "unknown"]


class ContractSpec(FinanceModel):
    """Caller-supplied contract terms. Every field is optional and sourced."""

    multiplier: Positive | None = None
    tick_size: Positive | None = None
    settlement: Literal["cash", "physical"] | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    exchange: str | None = Field(default=None, min_length=1, max_length=50)
    last_trade_date: date | None = None
    deliverable: str | None = Field(default=None, min_length=1, max_length=500)
    adjustment_factor: Positive | None = None


class RollLogic(FinanceModel):
    switch_rule: str | None = Field(default=None, min_length=1, max_length=200)
    adjustment_method: AdjustmentMethod = "unknown"


class AdjustedDeliverable(FinanceModel):
    """A dated change to what one contract delivers, on caller terms."""

    effective_date: date
    description: str = Field(min_length=1, max_length=500)
    adjustment_factor: Positive | None = None


class ContractRequest(FinanceModel):
    symbol: str
    spot_symbol: str | None = None
    # Scales the spot quote into futures price units before the basis.
    spot_multiplier: Positive = 1.0
    spec: ContractSpec = Field(default_factory=ContractSpec)
    roll: RollLogic = Field(default_factory=RollLogic)
    adjusted_deliverables: list[AdjustedDeliverable] = Field(default_factory=list, max_length=50)

    @field_validator("symbol", "spot_symbol")
    @classmethod
    def normalized(cls, value: str | None) -> str | None:
        return None if value is None else normalize_symbol(value)


class SeriesRequest(FinanceModel):
    """One continuous history whose roll identity is to be checked."""

    label: str = Field(min_length=1, max_length=100)
    symbol: str
    switch_rule: str | None = Field(default=None, min_length=1, max_length=200)
    adjustment_method: AdjustmentMethod = "unknown"

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str) -> str:
        return normalize_symbol(value)


class FuturesInput(FinanceModel):
    contracts: list[ContractRequest] = Field(min_length=1, max_length=25)
    series: list[SeriesRequest] = Field(default_factory=list, max_length=25)
    max_basis_skew_seconds: Annotated[
        float, Field(strict=True, allow_inf_nan=False, ge=0, le=86400)
    ] = 900.0

    @model_validator(mode="after")
    def consistent(self) -> FuturesInput:
        labels = [s.label for s in self.series]
        if len(set(labels)) != len(labels):
            raise ValueError("Duplicate series label.")
        return self


class SpecView(FinanceModel):
    multiplier: float | None
    tick_size: float | None
    tick_value: float | None  # derived: multiplier * tick_size, both caller
    settlement: str | None
    currency: str | None
    exchange: str | None
    last_trade_date: date | None
    deliverable: str | None
    adjustment_factor: float | None
    source: Literal["caller", "none"]
    unknown_fields: list[str]


class Basis(FinanceModel):
    spot_symbol: str
    spot_multiplier: float
    futures_price: float | None
    spot_price: float | None
    basis: float | None  # futures - spot_multiplier * spot, aligned only
    basis_pct: float | None
    futures_timestamp: datetime | None
    spot_timestamp: datetime | None
    skew_seconds: float | None
    max_skew_seconds: float
    futures_delay_minutes: int | None
    spot_delay_minutes: int | None
    reason: str | None


class ContractResult(FinanceModel):
    symbol: str
    kind: Literal["continuous", "dated", "unknown"]
    root: str | None
    delivery_month: int | None
    delivery_year: int | None
    current_contract: str | None  # provider underlying for a continuous series
    provider_expiry: date | None
    expiry_conflict: bool
    days_to_expiry: int | None
    price: float | None
    quote_timestamp: datetime | None
    fetched_at: datetime | None
    data_delay_minutes: int | None
    quote_age_seconds: float | None
    quote_type: str | None
    source: str | None
    spec: SpecView
    notional_per_contract: float | None
    roll: RollLogic
    roll_source: Literal["caller", "unknown"]
    adjusted_deliverables: list[AdjustedDeliverable]
    current_deliverable: AdjustedDeliverable | None
    basis: Basis | None
    issues: list[str]


class Compatibility(FinanceModel):
    left: str
    right: str
    compatible: bool
    splice_allowed: bool
    reasons: list[str]


class FuturesReport(FinanceModel):
    contracts: list[ContractResult]
    compatibility: list[Compatibility]
    assumptions: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = any(c.issues or c.spec.unknown_fields for c in self.contracts)
        return dict(
            sources=["caller", *(c.source for c in self.contracts if c.source)],
            data_quality="partial" if partial else "complete",
        )


def parse_symbol(symbol: str) -> tuple[str, str | None, int | None, int | None]:
    """(kind, root, delivery_month, delivery_year) from the symbol alone."""
    continuous = _CONTINUOUS.match(symbol)
    if continuous:
        return "continuous", continuous.group(1), None, None
    dated = _DATED.match(symbol)
    if dated:
        root, code, year = dated.groups()
        return "dated", root, MONTH_CODES[code], 2000 + int(year)
    return "unknown", None, None, None


def _root_of(symbol: str) -> str | None:
    return parse_symbol(symbol)[1]


def _compatibility(series: list[SeriesRequest]) -> list[Compatibility]:
    rows = []
    for left, right in combinations(series, 2):
        reasons = []
        if _root_of(left.symbol) is None or _root_of(right.symbol) is None:
            reasons.append("unparsed_symbol_root")
        elif _root_of(left.symbol) != _root_of(right.symbol):
            reasons.append("different_root")
        if left.switch_rule is None or right.switch_rule is None:
            reasons.append("unknown_switch_rule")
        elif left.switch_rule != right.switch_rule:
            reasons.append("different_switch_rule")
        if "unknown" in (left.adjustment_method, right.adjustment_method):
            reasons.append("unknown_adjustment_method")
        elif left.adjustment_method != right.adjustment_method:
            reasons.append("different_adjustment_method")
        rows.append(
            Compatibility(
                left=left.label,
                right=right.label,
                compatible=not reasons,
                splice_allowed=not reasons,
                reasons=reasons,
            )
        )
    return rows


def _spec_view(spec: ContractSpec) -> SpecView:
    fields = (
        "multiplier",
        "tick_size",
        "settlement",
        "currency",
        "exchange",
        "last_trade_date",
        "deliverable",
        "adjustment_factor",
    )
    unknown = [name for name in fields if getattr(spec, name) is None]
    return SpecView(
        multiplier=spec.multiplier,
        tick_size=spec.tick_size,
        tick_value=(
            spec.multiplier * spec.tick_size
            if spec.multiplier is not None and spec.tick_size is not None
            else None
        ),
        settlement=spec.settlement,
        currency=spec.currency,
        exchange=spec.exchange,
        last_trade_date=spec.last_trade_date,
        deliverable=spec.deliverable,
        adjustment_factor=spec.adjustment_factor,
        source="caller" if len(unknown) < len(fields) else "none",
        unknown_fields=unknown,
    )


def build_futures(
    client: OneFinanceClient, inputs: dict[str, Any], no_cache: bool
) -> FuturesReport:
    try:
        packet = FuturesInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    now = datetime.now(UTC)
    quotes: dict[str, Any] = {}
    wanted = dict.fromkeys(
        [
            *(c.symbol for c in packet.contracts),
            *(c.spot_symbol for c in packet.contracts if c.spot_symbol),
        ]
    )
    for symbol in wanted:
        try:
            quotes[symbol] = client.get_quote(symbol, no_cache=no_cache)
        except FinanceError as exc:
            quotes[symbol] = exc.effective_code

    contracts = []
    for request in packet.contracts:
        kind, root, month, year = parse_symbol(request.symbol)
        quote = quotes[request.symbol]
        issues: list[str] = []
        if isinstance(quote, str):
            issues.append(f"quote_unavailable:{quote}")
            quote = None
        if kind == "unknown":
            issues.append("unparsed_futures_symbol")
        spec = _spec_view(request.spec)
        provider_expiry = quote.contract_expiry if quote else None
        caller_expiry = request.spec.last_trade_date
        conflict = bool(provider_expiry and caller_expiry and provider_expiry != caller_expiry)
        if conflict:
            issues.append("expiry_conflict_provider_vs_caller")
        expiry = provider_expiry or caller_expiry
        price = quote.price if quote else None

        basis = None
        if request.spot_symbol:
            spot = quotes[request.spot_symbol]
            if isinstance(spot, str):
                issues.append(f"spot_quote_unavailable:{spot}")
                spot = None
            skew = (
                abs((quote.timestamp - spot.timestamp).total_seconds()) if quote and spot else None
            )
            aligned = skew is not None and skew <= packet.max_basis_skew_seconds
            value = (
                price - request.spot_multiplier * spot.price
                if aligned and price is not None and spot
                else None
            )
            basis = Basis(
                spot_symbol=request.spot_symbol,
                spot_multiplier=request.spot_multiplier,
                futures_price=price,
                spot_price=spot.price if spot else None,
                basis=value,
                basis_pct=(
                    100 * value / (request.spot_multiplier * spot.price)
                    if value is not None and spot and spot.price
                    else None
                ),
                futures_timestamp=quote.timestamp if quote else None,
                spot_timestamp=spot.timestamp if spot else None,
                skew_seconds=skew,
                max_skew_seconds=packet.max_basis_skew_seconds,
                futures_delay_minutes=quote.data_delay_minutes if quote else None,
                spot_delay_minutes=spot.data_delay_minutes if spot else None,
                reason=(
                    None
                    if value is not None
                    else "missing_quote"
                    if skew is None
                    else "timestamp_skew_exceeds_tolerance"
                ),
            )

        dated = sorted(request.adjusted_deliverables, key=lambda d: d.effective_date)
        current = [d for d in dated if d.effective_date <= now.date()]
        roll_known = (
            request.roll.switch_rule is not None or request.roll.adjustment_method != "unknown"
        )
        contracts.append(
            ContractResult(
                symbol=request.symbol,
                kind=kind,
                root=root,
                delivery_month=month,
                delivery_year=year,
                current_contract=quote.underlying_contract if quote else None,
                provider_expiry=provider_expiry,
                expiry_conflict=conflict,
                days_to_expiry=(expiry - now.date()).days if expiry else None,
                price=price,
                quote_timestamp=quote.timestamp if quote else None,
                fetched_at=quote.fetched_at if quote else None,
                data_delay_minutes=quote.data_delay_minutes if quote else None,
                quote_age_seconds=((now - quote.timestamp).total_seconds() if quote else None),
                quote_type=quote.quote_type if quote else None,
                source=quote.source if quote else None,
                spec=spec,
                notional_per_contract=(
                    price * spec.multiplier
                    if price is not None and spec.multiplier is not None
                    else None
                ),
                roll=request.roll,
                roll_source="caller" if roll_known else "unknown",
                adjusted_deliverables=dated,
                current_deliverable=current[-1] if current else None,
                basis=basis,
                issues=issues,
            )
        )

    series = packet.series or [
        SeriesRequest(
            label=c.symbol,
            symbol=c.symbol,
            switch_rule=c.roll.switch_rule,
            adjustment_method=c.roll.adjustment_method,
        )
        for c in packet.contracts
    ]
    return FuturesReport(
        contracts=contracts,
        compatibility=_compatibility(series),
        assumptions=[
            "Multiplier, tick, settlement type, deliverable and adjustment "
            "terms are caller-supplied; unsupplied fields stay null and are "
            "listed in unknown_fields. No exchange specification is inferred.",
            "A continuous =F series rolls between contracts. Its switch rule "
            "and adjustment method are unknown unless the caller states them; "
            "series with different or unknown roll logic are incompatible "
            "and must not be spliced or compared as one history.",
            "Basis is futures minus spot_multiplier times spot, computed "
            "only when both quote timestamps align within "
            "max_basis_skew_seconds; otherwise it is null with both "
            "timestamps and delays disclosed.",
            "Provider expiry and the current underlying contract are kept "
            "raw; around a roll they can disagree with each other and with "
            "a caller last_trade_date, which is flagged, not resolved.",
        ],
        fetched_at=now,
    )
