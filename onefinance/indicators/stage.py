"""Causal weekly stage estimates. The price-only rules are a heuristic."""

from __future__ import annotations

from datetime import date, timedelta
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import last_expected_session, uses_nyse_calendar
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries
from onefinance.indicators.patterns import trend_checks
from onefinance.indicators.scanner import _validated
from onefinance.indicators.stage_bases import stage_bases
from onefinance.indicators.structure import change, relative_strength, trend, volume_ratio
from onefinance.indicators.swings import scan_swings
from onefinance.indicators.weekly import WEEK_COUNT, week_end, weekly_bars

PHASES = {0: "transitional", 1: "basing", 2: "advancing", 3: "topping", 4: "declining"}
SLOPE = 1.0
BAND = 10.0
CONFIRM = 2


def weekly_stage(weeks: list[PriceBar], history: bool = False) -> dict[str, Any]:
    """Classify on confirmation, never backdating a transition to its first candidate."""
    if len(weeks) < 35:
        raise InsufficientDataError("Stage analysis requires 35 complete NYSE weeks.")
    current = previous = direction = 0
    last_candidate = -1
    streak = 0
    since: int | None = None
    changes = []
    for i in range(33, len(weeks)):
        close = weeks[i].close
        ma = fmean(b.close for b in weeks[i - 29 : i + 1])
        slope = change(ma, fmean(b.close for b in weeks[i - 33 : i - 3]))
        distance = change(close, ma)
        candidate = 0
        if slope > SLOPE and distance > 0:
            candidate = 2
        elif slope < -SLOPE and distance < 0:
            candidate = 4
        elif abs(slope) <= SLOPE and abs(distance) <= BAND and direction:
            candidate = 1 if direction == 4 else 3
        streak = streak + 1 if candidate == last_candidate else 1
        last_candidate = candidate
        if streak >= CONFIRM and candidate != current:
            previous, current = current, candidate
            since = i
            if current in (2, 4):
                direction = current
            changes.append(
                dict(
                    date=weeks[i].date,
                    previous_stage=previous or None,
                    stage=current or None,
                    phase=PHASES[current],
                    close=close,
                    ma30w=ma,
                    slope_4w_pct=slope,
                )
            )
    last = weeks[-1]
    prior = weeks[-21:-1]
    high = max(b.high for b in prior)
    low = min(b.low for b in prior)
    result: dict[str, Any] = dict(
        stage=current or None,
        phase=PHASES[current],
        previous_stage=previous or None,
        stage_since=weeks[since].date if since is not None else None,
        weeks_in_stage=len(weeks) - since if since is not None else None,
        transition="pending" if candidate != current else "confirmed" if current else "unresolved",
        candidate_phase=PHASES[candidate],
        candidate_weeks=streak,
        weinstein=dict(
            close=last.close,
            ma30w=ma,
            ma30w_slope_4w_pct=slope,
            distance_pct=distance,
            last_directional_stage=direction or None,
            prior_high_20w=high,
            prior_low_20w=low,
            range_event="breakout" if close > high else "breakdown" if close < low else None,
            volume_to_prior_20w=volume_ratio([last], prior),
            structure=scan_swings(weeks, 3, ["swing-structure"])["swing-structure"],
        ),
    )
    if history:
        result["history"] = changes
    return result


