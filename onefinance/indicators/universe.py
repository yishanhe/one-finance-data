"""Point-in-time comparisons over an explicit ticker list."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from statistics import fmean
from typing import Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import daily_prices
from onefinance.indicators.structure import change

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


def scan_universe(
    client: OneFinanceClient,
    command: str,
    symbols: list[str],
    filename: str | None,
    as_of: str | None,
    provider: str | None,
    no_cache: bool,
    benchmark: str | None,
) -> tuple[Row, Row]:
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
        raise InvalidArgumentError("Supply symbols or --symbols-file.")
    if benchmark:
        benchmark = normalize_symbol(benchmark)
    rows: History = {}
    errors = {}
    meta = {}
    ref: list[PriceBar] = []
    first_error = None
    end: date | None = None
    for name in dict.fromkeys([*names, *([benchmark] if benchmark else [])]):
        try:
            series = daily_prices(client, name, str(end) if end else as_of, provider, no_cache, 460)
        except FinanceError as exc:
            if name == benchmark:
                raise
            first_error = first_error or exc
            errors[name] = exc.to_dict()
            continue
        end = series.end
        meta[name] = dict(
            series.metadata, fetched_at=min(b.fetched_at for b in series.bars).isoformat()
        )
        if name in names:
            rows[name] = series.bars
        if name == benchmark:
            ref = series.bars
    if not rows and first_error:
        raise first_error
    data = ranking(rows, ref)
    data.update(as_of=end, errors=errors, benchmark=benchmark)
    return data, dict(by_symbol=meta, requested=names, partial=bool(errors), covered=len(rows))
