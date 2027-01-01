"""Interpolate quoted ATM total variance to annualized realized-volatility horizons."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from math import hypot, isfinite, sqrt
from typing import TYPE_CHECKING, Literal

from onefinance._clock import get_clock
from onefinance.core.errors import FinanceError
from onefinance.core.models import FinanceModel
from onefinance.options.atm import AtmPair, atm_pair, expiry_days
from onefinance.options.chains import fetch_chains

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.volatility import RealizedWindow


class ImpliedPoint(AtmPair):
    iv_pct: float


class VolatilitySpread(FinanceModel):
    target_days: float
    sample_size: int
    realized_pct: float | None
    implied_pct: float | None
    spread_vol_points: float | None
    method: Literal["exact", "linear_total_variance", "unavailable"]
    lower_expiry: date | None
    upper_expiry: date | None
    lower_offset_days: float | None
    upper_offset_days: float | None
    upper_weight: float | None
    exclusion: str | None


class ImpliedComparison(FinanceModel):
    valued_at: datetime
    points: dict[str, ImpliedPoint]
    windows: dict[str, VolatilitySpread]
    errors: dict[str, str]


def _spread(window: RealizedWindow, days: float, points: list[ImpliedPoint]) -> VolatilitySpread:
    """Time weight the two total variances, then convert back to annualized IV."""
    lower = max(
        (p for p in points if p.time_to_expiry_days <= days),
        key=lambda p: p.time_to_expiry_days,
        default=None,
    )
    upper = min(
        (p for p in points if p.time_to_expiry_days >= days),
        key=lambda p: p.time_to_expiry_days,
        default=None,
    )
    iv = weight = None
    method: Literal["exact", "linear_total_variance", "unavailable"] = "unavailable"
    exclusion = None
    if lower is None or upper is None:
        exclusion = "NO_BRACKET"
    elif lower.expiry == upper.expiry:
        method = "exact"
        iv = lower.iv_pct
    else:
        method = "linear_total_variance"
        short, long = lower.time_to_expiry_days, upper.time_to_expiry_days
        weight = (days - short) / (long - short)
        iv = hypot(
            lower.iv_pct * sqrt((1 - weight) * short / days),
            upper.iv_pct * sqrt(weight * long / days),
        )
    rv = window.annualized_pct
    if rv is None and not exclusion:
        exclusion = "NO_REALIZED_WINDOW"
    return VolatilitySpread(
        target_days=days,
        sample_size=window.sample_size,
        realized_pct=rv,
        implied_pct=iv,
        spread_vol_points=iv - rv if iv is not None and rv is not None else None,
        lower_expiry=lower.expiry if lower else None,
        upper_expiry=upper.expiry if upper else None,
        lower_offset_days=lower.time_to_expiry_days - days if lower else None,
        upper_offset_days=upper.time_to_expiry_days - days if upper else None,
        upper_weight=weight,
        method=method,
        exclusion=exclusion,
    )


def compare_iv(
    client: OneFinanceClient,
    symbol: str,
    realized: dict[str, RealizedWindow],
    annual_sessions: int,
    no_cache: bool,
) -> ImpliedComparison:
    targets = {k: 365 * window.sessions / annual_sessions for k, window in realized.items()}
    errors: dict[str, str] = {}
    points: dict[str, ImpliedPoint] = {}
    candidates: dict[str, set[date]] = {}
    now = get_clock().now()
    try:
        dates = client.get_options_expirations(symbol, provider="yfinance", no_cache=no_cache)
        times = {d: expiry_days(d, now) for d in sorted(set(dates))}
        for key, days in targets.items():
            before = [d for d, t in times.items() if 0 < t <= days]
            after = [d for d, t in times.items() if t >= days]
            candidates[key] = set(before[-2:] + after[:2])
        selected = sorted(set().union(*candidates.values()))
        if selected:
            spot = client.get_quote(symbol, provider="yfinance", no_cache=no_cache)
            chains, failed = fetch_chains(client, symbol, selected, no_cache, "yfinance")
            now = get_clock().now()
            counts = Counter(c.expiration_date for c in chains)
            for day in selected:
                if day in failed:
                    errors[str(day)] = "CHAIN_UNAVAILABLE"
                elif counts[day] != 1:
                    errors[str(day)] = "MISSING_OR_DUPLICATE_CHAIN"
            for chain in sorted(chains, key=lambda c: c.expiration_date):
                key = str(chain.expiration_date)
                if chain.expiration_date not in selected or key in errors:
                    continue
                if chain.symbol != symbol or chain.source != "yfinance":
                    errors[key] = "MISMATCHED_CHAIN"
                    continue
                pair = atm_pair(spot, chain, now, require_iv=True)
                if pair is None:
                    errors[key] = "NO_QUOTED_ATM_IV_PAIR"
                    continue
                assert pair.call.iv is not None and pair.put.iv is not None
                iv = 50 * (pair.call.iv + pair.put.iv)
                if not isfinite(iv):
                    errors[key] = "INVALID_IV"
                    continue
                points[key] = ImpliedPoint(**pair.model_dump(), iv_pct=iv)
        else:
            errors["expirations"] = "NO_FUTURE_EXPIRY"
    except FinanceError as exc:
        errors["options"] = exc.effective_code
    windows = {
        k: _spread(realized[k], days, [p for p in points.values() if p.expiry in candidates[k]])
        for k, days in targets.items()
    }
    return ImpliedComparison(valued_at=now, points=points, windows=windows, errors=errors)
