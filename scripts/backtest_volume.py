"""Walk-forward study of estimated end-of-day volume for SOXX / NVDA.

uv run python scripts/backtest_volume.py --out /tmp/volume-study

All times are regular-session bucket ends in ET. Daily Yahoo volume is the
target. The archived intraday sums are proxies for live cumulative volume.
The raw 5m run deliberately retains zero buckets for a data-quality diagnostic.
The hourly runs reject gaps and zeros in the prefix available at prediction time.
The long-run historical fraction uses 60m buckets instead of 5m. At hour
boundaries the two agree when intraday volumes are additive. No interpolation.
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import date, timedelta
from math import exp, log
from pathlib import Path
from statistics import fmean, median

import numpy as np

from onefinance.cache.manager import completed_sessions
from onefinance.charts.intraday import _fractions, _hours
from onefinance.core.client import OneFinanceClient
from onefinance.core.models import PriceBar

DURATION = timedelta(minutes=390)
METHODS = (
    "median20",
    "profile",
    "price_time",
    "nearest_price",
    "volume_time",
    "price_volume_time",
    "calibrated",
    "daily_pace",
    "remaining",
    "remaining_pace",
)


def coefficients(history, fields, target="actual"):
    """Per-symbol, per-time ridge on log volume. Standardize on training days only."""
    x = np.array([[log(row[field]) for field in fields] for row in history])
    y = np.log([r[target] for r in history])
    scale = np.maximum(x.std(axis=0), 1e-9)
    z = (x - x.mean(axis=0)) / scale
    beta = np.linalg.solve(z.T @ z + np.eye(len(fields)), z.T @ (y - y.mean()))
    return y.mean() - x.mean(axis=0) @ (beta / scale), beta / scale


def fit(history, current, fields, target="actual"):
    intercept, weights = coefficients(history, fields, target)
    return exp(intercept + np.array([log(current[field]) for field in fields]) @ weights)


def price_fits(rows):
    """Final fitted functions, for the next session. Volumes are in shares."""
    groups = defaultdict(list)
    for r in rows:
        if r["mode"] == "long_60m":
            groups[r["symbol"], r["time_et"], r["minutes_left"]].append(r)
    for (symbol, time, left), sample in sorted(groups.items()):
        recent = sample[-60:]
        intercept, (beta,) = coefficients(recent, ["price"])
        center = exp(fmean(log(r["price"]) for r in recent))
        yield dict(
            symbol=symbol,
            time_et=time,
            minutes_left=left,
            through=recent[-1]["date"],
            reference_price=center,
            exponent=beta,
            volume_at_reference=exp(intercept + log(center) * beta),
            price_min=min(r["price"] for r in recent),
            price_max=max(r["price"] for r in recent),
        )


def group(rows):
    groups = defaultdict(list)
    for b in rows:
        groups[b.date].append(b)
    return {d: sorted(g, key=lambda b: b.timestamp) for d, g in groups.items()}


def prefix(rows, start, minutes, step, *, raw=False):
    count = minutes // step
    parts = rows[:count]
    if len(parts) != count or any(
        b.timestamp != start + timedelta(minutes=i * step) or (not raw and b.volume <= 0)
        for i, b in enumerate(parts)
    ):
        return []
    return parts


def study(daily, fine, hours, mode):
    """Only completed prior dates feed fitting and profile construction."""
    raw = mode == "raw_5m"
    extended = mode == "long_60m"
    step = 5 if raw else 60
    times = [30, 60, 150, 180, 270, 300, 360, 385] if raw else list(range(60, 361, 60))
    rows = fine if raw else hours
    # Yahoo intraday shares before SOXX's 3:1 split are in pre-split units,
    # unlike daily history. This constant unit conversion applies to all volumes
    # before the event, never to percentages. No day-specific rescaling.
    units = {}
    factor = 1.0
    for b in reversed(daily):
        units[b.date] = factor
        factor *= b.split_ratio or 1
    train = defaultdict(list)
    results = []
    first_fine = min(fine, default=None)
    for i, b in enumerate(daily):
        d = b.date
        if not extended and d < first_fine:
            continue
        start, end = _hours(d)
        if end - start != DURATION or b.volume <= 0:
            continue
        past = daily[max(0, i - 20) : i]
        prior_days = {p.date for p in past}
        # Require a full 20-session lookback before starting the short study.
        ready = len(past) == 20 and (extended or past[0].date >= first_fine)
        if extended:
            prior_curves = []
            for p in past:
                opened, closed = _hours(p.date)
                if closed - opened != DURATION:
                    continue
                full = hours.get(p.date, [])
                if len(full) == 7 and prefix(full, opened, 420, 60):
                    prior_curves.append([bar.volume for bar in full])
        else:
            profiles = [v for p in past for v in fine.get(p.date, [])]
        base = median(p.volume for p in past if p.volume) if past else None
        for minutes in times:
            available = prefix(rows.get(d, []), start, minutes, step, raw=raw)
            if not available:
                continue
            cum = round(sum(x.volume for x in available) * units[d])
            price = available[-1].close
            if cum <= 0 or price <= 0:
                continue
            clock = (start + timedelta(minutes=minutes)).strftime("%H:%M")
            point = dict(
                mode=mode,
                symbol=b.symbol,
                date=d,
                time_et=clock,
                minutes_left=390 - minutes,
                price=price,
                cumulative=cum,
                actual=b.volume,
            )
            # Normalize by the trailing daily median. At the first hour the
            # recent and cumulative features coincide, so keep one of them.
            recent = sum(x.volume for x in available[-(60 // step) :]) * units[d]
            if base and recent > 0:
                point.update(
                    relative_total=b.volume / base,
                    relative_cum=cum / base,
                    relative_recent=recent / base,
                    relative_remaining=(b.volume - cum) / base,
                )
            else:
                point.update(
                    relative_total=None,
                    relative_cum=None,
                    relative_recent=None,
                    relative_remaining=None,
                )
            history = train[clock][-60:]
            if ready and len(history) >= (60 if extended else 15):
                if extended:
                    pool = [sum(v[: minutes // 60]) / sum(v) for v in prior_curves]
                else:
                    pool = _fractions(profiles, prior_days, timedelta(minutes=minutes), DURATION)
                fraction = median(pool) if len(pool) >= 5 else minutes / 390
                ratios = [r["cumulative"] / r["actual"] for r in history[-20:]]
                nearest = sorted(history, key=lambda r: abs(log(r["price"] / price)))[:7]
                normalized = [r for r in history if r["relative_cum"]]
                positive = [r for r in normalized if r["relative_remaining"] > 0]
                fallback = max(cum, round(cum / median(ratios)))
                daily_pace = remaining = remaining_pace = fallback
                if point["relative_cum"] and len(normalized) >= 10:
                    fields = ["relative_cum"]
                    daily_pace = max(
                        cum, round(base * fit(normalized, point, fields, "relative_total"))
                    )
                    if len(positive) >= 10:
                        remaining = cum + round(
                            base * fit(positive, point, fields, "relative_remaining")
                        )
                        if minutes > 60:
                            fields = ["relative_cum", "relative_recent"]
                        remaining_pace = cum + round(
                            base * fit(positive, point, fields, "relative_remaining")
                        )
                point.update(
                    trained_through=history[-1]["date"],
                    n_train=len(history),
                    n_profiles=len(pool),
                    median20=round(median(p.volume for p in past)),
                    profile=round(cum / fraction),
                    price_time=round(fit(history, point, ["price"])),
                    nearest_price=round(median(r["actual"] for r in nearest)),
                    volume_time=max(cum, round(fit(history, point, ["cumulative"]))),
                    price_volume_time=max(cum, round(fit(history, point, ["price", "cumulative"]))),
                    calibrated=fallback,
                    daily_pace=daily_pace,
                    remaining=remaining,
                    remaining_pace=remaining_pace,
                )
                results.append(point)
            train[clock].append(point)
    return results


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        for ticker in (row["symbol"], "ALL"):
            for t in (row["time_et"], "ALL"):
                groups[row["mode"], ticker, t].append(row)
    for (mode, ticker, t), group_rows in sorted(groups.items()):
        for model in METHODS:
            errors = [r[model] / r["actual"] - 1 for r in group_rows]
            absolute = [abs(e) for e in errors]
            yield dict(
                mode=mode,
                symbol=ticker,
                time_et=t,
                model=model,
                n=len(errors),
                sessions=len({r["date"] for r in group_rows}),
                mape_pct=100 * fmean(absolute),
                median_ape_pct=100 * median(absolute),
                p90_ape_pct=100 * np.percentile(absolute, 90),
                bias_pct=100 * fmean(errors),
                within_10_pct=100 * fmean(e <= 0.10 for e in absolute),
                within_20_pct=100 * fmean(e <= 0.20 for e in absolute),
            )


def write(path, rows):
    with path.open("w", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--end", type=date.fromisoformat, default=completed_sessions(1)[-1])
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--replay", type=Path, help="Reuse archived inputs from an earlier run.")
    parser.add_argument(
        "--validation",
        action="store_true",
        help="Separate hourly check on SPY, QQQ, AAPL and MSFT.",
    )
    args = parser.parse_args()
    if args.end > completed_sessions(1)[-1]:
        parser.error("--end must precede any unfinished session")
    args.out.mkdir(parents=True, exist_ok=True)
    client = OneFinanceClient()
    all_rows = []
    symbols = ("SPY", "QQQ", "AAPL", "MSFT") if args.validation else ("SOXX", "NVDA")
    for symbol in symbols:

        def fetch(days, interval):
            name = f"{symbol}_{interval}_{args.end}.jsonl"
            if args.replay:
                data = (args.replay / name).read_text().splitlines()
                return [PriceBar.model_validate_json(line) for line in data]
            bars = client.get_price_history(
                symbol,
                args.end - timedelta(days=days),
                args.end,
                interval=interval,
                provider="yfinance",
                no_cache=args.refresh,
            )

            with (args.out / name).open("w") as f:
                for bar in bars:
                    f.write(bar.model_dump_json() + "\n")
            return bars

        daily = fetch(700, "1d")
        fine = {} if args.validation else group(fetch(58, "5m"))
        hours = group(fetch(700, "60m"))
        modes = ("long_60m",) if args.validation else ("raw_5m", "hour_with_5m_profile", "long_60m")
        for mode in modes:
            sample = study(daily, fine, hours, mode)
            if not sample:
                raise ValueError(f"Insufficient data for {symbol} {mode}")
            print(symbol, mode, sample[0]["date"], sample[-1]["date"], len(sample))
            all_rows.extend(sample)
    write(args.out / "predictions.csv", all_rows)
    write(args.out / "metrics.csv", list(summarize(all_rows)))
    write(args.out / "price_fit.csv", list(price_fits(all_rows)))


if __name__ == "__main__":
    main()
