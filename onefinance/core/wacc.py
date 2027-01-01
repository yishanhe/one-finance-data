"""USD capital weights, trailing market beta and explicit premium assumptions."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from math import isfinite
from statistics import linear_regression
from typing import TYPE_CHECKING, Any

from onefinance.cache.manager import completed_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.drivers import annual_inputs, matching_balances
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel, PriceBar
from onefinance.core.trends import amount, divide, effective_tax

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class CostOfCapital(FinanceModel):
    symbol: str
    currency: str = "USD"
    fiscal_date: date
    opening_balance_date: date | None
    curve_date: date | None
    treasury_10y: float | None
    benchmark: str
    beta_start: date
    beta_end: date
    observations: int
    beta: float | None
    equity_premium: float
    cost_of_equity: float | None
    market_cap: float | None
    market_cap_fetched_at: datetime | None
    opening_debt: float | None
    closing_debt: float | None
    debt_value: float | None
    debt_basis: str
    equity_weight: float | None
    debt_weight: float | None
    interest_expense: float | None
    pretax_debt_cost: float | None
    effective_tax_rate: float | None
    wacc: float | None
    assumptions: list[str]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            data_quality="partial" if self.errors or self.wacc is None else "complete",
        )


def _returns(bars: list[PriceBar], symbol: str, sessions: list[date]) -> list[float] | None:
    # A covering cache hit can contain bars from another provider.
    prices = {
        b.date: b.adj_close
        for b in bars
        if b.symbol == symbol and b.source == "yfinance" and b.adj_close > 0
    }
    if any(d not in prices for d in sessions):
        return None
    return [prices[b] / prices[a] - 1 for a, b in zip(sessions, sessions[1:], strict=False)]


def build_wacc(
    client: OneFinanceClient,
    symbol: str,
    *,
    equity_premium: float,
    benchmark: str,
    market_debt: float | None,
    no_cache: bool,
) -> CostOfCapital:
    symbol = normalize_symbol(symbol)
    benchmark = normalize_symbol(benchmark)
    if not 0 <= equity_premium < 1:
        raise InvalidArgumentError("Supply equity_premium as a fraction from 0 to below 1.")
    if market_debt is not None and (not isfinite(market_debt) or market_debt < 0):
        raise InvalidArgumentError("Supply a nonnegative market value of debt in USD.")
    income, sheets, _, errors = annual_inputs(client, symbol, no_cache, cashflow=False)
    fy = income[0]
    opening, closing = matching_balances(fy, sheets)
    stamps = [r.fetched_at for r in (fy, opening, closing) if r]
    sources = {"caller", "yfinance"}
    if fy.currency != "USD" or not fy.currency_confirmed:
        errors["statements"] = "USD_REQUIRED"
        opening = closing = None
    d0, d1 = amount(opening, "total_debt"), amount(closing, "total_debt")
    interest = amount(fy, "interest_expense") if "statements" not in errors else None
    tax = effective_tax(fy)
    average = (d0 + d1) / 2 if d0 is not None and d1 is not None and min(d0, d1) >= 0 else None
    kd = divide(interest, average) if interest is not None and interest >= 0 else None
    debt = market_debt if market_debt is not None else d1
    if debt is None or debt < 0 or (debt == 0 and d1 is not None and d1 > 0):
        debt = None
        errors["debt_value"] = "MISSING_OR_INCONSISTENT"
    if debt and kd is None:
        errors["pretax_debt_cost"] = "MISSING_INTEREST_OR_AVERAGE_DEBT"
    if debt and tax is None:
        errors["tax"] = "MISSING_OR_OUT_OF_RANGE"

    cap = cap_time = None
    try:
        info = client.get_info(symbol, provider="yfinance", no_cache=no_cache)
        stamps.append(info.fetched_at)
        if (
            info.symbol == symbol
            and info.currency == "USD"
            and info.market_cap
            and info.market_cap > 0
        ):
            cap = info.market_cap
            cap_time = info.fetched_at
        else:
            errors["market_cap"] = "POSITIVE_USD_REQUIRED"
    except FinanceError as exc:
        errors["market_cap"] = exc.effective_code
    weight = cap / (cap + debt) if cap and debt is not None else None

    sessions = completed_sessions(253)
    start, end = sessions[0], sessions[-1]
    rf = curve_date = None
    try:
        rates = client.get_treasury_rates(
            start=end - timedelta(days=10), end=end, no_cache=no_cache
        )
        curve = max(
            (
                r
                for r in rates
                if end - timedelta(days=10) <= r.date <= end and r.year_10 is not None
            ),
            key=lambda r: r.date,
            default=None,
        )
        if curve and curve.year_10 is not None:
            rf = curve.year_10 / 100
            curve_date = curve.date
            stamps.append(curve.fetched_at)
            sources.add(curve.source)
        else:
            errors["treasury_10y"] = "NO_RECENT_CURVE"
    except FinanceError as exc:
        errors["treasury_10y"] = exc.effective_code

    def returns(ticker: str) -> list[float] | None:
        try:
            bars = client.get_price_history(
                ticker, start, end, provider="yfinance", no_cache=no_cache
            )
        except FinanceError as exc:
            errors[ticker] = exc.effective_code
            return None
        stamps.extend(b.fetched_at for b in bars)
        result = _returns(bars, ticker, sessions)
        if not result:
            errors[ticker] = "INCOMPLETE_ADJUSTED_HISTORY"
        return result

    x = returns(benchmark)
    y = returns(symbol) if symbol != benchmark else x
    beta = None
    if x and y:
        if max(x) > min(x):
            beta = linear_regression(x, y).slope
        else:
            errors["beta"] = "ZERO_BENCHMARK_VARIANCE"
    ke = rf + beta * equity_premium if rf is not None and beta is not None else None
    result = None
    if ke is not None and weight is not None and "statements" not in errors:
        if debt == 0:
            result = ke
        elif kd is not None and tax is not None:
            result = weight * ke + (1 - weight) * kd * (1 - tax)
    return CostOfCapital(
        symbol=symbol,
        fiscal_date=fy.fiscal_date,
        opening_balance_date=opening.fiscal_date if opening else None,
        curve_date=curve_date,
        treasury_10y=rf,
        benchmark=benchmark,
        beta_start=start,
        beta_end=end,
        observations=len(x) if x and y else 0,
        beta=beta,
        equity_premium=equity_premium,
        cost_of_equity=ke,
        market_cap=cap,
        market_cap_fetched_at=cap_time,
        opening_debt=d0,
        closing_debt=d1,
        debt_value=debt,
        debt_basis="caller_market_value" if market_debt is not None else "year_end_book_proxy",
        equity_weight=weight,
        debt_weight=1 - weight if weight is not None else None,
        interest_expense=interest,
        pretax_debt_cost=kd,
        effective_tax_rate=tax,
        wacc=result,
        assumptions=[
            "Caller supplies the equity risk premium as a fraction.",
            "CAPM uses the 10-year Treasury and 252 daily adjusted returns with an intercept.",
            "Annual interest over average book debt estimates pretax debt cost.",
            "Use effective tax for the shield. Include equity and debt only.",
        ],
        sources=sorted(sources),
        errors=errors,
        fetched_at=min(stamps),
    )
