"""Volatility surface: ATM term structure and 25-delta wings from valid quotes.

ATM IV per expiry reuses ``options.atm.atm_pair`` (nearest standard strike
to spot within 2%, both legs two-sided, spread at most 20%, IV required;
the point is the call/put IV mean). 25-delta wings interpolate IV linearly
in absolute delta between the two bracketing valid contracts on the same
side; there is no extrapolation, so a wing outside the observed delta
range is null with a reason. Delta comes from the provider when present,
otherwise from a European Black-Scholes calculation on the contract IV
with the disclosed continuous risk-free rate and dividend yield.
Risk reversal is IV(25d call) - IV(25d put) and butterfly is their mean
minus ATM, both in volatility points.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from math import hypot, isfinite, sqrt
from typing import TYPE_CHECKING, Any

from onefinance._clock import get_clock
from onefinance.cache.manager import last_expected_session
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, OptionChain, OptionContract, Quote
from onefinance.core.status import DataStatusValue
from onefinance.options.atm import ET, atm_pair, expiry_days
from onefinance.options.chains import fetch_chains
from onefinance.options.greeks import sensitivities

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

TARGET_DELTA = 0.25
DEFAULT_RISK_FREE_RATE = 0.04
DEFAULT_DIVIDEND_YIELD = 0.0
DEFAULT_MAX_SPREAD_PCT = 50.0


class Bracket(FinanceModel):
    contract_symbol: str
    strike: float
    delta: float
    delta_source: str
    iv_pct: float
    bid: float
    ask: float
    spread_pct: float
    quote_time: datetime | None
    last_trade_time: datetime | None


class Wing(FinanceModel):
    available: bool
    iv_pct: float | None
    target_abs_delta: float = TARGET_DELTA
    method: str  # exact, linear_in_abs_delta or unavailable
    brackets: list[Bracket] = []
    reason: str | None = None
    observed_abs_delta_range: list[float] | None = None


class ExpirySurface(FinanceModel):
    expiration: date
    days_to_expiry: float
    atm_iv_pct: float | None
    atm_strike: float | None
    atm_call_iv_pct: float | None
    atm_put_iv_pct: float | None
    atm_distance_pct: float | None
    atm_unavailable_reason: str | None
    call_25d: Wing
    put_25d: Wing
    risk_reversal_vol_points: float | None
    butterfly_vol_points: float | None
    valid_calls: int
    valid_puts: int
    excluded: dict[str, int]
    delta_sources: dict[str, int]
    quote_time_known: int
    quote_time_unknown: int
    stale_quotes_excluded: int
    chain_source: str
    chain_fetched_at: datetime
    warnings: list[str] = []


class TermPoint(FinanceModel):
    expiration: date
    days_to_expiry: float
    atm_iv_pct: float | None
    change_from_previous_vol_points: float | None
    slope_vol_points_per_30d: float | None


class ConstantMaturity(FinanceModel):
    target_days: float
    atm_iv_pct: float | None
    method: str  # exact, linear_total_variance or unavailable
    lower_expiration: date | None
    upper_expiration: date | None
    reason: str | None = None


class VolatilitySurface(FinanceModel):
    symbol: str
    status: DataStatusValue
    spot: float
    spot_time: datetime
    spot_source: str
    spot_age_seconds: float
    valued_at: datetime
    source: str
    expirations_requested: int
    expirations_used: int
    expirations_failed: list[date] = []
    assumptions: dict[str, Any]
    term_structure: list[TermPoint]
    constant_maturity: list[ConstantMaturity]
    expiries: list[ExpirySurface]
    warnings: list[str] = []
    limitations: list[str] = []

    def metadata(self) -> dict[str, Any]:
        return dict(
            symbol=self.symbol,
            status=self.status,
            source=self.source,
            expirations_used=self.expirations_used,
            expirations_failed=[str(d) for d in self.expirations_failed],
        )


def _valid_contracts(
    contracts: list[OptionContract],
    *,
    call: bool,
    spot: float,
    years: float,
    risk_free_rate: float,
    dividend_yield: float,
    max_spread_pct: float,
    first_session: date,
    now: datetime,
) -> tuple[list[Bracket], Counter[str]]:
    """Filter to valid quotes and attach a signed delta to each survivor."""
    excluded: Counter[str] = Counter()
    rows: list[Bracket] = []
    for leg in contracts:
        bid, ask, iv = leg.bid, leg.ask, leg.implied_volatility
        if leg.multiplier != 100:
            excluded["nonstandard_multiplier"] += 1
            continue
        if not leg.contract_symbol or not isfinite(leg.strike) or leg.strike <= 0:
            excluded["invalid_strike"] += 1
            continue
        if bid is None or ask is None or not isfinite(bid) or not isfinite(ask) or bid <= 0:
            excluded["no_two_sided_quote"] += 1
            continue
        if ask < bid:
            excluded["crossed_quote"] += 1
            continue
        mid = (bid + ask) / 2
        spread_pct = 100 * (ask - bid) / mid if mid > 0 else None
        if spread_pct is None or spread_pct > max_spread_pct:
            excluded["spread_above_maximum"] += 1
            continue
        if iv is None or not isfinite(iv) or iv <= 0 or iv > 5:
            excluded["invalid_iv"] += 1
            continue
        stamp = leg.quote_time
        if stamp is not None and (
            not stamp.tzinfo or stamp > now or stamp.astimezone(ET).date() < first_session
        ):
            excluded["stale_quote"] += 1
            continue
        if leg.delta is not None and isfinite(leg.delta) and 0 < abs(leg.delta) < 1:
            delta, delta_source = leg.delta, "provider"
            if (call and delta < 0) or (not call and delta > 0):
                excluded["delta_sign_mismatch"] += 1
                continue
        else:
            try:
                delta = sensitivities(
                    spot, leg.strike, years, iv, risk_free_rate, dividend_yield, call=call
                )["delta"]
            except (OverflowError, ZeroDivisionError, ValueError):
                excluded["delta_unavailable"] += 1
                continue
            if not isfinite(delta) or not 0 < abs(delta) < 1:
                excluded["delta_unavailable"] += 1
                continue
            delta_source = "black_scholes_from_iv"
        rows.append(
            Bracket(
                contract_symbol=leg.contract_symbol,
                strike=leg.strike,
                delta=delta,
                delta_source=delta_source,
                iv_pct=100 * iv,
                bid=bid,
                ask=ask,
                spread_pct=spread_pct,
                quote_time=stamp,
                last_trade_time=leg.last_trade_time,
            )
        )
    # One row per strike: keep the tightest market when a provider repeats one.
    by_strike: dict[float, Bracket] = {}
    for row in rows:
        kept = by_strike.get(row.strike)
        if kept is None or row.spread_pct < kept.spread_pct:
            if kept is not None:
                excluded["duplicate_strike"] += 1
            by_strike[row.strike] = row
        else:
            excluded["duplicate_strike"] += 1
    return sorted(by_strike.values(), key=lambda r: abs(r.delta)), excluded


def wing_iv(rows: list[Bracket]) -> Wing:
    """IV at |delta| = 0.25 by linear interpolation in absolute delta."""
    if not rows:
        return Wing(available=False, iv_pct=None, method="unavailable", reason="no_valid_quotes")
    observed = [abs(rows[0].delta), abs(rows[-1].delta)]
    for row in rows:
        if abs(abs(row.delta) - TARGET_DELTA) <= 1e-9:
            return Wing(
                available=True,
                iv_pct=row.iv_pct,
                method="exact",
                brackets=[row],
                observed_abs_delta_range=observed,
            )
    lower = max(
        (r for r in rows if abs(r.delta) < TARGET_DELTA), key=lambda r: abs(r.delta), default=None
    )
    upper = min(
        (r for r in rows if abs(r.delta) > TARGET_DELTA), key=lambda r: abs(r.delta), default=None
    )
    if lower is None or upper is None:
        return Wing(
            available=False,
            iv_pct=None,
            method="unavailable",
            reason=(
                "delta_range_above_target_no_extrapolation"
                if lower is None
                else "delta_range_below_target_no_extrapolation"
            ),
            observed_abs_delta_range=observed,
        )
    weight = (TARGET_DELTA - abs(lower.delta)) / (abs(upper.delta) - abs(lower.delta))
    iv = lower.iv_pct + weight * (upper.iv_pct - lower.iv_pct)
    return Wing(
        available=True,
        iv_pct=iv,
        method="linear_in_abs_delta",
        brackets=[lower, upper],
        observed_abs_delta_range=observed,
    )


def expiry_surface(
    quote: Quote,
    chain: OptionChain,
    now: datetime,
    *,
    risk_free_rate: float,
    dividend_yield: float,
    max_spread_pct: float,
) -> ExpirySurface:
    days = expiry_days(chain.expiration_date, now)
    years = days / 365
    first_session = last_expected_session(now.astimezone(ET).date())
    pair = atm_pair(quote, chain, now, require_iv=True)
    atm_iv = None
    if pair is not None:
        assert pair.call.iv is not None and pair.put.iv is not None
        atm_iv = 50 * (pair.call.iv + pair.put.iv)
    calls, excluded_calls = _valid_contracts(
        chain.calls,
        call=True,
        spot=quote.price,
        years=years,
        risk_free_rate=risk_free_rate,
        dividend_yield=dividend_yield,
        max_spread_pct=max_spread_pct,
        first_session=first_session,
        now=now,
    )
    puts, excluded_puts = _valid_contracts(
        chain.puts,
        call=False,
        spot=quote.price,
        years=years,
        risk_free_rate=risk_free_rate,
        dividend_yield=dividend_yield,
        max_spread_pct=max_spread_pct,
        first_session=first_session,
        now=now,
    )
    excluded = excluded_calls + excluded_puts
    call_wing, put_wing = wing_iv(calls), wing_iv(puts)
    rr = (
        call_wing.iv_pct - put_wing.iv_pct
        if call_wing.iv_pct is not None and put_wing.iv_pct is not None
        else None
    )
    butterfly = (
        (call_wing.iv_pct + put_wing.iv_pct) / 2 - atm_iv
        if call_wing.iv_pct is not None and put_wing.iv_pct is not None and atm_iv is not None
        else None
    )
    all_rows = calls + puts
    warnings = list(pair.warnings) if pair else []
    if any(r.quote_time is None for r in all_rows):
        warnings.append("unknown_quote_time")
    return ExpirySurface(
        expiration=chain.expiration_date,
        days_to_expiry=days,
        atm_iv_pct=atm_iv,
        atm_strike=pair.strike if pair else None,
        atm_call_iv_pct=100 * pair.call.iv if pair and pair.call.iv is not None else None,
        atm_put_iv_pct=100 * pair.put.iv if pair and pair.put.iv is not None else None,
        atm_distance_pct=pair.distance_pct if pair else None,
        atm_unavailable_reason=None if pair else "no_quoted_atm_iv_pair_within_2pct",
        call_25d=call_wing,
        put_25d=put_wing,
        risk_reversal_vol_points=rr,
        butterfly_vol_points=butterfly,
        valid_calls=len(calls),
        valid_puts=len(puts),
        excluded=dict(sorted(excluded.items())),
        delta_sources=dict(sorted(Counter(r.delta_source for r in all_rows).items())),
        quote_time_known=sum(r.quote_time is not None for r in all_rows),
        quote_time_unknown=sum(r.quote_time is None for r in all_rows),
        stale_quotes_excluded=excluded.get("stale_quote", 0),
        chain_source=chain.source,
        chain_fetched_at=chain.fetched_at,
        warnings=sorted(set(warnings)),
    )


def _constant_maturity(points: list[TermPoint], target: float) -> ConstantMaturity:
    usable = [p for p in points if p.atm_iv_pct is not None]
    lower = max(
        (p for p in usable if p.days_to_expiry <= target),
        key=lambda p: p.days_to_expiry,
        default=None,
    )
    upper = min(
        (p for p in usable if p.days_to_expiry >= target),
        key=lambda p: p.days_to_expiry,
        default=None,
    )
    if lower is None or upper is None:
        return ConstantMaturity(
            target_days=target,
            atm_iv_pct=None,
            method="unavailable",
            lower_expiration=lower.expiration if lower else None,
            upper_expiration=upper.expiration if upper else None,
            reason="no_bracketing_expiries_no_extrapolation",
        )
    assert lower.atm_iv_pct is not None and upper.atm_iv_pct is not None
    if lower.expiration == upper.expiration:
        return ConstantMaturity(
            target_days=target,
            atm_iv_pct=lower.atm_iv_pct,
            method="exact",
            lower_expiration=lower.expiration,
            upper_expiration=upper.expiration,
        )
    weight = (target - lower.days_to_expiry) / (upper.days_to_expiry - lower.days_to_expiry)
    iv = hypot(
        lower.atm_iv_pct * sqrt((1 - weight) * lower.days_to_expiry / target),
        upper.atm_iv_pct * sqrt(weight * upper.days_to_expiry / target),
    )
    return ConstantMaturity(
        target_days=target,
        atm_iv_pct=iv,
        method="linear_total_variance",
        lower_expiration=lower.expiration,
        upper_expiration=upper.expiration,
    )


TENOR_LADDER_DAYS = (0, 7, 14, 30, 60, 90, 180, 365, 540, 730)


def select_expirations(available: list[date], now: datetime, max_expirations: int) -> list[date]:
    """First expiry on/after each tenor-ladder rung, filled with the nearest.

    Daily expiries would otherwise fill every slot inside a month and
    leave the term structure with no long end.
    """
    future = [d for d in sorted(set(available)) if expiry_days(d, now) > 0]
    selected: list[date] = []
    for rung in TENOR_LADDER_DAYS[:max_expirations]:
        pick = next((d for d in future if expiry_days(d, now) >= rung), None)
        if pick is not None and pick not in selected:
            selected.append(pick)
    for day in future:
        if len(selected) >= max_expirations:
            break
        if day not in selected:
            selected.append(day)
    return sorted(selected)[:max_expirations]


def build_surface(
    client: OneFinanceClient,
    symbol: str,
    *,
    max_expirations: int = 8,
    expirations: list[date] | None = None,
    risk_free_rate: float = DEFAULT_RISK_FREE_RATE,
    dividend_yield: float = DEFAULT_DIVIDEND_YIELD,
    max_spread_pct: float = DEFAULT_MAX_SPREAD_PCT,
    no_cache: bool = False,
    provider: str | None = None,
) -> VolatilitySurface:
    from onefinance.core._symbols import normalize_symbol

    if not 1 <= max_expirations <= 24:
        raise InvalidArgumentError("Use max_expirations within 1-24.")
    if (
        not isfinite(risk_free_rate)
        or not isfinite(dividend_yield)
        or dividend_yield < 0
        or not isfinite(max_spread_pct)
        or not 0 < max_spread_pct <= 200
    ):
        raise InvalidArgumentError(
            "Use finite risk_free_rate, nonnegative dividend_yield and "
            "max_spread_pct within (0, 200]."
        )
    sym = normalize_symbol(symbol)
    now = get_clock().now()
    if expirations:
        selected = sorted(set(expirations))
        if any(expiry_days(d, now) <= 0 for d in selected):
            raise InvalidArgumentError("Expirations must be in the future.")
        selected = selected[:max_expirations]
    else:
        available = client.get_options_expirations(sym, no_cache=no_cache, provider=provider)
        selected = select_expirations(available, now, max_expirations)
    if not selected:
        raise InsufficientDataError(f"No future option expirations available for {sym}.")
    quote = client.get_quote(sym, no_cache=no_cache, provider=provider)
    if quote.price <= 0 or not isfinite(quote.price):
        raise InsufficientDataError(f"No usable spot quote for {sym}.")
    chains, failed = fetch_chains(client, sym, selected, no_cache, provider)
    now = get_clock().now()
    by_expiry = {c.expiration_date: c for c in chains if c.symbol == sym}
    rows = [
        expiry_surface(
            quote,
            by_expiry[d],
            now,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            max_spread_pct=max_spread_pct,
        )
        for d in selected
        if d in by_expiry
    ]
    term: list[TermPoint] = []
    previous: TermPoint | None = None
    for row in rows:
        change = slope = None
        if previous is not None and row.atm_iv_pct is not None and previous.atm_iv_pct is not None:
            change = row.atm_iv_pct - previous.atm_iv_pct
            gap = row.days_to_expiry - previous.days_to_expiry
            slope = 30 * change / gap if gap > 0 else None
        point = TermPoint(
            expiration=row.expiration,
            days_to_expiry=row.days_to_expiry,
            atm_iv_pct=row.atm_iv_pct,
            change_from_previous_vol_points=change,
            slope_vol_points_per_30d=slope,
        )
        term.append(point)
        if row.atm_iv_pct is not None:
            previous = point
    complete = (
        not failed
        and len(rows) == len(selected)
        and all(r.atm_iv_pct is not None and r.risk_reversal_vol_points is not None for r in rows)
    )
    any_value = any(
        r.atm_iv_pct is not None or r.risk_reversal_vol_points is not None for r in rows
    )
    warnings: list[str] = []
    if failed:
        warnings.append("some_expiration_chains_failed")
    if any(r.quote_time_unknown for r in rows):
        warnings.append("unknown_quote_time")
    if any(r.stale_quotes_excluded for r in rows):
        warnings.append("stale_quotes_excluded")
    return VolatilitySurface(
        symbol=sym,
        status="ok" if complete else "partial" if any_value else "unavailable",
        spot=quote.price,
        spot_time=quote.timestamp,
        spot_source=quote.source,
        spot_age_seconds=max(0.0, (now - quote.timestamp).total_seconds()),
        valued_at=now,
        source=rows[0].chain_source if rows else quote.source,
        expirations_requested=len(selected),
        expirations_used=len(rows),
        expirations_failed=sorted(failed),
        assumptions=dict(
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            rate_basis="continuous annual fractions; caller-overridable assumptions, not sourced",
            delta=(
                "provider delta when present and sign-consistent, otherwise "
                "European Black-Scholes delta from contract IV at spot with "
                "the stated rate and dividend yield; American exercise and "
                "discrete dividends are not modeled"
            ),
            atm=(
                "nearest standard strike to spot within 2% with both legs "
                "two-sided, spread at most 20% and IV present "
                "(options.atm.atm_pair); ATM IV is the call/put mean"
            ),
            interpolation=(
                "25-delta IV is linear in absolute delta between the two "
                "bracketing valid contracts on the same side; exact when a "
                "contract sits at |delta|=0.25; never extrapolated"
            ),
            valid_quote=(
                "standard multiplier 100, bid>0, ask>=bid, spread at most "
                "max_spread_pct of mid, IV within (0, 500%], and quote_time "
                "not before the last expected session when known; unknown "
                "quote_time is kept and flagged, last_trade_time is not "
                "treated as quote age"
            ),
            max_spread_pct=max_spread_pct,
            risk_reversal="IV(25-delta call) - IV(25-delta put), volatility points",
            butterfly="(IV(25-delta call) + IV(25-delta put)) / 2 - ATM IV, volatility points",
            expiry_selection=(
                "first expiry on/after each tenor rung "
                f"{list(TENOR_LADDER_DAYS[:max_expirations])} days, filled "
                "with the nearest remaining expiries"
                if not expirations
                else "caller-supplied expirations"
            ),
            constant_maturity=(
                "30/60/90-day ATM IV by linear total variance between "
                "bracketing expiries; no extrapolation"
            ),
        ),
        term_structure=term,
        constant_maturity=[_constant_maturity(term, d) for d in (30.0, 60.0, 90.0)],
        expiries=rows,
        warnings=warnings,
        limitations=[
            "IV is the provider's per-contract figure; it is not repriced "
            "from bid/ask here, so a stale or model-mismatched IV flows through.",
            "Black-Scholes delta is a European approximation; for American "
            "options and dividend payers the 25-delta strike can shift.",
            "Quote delay is provider-dependent; spot_age_seconds and "
            "quote_time fields state what is known, unknown stays unknown.",
        ],
    )
