"""Market-top evidence: benchmark highs versus participation and leadership.

Components come first. The composite is an equally weighted mean of the
per-component evidence-flag rates and is reported only when every component
is evaluable and the cohort fetched completely; it counts evidence, it does
not call a top. Cohort and thresholds are versioned, and caller overrides
are labeled as such. Historical snapshots truncate every history at the
requested lag, so no bar after the snapshot cutoff enters a snapshot.
"""

from __future__ import annotations

from datetime import timedelta
from statistics import fmean, median
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.indicators.structure import change

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Row = dict[str, Any]
History = dict[str, list[PriceBar]]

COHORT_VERSION = "sector-etfs-v1"
COHORT_DEFINITION = (
    "The 11 SPDR sector ETFs (XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY), "
    "equal-weighted by count; the benchmark is not a cohort member unless listed."
)
THRESHOLDS_VERSION = "market-top-thresholds-v1"
DEFAULT_THRESHOLDS: dict[str, float] = {
    "near_high_pct": 2.0,
    "breadth_above_ma50_min_pct": 50.0,
    "breadth_above_ma200_min_pct": 50.0,
    "leadership_positive_share_min_pct": 50.0,
    "failed_breakout_share_max_pct": 20.0,
    "distribution_days_25_min": 5.0,
    "distribution_days_5_min": 2.0,
}
WEIGHTS = {
    "benchmark": 0.2,
    "breadth": 0.2,
    "leadership": 0.2,
    "failed_breakouts": 0.2,
    "distribution": 0.2,
}
FAILED_WINDOW_SESSIONS = 21


def resolve_thresholds(overrides: dict[str, Any] | None) -> tuple[dict[str, float], Row]:
    """Merge caller thresholds over the versioned defaults, labeled."""
    values = dict(DEFAULT_THRESHOLDS)
    overridden: list[str] = []
    if overrides:
        if not isinstance(overrides, dict):
            raise InvalidArgumentError("thresholds must be an object of name to number.")
        for key, raw in overrides.items():
            if key not in DEFAULT_THRESHOLDS:
                raise InvalidArgumentError(
                    f"Unknown threshold {key!r}; use one of {sorted(DEFAULT_THRESHOLDS)}."
                )
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise InvalidArgumentError(f"Threshold {key} must be a number.")
            value = float(raw)
            if key.endswith("_pct") and not 0 <= value <= 100:
                raise InvalidArgumentError(f"Threshold {key} must be within 0-100.")
            if key.startswith("distribution_") and not 0 <= value <= 25:
                raise InvalidArgumentError(f"Threshold {key} must be within 0-25.")
            values[key] = value
            overridden.append(key)
    meta = dict(
        version=THRESHOLDS_VERSION if not overridden else f"{THRESHOLDS_VERSION}+caller",
        source="default" if not overridden else "caller_override",
        overridden=sorted(overridden),
        values=values,
        definition=(
            "near_high_pct: benchmark close within this percent of its 252-session "
            "high is at/near the high; staying there 10+ sessions without a new "
            "high is non-confirmation evidence. Breadth minima: share of the cohort "
            "above MA50/MA200 below the minimum is deterioration evidence. "
            "leadership_positive_share_min_pct: share with positive 63-session "
            "excess return versus the benchmark below the minimum is evidence. "
            "failed_breakout_share_max_pct: share of evaluated members whose most "
            "recent 20-session breakout failed within 21 sessions above the "
            "maximum is evidence. Distribution minima: active distribution days "
            "(close down at least 0.2% on higher volume, ftd/regime definition) "
            "in the 25/5-session age buckets at or above the minimum is evidence."
        ),
    )
    return values, meta


def _check(name: str, triggered: bool | None, actual: Any, threshold: Any) -> Row:
    return dict(name=name, triggered=triggered, actual=actual, threshold=threshold)


def _component(checks: list[Row], **fields: Any) -> Row:
    evaluable = [c for c in checks if c["triggered"] is not None]
    return dict(
        **fields,
        checks=checks,
        flag_count=sum(bool(c["triggered"]) for c in evaluable),
        evaluable_checks=len(evaluable),
        total_checks=len(checks),
        flag_rate=(
            sum(bool(c["triggered"]) for c in evaluable) / len(evaluable) if evaluable else None
        ),
        evaluable=bool(evaluable),
    )


