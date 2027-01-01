"""Read-only fill and exit scenarios for a caller-defined equity trade."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, model_validator

from onefinance.cache.manager import expected_sessions, last_expected_session, uses_nyse_calendar
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, PriceBar, Symbol
from onefinance.core.series import daily_prices

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Positive = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
type Shares = Annotated[int, Field(strict=True, ge=0)]


class Entry(FinanceModel):
    price: Positive
    fraction: Positive = Field(le=1)


class Target(FinanceModel):
    price: Positive
    rationale: str = Field(min_length=1, max_length=1000)
    horizon_sessions: int = Field(strict=True, gt=0)


class TradePlan(FinanceModel):
    symbol: Symbol
    side: Literal["long", "short"]
    as_of: date
    through: date | None = None
    capital: Positive
    risk_budget: Positive
    entries: list[Entry] = Field(min_length=1, max_length=20)
    partial_shares: list[Shares] | None = None
    stop: Positive
    targets: list[Target] = Field(min_length=1, max_length=20)
    slippage_bps: Positive = Field(lt=10000)
    gap_price: Positive

    @property
    def sign(self) -> int:
        return 1 if self.side == "long" else -1

    @model_validator(mode="after")
    def validate_plan(self) -> TradePlan:
        if not uses_nyse_calendar(self.symbol):
            raise ValueError("Use a US equity ticker.")
        if self.as_of != last_expected_session(self.as_of):
            raise ValueError("Use a completed US session for as_of.")
        if self.through is not None and (
            self.through != last_expected_session(self.through)
            or not 1 <= (self.through - self.as_of).days <= 366
        ):
            raise ValueError("Use a later completed session within 366 days for through.")
        if sum(Decimal(str(e.fraction)) for e in self.entries) > 1:
            raise ValueError("Entry fractions exceed available capital.")
        signed = [self.sign * e.price for e in self.entries]
        if not self.sign * self.gap_price < self.sign * self.stop < min(signed):
            raise ValueError("Place the stop beyond every entry and the gap beyond the stop.")
        if any(self.sign * t.price <= max(signed) for t in self.targets):
            raise ValueError("Place each target beyond every entry on the profitable side.")
        return self


class BarConflict(FinanceModel):
    date: date
    entry_indexes: list[int]
    stop: bool
    target_indexes: list[int]
    gap_through_stop: bool
    ambiguous_order: bool


class MarketContext(FinanceModel):
    source: str | None = None
    fetched_at: datetime | None = None
    atr14: float | None = None
    atr_start: date | None = None
    atr_sessions: int = 0
    last_close: float | None = None
    reviewed_sessions: int = 0
    flags: list[BarConflict] = []
    error: str | None = None


class Reward(FinanceModel):
    target_index: int
    exit_price: float
    pnl: float
    reward_to_risk: float | None
    distance_atr: float | None


class ExitScenario(FinanceModel):
    case: Literal["planned", "slippage", "gap"]
    weighted_cost: float
    notional: float
    unallocated_cash: float
    cash_shortfall: float
    stop_execution: float
    stop_distance_atr: float | None
    loss: float
    exceeds_budget: bool
    targets: list[Reward]


class Fill(FinanceModel):
    name: str
    entry_shares: list[int]
    shares: int
    notional: float
    unallocated_cash: float
    loss: float
    cases: list[ExitScenario]


class TradeReview(FinanceModel):
    plan: TradePlan
    market: MarketContext
    fills: list[Fill]


def _flag(plan: TradePlan, bar: PriceBar, previous: float) -> BarConflict | None:
    entries = [i for i, e in enumerate(plan.entries) if bar.low <= e.price <= bar.high]
    targets = [i for i, t in enumerate(plan.targets) if bar.low <= t.price <= bar.high]
    stop = bar.low <= plan.stop <= bar.high
    gap = plan.sign * bar.open < plan.sign * plan.stop <= plan.sign * previous
    ambiguous = bool((entries and (stop or targets)) or (stop and targets))
    if not ambiguous and not gap:
        return None
    return BarConflict(
        date=bar.date,
        entry_indexes=entries,
        stop=stop,
        target_indexes=targets,
        gap_through_stop=gap,
        ambiguous_order=ambiguous,
    )


def market_context(client: OneFinanceClient, plan: TradePlan, no_cache: bool) -> MarketContext:
    from onefinance.charts.analysis import atr14

    end = plan.through or plan.as_of
    try:
        series = daily_prices(
            client, plan.symbol, str(end), "yfinance", no_cache, 400 + (end - plan.as_of).days
        )
        meta = series.metadata
        # Leading sessions can precede the IPO. Require the actual planning
        # session and a contiguous, settled series from the first available bar.
        if (
            set(meta["comparison_issues"]) - {"incomplete_or_unexpected_sessions"}
            or meta["source"] != "yfinance"
            or [b.date for b in series.bars]
            != expected_sessions(plan.symbol, series.bars[0].date, end)
        ):
            raise InsufficientDataError("Unverified US listing, currency or split basis.")
        bars = [b for b in series.bars if b.date <= plan.as_of]
        if not bars or bars[-1].date != plan.as_of:
            raise InsufficientDataError("No planning session close.")
    except FinanceError as exc:
        return MarketContext(error=exc.effective_code)
    atr = atr14(bars)
    flags = []
    previous = bars[-1].close
    for bar in series.bars[len(bars) :]:
        item = _flag(plan, bar, previous)
        if item:
            flags.append(item)
        previous = bar.close
    valid = atr is not None and atr > 0 and isfinite(atr)
    return MarketContext(
        source=meta["source"],
        fetched_at=min(b.fetched_at for b in series.bars),
        atr14=atr if valid else None,
        atr_start=bars[0].date,
        atr_sessions=len(bars),
        last_close=bars[-1].close,
        reviewed_sessions=len(series.bars) - len(bars),
        flags=flags,
        error=None if valid else "ATR_UNAVAILABLE",
    )


def _number(value: Decimal) -> float:
    converted = float(value)
    if not isfinite(converted):
        raise InvalidArgumentError("Trade plan exceeds the numeric range.")
    return converted


def _case(
    plan: TradePlan,
    shares: int,
    cost: Decimal,
    atr: float | None,
    case: Literal["planned", "slippage", "gap"],
) -> ExitScenario:
    def distance(value: Decimal) -> float | None:
        return _number(value / Decimal(str(atr))) if atr else None

    sign = plan.sign
    slip = Decimal(str(plan.slippage_bps)) * sign / 10000 if case == "slippage" else Decimal(0)
    notional = cost * (1 + slip)
    weighted = notional / shares
    cash = Decimal(str(plan.capital)) - notional
    stop = Decimal(str(plan.gap_price if case == "gap" else plan.stop)) * (1 - slip)
    loss = sign * (notional - stop * shares)
    rewards = []
    for i, target in enumerate(plan.targets):
        exit_price = Decimal(str(target.price)) * (1 - slip)
        pnl = sign * (exit_price * shares - notional)
        rewards.append(
            Reward(
                target_index=i,
                exit_price=_number(exit_price),
                pnl=_number(pnl),
                reward_to_risk=_number(pnl / loss),
                distance_atr=distance(pnl / shares),
            )
        )
    return ExitScenario(
        case=case,
        weighted_cost=_number(weighted),
        notional=_number(notional),
        unallocated_cash=max(0.0, _number(cash)),
        cash_shortfall=max(0.0, _number(-cash)),
        stop_execution=_number(stop),
        stop_distance_atr=distance(loss / shares),
        loss=_number(loss),
        exceeds_budget=loss > Decimal(str(plan.risk_budget)),
        targets=rewards,
    )


def review_trade(client: OneFinanceClient, plan: TradePlan, no_cache: bool) -> TradeReview:
    capital = Decimal(str(plan.capital))
    prices = [Decimal(str(e.price)) for e in plan.entries]
    sizes = [
        int(capital * Decimal(str(e.fraction)) / price)
        for e, price in zip(plan.entries, prices, strict=True)
    ]
    if min(sizes) < 1 or sum(sizes) > 2**53 - 1:
        raise InvalidArgumentError(
            "Each entry must fund at least one share within exact integer range."
        )
    orders = {"no_fill": [0] * len(sizes)}
    for i in range(1, len(sizes) + 1):
        orders[f"first_{i}" if i < len(sizes) else "full"] = sizes[:i] + [0] * (len(sizes) - i)
    if plan.partial_shares is not None:
        partial = plan.partial_shares
        if (
            len(partial) != len(sizes)
            or any(q > n for q, n in zip(partial, sizes, strict=True))
            or partial in orders.values()
        ):
            raise InvalidArgumentError(
                "Supply a distinct partial share count per entry within planned sizes."
            )
        orders["partial"] = partial
    market = market_context(client, plan, no_cache)
    fills = []
    for name, quantities in orders.items():
        shares = sum(quantities)
        cost = sum((p * q for p, q in zip(prices, quantities, strict=True)), Decimal(0))
        cases = []
        if shares:
            cases = [
                _case(plan, shares, cost, market.atr14, kind)
                for kind in ("planned", "slippage", "gap")
            ]
        fills.append(
            Fill(
                name=name,
                entry_shares=quantities,
                shares=shares,
                notional=_number(cost),
                unallocated_cash=_number(capital - cost),
                loss=cases[0].loss if cases else 0,
                cases=cases,
            )
        )
    return TradeReview(plan=plan, market=market, fills=fills)
