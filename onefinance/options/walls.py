"""Near-expiry open interest by strike relative to a settled reference close."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import OptionChain
from onefinance.core.status import DataStatusValue
from onefinance.options.chains import fetch_chains
from onefinance.options.core import _find_gamma_flip, assess_oi_reliability, compute_max_pain


@dataclass(frozen=True)
class Wall:
    strike: float
    oi: int


@dataclass(frozen=True)
class Walls:
    # Top-level completeness; wall_status keeps the domain reason
    # (incomplete / unreliable / missing_side / disabled / ...).
    status: DataStatusValue
    wall_status: str
    call: Wall | None = None
    put: Wall | None = None
    expirations: tuple[date, ...] = ()
    failed: tuple[date, ...] = ()
    sources: tuple[str, ...] = ()
    fetched_at: datetime | None = None
    warning: str | None = None
    secondary_call: Wall | None = None
    secondary_put: Wall | None = None
    profile: tuple[tuple[float, int, int], ...] = ()
    max_pain: float | None = None
    gamma_flip: float | None = None


def _totals(chains: list[OptionChain], *, calls: bool) -> Counter[float]:
    totals: Counter[float] = Counter()
    for chain in chains:
        for contract in chain.calls if calls else chain.puts:
            k, oi = contract.strike, contract.open_interest
            if isfinite(k) and k > 0 and oi and oi > 0:
                totals[k] += oi
    return totals


def _rank(totals: Counter[float], close: float, sign: int) -> tuple[Wall | None, Wall | None]:
    strikes = sorted(
        (k for k in totals if sign * (k - close) > 0), key=lambda k: (-totals[k], abs(k - close))
    )
    top = [Wall(k, totals[k]) for k in strikes[:2]]
    return (top[0] if top else None, top[1] if len(top) > 1 else None)


def option_walls(
    client: OneFinanceClient,
    symbol: str,
    close: float,
    count: int = 6,
    *,
    no_cache: bool = False,
    provider: str | None = None,
    profile: bool = False,
    max_pain: bool = False,
    gamma_flip: bool = False,
) -> Walls:
    """Omit walls when any selected chain failed or has suspect OI."""
    if not 1 <= count <= 24:
        raise InvalidArgumentError("Use 1–24 expirations.")
    now = get_clock().now().astimezone(ZoneInfo("America/New_York"))
    selected: list[date] = []
    try:
        dates = client.get_options_expirations(symbol, no_cache=no_cache, provider=provider)
        selected = sorted(
            {d for d in dates if d > now.date() or (d == now.date() and now.time() < time(16))}
        )[:count]
        chains, failed = fetch_chains(client, symbol, selected, no_cache, provider)
    except FinanceError as exc:
        return Walls(
            "unavailable",
            "unavailable",
            failed=tuple(selected),
            warning=f"Option walls unavailable ({exc.effective_code}).",
        )
    used = tuple(sorted(c.expiration_date for c in chains))
    sources = tuple(sorted({c.source for c in chains}))
    oldest = min(c.fetched_at for c in chains)
    if (
        failed
        or used != tuple(selected)
        or any(c.symbol != symbol or not c.calls or not c.puts for c in chains)
    ):
        return Walls(
            "partial",
            "incomplete",
            expirations=used,
            failed=tuple(failed),
            sources=sources,
            fetched_at=oldest,
            warning="Incomplete option chains. Walls omitted.",
        )
    for sample in [chains, *([c] for c in chains)]:
        reliable, reason = assess_oi_reliability(sample)
        if not reliable or not any(
            (x.open_interest or 0) > 0 for c in sample for x in (*c.calls, *c.puts)
        ):
            return Walls(
                "unavailable",
                "unreliable",
                expirations=used,
                sources=sources,
                fetched_at=oldest,
                warning=reason or "No positive open interest. Walls omitted.",
            )
    calls = _totals(chains, calls=True)
    puts = _totals(chains, calls=False)
    call, call2 = _rank(calls, close, 1)
    put, put2 = _rank(puts, close, -1)
    complete = call and put
    nearest = min(chains, key=lambda c: c.expiration_date)
    pain = None
    if max_pain:
        pain = compute_max_pain(
            nearest, fetched_at=nearest.fetched_at, source=nearest.source
        ).max_pain_strike
    flip = None
    if gamma_flip:
        # Zero-day IV cannot be repriced by the daily Black-Scholes model.
        eligible = [c for c in chains if c.expiration_date > now.date()]
        if any(
            x.implied_volatility and x.implied_volatility > 0 and x.open_interest
            for c in eligible
            for x in (*c.calls, *c.puts)
        ):
            flip = _find_gamma_flip(eligible, close, as_of=now.date(), risk_free_rate=None)
    return Walls(
        "ok" if complete else "partial",
        "ok" if complete else "missing_side",
        call,
        put,
        used,
        sources=sources,
        fetched_at=oldest,
        warning=None
        if complete
        else "Missing positive OI above or below the close. Affected wall omitted.",
        secondary_call=call2,
        secondary_put=put2,
        profile=tuple((k, calls[k], puts[k]) for k in sorted(calls.keys() | puts.keys()))
        if profile
        else (),
        max_pain=pain,
        gamma_flip=flip,
    )
