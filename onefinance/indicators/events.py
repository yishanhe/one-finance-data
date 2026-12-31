"""Daily anchored prices, benchmark leadership and earnings reactions."""

from __future__ import annotations

from datetime import date
from typing import Any

from onefinance.core.models import EarningsCalendarEntry, PriceBar
from onefinance.indicators.formations import breakout, earnings_gap
from onefinance.indicators.structure import change

RELATIVE = ("rs-lead", "rs-divergence", "rs-breakdown", "bearish-rs-divergence")
EARNINGS = ("earnings-gap", "earnings-power-gap", "pead")


def anchored_vwap(
    bars: list[PriceBar], anchor: str | date, *, year_bars: int = 252
) -> dict[str, Any]:
    """Volume-weight daily typical prices from a fixed anchor through the cutoff."""
    if anchor in ("high", "low"):
        if len(bars) < year_bars:
            return dict(state="insufficient_data", required_bars=year_bars)
        year = bars[-year_bars:]
        point = (
            max(year, key=lambda b: b.high) if anchor == "high" else min(year, key=lambda b: b.low)
        )
        anchor = point.date
    elif anchor == "breakout":
        event = breakout(bars)
        if event["state"] == "insufficient_data":
            return event
        if "breakout" not in event:
            return dict(state="no_pattern", reason="no_breakout")
        anchor = event["breakout"]["date"]
    assert isinstance(anchor, date)
    window = [b for b in bars if b.date >= anchor]
    if not window or window[0].date != anchor:
        return dict(state="insufficient_data", reason="missing_anchor")
    if any(not b.volume for b in window):
        return dict(state="insufficient_data", reason="missing_volume", anchor_date=anchor)
    total = 0.0
    volume = 0
    previous = None
    value = 0.0
    for bar in window:
        if volume:
            previous = value
        total += (bar.high + bar.low + bar.close) / 3 * bar.volume
        volume += bar.volume
        value = total / volume
    state = "no_pattern"
    if previous is not None:
        if window[-2].close <= previous and window[-1].close > value:
            state = "reclaimed"
        elif window[-2].close >= previous and window[-1].close < value:
            state = "lost"
    return dict(
        state=state,
        anchor_date=anchor,
        sessions=len(window),
        vwap=value,
        previous_vwap=previous,
        previous_close=window[-2].close if len(window) >= 2 else None,
        close=window[-1].close,
        distance_pct=change(window[-1].close, value),
    )


def relative_signal(bars: list[PriceBar], benchmark: list[PriceBar], name: str) -> dict[str, Any]:
    lookback = 252 if name in ("rs-lead", "rs-breakdown") else 20
    if len(bars) <= lookback:
        return dict(state="insufficient_data", required_bars=lookback + 1)
    by_date = {b.date: b for b in benchmark}
    window = bars[-lookback - 1 :]
    if any(b.date not in by_date for b in window):
        return dict(state="insufficient_data", reason="unaligned_benchmark")
    refs = [by_date[b.date] for b in window]
    if name == "rs-breakdown":
        ratios = [b.close / r.close for b, r in zip(window, refs, strict=True)]
        floor = min(b.low for b in window[:-1])
        return dict(
            state="lagging"
            if ratios[-1] < min(ratios[:-1]) and window[-1].low > floor
            else "no_pattern",
            ratio=ratios[-1],
            previous_ratio_low=min(ratios[:-1]),
            previous_price_low=floor,
            low=window[-1].low,
        )
    if name == "bearish-rs-divergence":
        peak = max(b.high for b in window[:-1])
        ref_peak = max(b.high for b in refs[:-1])
        return dict(
            state="bearish"
            if refs[-1].high > ref_peak and window[-1].high < peak
            else "no_pattern",
            prior_high=peak,
            high=window[-1].high,
            benchmark_prior_high=ref_peak,
            benchmark_high=refs[-1].high,
        )
    if name == "rs-lead":
        line = [b.close / r.close for b, r in zip(window, refs, strict=True)]
        peak = max(b.high for b in window[:-1])
        lead = line[-1] > max(line[:-1]) and window[-1].high < peak
        return dict(
            state="leading" if lead else "no_pattern",
            ratio=line[-1],
            previous_ratio_high=max(line[:-1]),
            previous_price_high=peak,
            high=window[-1].high,
        )
    prior_low = min(b.low for b in window[:-1])
    ref_low = min(b.low for b in refs[:-1])
    leading = refs[-1].low < ref_low and window[-1].low > prior_low
    return dict(
        state="bullish" if leading else "no_pattern",
        prior_low=prior_low,
        low=window[-1].low,
        benchmark_prior_low=ref_low,
        benchmark_low=refs[-1].low,
    )


