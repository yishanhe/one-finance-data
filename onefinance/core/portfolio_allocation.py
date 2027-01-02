"""Allocation scenarios from one shared return history.

Current weights are compared with long-only minimum-variance, risk-parity
(equal risk contribution) and maximum-Sharpe allocations estimated from
the same adjusted daily returns, under caller weight floors and caps.
Covariance is the sample covariance, optionally shrunk toward its
diagonal; expected returns are the historical mean or caller-supplied
annual figures. Both are in-sample estimates with wide error bars, so
every scenario also reports realized holdout performance when a holdout
split is requested, kept separate from the estimates. Infeasible bounds
are reported with the conflicting totals instead of being silently
relaxed. Nothing here is a recommendation.
"""

from __future__ import annotations

from datetime import date, datetime
from itertools import pairwise
from math import fsum, sqrt
from statistics import mean
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.performance import YEAR, load_levels
from onefinance.core.series import daily_window

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
type Fraction = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=1)]

TOLERANCE = 1e-6


class AllocationHolding(FinanceModel):
    symbol: str
    weight: Number
    min_weight: Fraction = 0.0
    max_weight: Fraction = 1.0

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str) -> str:
        return normalize_symbol(value)


class CovarianceInput(FinanceModel):
    method: Literal["sample", "shrinkage"] = "sample"
    shrinkage: Fraction = 0.1


class ExpectedReturnsInput(FinanceModel):
    method: Literal["historical", "caller"] = "historical"
    annual: dict[str, Number] = Field(default_factory=dict)


class AllocationInput(FinanceModel):
    currency: Literal["USD"]
    start: date
    end: date
    holdings: list[AllocationHolding] = Field(min_length=2, max_length=25)
    cash_weight: Fraction = 0.0
    risk_free_rate: Number = 0.0
    covariance: CovarianceInput = Field(default_factory=CovarianceInput)
    expected_returns: ExpectedReturnsInput = Field(default_factory=ExpectedReturnsInput)
    holdout_fraction: Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, lt=0.9)] = 0.25
    frontier_points: Annotated[int, Field(strict=True, ge=0, le=25)] = 9

    @model_validator(mode="after")
    def consistent(self) -> AllocationInput:
        if len({h.symbol for h in self.holdings}) != len(self.holdings):
            raise ValueError("Duplicate holding.")
        total = fsum([self.cash_weight, *(h.weight for h in self.holdings)])
        if abs(total - 1) > TOLERANCE:
            raise ValueError("Holding weights plus cash_weight must equal 1.")
        if self.expected_returns.method == "caller":
            supplied = {normalize_symbol(s) for s in self.expected_returns.annual}
            if supplied != {h.symbol for h in self.holdings}:
                raise ValueError("Supply a caller expected return for every holding.")
        return self


class ScenarioWeight(FinanceModel):
    symbol: str
    weight_pct: float
    current_weight_pct: float
    delta_pp: float
    risk_contribution_pct: float | None


class Realized(FinanceModel):
    sample_size: int
    period_return_pct: float
    annualized_volatility_pct: float | None
    sharpe: float | None


class Scenario(FinanceModel):
    name: Literal["current", "minimum_variance", "risk_parity", "maximum_sharpe"]
    weights: list[ScenarioWeight]
    estimated_return_pct: float
    estimated_volatility_pct: float
    estimated_sharpe: float | None
    turnover_one_way_pct: float
    realized: Realized | None
    converged: bool | None
    iterations: int | None


class FrontierPoint(FinanceModel):
    risk_aversion: float
    estimated_return_pct: float
    estimated_volatility_pct: float
    weights_pct: dict[str, float]


class AllocationReport(FinanceModel):
    currency: str
    start: date
    end: date
    sample_size: int
    estimation_sample_size: int
    holdout_sample_size: int
    cash_weight_pct: float
    risk_free_rate_pct: float
    feasible: bool
    conflicts: list[str]
    current_violations: list[str]
    excluded: dict[str, list[str]]
    covariance_method: str
    shrinkage: float | None
    ridge_applied: bool
    expected_return_method: str
    expected_returns_pct: dict[str, float]
    volatilities_pct: dict[str, float]
    scenarios: list[Scenario]
    frontier: list[FrontierPoint]
    assumptions: list[str]
    source: str = "yfinance"
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["caller", self.source],
            data_quality="complete" if self.feasible and not self.excluded else "partial",
        )