def _benchmark(ref: list[PriceBar], thresholds: dict[str, float]) -> Row:
    if not ref:
        return _component(
            [_check("near_252_high", None, None, thresholds["near_high_pct"])],
            available=False,
            reason="no_benchmark_bars",
        )
    last = ref[-1]
    window = ref[-252:]
    high_index = max(range(len(ref) - len(window), len(ref)), key=lambda i: ref[i].high)
    high_bar = ref[high_index]
    distance = change(last.close, high_bar.high)
    prior = ref[-252:-1]
    new_high = last.high > max(b.high for b in prior) if len(ref) >= 252 else None
    ma50 = fmean(b.close for b in ref[-50:]) if len(ref) >= 50 else None
    ma200 = fmean(b.close for b in ref[-200:]) if len(ref) >= 200 else None
    near = distance is not None and distance >= -thresholds["near_high_pct"]
    checks = [
        _check(
            "near_high_without_new_high_10_sessions",
            near and len(ref) - 1 - high_index >= 10 if len(ref) >= 252 else None,
            len(ref) - 1 - high_index,
            10,
        ),
        _check(
            "close_below_ma50",
            last.close < ma50 if ma50 is not None else None,
            change(last.close, ma50) if ma50 else None,
            0.0,
        ),
        _check(
            "close_below_ma200",
            last.close < ma200 if ma200 is not None else None,
            change(last.close, ma200) if ma200 else None,
            0.0,
        ),
    ]
    return _component(
        checks,
        available=True,
        date=last.date,
        close=last.close,
        bars=len(ref),
        high_252=high_bar.high if len(ref) >= 252 else None,
        high_252_date=high_bar.date if len(ref) >= 252 else None,
        window_high=high_bar.high,
        window_sessions=len(window),
        distance_from_high_pct=distance,
        sessions_since_high=len(ref) - 1 - high_index,
        new_high_252=new_high,
        ma50=ma50,
        ma200=ma200,
        return_21_pct=change(last.close, ref[-22].close) if len(ref) > 21 else None,
        return_63_pct=change(last.close, ref[-64].close) if len(ref) > 63 else None,
        near_high_context=near if len(ref) >= 252 else None,
    )


def _breadth_component(rows: History, thresholds: dict[str, float]) -> tuple[Row, Row]:
    from onefinance.indicators.universe import breadth

    full = breadth(rows) if rows else None
    current = full["current"] if full else {}
    part = current.get("participation", {})

    def pct(key: str) -> float | None:
        return (part.get(key) or {}).get("pct")

    advances, declines = current.get("advances"), current.get("declines")
    ma50_pct, ma200_pct = pct("above_ma50"), pct("above_ma200")
    checks = [
        _check(
            "above_ma50_below_minimum",
            ma50_pct < thresholds["breadth_above_ma50_min_pct"] if ma50_pct is not None else None,
            ma50_pct,
            thresholds["breadth_above_ma50_min_pct"],
        ),
        _check(
            "above_ma200_below_minimum",
            ma200_pct < thresholds["breadth_above_ma200_min_pct"]
            if ma200_pct is not None
            else None,
            ma200_pct,
            thresholds["breadth_above_ma200_min_pct"],
        ),
        _check(
            "new_lows_exceed_new_highs",
            (part.get("low_252") or {}).get("count", 0)
            > (part.get("high_252") or {}).get("count", 0)
            if (part.get("low_252") or {}).get("eligible")
            else None,
            dict(
                new_highs_252=(part.get("high_252") or {}).get("count"),
                new_lows_252=(part.get("low_252") or {}).get("count"),
            ),
            "new_lows>new_highs",
        ),
        _check(
            "declines_exceed_advances",
            declines > advances if advances is not None and declines is not None else None,
            dict(advances=advances, declines=declines),
            "declines>advances",
        ),
    ]
    component = _component(
        checks,
        available=bool(rows),
        as_of=current.get("as_of"),
        covered=current.get("covered"),
        advances=advances,
        declines=declines,
        unchanged=current.get("unchanged"),
        advance_decline_ratio=current.get("advance_decline_ratio"),
        participation=part,
        changes_pp=full["changes_pp"] if full else {},
    )
    return component, current