def earnings_evidence(
    bars: list[PriceBar],
    benchmark: list[PriceBar],
    reaction: date,
    reports: list[EarningsCalendarEntry],
    report_date: date | None,
    selected: list[str],
) -> dict[str, Any]:
    """Match only releases that can explain the supplied opening session."""
    gap = earnings_gap(bars, reaction)
    result = {}
    if "earnings-gap" in selected:
        result["earnings-gap"] = gap
    extra = [name for name in EARNINGS[1:] if name in selected]
    if not extra:
        return result
    if gap["state"] == "insufficient_data":
        return {**result, **dict.fromkeys(extra, gap)}
    i = len(bars) - 1 - gap["sessions_since"]
    matches = []
    for row in reports:
        if (
            row.symbol != bars[i].symbol
            or row.date_is_estimate
            or row.report_date not in (bars[i - 1].date, reaction)
        ):
            continue
        if report_date and row.report_date != report_date:
            continue
        expected = "bmo" if row.report_date == reaction else "amc"
        if row.time_of_day == expected or (report_date and row.time_of_day is None):
            matches.append(row)
    if len(matches) != 1:
        return {
            **result,
            **{
                name: dict(state="insufficient_data", reason="ambiguous_or_missing_report")
                for name in extra
            },
        }
    report = matches[0]
    if report.eps_actual is None or report.eps_estimate is None:
        return {
            **result,
            **{name: dict(state="insufficient_data", reason="missing_eps") for name in extra},
        }
    surprise = report.eps_actual - report.eps_estimate
    common = dict(
        report_date=report.report_date,
        source=report.source,
        time_of_day=report.time_of_day,
        eps_actual=report.eps_actual,
        eps_estimate=report.eps_estimate,
        eps_surprise=surprise,
        reaction=gap["reaction"],
        gap_pct=gap["gap_pct"],
    )
    if "earnings-power-gap" in selected:
        ratio = gap["reaction"]["volume_to_prior_20"]
        if ratio is None:
            result["earnings-power-gap"] = dict(
                state="insufficient_data", reason="missing_volume_baseline", **common
            )
        else:
            matched = surprise > 0 and gap["gap_pct"] >= 5 and ratio >= 2
            result["earnings-power-gap"] = dict(
                state="matched" if matched else "no_pattern", **common
            )
    if "pead" in selected:
        prices = {b.date: b.close for b in benchmark}
        excess: dict[str, float | None] = {}
        for n, ret in gap["forward_returns_pct"].items():
            if ret is None or reaction not in prices or bars[i + int(n)].date not in prices:
                excess[n] = None
            else:
                excess[n] = ret - change(prices[bars[i + int(n)].date], prices[reaction])
        state = "no_pattern"
        if excess["5"] is None:
            state = "insufficient_data"
        elif surprise * excess["5"] > 0 and surprise * gap["forward_returns_pct"]["5"] > 0:
            state = "positive" if surprise > 0 else "negative"
        result["pead"] = dict(
            state=state,
            **common,
            forward_returns_pct=gap["forward_returns_pct"],
            excess_returns_pp=excess,
            sessions_since=gap["sessions_since"],
        )
    return result


def earnings_context(
    bars: list[PriceBar],
    reaction: date,
    width: int,
    minimum: int,
    max_depth: float,
    pivot_basis: str,
) -> dict[str, Any]:
    """Use only information visible at each of three completed closes."""
    from datetime import timedelta

    from onefinance.indicators.patterns import vcp

    i = next((j for j, b in enumerate(bars) if b.date == reaction), None)
    if not i:
        return dict(state="insufficient_data")
    prior = bars[i - 1].close
    opening = bars[i].open
    fill = next(
        (
            b.date
            for b in bars[i:]
            if (opening > prior and b.low <= prior) or (opening < prior and b.high >= prior)
        ),
        None,
    )

    def snapshot(index: int) -> dict[str, Any]:
        day = bars[index].date
        window = [b for b in bars[: index + 1] if b.date >= day - timedelta(days=400)]
        setup = (
            vcp(window, width, minimum, max_depth, pivot_basis)
            if len(window) >= 2 * width + 1
            else dict(state="insufficient_data")
        )
        event = breakout(window)
        return dict(
            as_of=day,
            bars_used=len(window),
            close=window[-1].close,
            breakout_state=event["state"],
            breakout_pivot=event.get("pivot_price"),
            vcp_state=setup["state"],
            vcp_pivot=setup.get("pivot_price"),
        )

    return dict(
        before=snapshot(i - 1),
        reaction=snapshot(i),
        latest=snapshot(len(bars) - 1),
        gap_filled_on=fill,
        anchored_vwap=anchored_vwap(bars, reaction),
    )
