"""Close-to-close realized volatility over independently validated US sessions."""

from __future__ import annotations

from datetime import date, datetime
from math import isfinite, log, sqrt
from statistics import stdev
from typing import TYPE_CHECKING, Any

from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, PriceBar
from onefinance.core.series import build_price_series, daily_window, require_comparable
from onefinance.options.term import ImpliedComparison, compare_iv

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

WINDOWS = (20, 60, 90)
ANNUAL_SESSIONS = 252


class RealizedWindow(FinanceModel):
    sessions: int
    start: date
    end: date
    sample_size: int
    annualized_pct: float | None
    missing_sessions: list[date]
    split_coverage: str
    splits: list[dict[str, Any]]
    issues: list[str]


class Volatility(FinanceModel):
    symbol: str
    as_of: date
    basis: str
    annual_sessions: int = ANNUAL_SESSIONS
    method: str = "sample_stdev_log_returns"
    realized: dict[str, RealizedWindow]
    implied: ImpliedComparison | None = None
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        partial = any(w.issues or w.split_coverage != "known" for w in self.realized.values())
        if self.implied:
            partial = (
                partial
                or bool(self.implied.errors)
                or any(w.exclusion for w in self.implied.windows.values())
                or any(p.warnings for p in self.implied.points.values())
            )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def _window(
    symbol: str, prices: list[PriceBar], dates: list[date], adjusted: bool
) -> RealizedWindow:
    start, end = dates[0], dates[-1]
    bars = [b for b in prices if start <= b.date <= end]
    sample = build_price_series(symbol, bars, start, end, adjusted=adjusted)
    meta = sample.metadata
    issues = list(meta["comparison_issues"])
    seen = {b.date for b in bars}
    missing = [d for d in dates if d not in seen]
    vol = None
    try:
        require_comparable(sample, "yfinance")
    except InsufficientDataError:
        if not issues:
            issues.append("invalid_daily_series")
    else:
        levels = [b.adj_close if adjusted else b.close for b in bars]
        if all(isfinite(x) and x > 0 for x in levels):
            returns = [log(b) - log(a) for a, b in zip(levels, levels[1:], strict=False)]
            vol = 100 * sqrt(ANNUAL_SESSIONS) * stdev(returns)
        else:
            issues.append("invalid_close")
    return RealizedWindow(
        sessions=len(dates) - 1,
        start=start,
        end=end,
        sample_size=len(dates) - 1 if vol is not None else 0,
        annualized_pct=vol,
        missing_sessions=missing,
        split_coverage=meta["split_coverage"],
        splits=meta["split_events_in_window"],
        issues=issues,
    )


def build_volatility(
    client: OneFinanceClient,
    symbol: str,
    as_of: str | None,
    adjusted: bool,
    no_cache: bool,
    implied: bool,
) -> Volatility:
    if implied and as_of is not None:
        raise InvalidArgumentError("Live implied volatility cannot be used with --as-of.")
    symbol = normalize_symbol(symbol)
    start, end = daily_window(as_of, 180)
    sessions = expected_sessions(symbol, start, end)
    if not sessions or len(sessions) <= max(WINDOWS):
        raise InvalidArgumentError("Use a US listing and a date covered by the NYSE calendar.")
    prices = client.get_price_history(
        symbol, sessions[-max(WINDOWS) - 1], end, provider="yfinance", no_cache=no_cache
    )
    realized = {str(n): _window(symbol, prices, sessions[-n - 1 :], adjusted) for n in WINDOWS}
    comparison = (
        compare_iv(client, symbol, realized, ANNUAL_SESSIONS, no_cache) if implied else None
    )
    stamps = [b.fetched_at for b in prices]
    sources = {b.source for b in prices}
    if comparison:
        for point in comparison.points.values():
            sources.update((point.chain_source, point.price_source))
            stamps.append(point.chain_fetched_at)
    return Volatility(
        symbol=symbol,
        as_of=end,
        basis="split_dividend" if adjusted else "split_only",
        realized=realized,
        implied=comparison,
        sources=sorted(sources),
        fetched_at=min(stamps, default=None),
    )
