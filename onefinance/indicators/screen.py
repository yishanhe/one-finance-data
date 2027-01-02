"""Technical screens over one common, settled price universe."""

from datetime import date, timedelta
from math import isclose, isfinite
from typing import Any

from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.earnings_versions import ScheduleHistory
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.membership import Interval, Membership
from onefinance.core.series import build_price_series, daily_window
from onefinance.indicators.diagnostics import diagnose, interval_path, split_date
from onefinance.indicators.patterns import trend_checks
from onefinance.indicators.scanner import _NON_MATCHES, PATTERN_NAMES, analyze
from onefinance.indicators.settlements import listing_return
from onefinance.indicators.stage import weekly_stage
from onefinance.indicators.stage_bases import stage_bases
from onefinance.indicators.structure import change, trend, volume_ratio
from onefinance.indicators.universe import (
    Row,
    load_histories,
    ranking,
    read_symbols,
    universe_metadata,
)
from onefinance.indicators.weekly import WEEK_COUNT, weekly_bars


def _all(values: list[bool | None]) -> bool | None:
    return False if False in values else None if None in values else True


_TREND_FIELDS = {"revenue_yoy", "roic"}


def _live_fundamentals(
    client: OneFinanceClient, name: str, fields: set[str], provider: str | None, no_cache: bool
) -> tuple[Row | None, Row]:
    """Keep vendor, fiscal-year and short settlement dates independent."""
    from onefinance.core.quality import ratio_metadata

    values: Row = dict.fromkeys(sorted(fields))
    metrics: Row = {}
    result: Row = dict(values=values, metadata={"metrics": metrics})
    errors: Row = {}
    ratios = fields - _TREND_FIELDS - {"short_float_pct"}
    if ratios:
        try:
            rows = client.get_ratios(name, period="annual", provider=provider, no_cache=no_cache)
        except FinanceError as exc:
            if ratios == fields:
                return None, exc.to_dict()
            errors["ratios"] = exc.to_dict()
        else:
            if rows:
                row = max(rows, key=lambda r: r.fiscal_date or date.min)
                result.update(
                    source=row.source,
                    period=row.period,
                    fiscal_date=row.fiscal_date,
                    fetched_at=row.fetched_at.isoformat(),
                )
                values.update({k: getattr(row, k) for k in ratios})
                for key, metric in ratio_metadata([row])["metrics"].items():
                    if key in ratios or ratios == fields:
                        metrics[key] = metric
            elif ratios == fields:
                return None, errors
    if trend_fields := fields & _TREND_FIELDS:
        try:
            trends = client.get_trends(name, limit=1, no_cache=no_cache)
        except FinanceError as exc:
            errors["trends"] = exc.to_dict()
        else:
            fy = next((p for p in trends.periods if p.period_kind == "annual"), None)
            relevant = {"income_annual", "annual"}
            if "roic" in trend_fields:
                relevant.add("balance_annual")
            if failures := {k: v for k, v in trends.errors.items() if k in relevant}:
                errors["trends"] = failures
            for key in sorted(trend_fields):
                values[key] = fy.metrics[key] if fy else None
                metrics[key] = dict(
                    unit="fraction",
                    basis="annual",
                    source="edgar",
                    fetched_at=trends.fetched_at.isoformat(),
                    fiscal_date=fy.fiscal_date if fy else None,
                    prior_fiscal_date=fy.comparisons.get("yoy") if fy else None,
                    exclusion=fy.exclusions.get(key) if fy else "missing_annual_period",
                )
            if "roic" in trend_fields and fy and fy.roic_debt:
                metrics["roic"]["debt_evidence"] = {
                    side: evidence.model_dump(
                        mode="json",
                        include={
                            "fiscal_date",
                            "status",
                            "value",
                            "formula",
                            "missing",
                            "exclusion",
                            "warnings",
                        },
                    )
                    for side, evidence in (
                        ("opening", fy.roic_debt.opening),
                        ("closing", fy.roic_debt.closing),
                    )
                }
    if "short_float_pct" in fields:
        try:
            short = client.get_short_interest(name, provider=provider, no_cache=no_cache)
        except FinanceError as exc:
            errors["short_interest"] = exc.to_dict()
        else:
            values["short_float_pct"] = short.short_float_pct
            metrics["short_float_pct"] = dict(
                unit="percentage_points",
                basis="short_interest",
                source=short.source,
                settlement_date=short.settlement_date,
                fetched_at=short.fetched_at.isoformat(),
            )
    return result, errors


