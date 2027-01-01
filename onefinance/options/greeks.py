"""Opt-in per-share European model for missing provider sensitivities."""

from __future__ import annotations

import math
from datetime import datetime, time

from onefinance.cache.manager import last_expected_session
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import GreekModel, OptionChain, OptionContract, Quote
from onefinance.options.atm import ET, expiry_days
from onefinance.options.core import _d1, _norm_pdf

GREEKS = ("delta", "gamma", "theta", "vega", "rho")


def model_inputs(
    enabled: bool, rate: float | None, dividend: float | None
) -> tuple[float, float] | None:
    if not enabled and rate is None and dividend is None:
        return None
    if (
        enabled is not True
        or rate is None
        or dividend is None
        or any(type(v) not in (float, int) or not math.isfinite(v) for v in (rate, dividend))
        or dividend < 0
    ):
        raise InvalidArgumentError(
            "Use --greeks with finite --risk-free-rate and nonnegative --dividend-yield."
        )
    return rate, dividend


def _cdf(x: float) -> float:
    return math.erfc(-x / math.sqrt(2)) / 2


def sensitivities(
    spot: float, strike: float, years: float, iv: float, rate: float, dividend: float, *, call: bool
) -> dict[str, float]:
    """Signed per-share sensitivities, scaled to calendar days and percentage points."""
    sign = 1 if call else -1
    root = math.sqrt(years)
    d1 = _d1(spot, strike, years, iv, rate, dividend)
    d2 = d1 - iv * root
    discounted = math.exp(-dividend * years)
    density = discounted * _norm_pdf(d1)
    delta = sign * discounted * _cdf(sign * d1)
    bond = sign * strike * math.exp(-rate * years) * _cdf(sign * d2)
    return dict(
        delta=delta,
        gamma=density / (spot * iv * root),
        theta=(-spot * density * iv / (2 * root) + dividend * spot * delta - rate * bond) / 365,
        vega=spot * density * root / 100,
        rho=years * bond / 100,
    )


def _fill(leg: OptionContract, model: GreekModel, *, call: bool) -> OptionContract:
    missing = [name for name in GREEKS if getattr(leg, name) is None]
    if not missing:
        return leg
    reason = model.error
    if not reason:
        if leg.multiplier != 100:
            reason = "UNVERIFIED_DELIVERABLE"
        elif leg.strike <= 0 or not math.isfinite(leg.strike):
            reason = "INVALID_STRIKE"
        elif (
            not leg.implied_volatility
            or leg.implied_volatility <= 0
            or not math.isfinite(leg.implied_volatility)
        ):
            reason = "INVALID_IV"
    if not reason:
        assert model.spot and leg.implied_volatility
        try:
            values = sensitivities(
                model.spot,
                leg.strike,
                model.years,
                leg.implied_volatility,
                model.risk_free_rate,
                model.dividend_yield,
                call=call,
            )
        except (OverflowError, ZeroDivisionError):
            reason = "NUMERIC_RANGE"
        else:
            if all(math.isfinite(values[k]) for k in missing):
                return leg.model_copy(
                    update={"modeled_greeks": missing, **{k: values[k] for k in missing}}
                )
            reason = "NUMERIC_RANGE"
    return leg.model_copy(update={"greek_exclusion": reason})


def model_chain(
    chain: OptionChain,
    quote: Quote | None,
    now: datetime,
    rates: tuple[float, float],
    error: str | None = None,
) -> OptionChain:
    cutoff = last_expected_session(now.astimezone(ET).date())
    years = expiry_days(chain.expiration_date, now) / 365
    if years <= 0:
        error = "EXPIRED"
    elif (
        not chain.fetched_at.tzinfo
        or chain.fetched_at > now
        or chain.fetched_at.astimezone(ET).date() < cutoff
    ):
        error = "STALE_CHAIN"
    elif not quote:
        error = error or "MISSING_SPOT"
    elif quote.symbol != chain.symbol or quote.price <= 0 or not math.isfinite(quote.price):
        error = "INVALID_SPOT"
    elif (
        not quote.timestamp.tzinfo
        or quote.timestamp > now
        or quote.timestamp == quote.fetched_at
        or quote.timestamp.astimezone(ET).date() < cutoff
    ):
        error = "UNVERIFIED_SPOT_TIME"
    model = GreekModel(
        risk_free_rate=rates[0],
        dividend_yield=rates[1],
        valued_at=now,
        expires_at=datetime.combine(chain.expiration_date, time(16), ET),
        years=max(0.0, years),
        spot=quote.price if quote else None,
        spot_time=quote.timestamp if quote else None,
        spot_source=quote.source if quote else None,
        spot_fetched_at=quote.fetched_at if quote else None,
        error=error,
    )
    return chain.model_copy(
        update=dict(
            greek_model=model,
            calls=[_fill(c, model, call=True) for c in chain.calls],
            puts=[_fill(p, model, call=False) for p in chain.puts],
        )
    )
