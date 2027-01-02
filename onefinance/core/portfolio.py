"""Portfolio returns, attribution and risk from supplied weights and observed prices."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from itertools import pairwise
from math import exp, expm1, fsum, log1p
from statistics import covariance, variance
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.performance import YEAR, PerformanceRow, _metrics, load_levels
from onefinance.core.series import daily_window

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
type Positive = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]

CASH = "cash"
CONFIDENCE = 0.95
TOLERANCE = 1e-6


class _Ticker(FinanceModel):
    symbol: str

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str) -> str:
        return normalize_symbol(value)


class Holding(_Ticker):
    weight: Number
    group: str | None = Field(default=None, min_length=1, max_length=100)


class BenchmarkGroup(_Ticker):
    group: str = Field(min_length=1, max_length=100)
    weight: Number


class CashFlow(FinanceModel):
    date: date
    amount: Number


class PortfolioInput(FinanceModel):
    currency: Literal["USD"]
    start: date
    end: date
    benchmark: str = "SPY"
    holdings: list[Holding] = Field(min_length=1, max_length=50)
    cash_weight: Number = 0.0
    annual_cash_rate: Annotated[float, Field(strict=True, allow_inf_nan=False, gt=-1)] = 0.0
    rebalance: Literal["none", "monthly", "quarterly"]
    initial_value: Positive | None = None
    flows: list[CashFlow] = Field(default_factory=list, max_length=500)
    benchmark_groups: list[BenchmarkGroup] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def consistent(self) -> PortfolioInput:
        if len({h.symbol for h in self.holdings}) != len(self.holdings):
            raise ValueError("Duplicate holding.")
        if abs(fsum([self.cash_weight, *(h.weight for h in self.holdings)]) - 1) > TOLERANCE:
            raise ValueError("Holding weights plus cash_weight must equal 1.")
        if self.flows and self.initial_value is None:
            raise ValueError("Supply initial_value with flows.")
        if self.benchmark_groups:
            names = [g.group for g in self.benchmark_groups]
            if len(set(names)) != len(names):
                raise ValueError("Duplicate benchmark group.")
            if abs(fsum(g.weight for g in self.benchmark_groups) - 1) > TOLERANCE:
                raise ValueError("Benchmark group weights must equal 1.")
            if any(h.group is None for h in self.holdings):
                raise ValueError("Supply a group for each holding with benchmark_groups.")
            if CASH in {*names, *(h.group for h in self.holdings)}:
                raise ValueError("The cash group is reserved for cash_weight.")
        return self


class HoldingResult(FinanceModel):
    symbol: str
    group: str | None
    start_weight_pct: float
    end_weight_pct: float | None
    drift_pp: float | None
    total_return_pct: float | None
    contribution_pp: float | None
    beta: float | None
    variance_share_pct: float | None
    issues: list[str]


class MoneyWeighted(FinanceModel):
    initial_value: float
    ending_value: float
    net_flows: float
    gain: float
    period_return_pct: float | None
    annualized_return_pct: float | None


class GroupEffect(FinanceModel):
    group: str
    portfolio_weight_pct: float
    benchmark_weight_pct: float
    allocation_pp: float
    selection_pp: float


class Attribution(FinanceModel):
    basis: str = (
        "Brinson effects per rebalance period, linked with Carino factors. "
        "Selection includes interaction."
    )
    benchmark_return_pct: float
    excess_return_pp: float
    groups: list[GroupEffect]


class WeightConcentration(FinanceModel):
    gross_exposure_pct: float
    net_exposure_pct: float
    largest_symbol: str
    largest_weight_pct: float
    effective_holdings: float


class RiskAttribution(FinanceModel):
    weight_basis: Literal["ending", "starting"]
    covered_weight_pct: float
    uncovered_weight_pct: float
    annualized_volatility_pct: float
    beta: float | None
    largest_variance_symbol: str | None
    effective_risk_holdings: float | None


class PortfolioReport(FinanceModel):
    currency: str
    benchmark: str
    start: date
    end: date
    sample_size: int
    rebalance: str
    rebalance_dates: list[date]
    rebalance_traded_pct: float | None
    performance: PerformanceRow | None
    benchmark_performance: PerformanceRow
    money_weighted: MoneyWeighted | None
    holdings: list[HoldingResult]
    cash_start_weight_pct: float
    cash_end_weight_pct: float | None
    cash_contribution_pp: float | None
    concentration: WeightConcentration
    risk: RiskAttribution | None
    attribution: Attribution | None
    excluded: dict[str, list[str]]
    assumptions: list[str]
    source: str = "yfinance"
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["caller", self.source],
            data_quality="partial" if self.excluded else "complete",
        )


def _rebalances(days: list[date], rule: str) -> list[int]:
    """Session indexes at the last close of each period inside the window."""
    if rule == "none":
        return []
    months = 1 if rule == "monthly" else 3
    return [
        i
        for i, (a, b) in enumerate(pairwise(days))
        if i and (a.year, (a.month - 1) // months) != (b.year, (b.month - 1) // months)
    ]


def _money_weighted(
    days: list[date], index: list[float], initial: float, flows: list[CashFlow]
) -> MoneyWeighted:
    """Flows arrive after the close and buy the portfolio at its current weights."""
    position = {day: i for i, day in enumerate(days)}
    amounts: dict[int, float] = defaultdict(float)
    for flow in flows:
        i = position.get(flow.date)
        if i is None or not 0 < i < len(days) - 1:
            raise InvalidArgumentError(f"{flow.date} is not a session inside the window.")
        amounts[i] += flow.amount
    value, last = initial, 0
    for i in sorted(amounts):
        value = value * index[i] / index[last] + amounts[i]
        last = i
        if value <= 0:
            raise InvalidArgumentError(f"The {days[i]} withdrawal exceeds the portfolio value.")
    ending = value * index[-1] / index[last]
    span = (days[-1] - days[0]).days
    cash = [
        (0.0, initial),
        *(((days[i] - days[0]).days / span, v) for i, v in sorted(amounts.items())),
        (1.0, -ending),
    ]
    growth = _internal_growth(cash)
    net = fsum(amounts.values())
    return MoneyWeighted(
        initial_value=initial,
        ending_value=ending,
        net_flows=net,
        gain=ending - initial - net,
        period_return_pct=None if growth is None else 100 * expm1(growth),
        annualized_return_pct=None if growth is None else 100 * expm1(growth * 365 / span),
    )


def _internal_growth(cash: list[tuple[float, float]]) -> float | None:
    """Solve the log growth over the window. Several or no solutions give None."""

    def balance(x: float) -> float:
        return fsum(amount * exp(x * (1 - t)) for t, amount in cash)

    grid = [i / 20 for i in range(-140, 141)]
    signs = [balance(x) > 0 for x in grid]
    brackets = [i for i, (a, b) in enumerate(pairwise(signs)) if a != b]
    if len(brackets) != 1:
        return None
    low, high = grid[brackets[0]], grid[brackets[0] + 1]
    side = signs[brackets[0]]
    for _ in range(60):
        middle = (low + high) / 2
        if (balance(middle) > 0) == side:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _period(levels: list[float], a: int, b: int) -> float:
    return levels[b] / levels[a] - 1


def _attribute(
    packet: PortfolioInput,
    levels: dict[str, list[float]],
    cash: list[float],
    index: list[float],
    cuts: list[int],
) -> Attribution:
    weights: dict[str, float] = defaultdict(float)
    for h in packet.holdings:
        weights[h.group or ""] += h.weight
    if packet.cash_weight:
        weights[CASH] = packet.cash_weight
    reference = {g.group: g for g in packet.benchmark_groups}
    names = list(dict.fromkeys([*reference, *weights]))
    periods = []
    growth = 1.0
    for a, b in pairwise(cuts):
        earned: dict[str, float] = defaultdict(float)
        for h in packet.holdings:
            earned[h.group or ""] += h.weight * _period(levels[h.symbol], a, b)
        earned[CASH] += packet.cash_weight * _period(cash, a, b)
        returns = {k: _period(levels[g.symbol], a, b) for k, g in reference.items()}
        total = fsum(g.weight * returns[k] for k, g in reference.items())
        effects = {}
        for name in names:
            group = reference.get(name)
            # A group outside the benchmark has no reference return to select against.
            held = weights[name] * returns[name] if group else earned[name]
            base = group.weight * returns[name] if group else 0.0
            active = weights[name] - (group.weight if group else 0.0)
            effects[name] = (held - base - active * total, earned[name] - held)
        growth *= 1 + total
        periods.append((_period(index, a, b), total, effects))
    if growth <= 0 or any(1 + total <= 0 for _, total, _ in periods):
        raise InsufficientDataError("The benchmark group weights lose their entire value.")
    scale = _carino(index[-1] - 1, growth - 1)
    factors = [_carino(p, total) / scale for p, total, _ in periods]
    return Attribution(
        benchmark_return_pct=100 * (growth - 1),
        excess_return_pp=100 * (index[-1] - growth),
        groups=[
            GroupEffect(
                group=name,
                portfolio_weight_pct=100 * weights[name],
                benchmark_weight_pct=100 * (reference[name].weight if name in reference else 0),
                allocation_pp=100
                * fsum(k * e[name][0] for k, (_, _, e) in zip(factors, periods, strict=True)),
                selection_pp=100
                * fsum(k * e[name][1] for k, (_, _, e) in zip(factors, periods, strict=True)),
            )
            for name in names
        ],
    )


def _carino(portfolio: float, benchmark: float) -> float:
    gap = portfolio - benchmark
    if abs(gap) < 1e-12:
        return 1 / (1 + portfolio)
    return (log1p(portfolio) - log1p(benchmark)) / gap


def _effective(shares: list[float]) -> float:
    return fsum(shares) ** 2 / fsum(v * v for v in shares)


def build_portfolio(
    client: OneFinanceClient, inputs: dict[str, Any], no_cache: bool
) -> PortfolioReport:
    try:
        packet = PortfolioInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if not any(h.weight for h in packet.holdings):
        raise InvalidArgumentError("Supply at least one nonzero holding weight.")
    benchmark = normalize_symbol(packet.benchmark)
    _, last = daily_window(packet.end.isoformat(), 0)
    days = expected_sessions(benchmark, packet.start, packet.end)
    if not days or days[0] != packet.start or days[-1] != packet.end or last != packet.end:
        raise InvalidArgumentError("Use completed NYSE sessions for start and end.")
    n = len(days) - 1
    if not 20 <= n <= 1260:
        raise InvalidArgumentError("Use a window of 20–1260 daily returns.")

    base = load_levels(client, benchmark, days, no_cache, required=True)
    if isinstance(base, list):
        raise InsufficientDataError(f"Unusable benchmark {benchmark}: {', '.join(base)}")
    symbols = dict.fromkeys(
        [*(h.symbol for h in packet.holdings), *(g.symbol for g in packet.benchmark_groups)]
    )
    symbols.pop(benchmark, None)
    loaded = {
        benchmark: base,
        **client.batch(
            lambda s: load_levels(client, s, days, no_cache), list(symbols), max_workers=2
        ),
    }
    levels = {s: r[0] for s, r in loaded.items() if isinstance(r, tuple)}
    excluded = {s: r for s, r in loaded.items() if isinstance(r, list)}
    stamp = min(r[1] for r in loaded.values() if isinstance(r, tuple))

    rate = expm1(log1p(packet.annual_cash_rate) / YEAR)
    cash = [(1 + rate) ** i for i in range(n + 1)]
    returns = {s: [b / a - 1 for a, b in pairwise(v)] for s, v in levels.items()}
    market = returns[benchmark]
    mass = (1 - CONFIDENCE) * n

    def metrics(series: list[float], changes: list[float]) -> PerformanceRow:
        return _metrics(days, series, changes, market, rate, mass, n, False, stamp)

    cuts = [0, *_rebalances(days, packet.rebalance), n]
    covered = [h for h in packet.holdings if h.symbol in levels]
    index: list[float] | None = None
    ending: dict[str, float] = {}
    earned: dict[str, float] = {}
    cash_end = cash_earned = traded = None
    if len(covered) == len(packet.holdings):
        index = [1.0]
        earned = dict.fromkeys((h.symbol for h in covered), 0.0)
        cash_earned = traded = 0.0
        for a, b in pairwise(cuts):
            start = index[a]
            for i in range(a + 1, b + 1):
                change = fsum(h.weight * _period(levels[h.symbol], a, i) for h in covered)
                index.append(start * (1 + change + packet.cash_weight * _period(cash, a, i)))
            if min(index) <= 0:
                raise InsufficientDataError("The supplied weights lose the entire portfolio.")
            growth = index[b] / start
            for h in covered:
                change = _period(levels[h.symbol], a, b)
                earned[h.symbol] += start * h.weight * change
                ending[h.symbol] = h.weight * (1 + change) / growth
            cash_earned += start * packet.cash_weight * _period(cash, a, b)
            cash_end = packet.cash_weight * cash[b] / cash[a] / growth
            if b < n:
                traded += fsum(abs(h.weight - ending[h.symbol]) for h in covered)

    # Unknown prices leave drift unknown, so covered risk uses the supplied weights.
    weights = ending if index else {h.symbol: h.weight for h in covered}
    spread = variance(market)
    betas = {
        h.symbol: covariance(returns[h.symbol], market) / spread if spread else None
        for h in covered
    }
    risk = None
    shares: dict[str, float] = {}
    if covered:
        combined = [fsum(w * returns[s][i] for s, w in weights.items()) for i in range(n)]
        total = variance(combined)
        # Identical daily returns leave only rounding noise, with no variance to attribute.
        if total > 1e-20:
            shares = {s: w * covariance(returns[s], combined) / total for s, w in weights.items()}
        risk = RiskAttribution(
            weight_basis="ending" if index else "starting",
            covered_weight_pct=100 * fsum(h.weight for h in covered),
            uncovered_weight_pct=100
            * fsum(h.weight for h in packet.holdings if h.symbol in excluded),
            annualized_volatility_pct=100 * (total * YEAR) ** 0.5,
            beta=fsum(w * covariance(returns[s], market) for s, w in weights.items()) / spread
            if spread
            else None,
            largest_variance_symbol=max(shares, key=lambda s: abs(shares[s])) if shares else None,
            effective_risk_holdings=_effective(list(shares.values()))
            if shares and min(shares.values()) >= 0
            else None,
        )

    current = ending if index else {h.symbol: h.weight for h in packet.holdings}
    largest = max(current, key=lambda s: abs(current[s]))
    gross = [abs(v) for v in current.values()]
    attribution = None
    if index and packet.benchmark_groups and not excluded:
        attribution = _attribute(packet, levels, cash, index, cuts)
    return PortfolioReport(
        currency=packet.currency,
        benchmark=benchmark,
        start=days[0],
        end=days[-1],
        sample_size=n,
        rebalance=packet.rebalance,
        rebalance_dates=[days[i] for i in cuts[1:-1]],
        rebalance_traded_pct=None if traded is None else 100 * traded,
        performance=metrics(index, [b / a - 1 for a, b in pairwise(index)]) if index else None,
        benchmark_performance=metrics(levels[benchmark], market),
        money_weighted=_money_weighted(days, index, packet.initial_value, packet.flows)
        if index and packet.initial_value is not None
        else None,
        holdings=[
            HoldingResult(
                symbol=h.symbol,
                group=h.group,
                start_weight_pct=100 * h.weight,
                end_weight_pct=100 * ending[h.symbol] if index else None,
                drift_pp=100 * (ending[h.symbol] - h.weight) if index else None,
                total_return_pct=100 * _period(levels[h.symbol], 0, n)
                if h.symbol in levels
                else None,
                contribution_pp=100 * earned[h.symbol] if index else None,
                beta=betas.get(h.symbol),
                variance_share_pct=100 * shares[h.symbol] if h.symbol in shares else None,
                issues=excluded.get(h.symbol, []),
            )
            for h in packet.holdings
        ],
        cash_start_weight_pct=100 * packet.cash_weight,
        cash_end_weight_pct=None if cash_end is None else 100 * cash_end,
        cash_contribution_pp=None if cash_earned is None else 100 * cash_earned,
        concentration=WeightConcentration(
            gross_exposure_pct=100 * fsum(gross),
            net_exposure_pct=100 * fsum(current.values()),
            largest_symbol=largest,
            largest_weight_pct=100 * current[largest],
            effective_holdings=_effective(gross),
        ),
        risk=risk,
        attribution=attribution,
        excluded=excluded,
        assumptions=[
            "All values are in USD. No currency is converted. Other listings are excluded.",
            "Supplied weights apply at the start close. Dividends are reinvested in their holding.",
            "Rebalancing restores the supplied weights at the last close of each period."
            if packet.rebalance != "none"
            else "Weights drift without rebalancing.",
            "External flows follow the close and trade every holding and cash at current weights.",
            "Cash earns annual_cash_rate, which is also the risk-free rate.",
            "Trading costs, taxes, borrow fees and margin interest are excluded.",
            "Risk applies fixed weights to past daily returns. It is not a forecast.",
        ],
        fetched_at=stamp,
    )