def _leadership(rows: History, ref: list[PriceBar], thresholds: dict[str, float]) -> Row:
    from onefinance.indicators.universe import rotation

    if not rows or not ref:
        return _component(
            [_check("median_excess_63_negative", None, None, 0.0)],
            available=False,
            reason="no_cohort_or_benchmark_bars",
            results={},
        )
    rot = rotation(rows, ref)
    results = rot["results"]
    excess63 = {
        s: r["excess_return_pp"]["63"]
        for s, r in results.items()
        if r["excess_return_pp"]["63"] is not None
    }
    excess21 = [
        r["excess_return_pp"]["21"]
        for r in results.values()
        if r["excess_return_pp"]["21"] is not None
    ]
    momentum = [r["momentum_pp"] for r in results.values() if r["momentum_pp"] is not None]
    phases: dict[str, int] = {}
    for r in results.values():
        phases[r["phase"]] = phases.get(r["phase"], 0) + 1
    known = sum(v for k, v in phases.items() if k != "unknown")
    weakening_share = (
        100 * (phases.get("weakening", 0) + phases.get("lagging", 0)) / known if known else None
    )
    positive_share = (
        100 * sum(v > 0 for v in excess63.values()) / len(excess63) if excess63 else None
    )
    med63 = median(excess63.values()) if excess63 else None
    checks = [
        _check("median_excess_63_negative", med63 < 0 if med63 is not None else None, med63, 0.0),
        _check(
            "positive_excess_share_below_minimum",
            positive_share < thresholds["leadership_positive_share_min_pct"]
            if positive_share is not None
            else None,
            positive_share,
            thresholds["leadership_positive_share_min_pct"],
        ),
        _check(
            "weakening_or_lagging_majority",
            weakening_share > 50 if weakening_share is not None else None,
            weakening_share,
            50.0,
        ),
    ]
    ranked = sorted(excess63.items(), key=lambda kv: -kv[1])
    return _component(
        checks,
        available=bool(excess63),
        eligible=len(excess63),
        median_excess_21_pp=median(excess21) if excess21 else None,
        median_excess_63_pp=med63,
        median_momentum_pp=median(momentum) if momentum else None,
        positive_excess_63_share_pct=positive_share,
        phases=phases,
        weakening_or_lagging_share_pct=weakening_share,
        leaders=[s for s, _ in ranked[:3]],
        laggards=[s for s, _ in ranked[-3:]][::-1] if ranked else [],
        results=results,
        counts=rot["counts"],
    )


def _failed_breakouts(rows: History, thresholds: dict[str, float]) -> Row:
    from onefinance.indicators.formations import breakout

    per_symbol: dict[str, Row] = {}
    for symbol, bars in rows.items():
        if not bars:
            continue
        recent = [b for b in bars if b.date >= bars[-1].date - timedelta(days=400)]
        if len(recent) < 21:
            per_symbol[symbol] = dict(state="insufficient_data", bars=len(recent))
            continue
        result = breakout(recent)
        cutoff = (
            bars[-FAILED_WINDOW_SESSIONS].date
            if len(bars) >= FAILED_WINDOW_SESSIONS
            else bars[0].date
        )
        failure = result.get("failure") or {}
        trigger = result.get("breakout") or {}
        per_symbol[symbol] = dict(
            state=result["state"],
            breakout_date=trigger.get("date"),
            failure_date=failure.get("date"),
            failed_recent=bool(failure.get("date") and failure["date"] >= cutoff),
            breakout_recent=bool(
                trigger.get("date")
                and trigger["date"] >= cutoff
                and result["state"] in ("broken_out", "retested")
            ),
        )
    evaluated = [r for r in per_symbol.values() if r["state"] != "insufficient_data"]
    failed = sum(bool(r.get("failed_recent")) for r in evaluated)
    succeeded = sum(bool(r.get("breakout_recent")) for r in evaluated)
    share = 100 * failed / len(evaluated) if evaluated else None
    checks = [
        _check(
            "failed_share_above_maximum",
            share > thresholds["failed_breakout_share_max_pct"] if share is not None else None,
            share,
            thresholds["failed_breakout_share_max_pct"],
        ),
        _check(
            "failures_exceed_recent_breakouts",
            failed > succeeded if evaluated else None,
            dict(failed=failed, breakout_holding=succeeded),
            "failed>holding",
        ),
    ]
    return _component(
        checks,
        available=bool(evaluated),
        window_sessions=FAILED_WINDOW_SESSIONS,
        definition=(
            "Per member, the most recent 20-session breakout run "
            "(indicators.formations.breakout, as in breadth): failed_recent when "
            "its failure close falls in the last 21 sessions; breakout_recent "
            "when the trigger is in that window and the run still holds."
        ),
        eligible=len(evaluated),
        failed_recent=failed,
        breakout_holding_recent=succeeded,
        failed_share_pct=share,
        per_symbol=per_symbol,
    )


