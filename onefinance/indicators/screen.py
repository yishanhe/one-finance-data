"""Technical screens over one common, settled price universe."""

from datetime import timedelta
from math import isfinite

from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.series import build_price_series, daily_prices
from onefinance.indicators.patterns import trend_checks
from onefinance.indicators.scanner import _NON_MATCHES, PATTERN_NAMES, analyze
from onefinance.indicators.stage import weekly_stage
from onefinance.indicators.stage_bases import stage_bases
from onefinance.indicators.structure import change, trend, volume_ratio
from onefinance.indicators.universe import Row, ranking, read_symbols
from onefinance.indicators.weekly import WEEK_COUNT, weekly_bars


def _all(values: list[bool | None]) -> bool | None:
    return False if False in values else None if None in values else True


def screen(
    client: OneFinanceClient,
    symbols: list[str],
    *,
    as_of: str | None,
    benchmark: str,
    stage: int | None,
    rs_min: float | None,
    trend_template: bool,
    patterns: str | None,
    max_pivot_distance: float | None,
    min_rvol: float | None,
    exclude_earnings_days: int | None,
    sort: str,
    matched_only: bool,
    provider: str | None,
    no_cache: bool,
) -> Row:
    names = read_symbols(symbols, None)
    benchmark = normalize_symbol(benchmark)
    selected = (
        list(dict.fromkeys(x.strip().lower() for x in patterns.split(",")))
        if patterns is not None
        else []
    )
    if not set(selected) <= set(PATTERN_NAMES) or "inside-week" in selected:
        raise InvalidArgumentError("Use comma-separated daily patterns.")
    if stage is not None and stage not in range(5):
        raise InvalidArgumentError("Use --stage 0–4.")
    if sort not in ("rs-percentile", "symbol", "rvol"):
        raise InvalidArgumentError("Choose rs-percentile, symbol or rvol.")
    if any(
        v is not None and (not isfinite(v) or v < 0) for v in (rs_min, min_rvol, max_pivot_distance)
    ) or (rs_min is not None and rs_min > 100):
        raise InvalidArgumentError("Use nonnegative thresholds and RS percentile 0–100.")
    if max_pivot_distance is not None and not selected:
        raise InvalidArgumentError("Pivot distance requires --patterns.")
    if exclude_earnings_days is not None and (as_of or exclude_earnings_days < 0):
        raise InvalidArgumentError("Earnings exclusion needs live dates and nonnegative days.")
    ref = daily_prices(client, benchmark, as_of, provider, no_cache, 1900)
    end = ref.end
    series = {benchmark: ref}
    errors = {}
    for name in names:
        if name == benchmark:
            continue
        try:
            series[name] = daily_prices(client, name, str(end), provider, no_cache, 1900)
        except FinanceError as exc:
            errors[name] = exc.to_dict()
    rows = {s: series[s].bars for s in names if s in series}
    if not rows:
        raise InsufficientDataError("No tickers have usable history.")
    ranks = ranking(rows, ref.bars)
    start = end - timedelta(days=400)
    cache = {
        s: build_price_series(s, [b for b in item.bars if b.date >= start], start, end)
        for s, item in series.items()
    }
    results: dict[str, Row] = {}
    for name, history in rows.items():
        bars = cache[name].bars
        checks: dict[str, bool | None] = {}
        try:
            weeks = weekly_bars(history, WEEK_COUNT)
            result = weekly_stage(weeks)
            phase = result["stage"] or 0
            since = result["stage_since"] if phase == 2 else None
        except InsufficientDataError:
            phase = since = None
        if stage is not None:
            checks["stage"] = phase == stage if phase is not None else None
        rs = ranks["results"][name]["percentile"]
        if rs_min is not None:
            checks["rs"] = rs >= rs_min if rs is not None else None
        template = trend_checks(trend(bars))
        if trend_template:
            checks["trend_template"] = _all(list(template.values()))
        rvol = volume_ratio(bars[-1:], bars[-21:-1]) if len(bars) >= 21 else None
        if min_rvol is not None:
            checks["rvol"] = rvol >= min_rvol if rvol is not None else None
        evidence = {}
        if selected:
            detected, _ = analyze(
                client,
                "patterns",
                name,
                str(end),
                provider,
                no_cache,
                include=",".join(selected),
                series_cache=cache,
            )
            evidence = detected["patterns"]
        hits = [k for k, v in evidence.items() if v["state"] not in _NON_MATCHES]
        unknown = any(v["state"] == "insufficient_data" for v in evidence.values())
        if selected:
            checks["pattern"] = True if hits else None if unknown else False
        pivots = [evidence[k]["pivot_price"] for k in hits if evidence[k].get("pivot_price")]
        pivot = min(pivots, key=lambda p: abs(change(bars[-1].close, p)), default=None)
        distance = change(bars[-1].close, pivot) if pivot else None
        if max_pivot_distance is not None:
            checks["pivot"] = abs(distance) <= max_pivot_distance if distance is not None else None
        earnings = None
        if exclude_earnings_days is not None:
            try:
                event = client.get_next_earnings(name, provider=provider, no_cache=no_cache)
                earnings = event.model_dump(mode="json")
                checks["earnings"] = (event.report_date - end).days > exclude_earnings_days
            except FinanceError as exc:
                earnings = exc.to_dict()
                checks["earnings"] = None
        matched = _all(list(checks.values()))
        if not matched_only or matched:
            results[name] = dict(
                symbol=name,
                matched=matched,
                checks=checks,
                stage=phase,
                base_count=stage_bases(history, since)["base_count"],
                rs_percentile=rs,
                trend_checks=template,
                patterns=hits,
                evidence=evidence,
                pivot=pivot,
                pivot_distance_pct=distance,
                rvol=rvol,
                earnings=earnings,
            )
    if sort == "symbol":
        results = dict(sorted(results.items()))
    else:
        key = "rs_percentile" if sort == "rs-percentile" else "rvol"
        results = dict(
            sorted(
                results.items(),
                key=lambda pair: pair[1][key] if pair[1][key] is not None else -1,
                reverse=True,
            )
        )
    return dict(
        data=dict(
            as_of=end, benchmark=benchmark, ranked=ranks["ranked"], results=results, errors=errors
        ),
        metadata=dict(
            requested=names,
            partial=bool(errors),
            by_symbol={s: v.metadata for s, v in series.items()},
        ),
    )