# --- small dense linear algebra (no scipy/numpy in the core package) ---


def _matvec(matrix: list[list[float]], vector: list[float]) -> list[float]:
    return [fsum(row[j] * vector[j] for j in range(len(vector))) for row in matrix]


def _quad(matrix: list[list[float]], vector: list[float]) -> float:
    return fsum(v * s for v, s in zip(vector, _matvec(matrix, vector), strict=True))


def _project(
    point: list[float], floors: list[float], caps: list[float], total: float
) -> list[float]:
    """Euclidean projection onto {floors <= w <= caps, sum w = total}."""
    low = min(p - c for p, c in zip(point, caps, strict=True)) - 1.0
    high = max(p - f for p, f in zip(point, floors, strict=True)) + 1.0
    for _ in range(80):
        mid = (low + high) / 2
        clipped = [min(max(p - mid, f), c) for p, f, c in zip(point, floors, caps, strict=True)]
        if fsum(clipped) > total:
            low = mid
        else:
            high = mid
    mid = (low + high) / 2
    return [min(max(p - mid, f), c) for p, f, c in zip(point, floors, caps, strict=True)]


def _feasible_start(
    floors: list[float], caps: list[float], total: float, hint: list[float]
) -> list[float]:
    return _project(hint, floors, caps, total)


def _minimize(
    objective: Any,
    gradient: Any,
    start: list[float],
    floors: list[float],
    caps: list[float],
    total: float,
    *,
    iterations: int = 4000,
) -> tuple[list[float], bool, int]:
    """FISTA projected gradient with backtracking; objective is minimized."""
    point = list(start)
    momentum = list(start)
    step = 1.0
    weight = 1.0
    value = objective(point)
    for index in range(1, iterations + 1):
        grad = gradient(momentum)
        while True:
            candidate = _project(
                [m - step * g for m, g in zip(momentum, grad, strict=True)],
                floors,
                caps,
                total,
            )
            move = [c - m for c, m in zip(candidate, momentum, strict=True)]
            bound = (
                objective(momentum)
                + fsum(g * d for g, d in zip(grad, move, strict=True))
                + fsum(d * d for d in move) / (2 * step)
            )
            if objective(candidate) <= bound + 1e-15 or step < 1e-14:
                break
            step /= 2
        shift = max(abs(c - p) for c, p in zip(candidate, point, strict=True))
        new_weight = (1 + sqrt(1 + 4 * weight * weight)) / 2
        ratio = (weight - 1) / new_weight
        momentum = [c + ratio * (c - p) for c, p in zip(candidate, point, strict=True)]
        point, weight = candidate, new_weight
        step = min(step * 1.05, 1e6)
        value = objective(point)
        if shift < 1e-12:
            return point, True, index
    return point, abs(objective(point) - value) < 1e-15, iterations


def minimum_variance(
    cov: list[list[float]],
    floors: list[float],
    caps: list[float],
    total: float,
    start: list[float],
    *,
    reward: list[float] | None = None,
) -> tuple[list[float], bool, int]:
    """Minimize w'Σw, optionally minus reward'w (frontier sweep)."""
    extra = reward or [0.0] * len(start)
    return _minimize(
        lambda w: _quad(cov, w) - fsum(e * x for e, x in zip(extra, w, strict=True)),
        lambda w: [2 * s - e for s, e in zip(_matvec(cov, w), extra, strict=True)],
        start,
        floors,
        caps,
        total,
    )


