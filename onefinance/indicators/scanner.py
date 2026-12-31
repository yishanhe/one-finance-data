"""Daily input validation and dispatch for CLI technical analysis."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import last_expected_session, uses_nyse_calendar
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import EarningsCalendarEntry, PriceBar
from onefinance.core.series import PriceSeries
from onefinance.indicators.bases import BASE_RULES, scan_base
from onefinance.indicators.candles import CANDLES, scan_candles
from onefinance.indicators.confluence import CONFLUENCE, scan_confluence
from onefinance.indicators.continuation import (
    COMPRESSION,
    PULLBACKS,
    TREND_EVENTS,
    scan_continuation,
)
from onefinance.indicators.events import (
    EARNINGS,
    RELATIVE,
    anchored_vwap,
    earnings_context,
    earnings_evidence,
    relative_signal,
)
from onefinance.indicators.formations import (
    DAILY_PATTERNS,
    breakout,
    cup_handle,
    double_bottom,
    undercut_rally,
)
from onefinance.indicators.growth import GROWTH, scan_growth
from onefinance.indicators.levels import HORIZONTAL, LEVELS, scan_levels
from onefinance.indicators.momentum import MOMENTUM, REVERSALS, scan_momentum
from onefinance.indicators.patterns import ftd, vcp
from onefinance.indicators.replay import (
    EVENT_PATTERNS,
    event_outcomes,
    outcomes,
    stage_outcomes,
    trigger_date,
)
from onefinance.indicators.stage import PHASES, stage_timeline
from onefinance.indicators.structure import relative_strength, structure
from onefinance.indicators.swings import CHANNELS, SWING_PATTERNS, TRIPLES, scan_swings
from onefinance.indicators.weekly import WEEK_COUNT, week_end, weekly_bars

DAILY_ONLY = ("inside-day", *EARNINGS)
PATTERN_NAMES = (
    "vcp",
    *BASE_RULES,
    *DAILY_PATTERNS,
    *SWING_PATTERNS,
    *PULLBACKS,
    *TREND_EVENTS,
    *COMPRESSION,
    *MOMENTUM,
    *REVERSALS,
    *RELATIVE,
    *LEVELS,
    *CANDLES,
    *GROWTH,
    "volume-climax",
    "anchored-vwap",
    "double-top",
)
CATEGORIES = {
    "confluence": CONFLUENCE,
    "growth": GROWTH,
    "channel": CHANNELS,
    "volume": ("volume-climax", "obv-divergence"),
    "levels": (*LEVELS, "level-hold"),
    "candlestick": CANDLES,
    "relative": RELATIVE,
    "earnings": EARNINGS,
    "momentum": MOMENTUM,
    "pullback": PULLBACKS,
    "compression": COMPRESSION,
    "trend": ("swing-structure", "anchored-vwap", *TREND_EVENTS),
    "base": ("vcp", *BASE_RULES, "cup-with-handle", "triangle", "rising-wedge", "falling-wedge"),
    "breakout": ("breakout", "trendline-breakout"),
    "reversal": (
        "undercut-rally",
        "double-bottom",
        "double-top",
        *REVERSALS,
        *TRIPLES,
        "head-and-shoulders",
        "rsi-divergence",
        "macd-divergence",
    ),
}
_NON_MATCHES = {"no_pattern", "insufficient_data", "invalidated", "mixed", "flat"}


def _validated(series: PriceSeries, end: date) -> None:
    meta = series.metadata
    if not series.bars or series.bars[-1].date != end:
        raise InsufficientDataError(f"{series.symbol} has no bar for {end}")
    if (
        meta["missing_sessions"] != []
        or meta["unsettled_bars"]
        or meta["unsafe_split_index"] is not None
    ):
        raise InsufficientDataError(
            f"{series.symbol} requires contiguous settled bars on a consistent split basis"
        )
    if any(a.date >= b.date for a, b in zip(series.bars, series.bars[1:], strict=False)):
        raise InsufficientDataError(f"{series.symbol} has duplicate or unordered daily bars")
    if any(
        not (0 < b.low <= min(b.close, b.open) <= max(b.close, b.open) <= b.high)
        for b in series.bars
    ):
        raise InsufficientDataError(f"{series.symbol} has invalid OHLC values")


def analyze(
    client: OneFinanceClient,
    command: str,
    symbol: str,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    *,
    include: str | None = None,
    category: str | None = None,
    matched_only: bool = False,
    require_all: bool = False,
    min_matches: int | None = None,
    within: int = 1,
    lifecycle: bool = False,
    stats: bool = False,
    by_stage: bool = False,
    target_pct: float | None = None,
    stage: int | None = None,
    series_cache: dict[str, PriceSeries] | None = None,
    timeframe: str = "daily",
    earnings_session: str | None = None,
    level: float | None = None,
    anchor: str | None = None,
    report_date: str | None = None,
    benchmark: str = "SPY",
    width: int = 3,
    minimum: int = 2,
    pivot_basis: str = "last",
    max_depth: float = 10,
    gain_pct: float = 1.25,
    first: int = 4,
    last: int = 10,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if timeframe not in ("daily", "weekly", "both"):
        raise InvalidArgumentError("Choose --timeframe daily, weekly or both.")
    weekly = timeframe == "weekly"
    both = timeframe == "both" or category == "confluence"
    if both and (weekly or category not in (None, "confluence")):
        raise InvalidArgumentError("Use --timeframe both with the confluence category.")
    if stage is not None and stage not in PHASES:
        raise InvalidArgumentError("Use --stage 1 to 4, or 0 for transitional.")
    stats = stats or by_stage or target_pct is not None
    if target_pct is None:
        target_pct = 5
    if not isfinite(target_pct) or target_pct <= 0:
        raise InvalidArgumentError("Use a positive finite --target-pct.")
    if (stats or lifecycle) and within < 2:
        raise InvalidArgumentError(
            "Use --within 2 or more for --stats, --by-stage, --target-pct or --lifecycle."
        )
    if not 1 <= within <= (1260 if stats else 60):
        raise InvalidArgumentError(
            "--within must be between 1 and 60 bars, or 2–1260 with --stats."
        )
    selected = list(EARNINGS if category == "earnings" else PATTERN_NAMES)
    if both:
        selected = list(CONFLUENCE)
    if level is not None and category in (None, "levels"):
        selected.append("level-hold")
    if include is not None:
        selected = list(dict.fromkeys(name.strip().lower() for name in include.split(",")))
        if not set(selected).issubset((*PATTERN_NAMES, *EARNINGS, *CONFLUENCE, "level-hold")):
            raise InvalidArgumentError(
                "Choose --include from "
                + ", ".join((*PATTERN_NAMES, *EARNINGS, *CONFLUENCE, "level-hold"))
            )
    if category is not None:
        if category not in CATEGORIES:
            raise InvalidArgumentError("Choose --category from " + ", ".join(CATEGORIES))
        selected = [name for name in selected if name in CATEGORIES[category]]
        if not selected:
            raise InvalidArgumentError("No selected patterns belong to this category.")
    if both or set(selected).intersection(CONFLUENCE):
        if weekly or not set(selected).issubset(CONFLUENCE) or earnings_session is not None:
            raise InvalidArgumentError(
                "Scan confluence separately from single-timeframe detectors."
            )
        both = True
    if earnings_session is not None and include is None and category is None:
        selected.append("earnings-gap")
    if weekly:
        if (
            earnings_session is not None
            or category == "earnings"
            or (include is not None and set(selected).intersection(DAILY_ONLY))
        ):
            raise InvalidArgumentError(
                "Use daily bars for earnings and inside-day. Weekly scans support inside-week."
            )
        selected = [name for name in selected if name not in DAILY_ONLY]
    if require_all and min_matches is not None:
        raise InvalidArgumentError("Choose --require-all or --min-matches.")
    threshold = len(selected) if require_all else min_matches
    if threshold is not None and not 1 <= threshold <= len(selected):
        raise InvalidArgumentError(f"Use --min-matches 1–{len(selected)}.")
    if level is None and "level-hold" in selected:
        raise InvalidArgumentError("level-hold requires --level.")
    if level is not None and (
        not isfinite(level)
        or level <= 0
        or not set(selected).intersection(
            (*HORIZONTAL, "breakdown", "breakdown-retest", "level-hold")
        )
    ):
        raise InvalidArgumentError(
            "Use a positive finite --level with a horizontal, breakdown or level-hold scan."
        )
    needs_report = bool(set(selected).intersection(EARNINGS[1:]))
    needs_session = bool(set(selected).intersection(EARNINGS)) or anchor == "earnings"
    if needs_session != (earnings_session is not None):
        raise InvalidArgumentError("Pair earnings scans with --earnings-session YYYY-MM-DD.")
    if report_date and not needs_report:
        raise InvalidArgumentError("--report-date requires earnings-power-gap or pead.")
    if anchor is not None and "anchored-vwap" not in selected:
        raise InvalidArgumentError("--anchor requires anchored-vwap.")
    try:
        report_day = date.fromisoformat(report_date) if report_date is not None else None
        anchor_value: str | date
        raw_anchor = anchor if anchor is not None else "high"
        if raw_anchor not in ("high", "low", "earnings", "breakout"):
            anchor_value = date.fromisoformat(raw_anchor)
        else:
            anchor_value = raw_anchor
    except ValueError as exc:
        raise InvalidArgumentError(
            "Use an ISO report date and a supported anchor or YYYY-MM-DD."
        ) from exc
    reaction = None
    if earnings_session is not None:
        try:
            reaction = date.fromisoformat(earnings_session)
        except ValueError as exc:
            raise InvalidArgumentError("Use YYYY-MM-DD for --earnings-session.") from exc
    wants_vcp = command == "vcp" or (command == "patterns" and "vcp" in selected)
    if pivot_basis not in ("last", "range"):
        raise InvalidArgumentError("--pivot-basis must be last or range.")
    if width < 1 or width > 30 or minimum < 2 or not (0 < max_depth <= 100):
        raise InvalidArgumentError(
            "Use pivot width 1–30, at least two contractions and depth in (0, 100]."
        )
    if not isfinite(gain_pct) or gain_pct <= 0 or not 2 <= first <= last:
        raise InvalidArgumentError(
            "Use a positive gain and 2 <= first rally day <= last rally day."
        )
    try:
        cutoff = date.fromisoformat(as_of) if as_of else None
        end = last_expected_session(cutoff or date.max)
        if weekly:
            end = week_end(end)
            monday = end - timedelta(days=end.weekday())
            start = monday - timedelta(weeks=WEEK_COUNT - 1)
            earliest = monday - timedelta(weeks=within - 1)
            fetch_start = start - timedelta(weeks=within - 1)
        else:
            start = end - timedelta(days=400)
            earliest = end
            for _ in range(within - 1):
                earliest = last_expected_session(earliest - timedelta(days=1))
            fetch_start = earliest - timedelta(days=400)
            if by_stage or stage is not None:
                first_week = week_end(earliest if by_stage else end)
                fetch_start = min(
                    fetch_start,
                    first_week - timedelta(weeks=WEEK_COUNT - 1, days=first_week.weekday()),
                )
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use a supported ISO date for --as-of.") from exc
    if cutoff and cutoff > get_clock().now().astimezone(ZoneInfo("America/New_York")).date():
        raise InvalidArgumentError("--as-of cannot be in the future.")

    if reaction is not None and (
        reaction > end or reaction <= start or last_expected_session(reaction) != reaction
    ):
        raise InvalidArgumentError(
            "Choose a completed earnings reaction session within the price window."
        )

    if isinstance(anchor_value, date) and (
        not start <= anchor_value <= end
        or last_expected_session(anchor_value) != anchor_value
        or (weekly and week_end(anchor_value) != anchor_value)
    ):
        raise InvalidArgumentError(
            "Choose a completed bar date in the price window (week end for weekly scans)."
        )
    if (
        reaction
        and report_day
        and report_day not in (reaction, last_expected_session(reaction - timedelta(days=1)))
    ):
        raise InvalidArgumentError("Report date must be the reaction session or its prior session.")

    def fetch(name: str) -> PriceSeries:
        name = normalize_symbol(name)
        if not uses_nyse_calendar(name):
            raise InvalidArgumentError(f"{name} requires a different session calendar.")
        if series_cache is not None and name in series_cache:
            return series_cache[name]
        series = client.get_price_series(
            name, fetch_start, end, provider=provider, no_cache=no_cache
        )
        _validated(series, end)
        if series_cache is not None:
            series_cache[name] = series
        return series

    context_enabled = reaction is not None and "earnings-gap" in selected
    if context_enabled and reaction is not None:
        fetch_start = min(
            fetch_start, last_expected_session(reaction - timedelta(days=1)) - timedelta(days=400)
        )
    series = fetch(symbol)
    bars = weekly_bars(series.bars, WEEK_COUNT + within - 1) if weekly else series.bars
    if not weekly and (stage is not None or context_enabled) and within == 1:
        bars = [b for b in bars if b.date >= start]
    warnings = []
    if any(not b.volume for b in bars):
        warnings.append(
            "Zero or missing volume prevents evaluation of affected volume comparisons."
        )
    if series.metadata["split_coverage"] == "unknown":
        warnings.append("Split-event coverage is incomplete.")
    if len({b.source for b in bars}) > 1:
        warnings.append("Mixed providers may report volume on different bases.")
    meta = dict(series.metadata)
    if weekly:
        meta["daily_bars_used"] = len(series.bars)
    oldest = min(b.fetched_at for b in bars)
    params: dict[str, Any]
    if stage is not None:
        label = stage_timeline(series.bars, [end])[end]
        meta["cutoff_stage"] = label
        meta["stage_matched"] = label == str(stage)
        if label == "unknown":
            warnings.append("Stage filter requires 35 complete NYSE weeks.")
        if not meta["stage_matched"]:
            meta.update(
                fetched_at=oldest.isoformat(),
                age_seconds=(get_clock().now() - oldest).total_seconds(),
            )
            return dict(
                symbol=series.symbol,
                as_of=end,
                bars_used=len(bars),
                params=dict(stage=stage),
                warnings=warnings,
                patterns={},
            ), meta
    comparison = []
    needs_benchmark = command == "patterns" and bool(
        set(selected).intersection((*RELATIVE, "pead", "multi-timeframe-rs"))
    )
    if command == "structure" or wants_vcp or needs_benchmark or stats:
        benchmark = normalize_symbol(benchmark)
        try:
            ref = series if series.symbol == benchmark else fetch(benchmark)
            comparison = bars if ref is series else ref.bars
            if weekly and ref is not series:
                comparison = weekly_bars(ref.bars, WEEK_COUNT + within - 1)
            if (stage is not None or context_enabled) and within == 1 and not weekly:
                comparison = [b for b in comparison if b.date >= start]
            oldest = min(oldest, min(b.fetched_at for b in comparison))
            meta["benchmark"] = dict(symbol=ref.symbol, **ref.metadata)
        except FinanceError as exc:
            comparison = []
            meta["benchmark"] = dict(symbol=benchmark, error=exc.to_dict())
            warnings.append("Benchmark unavailable. Relative strength is unavailable.")
    if command == "structure":
        params = dict(benchmark=benchmark, pivot_width=width)
        result = structure(bars, comparison, width)
    elif command == "ftd":
        if len(bars) < last or not any(b.volume for b in bars):
            raise InsufficientDataError(
                "FTD needs volume and at least one full rally window of bars."
            )
        params = dict(
            gain_pct=gain_pct,
            first_day=first,
            last_day=last,
            correction_pct=3,
            min_down_days=3,
            correction_lookback=40,
        )
        result = ftd(bars, gain_pct, first, last)
    else:
        params = {"timeframe": "weekly"} if weekly else {}
        reports: list[EarningsCalendarEntry] = []
        if both:
            params.update(timeframe="both", pivot_width=width)
        if needs_report and reaction is not None:
            params["report_date"] = report_day
            previous = last_expected_session(reaction - timedelta(days=1))
            try:
                reports = client.get_earnings_calendar(
                    report_day or previous,
                    report_day or reaction,
                    symbol=series.symbol,
                    provider=provider,
                    no_cache=no_cache,
                )
                if not reports and not provider:
                    reports = client.get_earnings_calendar(
                        report_day or previous,
                        report_day or reaction,
                        symbol=series.symbol,
                        provider="yfinance",
                        no_cache=True,
                    )
            except FinanceError as exc:
                meta["earnings_calendar_error"] = exc.to_dict()
                warnings.append("Earnings calendar unavailable.")
            if reports:
                oldest = min(oldest, min(row.fetched_at for row in reports))
            meta["earnings_sources"] = sorted({row.source for row in reports})

        def scan_at(bars: list[PriceBar], comparison: list[PriceBar]) -> dict[str, Any]:
            detections: dict[str, Any] = {}

            if wants_vcp:
                params.update(
                    benchmark=benchmark,
                    pivot_width=width,
                    min_contractions=minimum,
                    pivot_basis=pivot_basis,
                    max_final_depth_pct=max_depth,
                )
                if len(bars) < 2 * width + 1:
                    if command == "vcp":
                        raise InsufficientDataError(
                            "VCP needs enough bars to confirm at least one swing."
                        )
                    detections["vcp"] = dict(state="insufficient_data", required_bars=2 * width + 1)
                else:
                    evidence = vcp(bars, width, minimum, max_depth, pivot_basis)
                    rs = relative_strength(bars, comparison)
                    evidence["relative_strength"] = {k: v for k, v in rs.items() if k != "line"}
                    detections["vcp"] = evidence
            if command != "vcp":
                params.update(include=selected, category=category, matched_only=matched_only)
                if both:
                    if needs_benchmark:
                        params["benchmark"] = benchmark
                    return scan_confluence(bars, comparison, selected, width)
                if set(selected).intersection((*PULLBACKS, *TREND_EVENTS, *COMPRESSION)):
                    detections.update(scan_continuation(bars, selected, weekly=weekly))
                if set(selected).intersection(SWING_PATTERNS):
                    params["pivot_width"] = width
                    detections.update(scan_swings(bars, width, selected))
                if "breakout" in selected:
                    detections["breakout"] = breakout(bars)
                if "undercut-rally" in selected:
                    detections["undercut-rally"] = undercut_rally(bars)
                if level is not None:
                    params["level"] = level
                elif set(selected).intersection(HORIZONTAL):
                    params["pivot_width"] = width
                detections.update(scan_levels(bars, selected, width, level))
                if "ascending-base" in selected:
                    params["pivot_width"] = width
                detections.update(scan_growth(bars, selected, width, weekly=weekly))
                detections.update(scan_candles(bars, selected))
                detections.update(scan_momentum(bars, selected, weekly=weekly))
                for name in ("double-bottom", "double-top"):
                    if name in selected:
                        params["pivot_width"] = width
                        detections[name] = double_bottom(bars, width, top=name == "double-top")
                if "cup-with-handle" in selected:
                    params["pivot_width"] = width
                    detections["cup-with-handle"] = cup_handle(bars, width)
                if needs_benchmark:
                    params["benchmark"] = benchmark
                for name in RELATIVE:
                    if name in selected:
                        detections[name] = relative_signal(bars, comparison, name)
                if "anchored-vwap" in selected:
                    params["anchor"] = anchor_value
                    if anchor_value == "earnings":
                        assert reaction is not None
                        resolved_anchor: str | date = reaction
                    else:
                        resolved_anchor = anchor_value
                    detections["anchored-vwap"] = anchored_vwap(
                        bars, resolved_anchor, year_bars=52 if weekly else 252
                    )
                if reaction is not None:
                    params["earnings_session"] = reaction
                    detections.update(
                        earnings_evidence(bars, comparison, reaction, reports, report_day, selected)
                    )
                for name in selected:
                    if name in BASE_RULES:
                        rule = BASE_RULES[name]
                        params[name] = asdict(rule)
                        detections[name] = scan_base(bars, rule)
            return detections

        joint_dates: list[date] = []
        joint: dict[str, Any] = {}

        def record_joint(day: date, detected: dict[str, Any]) -> None:
            if threshold is None:
                return
            hits = {
                k: v
                for k, v in detected.items()
                if k in selected and v["state"] not in _NON_MATCHES
            }
            if len(hits) >= threshold:
                joint_dates.append(day)
                joint.clear()
                joint.update(hits)

        if within == 1:
            detections = scan_at(bars, comparison)
            record_joint(end, detections)
        else:
            sessions = [bar.date for bar in bars if bar.date >= earliest]
            if len(sessions) != within:
                raise InsufficientDataError("Not enough completed bars for --within.")
            params["within"] = within
            meta["window_start"] = sessions[0]
            matches: dict[str, dict[str, Any]] = {}
            dates: dict[str, list[date]] = {name: [] for name in selected}
            events: dict[str, list[date]] = {
                name: [] for name in selected if name in EVENT_PATTERNS
            }
            unavailable: dict[str, list[date]] = {}
            changes: dict[str, list[dict[str, Any]]] = {name: [] for name in selected}
            if lifecycle:
                params["lifecycle"] = True
            prices = {b.date: b.close for b in comparison} if stats else {}
            if stats:
                params.update(stats=True, benchmark=benchmark, target_pct=target_pct)
                if prices and any(day not in prices for day in sessions):
                    warnings.append("Benchmark history covers only part of the replay window.")
            timeline: dict[date, str] = {}
            if by_stage:
                params["by_stage"] = True
                timeline = stage_timeline(series.bars, sessions)
                if "unknown" in timeline.values():
                    warnings.append("Some dates lack 35 complete weeks of stage history.")
            pivots: dict[date, float] = {}
            for day in sessions:
                # Keep the same history as a standalone --as-of scan.
                since = day - (
                    timedelta(weeks=WEEK_COUNT - 1, days=day.weekday())
                    if weekly
                    else timedelta(days=400)
                )
                detections = scan_at(
                    [b for b in bars if since <= b.date <= day],
                    [b for b in comparison if since <= b.date <= day],
                )
                record_joint(day, detections)
                for name, evidence in detections.items():
                    if lifecycle and (
                        not changes[name] or changes[name][-1]["state"] != evidence["state"]
                    ):
                        changes[name].append(dict(date=day, state=evidence["state"]))
                    if evidence["state"] == "insufficient_data":
                        unavailable.setdefault(name, []).append(day)
                    elif evidence["state"] not in _NON_MATCHES:
                        matches[name] = evidence
                        dates[name].append(day)
                        if name in events and trigger_date(name, evidence) == day:
                            events[name].append(day)
                            if name == "breakout":
                                pivots[day] = evidence["pivot_price"]
            for name in selected:
                cutoff_evidence = dict(detections[name])
                current_state = cutoff_evidence["state"]
                latest = matches.get(name, cutoff_evidence)
                detections[name] = dict(
                    latest,
                    current_state=current_state,
                    matched_on=dates[name][-1] if dates[name] else None,
                    match_dates=dates[name],
                )
                if current_state != latest["state"]:
                    detections[name]["current"] = cutoff_evidence
                if name in events:
                    detections[name]["event_dates"] = events[name]
                if lifecycle:
                    detections[name]["lifecycle"] = changes[name]
                if stats:
                    evaluated = within - len(unavailable.get(name, []))
                    detections[name]["stats"] = dict(
                        **outcomes(bars, dates[name], prices, target_pct),
                        benchmark=benchmark,
                        evaluated_bars=evaluated,
                        match_rate_pct=100 * len(dates[name]) / evaluated if evaluated else None,
                    )
                    if name in events:
                        detections[name]["stats"].update(
                            event_outcomes(
                                bars,
                                events[name],
                                prices,
                                target_pct,
                                pivots if name == "breakout" else None,
                            )
                        )
                    if by_stage:
                        detections[name]["stats"]["by_stage"] = stage_outcomes(
                            bars,
                            timeline,
                            dates[name],
                            unavailable.get(name, []),
                            events.get(name),
                            prices,
                            target_pct,
                            pivots if name == "breakout" else None,
                        )
                        if name in events:
                            detections[name]["event_stages"] = {
                                d.isoformat(): timeline[d] for d in events[name]
                            }
            meta["unavailable_sessions"] = unavailable
        if command == "vcp":
            result = detections["vcp"]
        else:
            if matched_only:
                meta["insufficient_data"] = [
                    name for name in selected if detections[name]["state"] == "insufficient_data"
                ]
            result = dict(
                patterns={
                    name: detections[name]
                    for name in selected
                    if not matched_only or detections[name]["state"] not in _NON_MATCHES
                }
            )
            if threshold is not None:
                meta["combination_matched"] = bool(joint_dates)
                combo: dict[str, Any] = dict(
                    required=threshold,
                    selected=selected,
                    match_dates=joint_dates,
                    matched_on=joint_dates[-1] if joint_dates else None,
                    evidence=joint,
                )
                if stats:
                    combo["stats"] = outcomes(bars, joint_dates, prices, target_pct)
                result["combination"] = combo
                if not joint_dates:
                    result["patterns"] = {}
                elif matched_only:
                    result["patterns"] = {n: result["patterns"][n] for n in joint}
    if context_enabled and reaction is not None and "earnings-gap" in result["patterns"]:
        evidence = result["patterns"]["earnings-gap"]
        cutoff_day = evidence.get("matched_on") or end
        if evidence["state"] != "insufficient_data":
            evidence["context"] = earnings_context(
                [b for b in series.bars if b.date <= cutoff_day],
                reaction,
                width,
                minimum,
                max_depth,
                pivot_basis,
            )
            params.update(
                pivot_width=width,
                min_contractions=minimum,
                max_final_depth_pct=max_depth,
                pivot_basis=pivot_basis,
            )
    if stage is not None:
        params["stage"] = stage
    result.update(
        symbol=series.symbol, as_of=end, bars_used=len(bars), params=params, warnings=warnings
    )
    meta.update(
        fetched_at=oldest.isoformat(), age_seconds=(get_clock().now() - oldest).total_seconds()
    )
    return result, meta
