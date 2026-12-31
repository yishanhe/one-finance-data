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
from onefinance.indicators.patterns import trend_checks, vcp
from onefinance.indicators.replay import forward_horizons
from onefinance.indicators.stage_bases import stage_bases
from onefinance.indicators.structure import change, relative_strength, trend, volume_ratio
from onefinance.indicators.swings import scan_swings
from onefinance.indicators.weekly import WEEK_COUNT, week_end, weekly_bars

PHASES = {0: "transitional", 1: "basing", 2: "advancing", 3: "topping", 4: "declining"}
SLOPE = 1.0
BAND = 10.0
CONFIRM = 2
VCP_STATES = ("contracting", "broken_out", "invalidated", "no_pattern")
TRANSITIONS = ("pending", "confirmed", "unresolved")
TRANSITION_HORIZONS = (4, 13, 26)
MAX_TRANSITION_WEEKS = WEEK_COUNT - 35


def _vcp_at(daily: list[PriceBar], end: date) -> dict[str, Any]:
    """Match the default daily pattern scan with no post-cutoff evidence."""
    start = end - timedelta(days=400)
    rows = [b for b in daily if start <= b.date <= end]
    result = vcp(rows, 3, 2, 10)
    return dict(as_of=end, bars_used=len(rows), **result)


def _recent_changes(
    changes: list[dict[str, Any]],
    weeks: list[PriceBar],
    daily: list[PriceBar],
    within: int,
    from_stage: int | None,
    to_stage: int | None,
    with_vcp: bool,
    transition_vcp_state: str | None,
) -> list[dict[str, Any]]:
    # The first classification has no observed predecessor.
    first = weeks[-min(within, len(weeks))].date
    matches = []
    for change_row in changes[1:]:
        if change_row["date"] < first:
            continue
        if from_stage is not None and (change_row["previous_stage"] or 0) != from_stage:
            continue
        if to_stage is not None and (change_row["stage"] or 0) != to_stage:
            continue
        row = change_row.copy()
        if with_vcp:
            row["vcp"] = _vcp_at(daily, row["date"])
            if transition_vcp_state and row["vcp"]["state"] != transition_vcp_state:
                continue
        matches.append(row)
    return matches


