"""Return and risk comparisons on identical completed US sessions."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from math import expm1, fsum, isfinite, log1p, sqrt, sumprod
from statistics import correlation, fmean, stdev
from typing import TYPE_CHECKING, Any

from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.series import daily_window, require_comparable

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

YEAR = 252


class Drawdown(FinanceModel):
    depth_pct: float
    peak: date | None
    trough: date | None
    recovered: date | None
    trough_to_recovery_sessions: int | None


class Regression(FinanceModel):
    start: date
    end: date
    sample_size: int
    beta: float | None
    beta_se: float | None
    annual_alpha_pct: float | None
    r_squared: float | None


class PerformanceRow(FinanceModel):
    fetched_at: datetime
    start_adj_close: float
    end_adj_close: float
    total_return_pct: float
    annualized_return_pct: float
    annualized_volatility_pct: float
    drawdown: Drawdown
    downside_capture_pct: float | None
    var_loss_pct: float
    expected_shortfall_loss_pct: float
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    annual_tracking_error_pct: float
    information_ratio: float | None
    regression: Regression
    rolling: list[Regression]


class Performance(FinanceModel):
    benchmark: str
    start: date
    as_of: date
    sample_size: int
    down_sessions: int
    annual_sessions: int = YEAR
    basis: str = (
        "USD split/dividend adjusted levels. Daily simple returns for risk and correlation."
    )
    annual_risk_free_rate: float
    daily_risk_free_rate: float
    confidence: float
    loss_horizon_sessions: int = 1
    tail_observations: float
    beta_window: int
    rows: dict[str, PerformanceRow]
    correlation: dict[str, dict[str, float | None]]
    excluded: dict[str, list[str]]
    source: str = "yfinance"
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(sources=[self.source], data_quality="partial" if self.excluded else "complete")


def _drawdown(days: list[date], levels: list[float]) -> Drawdown:
    high = peak = trough = 0
    depth = 0.0
    for i, value in enumerate(levels):
        if value >= levels[high]:
            high = i
        loss = 1 - value / levels[high]
        if loss > depth:
            depth, peak, trough = loss, high, i
    recovery = (
        next((i for i in range(trough + 1, len(days)) if levels[i] >= levels[peak]), None)
        if depth
        else None
    )
    return Drawdown(
        depth_pct=100 * depth,
        peak=days[peak] if depth else None,
        trough=days[trough] if depth else None,
        recovered=days[recovery] if recovery else None,
        trough_to_recovery_sessions=recovery - trough if recovery else None,
    )


def _fit(days: list[date], x: list[float], y: list[float], rf: float) -> Regression:
    """OLS of excess returns with an intercept and classical residual standard error."""
    n = len(x)
    beta = se = alpha = r2 = None
    if min(x) != max(x):
        mx, my = fmean(x), fmean(y)
        dx = [v - mx for v in x]
        dy = [v - my for v in y]
        xx = sumprod(dx, dx)
        beta = sumprod(dx, dy) / xx
        alpha = 100 * YEAR * ((my - rf) - beta * (mx - rf))
        residual = fsum((v - beta * u) ** 2 for u, v in zip(dx, dy, strict=True))
        se = sqrt(residual / (n - 2) / xx)
        if min(y) != max(y):
            r2 = max(0.0, 1 - residual / sumprod(dy, dy))
    return Regression(
        start=days[0],
        end=days[-1],
        sample_size=n,
        beta=beta,
        beta_se=se,
        annual_alpha_pct=alpha,
        r_squared=r2,
    )


def _tail(returns: list[float], mass: float) -> tuple[float, float]:
    """Empirical inverse CDF for loss VaR, fractional boundary weight for ES."""
    worst = sorted(returns)
    k = int(mass)
    var = -worst[k]
    es = (-fsum(worst[:k]) + (mass - k) * var) / mass
    return 100 * var, 100 * es


def _geometric(values: list[float]) -> float:
    return expm1(fmean(log1p(v) for v in values))


def _metrics(
    days: list[date],
    levels: list[float],
    returns: list[float],
    market: list[float],
    rf: float,
    mass: float,
    window: int,
    rolling: bool,
    stamp: datetime,
) -> PerformanceRow:
    n = len(returns)
    dd = _drawdown(days, levels)
    annual = expm1(fsum(log1p(v) for v in returns) * YEAR / n)
    excess = fmean(returns) - rf
    vol = stdev(returns)
    downside = sqrt(fmean(min(v - rf, 0) ** 2 for v in returns))
    active = [v - m for v, m in zip(returns, market, strict=True)]
    tracking = stdev(active)
    down = [i for i, v in enumerate(market) if v < 0]
    capture = None
    if down:
        capture = (
            100 * _geometric([returns[i] for i in down]) / _geometric([market[i] for i in down])
        )
    var, es = _tail(returns, mass)
    fits = [
        _fit(days[i - window : i + 1], market[i - window : i], returns[i - window : i], rf)
        for i in range(window if rolling else n, n + 1)
    ]
    return PerformanceRow(
        fetched_at=stamp,
        start_adj_close=levels[0],
        end_adj_close=levels[-1],
        total_return_pct=100 * (levels[-1] / levels[0] - 1),
        annualized_return_pct=100 * annual,
        annualized_volatility_pct=100 * vol * sqrt(YEAR),
        drawdown=dd,
        downside_capture_pct=capture,
        var_loss_pct=var,
        expected_shortfall_loss_pct=es,
        sharpe=sqrt(YEAR) * excess / vol if vol else None,
        sortino=sqrt(YEAR) * excess / downside if downside else None,
        calmar=100 * annual / dd.depth_pct if dd.depth_pct else None,
        annual_tracking_error_pct=100 * tracking * sqrt(YEAR),
        information_ratio=sqrt(YEAR) * fmean(active) / tracking if tracking else None,
        regression=_fit(days, market, returns, rf),
        rolling=fits,
    )


def load_levels(
    client: OneFinanceClient,
    symbol: str,
    days: list[date],
    no_cache: bool,
    *,
    required: bool = False,
) -> tuple[list[float], datetime] | list[str]:
    """Load adjusted USD closes on exactly these sessions, or the reasons they are unusable."""
    try:
        series = client.get_price_series(
            symbol, days[0], days[-1], adjusted=True, provider="yfinance", no_cache=no_cache
        )
    except FinanceError as exc:
        if required:
            raise
        return [exc.effective_code]
    try:
        require_comparable(series, "yfinance")
    except InsufficientDataError:
        return series.metadata["comparison_issues"] or ["invalid_daily_series"]
    if [b.date for b in series.bars] != days:
        return ["unaligned_dates"]
    levels = [b.adj_close for b in series.bars]
    if not all(isfinite(x) and x > 0 for x in levels):
        return ["invalid_adjusted_close"]
    return levels, min(b.fetched_at for b in series.bars)


def build_performance(
    client: OneFinanceClient,
    symbols: list[str],
    benchmark: str,
    sessions: int,
    beta_window: int | None,
    risk_free_rate: float,
    confidence: float,
    as_of: str | None,
    rolling: bool,
    no_cache: bool,
) -> Performance:
    if (
        not isinstance(symbols, list)
        or not symbols
        or not all(isinstance(s, str) for s in [*symbols, benchmark])
    ):
        raise InvalidArgumentError("Supply a list of tickers and a benchmark.")
    benchmark = normalize_symbol(benchmark)
    tickers = list(dict.fromkeys([benchmark, *(normalize_symbol(s) for s in symbols)]))
    if len(tickers) > 26:
        raise InvalidArgumentError("Supply up to 25 securities plus the benchmark.")
    if beta_window is None and type(sessions) is int:
        beta_window = min(60, sessions)
    if (
        type(sessions) is not int
        or type(beta_window) is not int
        or not (20 <= sessions <= 1260 and 3 <= beta_window <= sessions)
    ):
        raise InvalidArgumentError("Use 20–1260 sessions and a beta window from 3 to sessions.")
    if (
        any(type(v) not in (int, float) or not isfinite(v) for v in (risk_free_rate, confidence))
        or risk_free_rate <= -1
        or not 0.5 < confidence < 1
    ):
        raise InvalidArgumentError(
            "Use annual risk-free rate > -1 and confidence between 0.5 and 1 as fractions."
        )
    start, end = daily_window(as_of, 2 * sessions + 14)
    dates = expected_sessions(benchmark, start, end)
    if not dates or len(dates) <= sessions:
        raise InvalidArgumentError("Use a US benchmark and a supported NYSE calendar window.")
    days = dates[-sessions - 1 :]
    rf = expm1(log1p(risk_free_rate) / YEAR)
    mass = float((1 - Decimal(str(confidence))) * sessions)

    base = load_levels(client, benchmark, days, no_cache, required=True)
    if isinstance(base, list):
        raise InsufficientDataError(f"Unusable benchmark {benchmark}: {', '.join(base)}")
    results = {
        benchmark: base,
        **client.batch(
            lambda s: load_levels(client, s, days, no_cache), tickers[1:], max_workers=2
        ),
    }
    returns = {}
    rows = {}
    excluded = {}
    for symbol in tickers:
        result = results[symbol]
        if isinstance(result, list):
            excluded[symbol] = result
            continue
        levels, stamp = result
        values = [b / a - 1 for a, b in zip(levels, levels[1:], strict=False)]
        returns[symbol] = values
        rows[symbol] = _metrics(
            days, levels, values, returns[benchmark], rf, mass, beta_window, rolling, stamp
        )
    matrix = {
        s: {
            t: correlation(x, y) if min(x) != max(x) and min(y) != max(y) else None
            for t, y in returns.items()
        }
        for s, x in returns.items()
    }
    return Performance(
        benchmark=benchmark,
        start=days[0],
        as_of=end,
        sample_size=sessions,
        down_sessions=sum(v < 0 for v in returns[benchmark]),
        annual_risk_free_rate=risk_free_rate,
        daily_risk_free_rate=rf,
        confidence=confidence,
        tail_observations=mass,
        beta_window=beta_window,
        rows=rows,
        correlation=matrix,
        excluded=excluded,
        fetched_at=min(r.fetched_at for r in rows.values()),
    )