def scan_stages(
    client: OneFinanceClient,
    symbols: list[str],
    *,
    as_of: str | None,
    benchmark: str,
    history: bool,
    stage: int | None,
    maturity: str | None = None,
    provider: str | None,
    no_cache: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if maturity is not None:
        if maturity not in ("early", "middle", "late") or stage not in (None, 2):
            raise InvalidArgumentError("Use --maturity early, middle or late with Stage 2.")
        stage = 2
    if stage is not None and stage not in PHASES:
        raise InvalidArgumentError("Choose --stage 1 to 4, or 0 for transitional.")
    try:
        cutoff = date.fromisoformat(as_of) if as_of is not None else date.max
        if (
            as_of is not None
            and cutoff > get_clock().now().astimezone(ZoneInfo("America/New_York")).date()
        ):
            raise InvalidArgumentError("--as-of cannot be in the future.")
        end = week_end(last_expected_session(cutoff))
        start = end - timedelta(days=end.weekday(), weeks=WEEK_COUNT - 1)
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use a supported ISO date for --as-of.") from exc
    benchmark = normalize_symbol(benchmark)
    if not uses_nyse_calendar(benchmark):
        raise InvalidArgumentError("Use a NYSE-calendar benchmark.")

    def fetch(name: str) -> PriceSeries:
        if not uses_nyse_calendar(name):
            raise InvalidArgumentError(f"{name} requires a different calendar.")
        series = client.get_price_series(name, start, end, provider=provider, no_cache=no_cache)
        _validated(series, end)
        return series

    requested = list(dict.fromkeys(s.strip().upper() for s in symbols))
    batch = len(symbols) > 1 or stage is not None
    results = {}
    errors = {}
    by_symbol = {}
    first_error = None
    ref = None
    ref_error = None
    for name in requested:
        try:
            symbol = normalize_symbol(name)
            series = ref if symbol == benchmark and ref is not None else fetch(symbol)
            daily = series.bars
            weeks = weekly_bars(daily, WEEK_COUNT)
            data = weekly_stage(weeks, history)
            data.update(stage_bases(daily, data["stage_since"] if data["stage"] == 2 else None))
        except FinanceError as exc:
            if not batch:
                raise
            first_error = first_error or exc
            errors[name] = exc.to_dict()
            continue
        warnings = []
        meta = dict(series.metadata)
        if symbol == benchmark:
            ref = series
        elif ref is None and ref_error is None:
            try:
                ref = fetch(benchmark)
            except FinanceError as exc:
                ref_error = exc.to_dict()
        if ref is None:
            warnings.append("Benchmark unavailable. Relative strength is unknown.")
            meta["benchmark"] = dict(symbol=benchmark, error=ref_error)
        else:
            meta["benchmark"] = dict(symbol=benchmark, **ref.metadata)
        rs = relative_strength(daily, ref.bars if ref else [])
        rs.pop("line")
        values = trend(daily)
        checks = trend_checks(values)
        if not data["weinstein"]["volume_to_prior_20w"]:
            warnings.append("Weekly volume comparison unavailable.")
        if series.metadata["split_coverage"] == "unknown":
            warnings.append("Split-event coverage is incomplete.")
        oldest = min(b.fetched_at for b in daily)
        if ref:
            oldest = min(oldest, min(b.fetched_at for b in ref.bars))
        meta.update(
            fetched_at=oldest.isoformat(), age_seconds=(get_clock().now() - oldest).total_seconds()
        )
        data.update(
            symbol=symbol,
            as_of=end,
            bars_used=len(daily),
            weeks_used=len(weeks),
            params=dict(
                benchmark=benchmark,
                slope_threshold_pct=SLOPE,
                flat_band_pct=BAND,
                confirmation_weeks=CONFIRM,
            ),
            warnings=warnings,
            relative_strength=rs,
            minervini=dict(
                checks=checks,
                passed=sum(v is True for v in checks.values()),
                evaluated=sum(v is not None for v in checks.values()),
                rs_rating=None,
                trend=values,
            ),
        )
        if not batch:
            return data, meta
        by_symbol[symbol] = meta
        if (stage is None or (data["stage"] or 0) == stage) and (
            maturity is None or data["stage_2_maturity"] == maturity
        ):
            results[symbol] = data
    if not by_symbol and first_error:
        raise first_error
    return dict(results=results, errors=errors), dict(
        requested=requested,
        by_symbol=by_symbol,
        partial=bool(errors),
        stage_filter=stage,
        maturity_filter=maturity,
    )
