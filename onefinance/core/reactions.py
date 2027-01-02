"""Session-matched close returns, opening gaps and post-print drift."""

from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance.cache.manager import _is_trading_day, completed_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import EarningsRecord, FinanceModel, PriceBar
from onefinance.indicators.structure import change

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")
_WINDOWS = (1, 5, 20)


class Window(FinanceModel):
    end: date
    return_pct: float | None
    benchmark_pct: float | None
    excess_pp: float | None
    exclusion: str | None


class Reaction(FinanceModel):
    report: EarningsRecord
    session: str | None
    reaction_date: date | None
    prior_date: date | None
    gap_pct: float | None
    returns: dict[str, Window]
    drift: dict[str, Window]
    exclusion: str | None


class ReactionStudy(FinanceModel):
    symbol: str
    benchmark: str
    through: date
    events: list[Reaction]
    samples: dict[str, int]
    median_excess_pp: dict[str, float | None]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = self.errors or any(
            r.exclusion or any(w.exclusion for w in [*r.returns.values(), *r.drift.values()])
            for r in self.events
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def _alignment(
    row: EarningsRecord, sessions: list[date]
) -> tuple[str | None, int | None, str | None]:
    import exchange_calendars as xc  # type: ignore[import-untyped]

    if not row.report_at or row.report_at.tzinfo is None:
        return None, None, "unknown_report_time"
    stamp = row.report_at.astimezone(_ET)
    day = stamp.date()
    if row.report_date != day or stamp.time() == time(0):
        return None, None, "ambiguous_report_time"
    idx = bisect_left(sessions, day)
    if idx == 0 or idx + 21 >= len(sessions):
        return None, None, "outside_calendar"
    if sessions[idx] != day:
        return "closed", idx, None
    cal = xc.get_calendar("XNYS", start=f"{day.year - 1}-01-01", end=f"{day.year + 1}-12-31")
    if stamp < cal.session_open(day):
        return "bmo", idx, None
    if stamp >= cal.session_close(day):
        return "amc", idx + 1, None
    return "dmh", None, "during_session"


def _result(prices: dict[date, PriceBar], days: list[date]) -> float | None:
    if not all(
        d in prices and prices[d].split_adjusted is True and prices[d].close > 0 for d in days
    ):
        return None
    return change(prices[days[-1]].close, prices[days[0]].close)


def reaction(
    row: EarningsRecord,
    sessions: list[date],
    through: date,
    stock: dict[date, PriceBar],
    market: dict[date, PriceBar],
) -> Reaction:
    session, i, reason = _alignment(row, sessions)
    if i is None:
        return Reaction(
            report=row,
            session=session,
            reaction_date=None,
            prior_date=None,
            gap_pct=None,
            returns={},
            drift={},
            exclusion=reason,
        )
    prior, day = sessions[i - 1], sessions[i]
    gap = None
    if day > through:
        reason = "unsettled_reaction"
    elif _result(stock, [prior, day]) is None or stock[day].open <= 0:
        reason = "missing_or_unadjusted_gap_input"
    else:
        gap = change(stock[day].open, stock[prior].close)

    def window(start: int, n: int) -> Window:
        days = sessions[start : start + n + 1]
        a = b = None
        missing = None
        if days[-1] > through:
            missing = "incomplete_window"
        else:
            a = _result(stock, days)
            b = _result(market, days)
            if a is None or b is None:
                missing = "missing_or_unadjusted_bars"
        return Window(
            end=days[-1],
            return_pct=a,
            benchmark_pct=b,
            excess_pp=a - b if a is not None and b is not None else None,
            exclusion=missing,
        )

    return Reaction(
        report=row,
        session=session,
        reaction_date=day,
        prior_date=prior,
        gap_pct=gap,
        returns={str(n): window(i - 1, n) for n in _WINDOWS},
        drift={str(n): window(i, n) for n in _WINDOWS},
        exclusion=reason,
    )


def build_reactions(
    client: OneFinanceClient, symbol: str, *, benchmark: str, limit: int, no_cache: bool
) -> ReactionStudy:
    symbol = normalize_symbol(symbol)
    benchmark = normalize_symbol(benchmark)
    if not 1 <= limit <= 40:
        raise InvalidArgumentError("Choose 1–40 reports.")
    through = completed_sessions(1)[0]
    rows = client.get_earnings(symbol, provider="yfinance", no_cache=no_cache)
    reports = sorted(
        [
            r
            for r in rows
            if r.symbol == symbol
            and r.report_date
            and r.report_date <= through
            and (r.eps_actual is not None or r.revenue_actual is not None)
        ],
        key=lambda r: r.report_date or date.min,
        reverse=True,
    )[:limit]
    if not reports:
        raise InsufficientDataError("No dated earnings prints.")
    # Only sessions around the reports are indexed; scan a padded window
    # instead of building the full 1885- calendar.
    window_start = min(r.report_date for r in reports if r.report_date) - timedelta(days=60)
    window_end = through + timedelta(days=60)
    sessions = [
        d
        for i in range((window_end - window_start).days + 1)
        if _is_trading_day(d := window_start + timedelta(days=i))
    ]
    start = min(r.report_date for r in reports if r.report_date) - timedelta(days=14)
    errors = {}

    def prices(ticker: str) -> dict[date, PriceBar]:
        try:
            return {
                b.date: b
                for b in client.get_price_history(ticker, start, through, no_cache=no_cache)
                if b.symbol == ticker and b.date <= through
            }
        except FinanceError as exc:
            errors[ticker] = exc.effective_code
            return {}

    stock = prices(symbol)
    market = prices(benchmark) if benchmark != symbol else stock
    events = [reaction(r, sessions, through, stock, market) for r in reports]
    samples = {}
    medians = {}
    for n in map(str, _WINDOWS):
        values = [
            v
            for event in events
            if n in event.returns and (v := event.returns[n].excess_pp) is not None
        ]
        samples[n] = len(values)
        medians[n] = median(values) if values else None
    inputs: list[PriceBar | EarningsRecord] = [*reports, *stock.values(), *market.values()]
    return ReactionStudy(
        symbol=symbol,
        benchmark=benchmark,
        through=through,
        events=events,
        samples=samples,
        median_excess_pp=medians,
        errors=errors,
        sources=sorted({r.source for r in inputs}),
        fetched_at=min(r.fetched_at for r in inputs),
    )
