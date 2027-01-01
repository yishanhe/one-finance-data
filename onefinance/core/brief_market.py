"""Session-specific price evidence for a morning brief."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance.cache.manager import _is_trading_day, last_expected_session, uses_nyse_calendar
from onefinance.core.errors import FinanceError, InsufficientDataError
from onefinance.core.models import Quote
from onefinance.core.series import daily_prices
from onefinance.indicators.structure import change
from onefinance.indicators.universe import SECTORS

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

ET = ZoneInfo("America/New_York")
type Row = dict[str, Any]

BASKETS = {
    "indices": ("equity_index", ["^GSPC", "^DJI", "^IXIC", "^RUT"]),
    "sectors": ("sector_etf", SECTORS),
    "volatility": ("volatility_index", ["^VIX", "^VIX3M"]),
    "credit": ("credit_etf_price_proxy", ["HYG", "LQD"]),
    "fx": ("fx_pair", ["EURUSD=X", "GBPUSD=X", "USDJPY=X"]),
    "commodities": ("continuous_futures", ["GC=F", "CL=F", "HG=F"]),
    "crypto": ("usd_pair", ["BTC-USD", "ETH-USD"]),
}
RANKINGS = {"breadth", "gainers", "losers", "most_active"}


def session_at(now: datetime) -> str:
    if not _is_trading_day(now.date()):
        return "closed"
    stamp = now.time()
    if time(4) <= stamp < time(9, 30):
        return "pre_market"
    if time(9, 30) <= stamp < time(16):
        return "regular"
    if time(16) <= stamp < time(20):
        return "post_market"
    return "closed"


def quote_row(q: Quote, close: datetime, now: datetime) -> Row:
    """Extended prints must come after the exact regular close used as denominator."""
    stamp = q.timestamp.astimezone(ET) if q.timestamp.tzinfo else None
    result = q.model_dump(exclude_none=True)
    result.update(since_close_pct=None, since_close_time=None, since_close_session=None)
    if not uses_nyse_calendar(q.symbol):
        result["basis"] = "provider_previous_close"
        return result
    # Yahoo uses the fetch timestamp when the exchange timestamp is absent.
    if stamp is None or stamp == q.fetched_at or stamp > now or stamp.date() < close.date():
        result["exclusion"] = "stale_or_unverified_trade"
        return result
    baseline: float | None
    if stamp.date() == close.date():
        if stamp.time() < time(16):
            result["exclusion"] = "unverified_regular_close"
            return result
        baseline = q.price
    elif (
        stamp.date() == now.date() and session_at(now) == "regular" and stamp.time() >= time(9, 30)
    ):
        baseline = q.prev_close
        if baseline and baseline > 0:
            result.update(
                since_close_pct=change(q.price, baseline),
                since_close_time=stamp,
                since_close_session="regular",
                baseline_price=baseline,
            )
            return result
    else:
        baseline = None
    if not baseline or baseline <= 0:
        result["exclusion"] = "unverified_regular_close"
        return result
    result["baseline_price"] = baseline
    if session_at(now) == "regular":
        result["exclusion"] = "no_current_regular_print"
        return result
    for phase, price, when in (
        ("pre_market", q.pre_market_price, q.pre_market_time),
        ("post_market", q.post_market_price, q.post_market_time),
    ):
        if not price or price <= 0 or not when or not when.tzinfo or not close < when <= now:
            continue
        local = when.astimezone(ET)
        if session_at(local) != phase:
            continue
        result.update(
            since_close_pct=change(price, baseline),
            since_close_time=local,
            since_close_session=phase,
        )
        return result
    result["exclusion"] = "no_extended_print"
    return result


def quote_views(
    client: OneFinanceClient,
    names: list[str],
    requested: set[str],
    close: datetime,
    now: datetime,
    no_cache: bool,
) -> dict[str, Row]:
    groups = {k: v for k, v in BASKETS.items() if k in requested}
    if "quotes" in requested or requested & RANKINGS:
        groups["quotes"] = ("watchlist", names)
    tickers = list(dict.fromkeys(s for _, symbols in groups.values() for s in symbols))
    if not tickers:
        return {}
    try:
        quotes = client.get_quotes(tickers, provider="yfinance", no_cache=no_cache)
    except FinanceError as exc:
        quotes = [exc] * len(tickers)
    rows: dict[str, Row] = {}
    errors = {}
    for symbol, q in zip(tickers, quotes, strict=True):
        if isinstance(q, FinanceError):
            errors[symbol] = q.effective_code
        elif q.symbol != symbol:
            errors[symbol] = "SYMBOL_MISMATCH"
        else:
            rows[symbol] = quote_row(q, close, now)
    output: dict[str, Row] = {}
    for key, (scope, symbols) in groups.items():
        if key in requested:
            output[key] = dict(
                scope=scope,
                requested=symbols,
                rows=[rows[s] for s in symbols if s in rows],
                errors={s: errors[s] for s in symbols if s in errors},
            )
    regular_day = now.date() if session_at(now) == "regular" else close.date()
    for view in requested & RANKINGS:
        subset = []
        field = "volume" if view == "most_active" else "change_pct"
        excluded = {}
        for s in names:
            row = rows.get(s)
            if row is None:
                excluded[s] = errors[s]
                continue
            stamp = row["timestamp"]
            if (
                not uses_nyse_calendar(s)
                or row.get("exclusion") not in (None, "no_extended_print")
                or not stamp.tzinfo
                or stamp > now
                or stamp.astimezone(ET).date() != regular_day
                or row.get(field) is None
                or (field == "volume" and not row[field])
            ):
                excluded[s] = "unavailable_for_regular_session"
                continue
            subset.append(row)
        out: Row = dict(
            scope="watchlist",
            session="regular",
            date=regular_day,
            requested=names,
            eligible=len(subset),
            sources=sorted({r["source"] for r in subset}),
            fetched_at=min((r["fetched_at"] for r in subset), default=None),
            errors=excluded,
        )
        if view == "breadth":
            out.update(
                advancing=sum(r[field] > 0 for r in subset),
                declining=sum(r[field] < 0 for r in subset),
                unchanged=sum(r[field] == 0 for r in subset),
            )
        else:
            subset.sort(key=lambda r: r[field], reverse=view != "losers")
            out["rows"] = [
                {k: r[k] for k in ("symbol", field, "timestamp", "source", "fetched_at")}
                for r in subset
                if view == "most_active" or (r[field] > 0 if view == "gainers" else r[field] < 0)
            ]
        output[view] = out
    return output


def windows(day: date) -> dict[str, tuple[date, date]]:
    current = last_expected_session(day - timedelta(days=7))
    previous = last_expected_session(day - timedelta(days=14))
    return {"recent": (current, day), "prior": (previous, current)}


def performance(
    client: OneFinanceClient,
    names: list[str],
    benchmark: str,
    sector: str | None,
    end: date,
    no_cache: bool,
) -> Row:
    ranges = windows(end)
    start = ranges["prior"][0]
    symbols = list(dict.fromkeys([*names, benchmark, *([sector] if sector else []), "^VIX"]))

    def history(s: str) -> Row:
        try:
            series = daily_prices(client, s, str(end), "yfinance", no_cache, (end - start).days)
            if series.metadata["split_adjusted"] is not True or any(
                b.symbol != s for b in series.bars
            ):
                raise InsufficientDataError("Unverified split basis or listing.")
        except FinanceError as exc:
            return {"error": exc.effective_code}
        return dict(
            closes={b.date: b.close for b in series.bars},
            source=series.metadata["source"],
            fetched_at=min(b.fetched_at for b in series.bars),
        )

    series = client.batch(history, symbols, max_workers=4)
    errors = {s: r["error"] for s, r in series.items() if "error" in r}
    periods = {}
    for label, (first, last) in ranges.items():
        rows: dict[str, Row] = {}
        for s in symbols:
            closes = series[s].get("closes", {})
            a, b = closes.get(first), closes.get(last)
            rows[s] = dict(start_close=a, end_close=b, return_pct=change(b, a) if a and b else None)
            if not a or not b:
                errors.setdefault(s, "MISSING_ENDPOINT")
        for s in names:
            value = rows[s]["return_pct"]
            for key, ref in (("benchmark", benchmark), ("sector", sector)):
                base = rows[ref]["return_pct"] if ref else None
                rows[s][key + "_excess_pp"] = (
                    value - base if value is not None and base is not None else None
                )
        periods[label] = dict(start=first, end=last, rows=rows)
    if sector is None:
        errors["sector"] = "SUPPLY_SECTOR_ETF"
    return dict(
        benchmark=benchmark,
        sector=sector,
        periods=periods,
        basis="split_adjusted_close",
        volatility_history=series["^VIX"].get("closes", {}),
        evidence={
            s: dict(source=r["source"], fetched_at=r["fetched_at"])
            for s, r in series.items()
            if "source" in r
        },
        errors=errors,
    )


def rates(client: OneFinanceClient, end: date, no_cache: bool) -> Row:
    result: Row = {"periods": {}, "errors": {}}
    for name, (first, last) in windows(end).items():
        try:
            curve = client.get_treasury_curve(first, last, real=True, no_cache=no_cache)
        except FinanceError as exc:
            result["errors"][name] = exc.effective_code
            continue
        delta = curve.changes["range"]
        aligned = curve.as_of == last and delta is not None and delta.baseline_date == first
        if not aligned:
            result["errors"][name] = "MISSING_ENDPOINT"
        real = curve.inflation
        point = next((d for d in real.rows if d.date == curve.as_of), None) if real else None
        if point is None or point.missing_real or point.missing_nominal:
            result["errors"][name + "_real"] = (real.error if real else None) or "MISSING_MATURITY"
        if curve.missing_maturities or (delta and None in delta.spread_change_bp.values()):
            result["errors"][name + "_nominal"] = "MISSING_MATURITY"
        result["periods"][name] = dict(
            start=first,
            end=last,
            as_of=curve.as_of,
            shape=curve.shape,
            yields_pct=curve.yields_pct,
            spreads_bp=curve.spreads_bp,
            source=curve.source,
            fetched_at=curve.fetched_at,
            spread_change_bp=delta.spread_change_bp if aligned and delta else None,
            inflation=point,
            real_source=real.real_source if real else None,
        )
    return result
