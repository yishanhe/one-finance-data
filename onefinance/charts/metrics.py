"""Chart-only descriptive statistics and date-aligned benchmark comparisons."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import fmean
from typing import Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import FinanceError
from onefinance.core.models import PriceBar
from onefinance.core.series import daily_prices
from onefinance.indicators.patterns import vcp
from onefinance.indicators.structure import change, relative_strength, volume_ratio


@dataclass(frozen=True)
class Volume:
    ma20: list[float | None]
    rvol: list[float | None]
    spikes: list[int]


def volume_series(history: list[PriceBar], size: int) -> Volume:
    """Use a trailing inclusive mean on the plot and a strictly prior base for RVOL."""
    means: list[float | None] = []
    ratios: list[float | None] = []
    for i in range(len(history) - size, len(history)):
        volumes = [b.volume for b in history[max(0, i - 19) : i + 1]]
        means.append(fmean(volumes) if len(volumes) == 20 and all(volumes) else None)
        ratios.append(volume_ratio([history[i]], history[i - 20 : i]) if i >= 20 else None)
    ranked = sorted(
        (i for i, r in enumerate(ratios) if r is not None and r >= 2),
        key=lambda i: ratios[i] or 0,
        reverse=True,
    )
    # Label the largest burst in each cluster. Every spike still gets its color.
    spikes: list[int] = []
    for i in ranked:
        if all(abs(i - other) >= max(2, size // 11) for other in spikes):
            spikes.append(i)
        if len(spikes) == 4:
            break
    return Volume(means, ratios, spikes)


def summary(
    history: list[PriceBar],
    curves: dict[str, list[float | None]],
    vol: Volume,
    atr: float | None,
    *,
    provisional: bool = False,
) -> dict[str, Any]:
    latest = history[-1]
    close = latest.close
    result = vcp(history, 3, 2, 10)
    trend = result["trend"]
    slope = trend["ma200_change_20_pct"]
    ma50 = trend["ma50"]
    ma200 = trend["ma200"]
    # Simplified price regime, independent of the faster EMA ordering.
    stage = None
    if slope is not None and ma50 and ma200:
        if ma50 > ma200:
            stage = 2 if close > ma50 and slope > 0 else 3
        else:
            stage = 4 if close < ma50 and slope < 0 else 1
    fast, medium, slow = (curves[key][-1] for key in ("ema9", "ema21", "ema50"))
    alignment = None
    if fast and medium and slow and ma200:
        alignment = (
            "bullish"
            if fast > medium > slow > ma200
            else "bearish"
            if fast < medium < slow < ma200
            else "mixed"
        )
    return dict(
        open=latest.open,
        high=latest.high,
        low=latest.low,
        close=close,
        volume=latest.volume,
        change_pct=change(close, history[-2].close) if len(history) > 1 else None,
        rvol20=vol.rvol[-1],
        volume_ma20=vol.ma20[-1],
        from_ema9_pct=change(close, fast) if fast else None,
        atr14=atr,
        atr14_pct=100 * atr / close if atr is not None else None,
        ma200_change_20_pct=slope,
        from_high_252_pct=trend["from_high_pct"],
        stage=stage,
        alignment=alignment,
        vcp=None if provisional else result["state"],
    )


_SECTORS = {
    "NVDA": "SOXX",
    "AMD": "SOXX",
    "AVGO": "SOXX",
    "INTC": "SOXX",
    "MU": "SOXX",
    "SOXX": "XLK",
    "SMH": "XLK",
    "AAPL": "XLK",
    "MSFT": "XLK",
    "TSLA": "XLY",
    "AMZN": "XLY",
    "GOOG": "XLC",
    "GOOGL": "XLC",
    "META": "XLC",
    "JPM": "XLF",
}


@dataclass(frozen=True)
class Comparison:
    symbol: str
    values: list[float]
    change_20_pct: float | None
    sources: list[str]


def comparisons(
    client: OneFinanceClient,
    bars: list[PriceBar],
    benchmark: str,
    sector: str | None,
    provider: str | None,
    no_cache: bool,
    warnings: list[str],
) -> list[Comparison]:
    """The same first session must exist in every normalized line."""
    symbol = bars[-1].symbol
    names = [benchmark, sector or _SECTORS.get(symbol)]
    results = []
    seen = {symbol}
    for name in names:
        if not name:
            continue
        name = normalize_symbol(name)
        if name in seen:
            continue
        seen.add(name)
        try:
            ref = daily_prices(
                client,
                name,
                bars[-1].date.isoformat(),
                provider,
                no_cache,
                days=(bars[-1].date - bars[0].date).days + 7,
            )
        except FinanceError as exc:
            warnings.append(f"RS vs {name} unavailable ({exc.effective_code}).")
            continue
        line = relative_strength(bars, ref.bars)["line"]
        if ref.symbol != name or any(not row["ratio"] for row in line):
            warnings.append(f"RS vs {name} requires matching sessions.")
            continue
        values = [100 * row["ratio"] / line[0]["ratio"] for row in line]
        results.append(
            Comparison(
                name,
                values,
                change(values[-1], values[-21]) if len(values) > 20 else None,
                sorted({b.source for b in ref.bars}),
            )
        )
    return results
