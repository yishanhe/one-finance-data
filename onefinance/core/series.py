"""Daily price series with per-bar quality annotations, for distribution and backtest work."""

from __future__ import annotations

from bisect import bisect_left
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from onefinance.cache.manager import price_bar_is_settled, trailing_missing_sessions
from onefinance.core.models import PriceBar
from onefinance.indicators.core import price_metadata


class PriceSeries(BaseModel):
    """Daily bars plus the facts needed to use them safely.

    ``metadata`` is ``price_metadata`` (split basis, interior gaps, data_quality)
    plus ``missing_trailing_sessions``, ``unsettled_bars`` and ``stale``.
    ``records()`` repeats the per-bar facts on each row, so a CSV keeps them
    (``onefinance.pandas.series_to_df`` gives a DataFrame):

    - ``missing_before``: NYSE sessions missing between the previous bar and this bar
      (None off the NYSE calendar).
    - ``stale``: the bar was fetched before its session closed, or it is the last
      bar and completed sessions after it are missing (None when unknown).
    - ``split_safe``: False for bars before an unverified split (``unsafe_split_index``);
      they are on a different price basis than the last bar.
    - ``close_basis``: ``adj_close`` when ``close`` holds the adjusted close.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    start: date
    end: date
    adjusted: bool = False
    bars: list[PriceBar]
    metadata: dict[str, Any]

    def records(self, mode: Literal["json", "python"] = "json") -> list[dict[str, Any]]:
        """One dict per bar: the bar fields plus the per-bar annotations."""
        meta = self.metadata
        gaps = meta["missing_sessions"]
        gap_dates = [date.fromisoformat(d) for d in gaps] if gaps is not None else None
        trailing = meta["missing_trailing_sessions"]
        unsafe = meta["unsafe_split_index"]
        rows = []
        for i, bar in enumerate(self.bars):
            row = bar.model_dump(mode=mode)
            if self.adjusted:
                row["close"] = row["adj_close"]
            missing_before: int | None = None
            if gap_dates is not None:
                missing_before = 0
                if i:
                    prev = self.bars[i - 1].date
                    missing_before = bisect_left(gap_dates, bar.date) - bisect_left(gap_dates, prev)
            stale: bool | None = not price_bar_is_settled(bar)
            if not stale and i == len(self.bars) - 1:
                stale = bool(trailing) if trailing is not None else None
            row.update(
                missing_before=missing_before,
                stale=stale,
                split_safe=unsafe is None or i >= unsafe,
                close_basis=meta["close_field"],
            )
            rows.append(row)
        return rows


def build_price_series(
    symbol: str, bars: list[PriceBar], start: date, end: date, *, adjusted: bool = False
) -> PriceSeries:
    """Annotate daily *bars* requested for ``[start, end]``."""
    metadata = price_metadata(bars, adjusted=adjusted)
    trailing = trailing_missing_sessions(bars, end)
    unsettled = [b.date.isoformat() for b in bars if not price_bar_is_settled(b)]
    metadata.update(
        missing_trailing_sessions=[d.isoformat() for d in trailing]
        if trailing is not None
        else None,
        unsettled_bars=unsettled,
        stale=True if unsettled or trailing else None if trailing is None else False,
    )
    return PriceSeries(
        symbol=symbol, start=start, end=end, adjusted=adjusted, bars=bars, metadata=metadata
    )