def _distribution(ref: list[PriceBar], thresholds: dict[str, float]) -> Row:
    from onefinance.indicators.patterns import ftd

    if not ref:
        return _component(
            [
                _check(
                    "distribution_days_25_at_least_minimum",
                    None,
                    None,
                    thresholds["distribution_days_25_min"],
                )
            ],
            available=False,
            reason="no_benchmark_bars",
        )
    window = [b for b in ref if b.date >= ref[-1].date - timedelta(days=400)]
    if len(window) < 10 or not any(b.volume for b in window):
        return _component(
            [
                _check(
                    "distribution_days_25_at_least_minimum",
                    None,
                    None,
                    thresholds["distribution_days_25_min"],
                )
            ],
            available=False,
            reason="insufficient_benchmark_volume_history",
            bars=len(window),
        )
    signal = ftd(window, 1.25, 4, 10)
    pressure = signal["distribution_pressure"]
    d25, d5 = pressure.get("d25_count"), pressure.get("d5_count")
    checks = [
        _check(
            "distribution_days_25_at_least_minimum",
            d25 >= thresholds["distribution_days_25_min"] if d25 is not None else None,
            d25,
            thresholds["distribution_days_25_min"],
        ),
        _check(
            "distribution_days_5_at_least_minimum",
            d5 >= thresholds["distribution_days_5_min"] if d5 is not None else None,
            d5,
            thresholds["distribution_days_5_min"],
        ),
    ]
    return _component(
        checks,
        available=d25 is not None,
        definition=(
            "ftd/regime definition: close down at least 0.2% on higher volume "
            "than the prior session; active until a later close recovers 5% "
            "above the distribution close; d5/d15/d25 are active counts by age."
        ),
        ftd_state=signal["state"],
        distribution_days_25=signal["distribution_days_25"],
        distribution_pressure=pressure,
        stalling_candidates_25=signal["stalling_candidates_25"],
    )


def _composite(components: dict[str, Row], complete_cohort: bool) -> Row:
    missing = [name for name, c in components.items() if not c["evaluable"]]
    if missing or not complete_cohort:
        return dict(
            available=False,
            score=None,
            grade=None,
            weights=WEIGHTS,
            missing_components=missing,
            reason=("cohort_incomplete" if not complete_cohort else "components_unavailable"),
            interpretation="evidence_count_only_no_top_call",
        )
    score = sum(WEIGHTS[name] * components[name]["flag_rate"] for name in WEIGHTS)
    grade = (
        "few_flags"
        if score < 0.25
        else "some_flags"
        if score < 0.5
        else "many_flags"
        if score < 0.75
        else "most_flags"
    )
    return dict(
        available=True,
        score=score,
        grade=grade,
        weights=WEIGHTS,
        flag_count=sum(c["flag_count"] for c in components.values()),
        evaluable_checks=sum(c["evaluable_checks"] for c in components.values()),
        missing_components=[],
        reason=None,
        interpretation="evidence_count_only_no_top_call",
        note=(
            "Equal-weighted mean of per-component flag rates. A count of "
            "deterioration evidence near benchmark highs, not a top call; "
            "the conclusion stays with the caller."
        ),
    )


def _snapshot(
    rows: History, ref: list[PriceBar], thresholds: dict[str, float], complete: bool
) -> Row:
    components = _components(rows, ref, thresholds)
    bench, breadth_c = components["benchmark"], components["breadth"]
    part = breadth_c.get("participation", {})
    return dict(
        as_of=ref[-1].date if ref else None,
        benchmark_distance_from_high_pct=bench.get("distance_from_high_pct"),
        above_ma50_pct=(part.get("above_ma50") or {}).get("pct"),
        above_ma200_pct=(part.get("above_ma200") or {}).get("pct"),
        median_excess_63_pp=components["leadership"].get("median_excess_63_pp"),
        failed_breakout_share_pct=components["failed_breakouts"].get("failed_share_pct"),
        distribution_days_25=(components["distribution"].get("distribution_pressure") or {}).get(
            "d25_count"
        ),
        composite=_composite(components, complete),
    )


