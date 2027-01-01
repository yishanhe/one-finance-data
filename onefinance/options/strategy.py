"""Signed option baskets on one underlying. Bounds use individual markets."""

from __future__ import annotations

from datetime import date, datetime
from math import fsum, isfinite
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, ValidationError

from onefinance._clock import get_clock
from onefinance.cache.manager import is_market_open_now, last_expected_session
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, GreekModel, OptionChain, OptionContract
from onefinance.options.atm import ET, expiry_days
from onefinance.options.chains import fetch_chains
from onefinance.options.greeks import GREEKS, model_chain, model_inputs

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class StrategyLeg(FinanceModel):
    expiration: date
    kind: Literal["call", "put"]
    strike: float = Field(strict=True, gt=0, allow_inf_nan=False)
    quantity: int = Field(strict=True)


class PricedLeg(StrategyLeg):
    source: str | None
    fetched_at: datetime | None
    contract: OptionContract | None
    issues: list[str]


class PayoffPoint(FinanceModel):
    spot: float
    intrinsic: float
    pnl_at_mid: float | None


class ExpiryPayoff(FinanceModel):
    expiration: date
    points: list[PayoffPoint]
    slope_above_last_strike: int


class OptionStrategy(FinanceModel):
    symbol: str
    valued_at: datetime
    market_session: str
    basis: str = (
        "Signed position totals in quote currency. Positive ask is a debit. "
        "Leg quotes do not guarantee a simultaneous fill."
    )
    legs: list[PricedLeg]
    net_bid: float | None
    net_ask: float | None
    mid: float | None
    quote_skew_seconds: float | None
    net_greeks: dict[str, float | None]
    greek_models: dict[date, GreekModel]
    payoff_by_expiry: list[ExpiryPayoff]
    data_quality: Literal["partial", "complete"]

    def metadata(self) -> dict[str, Any]:
        sources = {leg.source for leg in self.legs if leg.source}
        if self.greek_models:
            sources.update(m.spot_source for m in self.greek_models.values() if m.spot_source)
            sources.add("caller")
        return dict(
            sources=sorted(sources),
            data_quality=self.data_quality,
            missing_legs=sum(leg.contract is None for leg in self.legs),
        )


def validate_legs(legs: list[dict[str, Any]]) -> list[StrategyLeg]:
    if not isinstance(legs, list) or not 2 <= len(legs) <= 24:
        raise InvalidArgumentError("Supply 2 to 24 option legs.")
    try:
        rows = [StrategyLeg.model_validate(leg) for leg in legs]
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Supply expiration, kind (call or put), positive strike and signed integer quantity."
        ) from exc
    if any(leg.quantity == 0 for leg in rows):
        raise InvalidArgumentError("Each leg must have nonzero quantity.")
    if len({(leg.expiration, leg.kind, leg.strike) for leg in rows}) != len(rows):
        raise InvalidArgumentError("Combine quantities for identical contracts before pricing.")
    return rows


def _leg(row: StrategyLeg, chain: OptionChain | None, now: datetime, cutoff: date) -> PricedLeg:
    contract = None
    issues = []
    if chain is None:
        issues.append("CHAIN_UNAVAILABLE")
    else:
        side = chain.calls if row.kind == "call" else chain.puts
        matches = [c for c in side if c.strike == row.strike]
        if len(matches) != 1:
            issues.append("AMBIGUOUS_CONTRACT" if matches else "MISSING_CONTRACT")
        else:
            contract = matches[0]
            if contract.multiplier != 100:
                issues.append("UNVERIFIED_DELIVERABLE")
            if expiry_days(row.expiration, now) <= 0:
                issues.append("EXPIRED")
            if (
                not chain.fetched_at.tzinfo
                or chain.fetched_at > now
                or chain.fetched_at.astimezone(ET).date() < cutoff
            ):
                issues.append("STALE_CHAIN")
            stamp = contract.quote_time
            if stamp is None:
                issues.append("UNKNOWN_QUOTE_TIME")
            elif not stamp.tzinfo or stamp > now or stamp.astimezone(ET).date() < cutoff:
                issues.append("INVALID_QUOTE_TIME")
            bid, ask = contract.bid, contract.ask
            if any(v is None or not isfinite(v) or v <= 0 for v in (bid, ask)):
                issues.append("INCOMPLETE_MARKET")
            elif bid is not None and ask is not None and bid > ask:
                issues.append("CROSSED_MARKET")
    return PricedLeg(
        **row.model_dump(),
        source=chain.source if chain else None,
        fetched_at=chain.fetched_at if chain else None,
        contract=contract,
        issues=issues,
    )


