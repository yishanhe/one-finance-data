"""Point-in-time comparisons over an explicit ticker list."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from statistics import fmean, pstdev
from threading import Lock
from time import monotonic, sleep
from typing import Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient, _in_context
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries, daily_prices, daily_window, require_comparable
from onefinance.indicators.structure import change

SECTORS = "XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY".split()
History = dict[str, list[PriceBar]]
Row = dict[str, Any]


def _rank(rows: History, ref: list[PriceBar], lag: int) -> dict[str, Row]:
    prices = {b.date: b.close for b in ref}
    result: dict[str, Row] = {}
    for ticker, history in rows.items():
        bars = history[:-lag] if lag else history
        if not bars:
            continue
        last = bars[-1]
        returns = {}
        excess = {}
        for n in (21, 63, 126, 189, 252):
            first = bars[-1 - n] if len(bars) > n else None
            gain = change(last.close, first.close) if first else None
            returns[str(n)] = gain
            excess[str(n)] = (
                gain - change(prices[last.date], prices[first.date])
                if first and gain is not None and first.date in prices and last.date in prices
                else None
            )
        components = [excess[str(n)] for n in (63, 63, 126, 189, 252)]
        score = fmean(v for v in components if v is not None) if None not in components else None
        ratios = [b.close / prices[b.date] for b in bars[-252:] if b.date in prices]
        result[ticker] = dict(
            returns_pct=returns,
            excess_return_pp=excess,
            score_pp=score,
            rs_high_252=ratios[-1] >= max(ratios) if len(ratios) == 252 else None,
            rank=None,
            percentile=None,
        )
    eligible = sorted(
        (s for s in result if result[s]["score_pp"] is not None),
        key=lambda s: -result[s]["score_pp"],
    )
    for i, s in enumerate(eligible):
        row = result[s]
        if i == 0 or row["score_pp"] != result[eligible[i - 1]]["score_pp"]:
            position = i + 1
        row["rank"] = position
        row["percentile"] = (
            100 * (len(eligible) - position) / (len(eligible) - 1) if len(eligible) > 1 else None
        )
    return result


def ranking(rows: History, ref: list[PriceBar]) -> Row:
    current = _rank(rows, ref, 0)
    previous = _rank(rows, ref, 21)
    for s, row in current.items():
        old = previous.get(s, {}).get("rank")
        row["rank_change_21"] = old - row["rank"] if old and row["rank"] else None
    return dict(
        results=dict(sorted(current.items(), key=lambda x: x[1]["rank"] or len(rows) + 1)),
        ranked=sum(r["rank"] is not None for r in current.values()),
        ranked_21_ago=sum(r["rank"] is not None for r in previous.values()),
    )


def read_symbols(symbols: list[str], filename: str | None) -> list[str]:
    if isinstance(symbols, str):
        raise InvalidArgumentError("Pass a list of symbols, e.g. ['AAPL', 'MSFT'].")
    if filename:
        try:
            symbols = [
                *symbols,
                *Path(filename).read_text(encoding="utf-8-sig").replace(",", " ").split(),
            ]
        except (OSError, UnicodeError) as exc:
            raise InvalidArgumentError("Cannot read --symbols-file as UTF-8.") from exc
    names = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
    if not names:
        raise InvalidArgumentError("Supply tickers, --watchlist or --symbols-file.")
    return names


def load_histories(
    client: OneFinanceClient,
    names: list[str],
    benchmark: str | None,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    days: int,
    max_workers: int,
    min_interval_ms: int,
    *,
    listing_ends: dict[str, date] | None = None,
) -> tuple[dict[str, PriceSeries], dict[str, Row]]:
    """Share one validated history per ticker and preserve caller order and audit context."""
    if not 1 <= max_workers <= 8 or not 0 <= min_interval_ms <= 60000:
        raise InvalidArgumentError("Use --max-workers 1–8 and --min-interval-ms 0–60000.")
    _, end = daily_window(as_of, days)
    requested = list(dict.fromkeys([*names, *([benchmark] if benchmark else [])]))
    lock = Lock()
    next_start = 0.0

    def fetch(name: str) -> PriceSeries:
        nonlocal next_start
        with lock:
            wait = next_start - monotonic()
            if wait > 0:
                sleep(wait)
            next_start = monotonic() + min_interval_ms / 1000
        if listing_ends is not None and name != benchmark:
            cutoff = min(end, listing_ends.get(name, end))
            return daily_prices(
                client, name, str(cutoff), provider, no_cache, days, allow_trailing=True
            )
        return daily_prices(client, name, str(end), provider, no_cache, days)

    histories = {}
    errors = {}
    first_error = None
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        tasks = {name: pool.submit(_in_context(fetch), name) for name in requested}
        for name, task in tasks.items():
            try:
                histories[name] = task.result()
            except FinanceError as exc:
                if name == benchmark:
                    raise
                first_error = first_error or exc
                errors[name] = exc.to_dict()
    if listing_ends is None and first_error and not any(name in histories for name in names):
        raise first_error
    return histories, errors


def scan_universe(
    client: OneFinanceClient,
    command: str,
    symbols: list[str] | None,
    *,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    benchmark: str | None,
    max_workers: int = 2,
    min_interval_ms: int = 0,
    strict: bool = False,
) -> Row:
    if symbols is None and command in ("rotation", "regime"):
        symbols = SECTORS
    names = read_symbols(symbols if symbols is not None else [], None)
    if benchmark is not None:
        benchmark = normalize_symbol(benchmark)
    if strict and provider is None:
        provider = "yfinance"
    histories, errors = load_histories(
        client,
        names,
        benchmark,
        as_of,
        provider,
        no_cache,
        1900 if command in ("breadth", "regime") else 460,
        max_workers,
        min_interval_ms,
    )
    end = next(iter(histories.values())).end
    rows = {s: histories[s].bars for s in names if s in histories}
    ref = histories[benchmark].bars if benchmark else []
    if command == "matrix" and benchmark:
        if strict:
            if errors:
                raise InsufficientDataError("Missing comparison histories: " + ", ".join(errors))
            for name, series in histories.items():
                require_comparable(series, provider or "yfinance")
                if [b.date for b in series.bars] != [b.date for b in ref]:
                    raise InsufficientDataError(f"{name} does not match the benchmark sessions.")
        data = matrix({**rows, benchmark: ref}, histories)
        data["strict"] = strict
        data["price_basis"] = (
            "split_adjusted_close"
            if all(v.metadata["split_adjusted"] is True for v in histories.values())
            else "provider_close"
        )
        data["sources"] = sorted({b.source for v in histories.values() for b in v.bars})
    elif command == "regime":
        data = regime(rows, ref)
    elif command == "rotation":
        data = rotation(rows, ref)
    elif command == "breadth":
        data = breadth(rows)
    else:
        data = ranking(rows, ref)
    data.update(as_of=end, errors=errors)
    if benchmark:
        data["benchmark"] = benchmark
    partial = bool(errors)
    if command == "matrix":
        partial |= any(
            "state" in pair for pairs in data["pairs"].values() for pair in pairs.values()
        )
    return dict(data=data, metadata=universe_metadata(names, histories, partial))


def universe_metadata(names: list[str], histories: dict[str, PriceSeries], partial: bool) -> Row:
    """Count successful requested tickers before filtering, excluding extra benchmarks."""
    meta = {
        s: dict(v.metadata, fetched_at=min(b.fetched_at for b in v.bars).isoformat())
        for s, v in histories.items()
    }
    return dict(
        by_symbol=meta, requested=names, partial=partial, covered=sum(s in histories for s in names)
    )


def _participation(flags: list[bool]) -> Row:
    return dict(
        count=sum(flags), eligible=len(flags), pct=100 * sum(flags) / len(flags) if flags else None
    )


def _breadth(rows: History, lag: int) -> Row:
    from datetime import timedelta

    from onefinance.indicators.formations import breakout
    from onefinance.indicators.stage import stage_timeline

    sample = [r[: len(r) - lag] for r in rows.values() if len(r) > lag]
    moves = [b[-1].close - b[-2].close for b in sample if len(b) > 1]
    up = sum(m > 0 for m in moves)
    down = sum(m < 0 for m in moves)
    flags = {
        f"above_ma{n}": _participation(
            [b[-1].close > fmean(x.close for x in b[-n:]) for b in sample if len(b) >= n]
        )
        for n in (20, 50, 150, 200)
    }
    flags["high_252"] = _participation(
        [b[-1].high >= max(x.high for x in b[-252:]) for b in sample if len(b) >= 252]
    )
    flags["low_252"] = _participation(
        [b[-1].low <= min(x.low for x in b[-252:]) for b in sample if len(b) >= 252]
    )
    labels = []
    events = []
    for bars in sample:
        day = bars[-1].date
        labels.append(stage_timeline(bars, [day])[day])
        recent = [b for b in bars if b.date >= day - timedelta(days=400)]
        if len(recent) >= 21:
            events.append((day, breakout(recent)))
    for label in ("0", "1", "2", "3", "4"):
        flags["stage_" + label] = _participation([x == label for x in labels if x != "unknown"])
    for event in ("breakout", "failure"):
        flags[event] = _participation([(r.get(event) or {}).get("date") == d for d, r in events])
    return dict(
        as_of=sample[0][-1].date if sample else None,
        covered=len(sample),
        advances=up,
        declines=down,
        unchanged=moves.count(0),
        advance_decline_ratio=up / down if down else None,
        unknown_stage=labels.count("unknown"),
        participation=flags,
    )


def breadth(rows: History) -> Row:
    now = _breadth(rows, 0)
    prior = {str(n): _breadth(rows, n) for n in (5, 20)}
    changes: dict[str, Row] = {}
    for lag, snapshot in prior.items():
        changes[lag] = {}
        for k, v in now["participation"].items():
            old = snapshot["participation"][k]["pct"]
            changes[lag][k] = v["pct"] - old if v["pct"] is not None and old is not None else None
    return dict(current=now, previous=prior, changes_pp=changes)


def _ratio_stats(history: list[PriceBar], ref: list[PriceBar]) -> Row:
    """Close/benchmark ratio with ROC and a 20-session ROC z-score (matrix-style)."""
    prices = {b.date: b.close for b in ref}
    ratios = [b.close / prices[b.date] for b in history if b.date in prices][-273:]
    roc = {
        str(n): change(ratios[-1], ratios[-1 - n]) if len(ratios) > n else None for n in (21, 63)
    }
    past = [change(ratios[i], ratios[i - 20]) for i in range(20, len(ratios) - 1)]
    sigma = pstdev(past) if len(past) == 252 else None
    value = change(ratios[-1], ratios[-21]) if len(ratios) > 20 else None
    return dict(
        ratio=ratios[-1] if ratios else None,
        ratio_roc_pct=roc,
        ratio_z20=(value - fmean(past)) / sigma if sigma and value is not None else None,
    )


def rotation(rows: History, ref: list[PriceBar]) -> Row:
    """Compare 63-session excess strength with its change over 21 sessions."""
    snapshots = {lag: _rank(rows, ref, lag) for lag in (0, 5, 21)}
    ranks = {}
    for lag, snapshot in snapshots.items():
        scores = {
            s: r["excess_return_pp"]["63"]
            for s, r in snapshot.items()
            if r["excess_return_pp"]["63"] is not None
        }
        ranks[lag] = {s: 1 + sum(v > score for v in scores.values()) for s, score in scores.items()}
    result = {}
    for ticker, row in snapshots[0].items():
        current = row["excess_return_pp"]["63"]
        old = snapshots[21].get(ticker, {}).get("excess_return_pp", {}).get("63")
        delta = None
        phase = "unknown"
        if current is not None and old is not None:
            delta = current - old
            if not current or not delta:
                phase = "neutral"
            elif current > 0:
                phase = "leading" if delta > 0 else "weakening"
            else:
                phase = "improving" if delta > 0 else "lagging"
        result[ticker] = dict(
            phase=phase,
            **_ratio_stats(rows[ticker], ref),
            excess_return_pp=row["excess_return_pp"],
            momentum_pp=delta,
            rank=ranks[0].get(ticker),
            rank_change={
                str(n): ranks[n][ticker] - ranks[0][ticker]
                if ticker in ranks[n] and ticker in ranks[0]
                else None
                for n in (5, 21)
            },
        )
    return dict(
        results=dict(sorted(result.items(), key=lambda x: x[1]["rank"] or len(rows) + 1)),
        counts={str(n): len(r) for n, r in ranks.items()},
    )


def regime(rows: History, ref: list[PriceBar]) -> Row:
    """Keep the benchmark and breadth populations separate."""
    from datetime import timedelta

    from onefinance.indicators.patterns import ftd

    window = [b for b in ref if b.date >= ref[-1].date - timedelta(days=400)]
    signal = (
        ftd(window, 1.25, 4, 10)
        if len(window) >= 10 and any(b.volume for b in window)
        else dict(state="insufficient_data")
    )
    return dict(
        universe=list(rows), ftd=signal, breadth=breadth(rows), rotation=rotation(rows, ref)
    )


def _incompatibility(a: Row, b: Row) -> str | None:
    conflicts = {
        "listing_mismatch",
        "mixed_quote_unit",
        "mixed_exchange",
        "mixed_provider_symbol",
        "mixed_exchange_timezone",
    }
    if any(conflicts.intersection(m["comparison_issues"]) for m in (a, b)):
        return "incompatible_listing_or_unit"
    if a["quote_unit"] and b["quote_unit"] and a["quote_unit"] != b["quote_unit"]:
        return "incompatible_listing_or_unit"
    if {a["split_adjusted"], b["split_adjusted"]} == {True, False}:
        return "incompatible_split_basis"
    return None


def matrix(rows: History, histories: dict[str, PriceSeries] | None = None) -> Row:
    """Ratio momentum uses aligned closes, excluding the current ROC from its baseline."""
    from statistics import pstdev

    def pair(left: str, right: str) -> Row:
        if histories and (
            reason := _incompatibility(histories[left].metadata, histories[right].metadata)
        ):
            return dict(state=reason)
        a, b = rows[left], rows[right]
        n = min(len(a), len(b), 273)
        ratios = [
            x.close / y.close for x, y in zip(a[-n:], b[-n:], strict=True) if x.date == y.date
        ]
        if len(ratios) != n:
            return dict(state="unaligned")
        roc = {
            str(k): change(ratios[-1], ratios[-1 - k]) if n > k else None
            for k in (1, 5, 20, 60, 126, 252)
        }
        past = [change(ratios[i], ratios[i - 20]) for i in range(20, n - 1)]
        sigma = pstdev(past) if len(past) == 252 else None
        value = roc["20"]
        return dict(
            ratio=ratios[-1],
            roc_pct=roc,
            z20=(value - fmean(past)) / sigma if sigma and value is not None else None,
        )

    return dict(
        symbols=list(rows),
        pairs={x: {y: pair(x, y) for y in rows if x != y} for x in rows},
    )