def screen(
    client: OneFinanceClient,
    symbols: list[str] | None,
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
    max_workers: int,
    min_interval_ms: int,
    replay: int | None,
    holding_days: int | None,
    cost_bps: float,
    max_pe: float | None,
    min_roe_pct: float | None,
    min_net_margin_pct: float | None,
    max_debt_equity: float | None,
    max_pb: float | None,
    min_roic_pct: float | None,
    min_revenue_growth_pct: float | None,
    min_dividend_yield_pct: float | None,
    min_short_float_pct: float | None,
    diff: int | None,
    matched_only: bool,
    provider: str | None,
    no_cache: bool,
    explain: bool = False,
    membership: Row | None = None,
    earnings_versions: list[Row] | None = None,
    oos_start: str | None = None,
) -> Row:
    explain_filters = dict(
        stage=stage,
        rs_min=rs_min,
        min_rvol=min_rvol,
        max_pivot_distance=max_pivot_distance,
        exclude_earnings_days=exclude_earnings_days,
        max_pe=max_pe,
        min_roe_pct=min_roe_pct,
        min_net_margin_pct=min_net_margin_pct,
        max_debt_equity=max_debt_equity,
        max_pb=max_pb,
        min_roic_pct=min_roic_pct,
        min_revenue_growth_pct=min_revenue_growth_pct,
        min_dividend_yield_pct=min_dividend_yield_pct,
        min_short_float_pct=min_short_float_pct,
    )
    explain_fn = None
    if explain:
        from onefinance.cli.explain import explain_scan_row

        explain_fn = explain_scan_row

    live_only = {
        "roic": min_roic_pct,
        "revenue_yoy": min_revenue_growth_pct,
        "dividend_yield": min_dividend_yield_pct,
        "short_float_pct": min_short_float_pct,
    }
    limits = {
        "pe_ratio": max_pe,
        "pb_ratio": max_pb,
        "return_on_equity": min_roe_pct,
        "net_margin": min_net_margin_pct,
        "debt_to_equity": max_debt_equity,
        **live_only,
    }
    active = {k: v for k, v in limits.items() if v is not None}
    historical = bool(active) and any(v is not None for v in (as_of, diff, replay))
    if historical and active.keys() & live_only.keys():
        raise InvalidArgumentError(
            "ROIC, revenue growth, dividend yield and short float require a live scan."
        )
    if (
        any(not isfinite(v) for v in active.values())
        or (max_pe is not None and max_pe <= 0)
        or (max_pb is not None and max_pb <= 0)
        or (min_dividend_yield_pct is not None and min_dividend_yield_pct < 0)
        or (min_short_float_pct is not None and min_short_float_pct < 0)
        or (max_debt_equity is not None and max_debt_equity < 0)
    ):
        raise InvalidArgumentError(
            "Use finite thresholds, positive P/E and P/B limits and nonnegative "
            "debt/equity, dividend yield and short float limits."
        )
    fundamental_errors: Row = {}
    live_sources: set[str] = set()
    unknown: dict[str, list[str]] = {}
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
    if earnings_versions is not None and exclude_earnings_days is None:
        raise InvalidArgumentError("--earnings-versions requires --exclude-earnings-days.")
    schedules = ScheduleHistory(earnings_versions) if earnings_versions is not None else None
    if exclude_earnings_days is not None and exclude_earnings_days < 0:
        raise InvalidArgumentError("Use nonnegative --exclude-earnings-days.")
    if diff is not None and not 1 <= diff <= 252:
        raise InvalidArgumentError("Use --diff 1–252.")
    if holding_days is not None and replay is None:
        raise InvalidArgumentError("--holding-days requires --replay.")
    if cost_bps and replay is None:
        raise InvalidArgumentError("--cost-bps requires --replay.")
    if oos_start is not None and replay is None:
        raise InvalidArgumentError("--oos-start requires --replay.")
    if not isfinite(cost_bps) or not 0 <= cost_bps <= 1000:
        raise InvalidArgumentError("Use --cost-bps 0-1000 basis points per side.")
    step = 5 if holding_days is None else holding_days
    if replay is not None and (not 2 <= replay <= 252 or not 1 <= step <= 252 or diff is not None):
        raise InvalidArgumentError("Use --replay 2–252 and holding days 1–252 without diff.")
    days = 1900 + 2 * (diff or replay or 0)
    roster = None
    listing_ends = None
    listing_exits: dict[str, Interval] = {}
    successors: set[str] = set()
    constituents: dict[date, dict[str, str]] = {}
    replay_dates: list[date] = []
    if membership is not None:
        if symbols or replay is None:
            raise InvalidArgumentError("Use membership with replay and without a ticker list.")
        roster = Membership.parse(membership)
        start, cutoff = daily_window(as_of, 2 * replay + 14)
        sessions = expected_sessions(benchmark, start, cutoff)
        if not sessions or len(sessions) < replay:
            raise InvalidArgumentError("Membership replay requires a supported NYSE calendar.")
        as_of = str(cutoff)
        replay_dates = sessions[-replay:]
        for day in [*replay_dates[:-1:step], cutoff]:
            constituents[day] = {s: r.issuer_id for s, r in roster.members_on(day, day).items()}
        names = list(dict.fromkeys(s for group in constituents.values() for s in group))
        listing_ends = {}
        for row in roster.intervals:
            if (
                row.exit_reason not in ("delisted", "ticker_change")
                or not row.known_to
                or row.known_to > cutoff
                or not row.effective_to
            ):
                continue
            listing_ends[row.symbol] = row.effective_to - timedelta(days=1)
            if replay_dates[0] < row.effective_to <= cutoff:
                listing_exits[row.symbol] = row
                terms = row.settlement
                if terms and terms.successor and max(terms.known_from, terms.settled_on) <= cutoff:
                    successors.add(terms.successor)
    else:
        names = read_symbols(symbols or [], None)
    series, errors = load_histories(
        client,
        [*names, *sorted(successors.difference(names))],
        benchmark,
        as_of,
        provider,
        no_cache,
        days,
        max_workers,
        min_interval_ms,
        listing_ends=listing_ends,
    )
    ref = series[benchmark]
    end = ref.end
    if roster and replay and [b.date for b in ref.bars[-replay:]] != replay_dates:
        raise InsufficientDataError("Benchmark bars do not match the replay calendar.")
    split = None
    if replay and oos_start is not None:
        if len(ref.bars) < replay:
            raise InsufficientDataError("Benchmark history shorter than --replay.")
        split = split_date(
            oos_start,
            [
                (ref.bars[-1 - lag].date, ref.bars[step - lag].date)
                for lag in range(replay - 1, step, -step)
            ],
        )
    snapshots: dict[str, dict[date, Row]] = {}
    if historical:
        from onefinance.indicators.historical import historical_rows

        if diff and len(ref.bars) <= diff:
            raise InsufficientDataError("Benchmark history shorter than --diff.")
        if replay and len(ref.bars) < replay:
            raise InsufficientDataError("Benchmark history shorter than --replay.")
        lags = [0] + ([diff] if diff else list(range(replay - 1, 0, -step)) if replay else [])
        dates = [ref.bars[-1 - lag].date for lag in lags]
        for ticker in names:
            if ticker in series:
                member_dates = [d for d in dates if not roster or ticker in constituents[d]]
                snapshots[ticker] = historical_rows(
                    client, ticker, member_dates, series[ticker].bars, set(active), no_cache
                )
    earnings_history: dict[str, list[Any] | FinanceError] = {}

    def evaluate(lag: int) -> tuple[dict[str, Row], int]:
        end = ref.bars[-1 - lag].date
        histories = {
            s: [b for b in item.bars if end - timedelta(days=1900) <= b.date <= end]
            for s, item in series.items()
        }
        rows = {
            s: histories[s]
            for s in (constituents[end] if roster else names)
            if histories.get(s) and histories[s][-1].date == end
        }
        if not rows and not lag and not roster:
            raise InsufficientDataError("No tickers have usable history.")
        ranks = ranking(rows, histories[benchmark])
        start = end - timedelta(days=400)
        cache = {
            s: build_price_series(s, [b for b in history if b.date >= start], start, end)
            for s, history in histories.items()
            if history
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
            missing_pattern = any(v["state"] == "insufficient_data" for v in evidence.values())
            if selected:
                checks["pattern"] = True if hits else None if missing_pattern else False
            pivots = [evidence[k]["pivot_price"] for k in hits if evidence[k].get("pivot_price")]
            pivot = min(pivots, key=lambda p: abs(change(bars[-1].close, p)), default=None)
            distance = change(bars[-1].close, pivot) if pivot else None
            if max_pivot_distance is not None:
                checks["pivot"] = (
                    abs(distance) <= max_pivot_distance if distance is not None else None
                )
            earnings = None
            if exclude_earnings_days is not None:
                live = as_of is None and lag == 0
                try:
                    if schedules is not None:
                        earnings, checks["earnings"] = schedules.check(
                            name, end, exclude_earnings_days
                        )
                    elif live:
                        event = client.get_next_earnings(name, provider=provider, no_cache=no_cache)
                        earnings = event.model_dump(mode="json")
                        checks["earnings"] = (event.report_date - end).days > exclude_earnings_days
                    else:
                        cached = earnings_history.get(name)
                        if cached is None:
                            try:
                                cached = client.get_earnings(
                                    name, provider=provider, no_cache=no_cache
                                )
                            except FinanceError as exc:
                                cached = exc
                            earnings_history[name] = cached
                        if isinstance(cached, FinanceError):
                            raise cached
                        recorded = _next_recorded_report(cached, end)
                        if recorded is None:
                            earnings = {"report_date": None}
                            checks["earnings"] = None
                        else:
                            earnings = recorded.model_dump(mode="json")
                            checks["earnings"] = (
                                recorded.report_date - end
                            ).days > exclude_earnings_days
                except FinanceError as exc:
                    earnings = exc.to_dict()
                    checks["earnings"] = None
            fundamentals: Row | None = None
            if active:
                if historical:
                    fundamentals = snapshots[name][end]
                    if fundamentals["errors"]:
                        fundamental_errors.setdefault(name, {})[end.isoformat()] = fundamentals[
                            "errors"
                        ]
                else:
                    fundamentals, failures = _live_fundamentals(
                        client, name, set(active), provider, no_cache
                    )
                    if failures:
                        fundamental_errors[name] = failures
                    if fundamentals:
                        if source := fundamentals.get("source"):
                            live_sources.add(source)
                        for metric in fundamentals["metadata"]["metrics"].values():
                            if source := metric.get("source"):
                                live_sources.add(source)
                for field, limit in active.items():
                    value = fundamentals["values"][field] if fundamentals else None
                    if value is None or not isfinite(value):
                        checks[field] = None
                        if field not in unknown.setdefault(name, []):
                            unknown[name].append(field)
                    elif field in ("pe_ratio", "pb_ratio"):
                        checks[field] = 0 < value <= limit
                    elif field == "debt_to_equity":
                        checks[field] = 0 <= value <= limit
                    elif field == "short_float_pct":
                        checks[field] = value >= limit
                    elif field == "revenue_yoy":
                        # A growth rate such as 120 / 100 - 1 rounds just below 20%.
                        checks[field] = value >= limit / 100 or isclose(
                            value, limit / 100, rel_tol=1e-14
                        )
                    else:
                        checks[field] = value >= limit / 100
            matched = _all(list(checks.values()))
            if diff or replay or not matched_only or matched:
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
                    **({"fundamentals": fundamentals} if active else {}),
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
        return results, ranks["ranked"]

    results, ranked = evaluate(0)
    data: Row = dict(as_of=end, benchmark=benchmark, ranked=ranked, results=results, errors=errors)
    partial = bool(errors)
    if roster:
        missing = [s for s in constituents[end] if s not in results]
        data["membership"] = dict(
            roster.history(end), members=constituents[end], unavailable=missing
        )
        partial |= roster.coverage == "partial" or bool(missing)
    if replay:
        if len(ref.bars) < replay:
            raise InsufficientDataError("Benchmark history shorter than --replay.")
        from statistics import fmean

        cohorts = []
        growth = base = net_growth = 1.0
        incomplete = False
        weights_known = True
        weights: dict[str, float] = {}
        closes = {s: {b.date: b.close for b in item.bars} for s, item in series.items()}
        dividends: dict[str, list[tuple[date, float]]] = {}
        dividend_errors: dict[str, Row] = {}
        paths: dict[date, Any] = {}

        def cash_dividends(symbol: str) -> list[tuple[date, float]]:
            if symbol not in dividends:
                try:
                    actions = client.get_corporate_actions(
                        symbol, provider=provider, no_cache=no_cache
                    )
                    dividends[symbol] = [
                        (row.date, row.amount)
                        for row in actions
                        if row.action_type == "dividend" and row.amount is not None
                    ]
                except FinanceError as exc:
                    dividend_errors[symbol] = exc.to_dict()
                    dividends[symbol] = []
            return dividends[symbol]

        for lag in range(replay - 1, 0, -step):
            snapshot, eligible = evaluate(lag)
            picks = [s for s, r in snapshot.items() if r["matched"]]
            signal = ref.bars[-1 - lag]
            cohort: Row = dict(
                as_of=signal.date,
                ranked=eligible,
                selected=picks,
                unavailable=[
                    s
                    for s in (constituents[signal.date] if roster else names)
                    if s not in snapshot or snapshot[s]["matched"] is None
                ],
                entry=None,
                end=None,
                return_pct=None,
                benchmark_return_pct=None,
                excess_pp=None,
                traded_pct=None,
                cost_pct=None,
                net_return_pct=None,
            )
            if schedules is not None:
                cohort["earnings"] = {s: r["earnings"] for s, r in snapshot.items()}
            if roster:
                cohort["membership"] = dict(known_at=signal.date, members=constituents[signal.date])
                partial |= bool(cohort["unavailable"])
            if historical:
                cohort["fundamentals"] = {k: v["fundamentals"] for k, v in snapshot.items()}
            if lag >= step + 1:
                entry_bar = ref.bars[-1 - lag + 1]
                exit_bar = ref.bars[-1 - lag + 1 + step]
                returns = {}
                changes: dict[str, Row] = {}
                missing_prices = []
                for symbol in picks:
                    change_row = listing_exits.get(symbol)
                    if (
                        change_row
                        and change_row.known_to
                        and change_row.known_to <= exit_bar.date
                        and change_row.effective_to
                        and change_row.effective_to <= exit_bar.date
                    ):
                        changes[symbol] = listing_return(
                            symbol,
                            entry_bar.date,
                            exit_bar.date,
                            listing_exits,
                            series,
                            cash_dividends,
                            dividend_errors,
                        )
                        gain_pct = changes[symbol]["return_pct"]
                    else:
                        gain_pct = _holding_return(
                            closes.get(symbol, {}),
                            cash_dividends(symbol),
                            entry_bar.date,
                            exit_bar.date,
                        )
                    if gain_pct is None:
                        missing_prices.append(symbol)
                    else:
                        returns[symbol] = gain_pct
                if changes:
                    cohort["listing_changes"] = changes
                if missing_prices:
                    cohort["unavailable"] = list(
                        dict.fromkeys([*cohort["unavailable"], *missing_prices])
                    )
                benchmark_gain = _holding_return(
                    closes[benchmark],
                    cash_dividends(benchmark),
                    entry_bar.date,
                    exit_bar.date,
                )
                if benchmark_gain is None:
                    raise InsufficientDataError("Benchmark history shorter than --replay.")
                base *= 1 + benchmark_gain / 100
                cohort.update(
                    entry=entry_bar.date,
                    end=exit_bar.date,
                    returns_pct=returns,
                    benchmark_return_pct=benchmark_gain,
                )
                if (roster or schedules is not None) and cohort["unavailable"]:
                    # Reweighting across survivors would discard a missing holding.
                    partial = incomplete = True
                    weights_known = False
                    cohort["missing_prices"] = missing_prices
                else:
                    held = list(returns)
                    gain = fmean(returns.values()) if returns else 0.0
                    growth *= 1 + gain / 100
                    target = {s: 1 / len(held) for s in held} if held else {}
                    traded = sum(
                        abs(target.get(s, 0.0) - weights.get(s, 0.0))
                        for s in set(target) | set(weights)
                    )
                    if held and gain > -100:
                        scale = 1 + gain / 100
                        weights = {}
                        for s in held:
                            listing = s
                            factor = 1 + returns[s] / 100
                            if s in changes:
                                if not changes[s]["ending_symbol"]:
                                    continue
                                listing = changes[s]["ending_symbol"]
                                factor = changes[s]["stock_value"] / changes[s]["entry_close"]
                            weights[listing] = weights.get(listing, 0) + target[s] * factor / scale
                    else:
                        weights = {}
                    if held and lag - step < step + 1:
                        traded += sum(weights.values())
                        weights = {}
                    cohort.update(return_pct=gain, excess_pp=gain - benchmark_gain)
                    if weights_known:
                        cost_fraction = traded * cost_bps / 10000
                        net_factor = (1 + gain / 100) * (1 - cost_fraction)
                        net_growth *= net_factor
                        cohort.update(
                            traded_pct=traded * 100,
                            cost_pct=cost_fraction * 100,
                            net_return_pct=(net_factor - 1) * 100,
                        )
                    elif not cost_bps:
                        cohort["net_return_pct"] = gain
                    weights_known = True
                paths[signal.date] = interval_path(
                    [b.date for b in ref.bars if entry_bar.date <= b.date <= exit_bar.date],
                    list(returns),
                    benchmark,
                    closes,
                    dividends,
                    traceable=not changes and cohort["return_pct"] is not None,
                )
            if explain_fn is not None:
                cohort["explanations"] = {
                    s: explain_fn(r, explain_filters)
                    for s, r in snapshot.items()
                    if not matched_only or r["matched"]
                }
            cohorts.append(cohort)
        complete = sum(c["return_pct"] is not None for c in cohorts)
        data["replay"] = dict(
            sessions=replay,
            holding_days=step,
            cost_bps=cost_bps,
            cohorts=cohorts,
            complete=complete,
            compounded_return_pct=(growth - 1) * 100 if complete and not incomplete else None,
            net_compounded_return_pct=(net_growth - 1) * 100
            if complete and not incomplete
            else None,
            benchmark_return_pct=(base - 1) * 100 if complete or incomplete else None,
            warning=(
                (
                    "User-supplied membership coverage is unverified. "
                    "Missing signals or prices invalidate affected returns. "
                    if roster
                    else "Fixed input membership may introduce survivorship bias. "
                )
                + "Returns use next-session closes, cash dividends and rebalance costs."
            ),
            dividend_errors=dividend_errors,
            diagnostics=diagnose(
                cohorts,
                paths,
                closes,
                split=split,
                coverage=roster.coverage if roster else None,
                excluded=errors.keys() & set(names),
                dividend_errors=dividend_errors,
                retrospective_earnings=exclude_earnings_days is not None and schedules is None,
                cost_bps=cost_bps,
            ),
        )
        if matched_only:
            data["results"] = {s: r for s, r in results.items() if r["matched"]}
    if diff:
        if len(ref.bars) <= diff:
            raise InsufficientDataError("Benchmark history shorter than --diff.")
        old, count = evaluate(diff)
        data["diff"] = compare(old, results, names)
        if schedules is not None:
            data["diff"]["previous_earnings"] = {s: r["earnings"] for s, r in old.items()}
        if historical:
            data["diff"]["previous_fundamentals"] = {k: v["fundamentals"] for k, v in old.items()}
        data["diff"].update(as_of=ref.bars[-1 - diff].date, sessions=diff, ranked=count)
        if explain_fn is not None:
            for name, change_row in data["diff"]["changed"].items():
                change_row["before"]["explanation"] = explain_fn(old[name], explain_filters)
                change_row["after"]["explanation"] = explain_fn(results[name], explain_filters)
        if matched_only:
            data["results"] = {s: r for s, r in results.items() if r["matched"]}
    if explain_fn is not None:
        for row in data["results"].values():
            row["explanation"] = explain_fn(row, explain_filters)
    metadata = universe_metadata(names, series, partial or bool(unknown))
    if active:
        basis = "edgar_as_of_fy" if historical else "vendor"
        if active.keys() & _TREND_FIELDS:
            basis = "edgar_fy" if active.keys() <= _TREND_FIELDS else "mixed"
        metadata["fundamental_basis"] = basis
        if not historical:
            live_sources.update(b.source for item in series.values() for b in item.bars)
            metadata["sources"] = sorted(live_sources)
        metadata.update(fundamental_errors=fundamental_errors, unknown_fundamentals=unknown)
    if schedules is not None:
        metadata.update(
            earnings_basis="as_known_at_close",
            earnings_sources=sorted(schedules.sources),
            unknown_earnings=sorted(schedules.unknown),
        )
        metadata["partial"] |= bool(schedules.unknown)
    return dict(data=data, metadata=metadata)


def _holding_return(
    closes: dict[date, float],
    dividends: list[tuple[date, float]],
    entry: date,
    exit: date,
) -> float | None:
    """Close-to-close return plus cash dividends with ex-date after entry through exit."""
    start = closes.get(entry)
    finish = closes.get(exit)
    if start is None or finish is None or start <= 0:
        return None
    cash = sum(amount for day, amount in dividends if entry < day <= exit)
    return 100 * ((finish + cash) / start - 1)


def _next_recorded_report(records: list[Any], cutoff: date) -> Any | None:
    """Earliest recorded report on or after *cutoff*, if history covers the cutoff."""
    dated = [row for row in records if getattr(row, "report_date", None) is not None]
    if not dated:
        return None
    report_dates = [row.report_date for row in dated]
    upcoming = [row for row in dated if row.report_date >= cutoff]
    if not upcoming or min(report_dates) > cutoff:
        return None
    return min(upcoming, key=lambda row: row.report_date)


def compare(previous: dict[str, Row], current: dict[str, Row], names: list[str]) -> Row:
    changes: Row = dict(entered=[], exited=[], unavailable=[], changed={})

    def summary(row: Row) -> Row:
        return dict(
            matched=row["matched"],
            stage=row["stage"],
            rs_percentile=row["rs_percentile"],
            checks=row["checks"],
            states={k: e["state"] for k, e in row["evidence"].items()},
        )

    for name in names:
        before = previous.get(name)
        after = current.get(name)
        if not before or not after or before["matched"] is None or after["matched"] is None:
            changes["unavailable"].append(name)
            continue
        if before["matched"] != after["matched"]:
            changes["entered" if after["matched"] else "exited"].append(name)
        old, new = summary(before), summary(after)
        if old != new:
            changes["changed"][name] = dict(before=old, after=new)
    return changes