def _total(legs: list[PricedLeg], field: str) -> float | None:
    values = []
    for leg in legs:
        c = leg.contract
        if (
            c is None
            or c.multiplier != 100
            or "EXPIRED" in leg.issues
            or "STALE_CHAIN" in leg.issues
        ):
            return None
        if field in ("bid", "ask"):
            if "INVALID_QUOTE_TIME" in leg.issues or "CROSSED_MARKET" in leg.issues:
                return None
            value = c.bid if (field == "bid") == (leg.quantity > 0) else c.ask
            if value is None or value <= 0:
                return None
        else:
            value = getattr(c, field)
        if value is None or not isfinite(value):
            return None
        values.append(value * c.multiplier * leg.quantity)
    return round(fsum(values), 10)


def _payoff(expiry: date, legs: list[PricedLeg]) -> ExpiryPayoff:
    bid, ask = _total(legs, "bid"), _total(legs, "ask")
    mid = None if bid is None or ask is None else (bid + ask) / 2
    points = []
    for spot in sorted({0.0, *(leg.strike for leg in legs)}):
        intrinsic = fsum(
            100
            * leg.quantity
            * max(0, (spot - leg.strike) if leg.kind == "call" else (leg.strike - spot))
            for leg in legs
        )
        points.append(
            PayoffPoint(
                spot=spot,
                intrinsic=round(intrinsic, 10),
                pnl_at_mid=None if mid is None else round(intrinsic - mid, 10),
            )
        )
    return ExpiryPayoff(
        expiration=expiry,
        points=points,
        slope_above_last_strike=100 * sum(leg.quantity for leg in legs if leg.kind == "call"),
    )


def build_strategy(
    client: OneFinanceClient,
    symbol: str,
    legs: list[dict[str, Any]],
    model_greeks: bool,
    risk_free_rate: float | None,
    dividend_yield: float | None,
    no_cache: bool,
    provider: str | None,
) -> OptionStrategy:
    sym = normalize_symbol(symbol)
    rows = validate_legs(legs)
    rates = model_inputs(model_greeks, risk_free_rate, dividend_yield)
    dates = sorted({leg.expiration for leg in rows})
    chains, failed = fetch_chains(client, sym, dates, no_cache, provider)
    if (
        any(c.symbol != sym for c in chains)
        or sorted([c.expiration_date for c in chains] + failed) != dates
    ):
        raise InsufficientDataError("Underlying or expiry mismatch.")
    quote = None
    error = None
    if rates:
        try:
            quote = client.get_quote(sym, no_cache=no_cache)
        except FinanceError as exc:
            error = exc.effective_code
    now = get_clock().now()
    cutoff = last_expected_session(now.astimezone(ET).date())
    by_date = {}
    for c in sorted(chains, key=lambda c: c.expiration_date):
        by_date[c.expiration_date] = model_chain(c, quote, now, rates, error) if rates else c
    priced = [_leg(row, by_date.get(row.expiration), now, cutoff) for row in rows]
    stamps = [
        leg.contract.quote_time
        for leg in priced
        if leg.contract and leg.contract.quote_time and "INVALID_QUOTE_TIME" not in leg.issues
    ]
    skew = (max(stamps) - min(stamps)).total_seconds() if len(stamps) == len(rows) else None
    bid, ask = _total(priced, "bid"), _total(priced, "ask")
    greeks = {field: _total(priced, field) for field in GREEKS}
    payoffs = []
    for expiry in dates:
        group = [leg for leg in priced if leg.expiration == expiry]
        if all(
            leg.contract and leg.contract.multiplier == 100 and "EXPIRED" not in leg.issues
            for leg in group
        ):
            payoffs.append(_payoff(expiry, group))
    partial = any(leg.issues for leg in priced) or None in greeks.values()
    return OptionStrategy(
        symbol=sym,
        valued_at=now,
        market_session="open" if is_market_open_now() else "closed",
        legs=priced,
        net_bid=bid,
        net_ask=ask,
        mid=None if bid is None or ask is None else round((bid + ask) / 2, 10),
        quote_skew_seconds=skew,
        net_greeks=greeks,
        greek_models={d: c.greek_model for d, c in by_date.items() if c.greek_model},
        payoff_by_expiry=payoffs,
        data_quality="partial" if partial else "complete",
    )