def risk_parity(
    cov: list[list[float]],
    floors: list[float],
    caps: list[float],
    total: float,
    start: list[float],
) -> tuple[list[float], bool, int]:
    """Equalize risk-contribution shares w_i(Σw)_i / w'Σw."""
    n = len(start)

    def shares(w: list[float]) -> tuple[list[float], list[float], float]:
        sigma_w = _matvec(cov, w)
        variance = fsum(x * s for x, s in zip(w, sigma_w, strict=True))
        if variance <= 0:
            return [1 / n] * n, sigma_w, variance
        return [x * s / variance for x, s in zip(w, sigma_w, strict=True)], sigma_w, variance

    def objective(w: list[float]) -> float:
        rc, _, _ = shares(w)
        return fsum((r - 1 / n) ** 2 for r in rc)

    def gradient(w: list[float]) -> list[float]:
        rc, sigma_w, variance = shares(w)
        if variance <= 0:
            return [0.0] * n
        grad = []
        for j in range(n):
            total_grad = 0.0
            for i in range(n):
                d_rc = ((sigma_w[i] if i == j else 0.0) + w[i] * cov[i][j]) / variance - rc[
                    i
                ] * 2 * sigma_w[j] / variance
                total_grad += 2 * (rc[i] - 1 / n) * d_rc
            grad.append(total_grad)
        return grad

    return _minimize(objective, gradient, start, floors, caps, total)


def maximum_sharpe(
    cov: list[list[float]],
    excess: list[float],
    floors: list[float],
    caps: list[float],
    total: float,
    starts: list[list[float]],
) -> tuple[list[float], bool, int]:
    """Maximize excess'w / sqrt(w'Σw) from several starts; keep the best."""

    def sharpe(w: list[float]) -> float:
        variance = _quad(cov, w)
        if variance <= 0:
            return float("-inf")
        return fsum(e * x for e, x in zip(excess, w, strict=True)) / sqrt(variance)

    def gradient(w: list[float]) -> list[float]:
        variance = _quad(cov, w)
        if variance <= 0:
            return [0.0] * len(w)
        sigma_w = _matvec(cov, w)
        numerator = fsum(e * x for e, x in zip(excess, w, strict=True))
        return [
            -(e / sqrt(variance) - numerator * s / variance**1.5)
            for e, s in zip(excess, sigma_w, strict=True)
        ]

    best: tuple[list[float], bool, int] | None = None
    for start in starts:
        result = _minimize(
            lambda w: -sharpe(w), gradient, start, floors, caps, total, iterations=2000
        )
        if best is None or sharpe(result[0]) > sharpe(best[0]):
            best = result
    assert best is not None
    return best


def _covariance(
    returns: list[list[float]], method: str, shrinkage: float
) -> tuple[list[list[float]], bool]:
    """Annualized covariance of daily return columns; ridge if singular."""
    n = len(returns)
    days = len(returns[0])
    means = [mean(column) for column in returns]
    cov = [
        [
            YEAR
            * fsum((returns[i][t] - means[i]) * (returns[j][t] - means[j]) for t in range(days))
            / (days - 1)
            for j in range(n)
        ]
        for i in range(n)
    ]
    if method == "shrinkage":
        cov = [
            [
                (1 - shrinkage) * cov[i][j] + (shrinkage * cov[i][i] if i == j else 0.0)
                for j in range(n)
            ]
            for i in range(n)
        ]
    # Cholesky probe: a singular sample (identical series) gets a tiny
    # disclosed ridge so the optimizers stay well posed.
    ridge = False
    scale = fsum(cov[i][i] for i in range(n)) / n or 1.0
    for attempt in range(6):
        bump = 0.0 if attempt == 0 else scale * 10 ** (-12 + attempt)
        trial = [[cov[i][j] + (bump if i == j else 0.0) for j in range(n)] for i in range(n)]
        if _positive_definite(trial):
            return trial, ridge
        ridge = True
    return trial, ridge


def _positive_definite(matrix: list[list[float]]) -> bool:
    n = len(matrix)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            value = matrix[i][j] - fsum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                if value <= 0:
                    return False
                lower[i][j] = sqrt(value)
            else:
                lower[i][j] = value / lower[j][j]
    return True