def _components(rows: History, ref: list[PriceBar], thresholds: dict[str, float]) -> dict[str, Row]:
    breadth_c, _ = _breadth_component(rows, thresholds)
    return {
        "benchmark": _benchmark(ref, thresholds),
        "breadth": breadth_c,
        "leadership": _leadership(rows, ref, thresholds),
        "failed_breakouts": _failed_breakouts(rows, thresholds),
        "distribution": _distribution(ref, thresholds),
    }


def market_top(
    rows: History,
    ref: list[PriceBar],
    *,
    benchmark: str,
    cohort: Row,
    thresholds: dict[str, Any] | None = None,
    history_lags: list[int] | None = None,
    complete_cohort: bool = True,
) -> Row:
    """Assemble components, composite and point-in-time lag snapshots."""
    values, thresholds_meta = resolve_thresholds(thresholds)
    lags = sorted(set(history_lags if history_lags is not None else [21, 63]))
    if any(isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 252 for n in lags):
        raise InvalidArgumentError("history_lags must be integers within 0-252 sessions.")
    components = _components(rows, ref, values)
    history: dict[str, Row] = {}
    for lag in lags:
        if lag == 0:
            history["0"] = _snapshot(rows, ref, values, complete_cohort)
            continue
        if len(ref) <= lag or any(len(bars) <= lag for bars in rows.values()):
            history[str(lag)] = dict(
                available=False, reason="insufficient_history_for_lag", lag_sessions=lag
            )
            continue
        cut_rows = {s: bars[: len(bars) - lag] for s, bars in rows.items()}
        history[str(lag)] = dict(
            available=True,
            lag_sessions=lag,
            **_snapshot(cut_rows, ref[: len(ref) - lag], values, complete_cohort),
        )
    return dict(
        benchmark=benchmark,
        as_of=ref[-1].date if ref else None,
        cohort=cohort,
        thresholds=thresholds_meta,
        components=components,
        composite=_composite(components, complete_cohort),
        history=history,
        status="ok"
        if complete_cohort and all(c["evaluable"] for c in components.values())
        else "partial",
        limitations=[
            "Evidence counts only; no market-top conclusion is asserted.",
            "Cohort is the listed tickers only, equal-weighted by count, with "
            "survivorship as supplied; it is not a broad-market census.",
            "Lag snapshots truncate each history by session count; members "
            "with missing sessions may cut off on a different date.",
        ],
    )


def build_market_top(
    client: OneFinanceClient,
    symbols: list[str] | None,
    *,
    benchmark: str = "SPY",
    cohort_label: str | None = None,
    thresholds: dict[str, Any] | None = None,
    history_lags: list[int] | None = None,
    max_workers: int = 2,
    min_interval_ms: int = 0,
    as_of: str | None = None,
    provider: str | None = None,
    no_cache: bool = False,
) -> Row:
    from onefinance.indicators.universe import (
        SECTORS,
        load_histories,
        read_symbols,
        universe_metadata,
    )

    caller_cohort = symbols is not None
    names = read_symbols(symbols if symbols is not None else list(SECTORS), None)
    bench = normalize_symbol(benchmark)
    histories, errors = load_histories(
        client, names, bench, as_of, provider, no_cache, 1900, max_workers, min_interval_ms
    )
    rows = {s: histories[s].bars for s in names if s in histories}
    ref = histories[bench].bars
    cohort = dict(
        version=cohort_label or ("caller-supplied" if caller_cohort else COHORT_VERSION),
        source="caller" if caller_cohort or cohort_label else "default",
        definition=(
            "Caller-supplied ticker list, equal-weighted by count."
            if caller_cohort
            else COHORT_DEFINITION
        ),
        symbols=names,
        covered=sorted(rows),
        requested=len(names),
    )
    data = market_top(
        rows,
        ref,
        benchmark=bench,
        cohort=cohort,
        thresholds=thresholds,
        history_lags=history_lags,
        complete_cohort=not errors,
    )
    data["errors"] = errors
    return dict(data=data, metadata=universe_metadata(names, histories, bool(errors)))
