"""Describe how a screen replay earned its return and what it could not observe."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from math import prod
from statistics import fmean, median
from typing import Any

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.performance import _drawdown

type Row = dict[str, Any]
type Dividends = list[tuple[date, float]]
# Session dates, portfolio levels and benchmark levels from an entry close of 1.
type Path = tuple[list[date], list[float] | None, list[float]]


def split_date(value: str | None, intervals: Sequence[tuple[date, date]]) -> date | None:
    """Require a finished interval on each side so neither sample is empty."""
    if value is None:
        return None
    try:
        split = date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidArgumentError("Use an ISO date for --oos-start.") from exc
    if not any(end < split for _, end in intervals) or not any(
        signal >= split for signal, _ in intervals
    ):
        raise InvalidArgumentError(
            "--oos-start needs a finished interval before it and a signal on or after it."
        )
    return split


def _levels(days: list[date], closes: dict[date, float], dividends: Dividends) -> list[float]:
    """Hold dividends as cash until the exit, matching the interval return."""
    start = closes[days[0]]
    return [
        (closes[day] + sum(cash for paid, cash in dividends if days[0] < paid <= day)) / start
        for day in days[1:]
    ]


def interval_path(
    days: list[date],
    held: Sequence[str],
    benchmark: str,
    closes: dict[str, dict[date, float]],
    dividends: dict[str, Dividends],
    *,
    traceable: bool,
) -> Path:
    """Mark an equal-weight holding at each close. Replay histories are contiguous."""
    market = _levels(days, closes[benchmark], dividends[benchmark])
    if not traceable:
        return days[1:], None, market
    if not held:
        return days[1:], [1.0] * len(market), market
    marks = [_levels(days, closes[s], dividends[s]) for s in held]
    return days[1:], [fmean(row) for row in zip(*marks, strict=True)], market


def _compound(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    if not values or len(known) != len(values):
        return None
    return 100 * (prod(1 + v / 100 for v in known) - 1)


def _section(cohorts: list[Row], paths: dict[date, Path]) -> Row:
    """Compound finished intervals only. One unknown interval leaves the total null."""
    ended = [c for c in cohorts if c["end"]]
    invested = [c for c in ended if c["returns_pct"]]
    counts = [len(c["returns_pct"]) for c in ended]
    gross = _compound([c["return_pct"] for c in ended])
    net = _compound([c["net_return_pct"] for c in ended])
    market = _compound([c["benchmark_return_pct"] for c in ended])
    traded = [c["traded_pct"] for c in ended]
    known_trades = bool(ended) and None not in traded
    compared = [c for c in ended if c["net_return_pct"] is not None]

    days: list[date] = [ended[0]["entry"]] if ended else []
    levels: list[float] | None = [1.0]
    index = [1.0]
    for cohort in ended:
        sessions, marks, reference = paths[cohort["as_of"]]
        days += sessions
        index += [index[-1] * mark for mark in reference]
        if levels is None or marks is None or cohort["cost_pct"] is None:
            levels = None
        else:
            base = levels[-1] * (1 - cohort["cost_pct"] / 100)
            levels += [base * mark for mark in marks]
    return dict(
        start=ended[0]["entry"] if ended else None,
        end=ended[-1]["end"] if ended else None,
        cohorts=dict(
            total=len(cohorts),
            finished=len(ended),
            invested=len(invested),
            cash=sum(not c["selected"] for c in ended),
            priced=sum(c["return_pct"] is not None for c in ended),
        ),
        holdings=dict(
            minimum=min(counts, default=None),
            median=median(counts) if counts else None,
            maximum=max(counts, default=None),
        ),
        gross_return_pct=gross,
        net_return_pct=net,
        benchmark_return_pct=market,
        net_excess_pp=net - market if net is not None and market is not None else None,
        cost_drag_pp=gross - net if gross is not None and net is not None else None,
        beat_benchmark=dict(
            count=sum(c["net_return_pct"] > c["benchmark_return_pct"] for c in compared),
            eligible=len(compared),
        ),
        exposure_pct=100 * len(invested) / len(ended) if ended else None,
        traded_pct=sum(traded) if known_trades else None,
        mean_traded_pct=fmean(traded) if known_trades else None,
        drawdown=_drawdown(days, levels).model_dump() if ended and levels else None,
        benchmark_drawdown=_drawdown(days, index).model_dump() if ended else None,
    )


def _unpriced(cohorts: list[Row], closes: dict[str, dict[date, float]]) -> list[Row]:
    rows = []
    for cohort in cohorts:
        if not cohort["end"]:
            continue
        for symbol in cohort["selected"]:
            if symbol in cohort["returns_pct"]:
                continue
            issue = cohort.get("listing_changes", {}).get(symbol, {}).get("issue")
            known = closes.get(symbol, {})
            rows.append(
                dict(
                    as_of=cohort["as_of"],
                    symbol=symbol,
                    reason=issue
                    or ("missing_entry" if cohort["entry"] not in known else "missing_exit"),
                )
            )
    return rows


def diagnose(
    cohorts: list[Row],
    paths: dict[date, Path],
    closes: dict[str, dict[date, float]],
    *,
    split: date | None,
    coverage: str | None,
    excluded: set[str],
    dividend_errors: dict[str, Row],
    retrospective_earnings: bool,
    cost_bps: float,
) -> Row:
    flags: list[Row] = [
        dict(code="unverified_membership", coverage=coverage)
        if coverage
        else dict(code="fixed_universe_selection_bias")
    ]
    if rows := _unpriced(cohorts, closes):
        flags.append(dict(code="unavailable_returns", rows=rows))
    if excluded:
        flags.append(dict(code="excluded_histories", symbols=sorted(excluded)))
    unknown = {
        c["as_of"].isoformat(): names
        for c in cohorts
        if (names := [s for s in c["unavailable"] if s not in {*c["selected"], *excluded}])
    }
    if unknown:
        flags.append(dict(code="unknown_signals", symbols=unknown))
    if dividend_errors:
        flags.append(dict(code="missing_dividends", symbols=sorted(dividend_errors)))
    if retrospective_earnings:
        flags.append(dict(code="retrospective_earnings_dates"))
    if not cost_bps:
        flags.append(dict(code="zero_trading_cost"))
    if unfinished := [c["as_of"] for c in cohorts if not c["end"]]:
        flags.append(dict(code="unfinished_intervals", as_of=unfinished))
    result: Row = dict(
        basis="Daily closes. Each interval's trading cost is charged at its entry.",
        full=_section(cohorts, paths),
        flags=flags,
    )
    if split:
        before = [c for c in cohorts if c["end"] and c["end"] < split]
        after = [c for c in cohorts if c["as_of"] >= split]
        result.update(
            oos_start=split,
            in_sample=_section(before, paths),
            out_of_sample=_section(after, paths),
            excluded_from_split=[c["as_of"] for c in cohorts if c not in before and c not in after],
        )
    return result
