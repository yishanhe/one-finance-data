"""Daily chart preparation and optional headless PNG rendering."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from onefinance._clock import get_clock
from onefinance.charts.analysis import (
    Anchors,
    Geometry,
    Level,
    analyze,
    anchored_vwap,
    atr14,
    averages,
)
from onefinance.charts.intraday import Snapshot, regular_session, snapshot
from onefinance.charts.metrics import Comparison, Volume, comparisons, summary, volume_series
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import ConfigError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series, daily_prices
from onefinance.indicators.structure import change
from onefinance.indicators.weekly import WEEK_COUNT
from onefinance.options.walls import Walls, option_walls

# Chart proxies. Prices, anchors and option strikes must all use the same symbol.
_PROXIES = {
    "SOXL": "SOXX",
    "SOXS": "SOXX",
    "TQQQ": "QQQ",
    "SQQQ": "QQQ",
    "QLD": "QQQ",
    "QID": "QQQ",
    "PSQ": "QQQ",
    "SPXL": "SPY",
    "SPXS": "SPY",
    "UPRO": "SPY",
    "SPXU": "SPY",
    "SH": "SPY",
    "SSO": "SPY",
    "SDS": "SPY",
    "TNA": "IWM",
    "TZA": "IWM",
    "NVDL": "NVDA",
    "NVDU": "NVDA",
    "NVD": "NVDA",
    "TSLL": "TSLA",
    "TSLQ": "TSLA",
    "TSLS": "TSLA",
}


@dataclass(frozen=True)
class Chart:
    symbol: str
    bars: list[PriceBar]
    averages: dict[str, list[float | None]]
    geometry: Geometry
    walls: Walls
    entry: tuple[float, float] | None
    market_open: bool
    missing_volume: bool
    compact: bool
    window: int
    stats: dict[str, Any]
    volume: Volume
    rs: list[Comparison]
    intraday: Snapshot | None
    stages: dict[str, Any] | None = None


def _stage_band(history: list[PriceBar], bars: list[PriceBar]) -> dict[str, Any]:
    """Group visible sessions, including a change on the first visible bar."""
    from onefinance.indicators.stage import PHASES, stage_timeline

    prior = next((b.date for b in reversed(history) if b.date < bars[0].date), None)
    labels = stage_timeline(history, ([prior] if prior else []) + [b.date for b in bars])
    previous = labels[prior] if prior else "unknown"
    segments: list[dict[str, Any]] = []
    transitions = []
    for i, bar in enumerate(bars):
        stage = labels[bar.date]
        if not segments or stage != previous:
            if previous != stage and "unknown" not in (previous, stage):
                transitions.append(
                    dict(date=bar.date, index=i, from_stage=previous, to_stage=stage)
                )
            phase = "unknown" if stage == "unknown" else PHASES[int(stage)]
            segments.append(dict(start=bar.date, first_index=i, stage=stage, phase=phase))
        segments[-1].update(end=bar.date, last_index=i)
        previous = stage
    return dict(segments=segments, transitions=transitions)


def render_chart(
    client: OneFinanceClient,
    symbol: str,
    *,
    window: int = 90,
    underlying: str | None = None,
    as_of: str | None = None,
    intraday: bool = False,
    stages: bool = False,
    no_walls: bool = False,
    expirations: int = 6,
    compact: bool = False,
    vwap: bool = True,
    vwap_anchor: str = "swing",
    benchmark: str = "SPY",
    sector: str | None = None,
    oi_profile: bool | None = None,
    max_pain: bool = False,
    gamma_flip: bool = False,
    ascending: Anchors | None = None,
    descending: Anchors | None = None,
    rebound: Anchors | None = None,
    entry: tuple[float, float] | None = None,
    stop: float | None = None,
    targets: tuple[float, ...] = (),
    lang: str = "zh",
    output_dir: Path = Path("."),
    inspect: bool = False,
    provider: str | None = None,
    no_cache: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the JSON data and metadata from the exact inputs used to draw a chart."""
    requested = normalize_symbol(symbol)
    symbol = normalize_symbol(underlying) if underlying else _PROXIES.get(requested, requested)
    if intraday and as_of:
        raise InvalidArgumentError("--intraday cannot be combined with --as-of.")
    if symbol in _PROXIES:
        raise InvalidArgumentError("Choose an unleveraged --underlying.")
    if not 20 <= window <= 250 or lang not in ("zh", "en"):
        raise InvalidArgumentError("Use --window 20–250 and --lang zh or en.")
    prices = [*(entry or ()), *targets, *([] if stop is None else [stop])]
    if (
        any(not isfinite(p) or p <= 0 for p in prices)
        or len(targets) > 5
        or (entry and entry[0] >= entry[1])
    ):
        raise InvalidArgumentError("Use positive prices, entry LOW < HIGH and up to five targets.")
    if not inspect:
        try:
            from onefinance.charts.renderer import draw
        except ImportError as exc:
            error = ConfigError("PNG rendering requires onefinance[charts].")
            error.suggested_action = "Install the renderer with pip install 'onefinance[charts]'."
            raise error from exc

    days = max(400, 2 * window + 300)
    series = daily_prices(
        client, symbol, as_of, provider, no_cache, days + (7 * WEEK_COUNT if stages else 0)
    )
    settled = series.bars
    cutoff = series.end - timedelta(days=days)
    session = None if as_of else regular_session()
    warnings: list[str] = []
    live = None
    if intraday and session:
        bar, live = snapshot(client, series.bars, session, provider, no_cache, warnings)
        if bar:
            series = build_price_series(symbol, [*series.bars, bar], series.start, bar.date)
            series.metadata["data_quality"] = "partial"
    elif intraday:
        warnings.append("Outside the regular session. Showing settled prices only.")
    if session and not live:
        warnings.append("Market open. The current incomplete session is excluded.")
    # Keep EMA seeds and volume baselines independent of the weekly warm-up.
    inputs = [b for b in series.bars if b.date >= cutoff] if stages else series.bars
    bars = inputs[-window:]
    band = _stage_band(settled, bars) if stages else None
    if band and any(seg["stage"] == "unknown" for seg in band["segments"]):
        warnings.append("Weekly stage unavailable for some bars. Requires 35 complete weeks.")
    close = bars[-1].close
    curves = averages(inputs, window)
    if compact:
        curves.pop("ma200")
    atr = atr14(inputs)
    geometry = analyze(
        bars,
        provisional=bool(live),
        atr=atr14(inputs[:-1]) if live else atr,
        ascending=ascending,
        descending=descending,
        rebound=rebound,
    )
    volume = volume_series(inputs, len(bars))
    stats = summary(inputs, curves, volume, atr, provisional=bool(live))
    if vwap:
        start, values = anchored_vwap(bars, geometry.swing, vwap_anchor)
        if start is None:
            warnings.append("No confirmed swing for AVWAP. Use --vwap-anchor start or a date.")
        elif values[-1] is None:
            warnings.append("Missing volume at or after the AVWAP anchor. AVWAP omitted.")
        else:
            curves["avwap"] = values
            stats["avwap"] = dict(
                anchor=bars[start].date,
                index=start,
                method="daily_hlc3",
                estimated=True,
                from_avwap_pct=change(close, values[-1]),
            )
    if requested != symbol:
        warnings.append(f"Using {symbol} for all prices, plan levels and options for {requested}.")
    if len(bars) < window or len(inputs) < len(bars) + (49 if compact else 199):
        warnings.append("Short history. Some bars or moving averages may be unavailable.")
    if len({b.source for b in series.bars}) > 1:
        warnings.append("Mixed providers may report volume on different bases.")
    if series.metadata["split_coverage"] == "unknown":
        warnings.append("Split-event coverage is incomplete.")
    if not geometry.swing:
        warnings.append("No confirmed main swing. Fibonacci omitted.")
    for kind in ("support", "resistance"):
        if not any(level.kind == kind for level in geometry.levels):
            warnings.append(f"No confirmed {kind} on this side of the close.")
    for direction in ("ascending", "descending"):
        if not any(line.kind == direction for line in geometry.trendlines):
            warnings.append(f"No valid {direction} trendline.")
    missing_volume = any(not bar.volume for bar in bars)
    if missing_volume:
        warnings.append("Volume is zero or unavailable on some sessions.")

    rs = (
        []
        if compact or (live and len(bars) < 3)
        else comparisons(
            client, bars[:-1] if live else bars, benchmark, sector, provider, no_cache, warnings
        )
    )
    if no_walls:
        walls = Walls("unavailable", "disabled")
    elif as_of or series.metadata["split_after_last_bar"]:
        walls = Walls(
            "unavailable",
            "unavailable",
            warning="Current options cannot be paired with this snapshot.",
        )
    else:
        walls = option_walls(
            client,
            symbol,
            close,
            expirations,
            no_cache=no_cache,
            provider=provider,
            profile=not compact if oi_profile is None else oi_profile,
            max_pain=max_pain,
            gamma_flip=gamma_flip,
        )
    if walls.warning:
        warnings.append(walls.warning)
    for kind, wall in (("call", walls.call), ("put", walls.put)):
        if wall:
            geometry.levels.append(Level(kind, wall.strike, oi=wall.oi))
    if not compact:
        for kind, wall in (("call2", walls.secondary_call), ("put2", walls.secondary_put)):
            if wall:
                geometry.levels.append(Level(kind, wall.strike, oi=wall.oi))
    for kind, enabled, value in (
        ("max_pain", max_pain, walls.max_pain),
        ("gamma_flip", gamma_flip, walls.gamma_flip),
    ):
        if enabled:
            if value:
                geometry.levels.append(Level(kind, value))
            else:
                warnings.append(f"{kind} unavailable for the selected option data.")
    if stop is not None:
        geometry.levels.append(Level("stop", stop))
    geometry.levels.extend(Level("target", t) for t in targets)
    chart = Chart(
        symbol,
        bars,
        curves,
        geometry,
        walls,
        entry,
        bool(session),
        missing_volume,
        compact,
        window,
        stats,
        volume,
        rs,
        live,
        band,
    )
    data: dict[str, Any] = dict(
        requested_symbol=requested,
        symbol=symbol,
        as_of=bars[-1].date,
        close=close,
        bars_used=len(series.bars),
        bars_displayed=len(bars),
        indicators={name: values[-1] for name, values in curves.items()},
        walls=asdict(walls),
        entry=entry,
        summary=stats,
        relative_strength=[asdict(line) for line in rs],
        volume=asdict(volume),
        intraday=asdict(live) if live else None,
        warnings=warnings,
        **asdict(geometry),
    )
    if band:
        data["stages"] = band
    for level in data["levels"]:
        level["distance_pct"] = change(level["price"], close)
    if inspect:
        data["bars"] = [
            b.model_dump(include={"date", "open", "high", "low", "close", "volume"}) for b in bars
        ]
        data["averages"] = curves
    else:
        path, layout = draw(chart, output_dir, lang)
        data.update(file=str(path), layout=layout)
        if layout["language"] != lang:
            warnings.append("Chinese font unavailable. Rendered in English.")
        if layout["hidden_labels"]:
            warnings.append("Some labels omitted to prevent overlap. See layout.hidden_labels.")
    oldest = min(b.fetched_at for b in series.bars)
    meta = dict(series.metadata)
    meta.update(
        sources=sorted(
            {b.source for b in series.bars}
            | set(walls.sources)
            | {source for comp in rs for source in comp.sources}
        ),
        fetched_at=oldest.isoformat(),
        age_seconds=(get_clock().now() - oldest).total_seconds(),
    )
    return data, meta
