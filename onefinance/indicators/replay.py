"""State transitions and descriptive outcomes from historical pattern scans."""

from datetime import date
from statistics import fmean, median
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.bases import BASE_RULES
from onefinance.indicators.structure import change

# Detectors whose evidence persists after a dated trigger. Only take the
# trigger when it is visible on its own bar, never retroactively.
BREAKS = ("breakout", "vcp", "cup-with-handle", "double-bottom", "double-top")
CROSSES = (
    *BASE_RULES,
    "trendline-breakout",
    "triangle",
    "rising-wedge",
    "falling-wedge",
    "head-and-shoulders",
    "price-channel",
    "channel-breakout",
    "rectangle",
    "triple-top",
    "triple-bottom",
)
EVENT_PATTERNS = (
    *BREAKS,
    *CROSSES,
    "breakdown",
    "breakdown-retest",
    "first-pullback",
    "late-stage-failure",
    "buyable-gap-up",
    "weekly-base-daily-breakout",
)


def trigger_date(name: str, evidence: dict[str, Any]) -> date | None:
    if name in BREAKS:
        event = evidence.get("breakout") or {}
    elif name in CROSSES:
        event = evidence.get("event") or {}
    elif name == "first-pullback":
        event = evidence.get("retest") or {}
    elif name == "late-stage-failure":
        event = evidence.get("failure") or {}
    elif name == "breakdown":
        return evidence.get("breakdown_date")
    elif name == "breakdown-retest":
        return evidence.get("retest_date")
    else:
        event = evidence
    return event.get("date")


def outcomes(
    bars: list[PriceBar],
    dates: list[date],
    benchmark_prices: dict[date, float] | None = None,
    target_pct: float = 5,
) -> dict[str, Any]:
    """Measure each observed run once, from its first matching close."""
    indices = {b.date: i for i, b in enumerate(bars)}
    hits = {indices[d] for d in dates}
    starts = sorted(i for i in hits if i - 1 not in hits)
    return dict(
        matching_bars=len(hits),
        runs=len(starts),
        horizons=forward_horizons(
            bars, starts, benchmark_prices=benchmark_prices, target_pct=target_pct
        ),
    )


def event_outcomes(
    bars: list[PriceBar],
    events: list[date],
    benchmark_prices: dict[date, float] | None = None,
    target_pct: float = 5,
    pivots: dict[date, float] | None = None,
) -> dict[str, Any]:
    dates = set(events)
    starts = [i for i, b in enumerate(bars) if b.date in dates]
    return dict(
        event_count=len(starts),
        event_horizons=forward_horizons(
            bars, starts, benchmark_prices=benchmark_prices, target_pct=target_pct, pivots=pivots
        ),
    )


def _relative_outcomes(
    bars: list[PriceBar], indices: list[int], period: int, prices: dict[date, float]
) -> dict[str, Any]:
    """Use exact session closes from the validated, contiguous benchmark series."""
    stock = []
    reference = []
    for i in indices:
        start, end = bars[i], bars[i + period]
        if start.date not in prices or end.date not in prices:
            continue
        stock.append(change(end.close, start.close))
        reference.append(change(prices[end.date], prices[start.date]))
    excess = [a - b for a, b in zip(stock, reference, strict=True)]
    return dict(
        samples=len(excess),
        mean_return_pct=fmean(stock) if stock else None,
        mean_benchmark_return_pct=fmean(reference) if reference else None,
        mean_excess_return_pp=fmean(excess) if excess else None,
        outperformance_rate_pct=100 * sum(v > 0 for v in excess) / len(excess) if excess else None,
    )


def forward_horizons(
    bars: list[PriceBar],
    starts: list[int],
    periods: tuple[int, ...] = (1, 5, 10, 20),
    *,
    benchmark_prices: dict[date, float] | None = None,
    target_pct: float | None = None,
    pivots: dict[date, float] | None = None,
) -> dict[str, Any]:
    """Measure complete close-to-close paths in units of the supplied bars."""
    horizons: dict[str, dict[str, Any]] = {}
    for n in periods:
        valid = [i for i in starts if i + n < len(bars)]
        returns = [change(bars[i + n].close, bars[i].close) for i in valid]
        drawdowns = []
        for i in valid:
            peak = bars[i].close
            worst = 0.0
            for b in bars[i + 1 : i + n + 1]:
                peak = max(peak, b.close)
                worst = min(worst, change(b.close, peak))
            drawdowns.append(worst)
        horizons[str(n)] = dict(
            samples=len(valid),
            mean_return_pct=fmean(returns) if valid else None,
            positive_rate_pct=100 * sum(r > 0 for r in returns) / len(valid) if valid else None,
            worst_drawdown_pct=min(drawdowns, default=None),
        )
        if target_pct is not None:
            mfe = []
            mae = []
            times = []
            failures = []
            for i in valid:
                entry = bars[i].close
                future = bars[i + 1 : i + n + 1]
                highs = [entry, *(b.high for b in future)]
                mfe.append(change(max(highs), entry))
                mae.append(change(min(entry, min(b.low for b in future)), entry))
                times.append(highs.index(max(highs)))
                if pivots is not None and bars[i].date in pivots:
                    failures.append(any(b.close < pivots[bars[i].date] for b in future))
            horizons[str(n)].update(
                median_return_pct=median(returns) if valid else None,
                mean_mfe_pct=fmean(mfe) if valid else None,
                mean_mae_pct=fmean(mae) if valid else None,
                median_bars_to_peak=median(times) if valid else None,
                target_pct=target_pct,
                target_hit_rate_pct=100 * sum(v >= target_pct for v in mfe) / len(valid)
                if valid
                else None,
            )
            if pivots is not None:
                horizons[str(n)].update(
                    failure_samples=len(failures),
                    failure_rate_pct=100 * sum(failures) / len(failures) if failures else None,
                )
        if benchmark_prices is not None:
            horizons[str(n)]["relative"] = _relative_outcomes(bars, valid, n, benchmark_prices)
    return horizons


def stage_outcomes(
    bars: list[PriceBar],
    timeline: dict[date, str],
    dates: list[date],
    unavailable: list[date],
    events: list[date] | None,
    benchmark_prices: dict[date, float] | None = None,
    target_pct: float = 5,
    pivots: dict[date, float] | None = None,
) -> dict[str, Any]:
    """Group globally identified runs and triggers by the stage at their start."""
    hits = set(dates)
    missing = set(unavailable)
    triggers = set(events or [])
    starts = [
        i for i, b in enumerate(bars) if b.date in hits and (not i or bars[i - 1].date not in hits)
    ]
    groups: dict[str, Any] = {}
    for label in ("1", "2", "3", "4", "0", "unknown"):
        days = {day for day, stage in timeline.items() if stage == label}
        if not days:
            continue
        evaluated = len(days - missing)
        matched = len(days & hits)
        indices = [i for i in starts if bars[i].date in days]
        group: dict[str, Any] = dict(
            evaluated_bars=evaluated,
            matching_bars=matched,
            match_rate_pct=100 * matched / evaluated if evaluated else None,
            runs=len(indices),
            horizons=forward_horizons(
                bars, indices, benchmark_prices=benchmark_prices, target_pct=target_pct
            ),
        )
        if events is not None:
            group.update(
                event_outcomes(bars, sorted(triggers & days), benchmark_prices, target_pct, pivots)
            )
        groups[label] = group
    return groups