def transition_outcomes(
    weeks: list[PriceBar],
    matches: list[dict[str, Any]],
    benchmark: str,
    prices: dict[date, float],
) -> dict[str, Any]:
    """Measure from the confirmation close through the scan cutoff, even across later changes."""
    index = {w.date: i for i, w in enumerate(weeks)}
    pairs: dict[str, list[int]] = {}
    starts = []
    for row in matches:
        i = index[row["date"]]
        starts.append(i)
        pair = f"{row['previous_stage'] or 0}->{row['stage'] or 0}"
        pairs.setdefault(pair, []).append(i)

    def summarize(indices: list[int]) -> dict[str, Any]:
        horizons = forward_horizons(weeks, indices, TRANSITION_HORIZONS, benchmark_prices=prices)
        return dict(count=len(indices), horizons=horizons)

    return dict(
        benchmark=benchmark,
        **summarize(starts),
        by_pair={k: summarize(v) for k, v in pairs.items()},
    )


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
    within: int | None = None,
    from_stage: int | None = None,
    to_stage: int | None = None,
    transition: str | None = None,
    with_vcp: bool = False,
    vcp_state: str | None = None,
    transition_vcp_state: str | None = None,
    stats: bool = False,
    force_batch: bool = False,
    provider: str | None,
    no_cache: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    for value in (from_stage, to_stage):
        if value is not None and value not in PHASES:
            raise InvalidArgumentError("Use 0–4 for --from-stage and --to-stage.")
    if from_stage is not None and from_stage == to_stage:
        raise InvalidArgumentError("Choose distinct stages for a transition.")
    if transition is not None and transition not in TRANSITIONS:
        raise InvalidArgumentError("Choose --transition pending, confirmed or unresolved.")
    for state in (vcp_state, transition_vcp_state):
        if state is not None and state not in VCP_STATES:
            raise InvalidArgumentError("Choose a VCP state from " + ", ".join(VCP_STATES))
    with_vcp = with_vcp or vcp_state is not None or transition_vcp_state is not None
    if stats and within is None:
        within = MAX_TRANSITION_WEEKS
    if within is None and any(x is not None for x in (from_stage, to_stage, transition_vcp_state)):
        within = 1
    if within is not None and not 1 <= within <= MAX_TRANSITION_WEEKS:
        raise InvalidArgumentError(f"Use --within 1–{MAX_TRANSITION_WEEKS} completed weeks.")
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

    # Cover the oldest possible VCP without extending the stage history itself.
    fetch_start = start
    if with_vcp and within is not None:
        first_monday = end - timedelta(days=end.weekday(), weeks=within - 1)
        fetch_start = min(start, first_monday - timedelta(days=400))

    def fetch(name: str) -> PriceSeries:
        from onefinance.indicators.scanner import _validated

        if not uses_nyse_calendar(name):
            raise InvalidArgumentError(f"{name} requires a different calendar.")
        series = client.get_price_series(
            name, fetch_start, end, provider=provider, no_cache=no_cache
        )
        _validated(series, end)
        return series

    requested = list(dict.fromkeys(s.strip().upper() for s in symbols))
    batch = (
        force_batch
        or len(symbols) > 1
        or any(v is not None for v in (stage, within, transition, vcp_state))
    )
    results = {}
    errors = {}
    by_symbol = {}
    first_error = None
    ref = None
    ref_error = None
    benchmark_prices: dict[date, float] = {}
    for name in requested:
        try:
            symbol = normalize_symbol(name)
            series = ref if symbol == benchmark and ref is not None else fetch(symbol)
            daily = [b for b in series.bars if b.date >= start]
            weeks = weekly_bars(daily, WEEK_COUNT)
            data = weekly_stage(weeks, history or within is not None)
        except FinanceError as exc:
            if not batch:
                raise
            first_error = first_error or exc
            errors[name] = exc.to_dict()
            continue
        meta = dict(series.metadata)
        by_symbol[symbol] = meta
        if symbol == benchmark:
            ref = series
        if stage is not None and (data["stage"] or 0) != stage:
            continue
        if transition is not None and data["transition"] != transition:
            continue
        if within is not None:
            changes = data["history"]
            meta["transition_weeks_available"] = min(
                within, sum(w.date > changes[0]["date"] for w in weeks) if changes else 0
            )
            data["matched_transitions"] = _recent_changes(
                changes,
                weeks,
                series.bars,
                within,
                from_stage,
                to_stage,
                with_vcp,
                transition_vcp_state,
            )
            if not history:
                del data["history"]
            if not data["matched_transitions"]:
                continue
        if with_vcp:
            data["vcp"] = _vcp_at(daily, end)
            if vcp_state and data["vcp"]["state"] != vcp_state:
                continue
        data.update(stage_bases(daily, data["stage_since"] if data["stage"] == 2 else None))
        if maturity is not None and data["stage_2_maturity"] != maturity:
            continue
        warnings = []
        if within is not None and meta["transition_weeks_available"] < within:
            warnings.append("Transition history covers fewer weeks than requested.")
        if ref is None and ref_error is None:
            try:
                ref = fetch(benchmark)
            except FinanceError as exc:
                ref_error = exc.to_dict()
        if ref is None:
            warnings.append("Benchmark unavailable. Relative strength is unknown.")
            meta["benchmark"] = dict(symbol=benchmark, error=ref_error)
        else:
            meta["benchmark"] = dict(symbol=benchmark, **ref.metadata)
        if stats:
            if ref and not benchmark_prices:
                benchmark_prices = {b.date: b.close for b in ref.bars}
            outcomes = transition_outcomes(
                weeks, data["matched_transitions"], benchmark, benchmark_prices
            )
            data["transition_stats"] = outcomes
            if any(h["relative"]["samples"] < h["samples"] for h in outcomes["horizons"].values()):
                warnings.append("Benchmark history does not cover all transition returns.")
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
        results[symbol] = data
    if not by_symbol and first_error:
        raise first_error
    metadata: dict[str, Any] = dict(
        requested=requested,
        by_symbol=by_symbol,
        covered=len(by_symbol),
        partial=bool(errors),
        stage_filter=stage,
        maturity_filter=maturity,
    )
    if within is not None or transition or vcp_state:
        metadata["filters"] = dict(
            within=within,
            from_stage=from_stage,
            to_stage=to_stage,
            transition=transition,
            vcp_state=vcp_state,
            transition_vcp_state=transition_vcp_state,
        )
    if stats:
        metadata["filters"]["stats"] = True
    return dict(results=results, errors=errors), metadata


def stage_timeline(daily: list[PriceBar], days: list[date]) -> dict[date, str]:
    """Resolve each close against the last fully settled week, never a future Friday."""
    from bisect import bisect_right

    try:
        weeks = weekly_bars(daily, len(daily))
    except InsufficientDataError:
        return dict.fromkeys(days, "unknown")
    ends = [w.date for w in weeks]
    labels: dict[int, str] = {}
    timeline = {}
    for day in days:
        count = bisect_right(ends, day)
        if count not in labels:
            if count < 35:
                labels[count] = "unknown"
            else:
                result = weekly_stage(weeks[max(0, count - WEEK_COUNT) : count])
                labels[count] = str(result["stage"] or 0)
        timeline[day] = labels[count]
    return timeline