def build_allocation(
    client: OneFinanceClient, inputs: dict[str, Any], no_cache: bool
) -> AllocationReport:
    try:
        packet = AllocationInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    symbols = [h.symbol for h in packet.holdings]
    _, last = daily_window(packet.end.isoformat(), 0)
    days = expected_sessions(symbols[0], packet.start, packet.end)
    if not days or days[0] != packet.start or days[-1] != packet.end or last != packet.end:
        raise InvalidArgumentError("Use completed NYSE sessions for start and end.")
    n_days = len(days) - 1
    if not 40 <= n_days <= 1260:
        raise InvalidArgumentError("Use a window of 40–1260 daily returns.")

    loaded = client.batch(lambda s: load_levels(client, s, days, no_cache), symbols, max_workers=2)
    levels = {s: r[0] for s, r in loaded.items() if isinstance(r, tuple)}
    excluded = {s: r for s, r in loaded.items() if isinstance(r, list)}
    stamp = max(
        (r[1] for r in loaded.values() if isinstance(r, tuple)),
        default=datetime.now().astimezone(),
    )

    total = 1 - packet.cash_weight
    floors = [h.min_weight for h in packet.holdings]
    caps = [h.max_weight for h in packet.holdings]
    current = [h.weight for h in packet.holdings]
    conflicts: list[str] = []
    for holding in packet.holdings:
        if holding.min_weight > holding.max_weight:
            conflicts.append(
                f"{holding.symbol} floor {holding.min_weight:.4f} exceeds "
                f"cap {holding.max_weight:.4f}"
            )
    if fsum(floors) > total + TOLERANCE:
        conflicts.append(f"floors sum to {fsum(floors):.4f}, above the {total:.4f} to allocate")
    if fsum(caps) < total - TOLERANCE:
        conflicts.append(f"caps sum to {fsum(caps):.4f}, below the {total:.4f} to allocate")
    if excluded:
        conflicts.append(f"unpriced holdings: {', '.join(sorted(excluded))}")
    violations = [
        f"{h.symbol} current {h.weight:.4f} outside [{h.min_weight:.4f}, {h.max_weight:.4f}]"
        for h in packet.holdings
        if h.weight < h.min_weight - TOLERANCE or h.weight > h.max_weight + TOLERANCE
    ]
    if any(w < 0 for w in current):
        violations.append("current weights include a short position; scenarios are long-only")

    holdout = int(n_days * packet.holdout_fraction)
    estimation = n_days - holdout
    assumptions = [
        "All scenarios use the same adjusted daily return history; cash "
        "weight is held fixed and earns risk_free_rate.",
        "Covariance and historical expected returns are in-sample "
        "estimates from the estimation window, not forecasts; historical "
        "means are especially noisy.",
        "Estimated return, volatility and Sharpe are in-sample. Realized "
        "holdout figures apply fixed weights to later returns (daily "
        "rebalanced) and are reported separately.",
        "Risk parity minimizes squared deviation from equal risk "
        "contribution; exact equality can be unattainable under "
        "long-only bounds when an asset hedges the others.",
        "Turnover is one-way: half the sum of absolute weight changes "
        "versus current. Trading costs and taxes are excluded.",
        "Scenarios are arithmetic comparisons under the stated assumptions, not a recommendation.",
    ]
    base = dict(
        currency=packet.currency,
        start=days[0],
        end=days[-1],
        sample_size=n_days,
        estimation_sample_size=estimation,
        holdout_sample_size=holdout,
        cash_weight_pct=100 * packet.cash_weight,
        risk_free_rate_pct=100 * packet.risk_free_rate,
        feasible=not conflicts,
        conflicts=conflicts,
        current_violations=violations,
        excluded=excluded,
        covariance_method=packet.covariance.method,
        shrinkage=(
            packet.covariance.shrinkage if packet.covariance.method == "shrinkage" else None
        ),
        expected_return_method=packet.expected_returns.method,
        assumptions=assumptions,
        fetched_at=stamp,
    )
    if conflicts:
        return AllocationReport(
            **base,
            ridge_applied=False,
            expected_returns_pct={},
            volatilities_pct={},
            scenarios=[],
            frontier=[],
        )

    returns = [[b / a - 1 for a, b in pairwise(levels[s])] for s in symbols]
    estimation_returns = [column[:estimation] for column in returns]
    holdout_returns = [column[estimation:] for column in returns]
    cov, ridge = _covariance(
        estimation_returns, packet.covariance.method, packet.covariance.shrinkage
    )
    if packet.expected_returns.method == "caller":
        annual = {normalize_symbol(s): v for s, v in packet.expected_returns.annual.items()}
        mu = [annual[s] for s in symbols]
    else:
        mu = [YEAR * mean(column) for column in estimation_returns]
    excess = [m - packet.risk_free_rate for m in mu]

    equal = _feasible_start(floors, caps, total, [total / len(symbols)] * len(symbols))
    projected_current = _feasible_start(floors, caps, total, current)
    min_var = minimum_variance(cov, floors, caps, total, equal)
    parity = risk_parity(cov, floors, caps, total, equal)
    sharpe = maximum_sharpe(
        cov, excess, floors, caps, total, [equal, projected_current, min_var[0]]
    )

    def realized(weights: list[float]) -> Realized | None:
        if not holdout:
            return None
        daily = [
            fsum(w * holdout_returns[i][t] for i, w in enumerate(weights))
            + packet.cash_weight * packet.risk_free_rate / YEAR
            for t in range(holdout)
        ]
        growth = 1.0
        for change in daily:
            growth *= 1 + change
        spread = (
            sqrt(fsum((d - mean(daily)) ** 2 for d in daily) / (holdout - 1) * YEAR)
            if holdout > 1
            else None
        )
        return Realized(
            sample_size=holdout,
            period_return_pct=100 * (growth - 1),
            annualized_volatility_pct=100 * spread if spread else None,
            sharpe=((YEAR * mean(daily) - packet.risk_free_rate) / spread if spread else None),
        )

    def scenario(
        name: Any,
        weights: list[float],
        converged: bool | None,
        iterations: int | None,
    ) -> Scenario:
        variance = _quad(cov, weights)
        volatility = sqrt(max(variance, 0.0))
        sigma_w = _matvec(cov, weights)
        estimated = fsum(m * w for m, w in zip(mu, weights, strict=True)) + (
            packet.cash_weight * packet.risk_free_rate
        )
        return Scenario(
            name=name,
            weights=[
                ScenarioWeight(
                    symbol=symbol,
                    weight_pct=100 * w,
                    current_weight_pct=100 * c,
                    delta_pp=100 * (w - c),
                    risk_contribution_pct=(100 * w * s / variance if variance > 0 else None),
                )
                for symbol, w, c, s in zip(symbols, weights, current, sigma_w, strict=True)
            ],
            estimated_return_pct=100 * estimated,
            estimated_volatility_pct=100 * volatility,
            estimated_sharpe=(
                (estimated - packet.risk_free_rate) / volatility if volatility else None
            ),
            turnover_one_way_pct=50
            * fsum(abs(w - c) for w, c in zip(weights, current, strict=True)),
            realized=realized(weights),
            converged=converged,
            iterations=iterations,
        )

    scenarios = [
        scenario("current", current, None, None),
        scenario("minimum_variance", *min_var),
        scenario("risk_parity", *parity),
        scenario("maximum_sharpe", *sharpe),
    ]

    frontier: list[FrontierPoint] = []
    if packet.frontier_points:
        # Risk-aversion sweep: minimize w'Σw - gamma * mu'w. Gamma 0 is the
        # minimum-variance point; larger gamma trades variance for return.
        gammas = [0.0] + [
            10 ** (-3 + 4 * i / max(packet.frontier_points - 2, 1))
            for i in range(packet.frontier_points - 1)
        ]
        seen: set[tuple[int, ...]] = set()
        start = min_var[0]
        for gamma in gammas:
            weights, _, _ = minimum_variance(
                cov,
                floors,
                caps,
                total,
                start,
                reward=[gamma * m for m in mu],
            )
            start = weights
            key = tuple(round(1000 * w) for w in weights)
            if key in seen:
                continue
            seen.add(key)
            frontier.append(
                FrontierPoint(
                    risk_aversion=gamma,
                    estimated_return_pct=100
                    * (
                        fsum(m * w for m, w in zip(mu, weights, strict=True))
                        + packet.cash_weight * packet.risk_free_rate
                    ),
                    estimated_volatility_pct=100 * sqrt(max(_quad(cov, weights), 0.0)),
                    weights_pct={s: 100 * w for s, w in zip(symbols, weights, strict=True)},
                )
            )
        frontier.sort(key=lambda point: point.estimated_volatility_pct)

    return AllocationReport(
        **base,
        ridge_applied=ridge,
        expected_returns_pct={s: 100 * m for s, m in zip(symbols, mu, strict=True)},
        volatilities_pct={s: 100 * sqrt(max(cov[i][i], 0.0)) for i, s in enumerate(symbols)},
        scenarios=scenarios,
        frontier=frontier,
    )
