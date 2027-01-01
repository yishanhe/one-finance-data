"""Deterministic year-end DCF and constant-growth inversion for positive flows."""

from __future__ import annotations

from math import isfinite
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import DCFValuation, FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Projection(FinanceModel):
    year: int
    growth: float
    unlevered_fcf: float
    present_value: float


class Sensitivity(FinanceModel):
    wacc: float
    terminal_growth: float
    value_per_share: float | None
    exclusion: str | None


class DiscountedCashFlow(FinanceModel):
    symbol: str
    currency: str = "USD"
    base_fcf: float
    wacc: float
    terminal_growth: float
    net_debt: float
    shares: float
    price: float
    projections: list[Projection]
    terminal_value: float
    discounted_terminal_value: float
    terminal_share_of_ev: float
    enterprise_value: float
    equity_value: float
    value_per_share: float
    implied_annual_growth: float | None
    reverse_exclusion: str | None
    sensitivity: list[Sensitivity]
    provider_dcf: DCFValuation | None
    provider_error: str | None
    assumptions: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = ["caller"]
        if self.provider_dcf:
            sources.append(self.provider_dcf.source)
        return dict(
            sources=sources,
            **(
                {"cache_status": "bypass"}
                if not self.provider_dcf and not self.provider_error
                else {}
            ),
            data_quality="partial" if self.provider_error or self.reverse_exclusion else "complete",
        )


def _checked(value: float) -> float:
    if not isfinite(value):
        raise InvalidArgumentError("DCF inputs exceed the supported numeric range.")
    return value


def _implied(base: float, years: int, wacc: float, terminal: float, target: float) -> float | None:
    if target <= 0:
        return None

    # EV is strictly increasing for constant growth above -100%. Solve in
    # discounted annual factors to avoid cancellation near that boundary.
    def value(factor: float) -> float:
        flow = base
        total = 0.0
        for _ in range(years):
            flow *= factor
            total += flow
        return total + flow * (1 + terminal) / (wacc - terminal)

    low, high = 0.0, 1.0
    while value(high) < target:
        high = _checked(high * 2)
    for _ in range(120):
        mid = (low + high) / 2
        if value(mid) < target:
            low = mid
        else:
            high = mid
    result = _checked(high * (1 + wacc) - 1)
    if abs(value((1 + result) / (1 + wacc)) - target) > 1e-8 * target:
        raise InvalidArgumentError("Cannot resolve implied growth at this scale.")
    return result


def build_dcf_model(
    client: OneFinanceClient,
    symbol: str,
    *,
    base_fcf: float,
    growth: list[float],
    wacc: float,
    terminal_growth: float,
    net_debt: float,
    shares: float,
    price: float,
    compare: bool,
    no_cache: bool,
) -> DiscountedCashFlow:
    symbol = normalize_symbol(symbol)
    if not 1 <= len(growth) <= 50 or any(not isfinite(g) or g <= -1 for g in growth):
        raise InvalidArgumentError("Supply 1–50 annual growth fractions greater than -1.")
    for x in (base_fcf, shares, price, net_debt, wacc, terminal_growth):
        _checked(x)
    if min(base_fcf, shares, price) <= 0:
        raise InvalidArgumentError("Base unlevered FCF, diluted shares and price must be positive.")
    if not (0 < wacc < 1 and -1 < terminal_growth < wacc):
        raise InvalidArgumentError("Require 0 < WACC < 1 and -1 < terminal growth < WACC.")
    projections = []
    flow = base_fcf
    for year, rate in enumerate(growth, 1):
        flow = _checked(flow * (1 + rate))
        pv = flow / (1 + wacc) ** year
        if pv <= 0:
            raise InvalidArgumentError("Projected cash flow is too small.")
        projections.append(Projection(year=year, growth=rate, unlevered_fcf=flow, present_value=pv))

    def valuation(discount: float, terminal: float) -> tuple[float, float, float]:
        tv = _checked(flow * (1 + terminal) / (discount - terminal))
        pv_terminal = tv / (1 + discount) ** len(growth)
        ev = _checked(
            sum(p.unlevered_fcf / (1 + discount) ** p.year for p in projections) + pv_terminal
        )
        return tv, pv_terminal, ev

    tv, pv_terminal, ev = valuation(wacc, terminal_growth)
    equity = _checked(ev - net_debt)
    grid = []
    for discount in (wacc - 0.01, wacc, wacc + 0.01):
        for terminal in (terminal_growth - 0.005, terminal_growth, terminal_growth + 0.005):
            valid = 0 < discount < 1 and -1 < terminal < discount
            grid.append(
                Sensitivity(
                    wacc=discount,
                    terminal_growth=terminal,
                    value_per_share=_checked((valuation(discount, terminal)[2] - net_debt) / shares)
                    if valid
                    else None,
                    exclusion=None if valid else "invalid_rate_pair",
                )
            )
    implied = _implied(
        base_fcf, len(growth), wacc, terminal_growth, _checked(price * shares + net_debt)
    )
    provider = None
    error = None
    if compare:
        try:
            provider = client.get_dcf(symbol, no_cache=no_cache)
        except FinanceError as exc:
            error = exc.effective_code
    return DiscountedCashFlow(
        symbol=symbol,
        base_fcf=base_fcf,
        wacc=wacc,
        terminal_growth=terminal_growth,
        net_debt=net_debt,
        shares=shares,
        price=price,
        projections=projections,
        terminal_value=tv,
        discounted_terminal_value=pv_terminal,
        terminal_share_of_ev=pv_terminal / ev,
        enterprise_value=ev,
        equity_value=equity,
        value_per_share=_checked(equity / shares),
        implied_annual_growth=implied,
        reverse_exclusion=None if implied is not None else "nonpositive_implied_ev",
        sensitivity=grid,
        provider_dcf=provider,
        provider_error=error,
        assumptions=[
            "Caller supplies USD flows, debt and shares on a common scale.",
            "Year-end unlevered cash flows with constant WACC and perpetual terminal growth.",
            "Equity equals enterprise value less net debt. No other claims are included.",
            "Reverse DCF holds WACC, horizon and terminal growth fixed.",
        ],
    )
