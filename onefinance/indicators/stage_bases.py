"""Independent Stage 2 consolidation breakouts."""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

from onefinance.core.models import PriceBar
from onefinance.indicators.bases import BASE_RULES, scan_base
from onefinance.indicators.formations import cup_handle, double_bottom
from onefinance.indicators.patterns import vcp
from onefinance.indicators.replay import trigger_date
from onefinance.indicators.structure import volume_ratio


def stage_bases(bars: list[PriceBar], since: date | None) -> dict[str, Any]:
    """Count disjoint daily bases broken out during the current confirmed Stage 2.

    The first base can form before confirmation. After a breakout, start a new
    search the next day so a rolling window cannot count the same shelf twice.
    """
    if since is None:
        return dict(base_count=None, stage_2_maturity=None, bases=[])
    records: list[dict[str, Any]] = []
    # Warm up before confirmation so follow-on highs from a prior breakout
    # cannot be mistaken for the first base of the new stage.
    warmup = since - timedelta(days=400)
    start = 0
    for i, b in enumerate(bars):
        if b.date < warmup or i - start < 6 or b.close <= bars[i - 1].close:
            continue
        while bars[start].date < b.date - timedelta(days=400):
            start += 1
        window = bars[start : i + 1]
        matches = []
        for name, setup, first in _bullish_setups(window):
            if (
                trigger_date(name, setup) == b.date
                and setup["state"] == "broken_out"
                and bars[i - 1].close <= setup["pivot_price"] < b.close
            ):
                matches.append(dict(pattern=name, start=first, pivot=setup["pivot_price"]))
        if matches:
            start = i + 1
            if b.date < since:
                continue
            records.append(
                dict(
                    number=len(records) + 1,
                    date=b.date,
                    close=b.close,
                    setups=matches,
                    volume_to_prior_20=volume_ratio([b], bars[i - 20 : i]) if i >= 20 else None,
                )
            )
    count = len(records)
    maturity = None if not count else "early" if count <= 2 else "middle" if count <= 4 else "late"
    return dict(base_count=count, stage_2_maturity=maturity, bases=records)


def _bullish_setups(window: list[PriceBar]) -> Iterator[tuple[str, dict[str, Any], date]]:
    for name in ("flat-base", "bull-flag", "high-tight-flag"):
        setup = scan_base(window, BASE_RULES[name])
        if setup.get("event"):
            yield name, setup, setup["start"]
    double = double_bottom(window, 3)
    if double.get("breakout"):
        yield "double-bottom", double, double["first_date"]
    cup = cup_handle(window, 3)
    if cup.get("breakout"):
        yield "cup-with-handle", cup, cup["left_date"]
    contraction = vcp(window, 3, 2, 10)
    if contraction.get("breakout"):
        yield "vcp", contraction, contraction["contractions"][0]["high_date"]
