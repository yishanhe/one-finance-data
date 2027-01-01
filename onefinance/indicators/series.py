"""Selected daily indicator paths. Warm-up is counted from each continuous run."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from math import isfinite
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel, PriceBar
from onefinance.indicators.core import (
    _bollinger_bands,
    _cci,
    _ema_series,
    _rsi_series,
    _sma,
    _true_range,
    _wilder_smooth_series,
)

type Path = list[float | None]
type Paths = dict[str, Path]

GROUPS = {
    "macd": ("macd_dif", "macd_dea", "macd_bar"),
    "kdj9": ("kdj_k", "kdj_d", "kdj_j"),
    "bands": ("bb_upper", "bb_lower", "bb_bandwidth"),
}
PERIODS = ("ma", "ema", "rsi", "cci", "atr", "zscore", "roc", "mfi", "vwma")
_FIXED = {"close", "pvo", *GROUPS["kdj9"], *GROUPS["bands"], *GROUPS["macd"]}


class SeriesOptions(FinanceModel):
    model_config = ConfigDict(strict=True)
    window: int | None = Field(default=None, ge=1)
    macd: str = "12,26,9"
    histogram_multiplier: Literal[1, 2] = 2
    signal_smoothing: Literal["ema", "sma"] = "ema"
    seed: Literal["first", "sma"] = "first"
    ddof: Literal[0, 1] = 0
    vwma_price: Literal["close", "typical"] = "close"
    atr_lookback: int = Field(default=60, ge=1, le=1260)
    pivot_width: int = Field(default=3, ge=1, le=30)


@dataclass(frozen=True)
class Selection:
    fields: list[str]
    crossings: list[tuple[str, str | float]]
    warmup: dict[str, int]
    options: SeriesOptions
    macd: tuple[int, int, int]


def _period(name: str) -> tuple[str, int]:
    match = re.fullmatch(r"([a-z]+)([1-9][0-9]{0,2})", name)
    if match and match[1] in PERIODS:
        n = int(match[2])
        if n <= 500 and (n >= 2 or match[1] in ("roc", "atr", "ma", "ema", "vwma")):
            return match[1], n
    raise InvalidArgumentError(f"Unknown indicator or unsupported period: {name}.")


def select(series: str, cross: str | None, settings: dict[str, Any]) -> Selection:
    try:
        opt = SeriesOptions.model_validate(settings)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Invalid series option: " + str(exc.errors()[0]["loc"][0])
        ) from exc
    parts = [x.strip() for x in opt.macd.split(",")]
    if len(parts) != 3 or any(not re.fullmatch("[1-9][0-9]{0,2}", x) for x in parts):
        raise InvalidArgumentError("Use three positive MACD periods such as 12,26,9.")
    fast, slow, signal = map(int, parts)
    if fast >= slow or max(slow, signal) > 500:
        raise InvalidArgumentError("MACD requires fast < slow and periods <= 500.")
    signal_start = (
        slow if opt.seed == "first" and opt.signal_smoothing == "ema" else slow + signal - 1
    )
    warmups = {
        "close": 1,
        "pvo": 26,
        "macd_dif": slow,
        "macd_dea": signal_start,
        "macd_bar": signal_start,
        **dict.fromkeys(GROUPS["kdj9"], 9),
        **dict.fromkeys(GROUPS["bands"], 20),
    }
    selected: dict[str, int] = {}
    for token in series.lower().split(","):
        name = token.strip()
        if name in GROUPS or name in _FIXED:
            for field in GROUPS.get(name, (name,)):
                selected[field] = warmups[field]
        else:
            kind, n = _period(name)
            selected[name] = n + int(kind in ("roc", "atr", "rsi", "mfi"))
            if kind == "atr":
                selected[name + "_pct"] = n + 1
                selected[name + "_pct_percentile"] = n + 1 + opt.atr_lookback
    if len(selected) > 48:
        raise InvalidArgumentError("Select at most 48 output columns.")
    crosses: list[tuple[str, str | float]] = []
    if cross is not None:
        allowed = {"close", *selected}
        for pair in cross.lower().split(","):
            left, sep, right = pair.partition(":")
            left, right = left.strip(), right.strip()
            if not sep or left not in allowed or left == right:
                raise InvalidArgumentError(
                    "Use selected series in --cross, e.g. ema10:ema50,rsi14:50."
                )
            rhs: str | float = right
            if right not in allowed:
                try:
                    rhs = float(right)
                except ValueError as exc:
                    raise InvalidArgumentError(
                        "Cross against a selected column or number."
                    ) from exc
                if not isfinite(rhs):
                    raise InvalidArgumentError("Cross levels must be finite.")
            if (left, rhs) not in crosses:
                crosses.append((left, rhs))
        if len(crosses) > 16:
            raise InvalidArgumentError("Use at most 16 crossing rules.")
    return Selection(list(selected), crosses, selected, opt, (fast, slow, signal))


def _smooth(values: list[float], n: int, seed: str, *, wilder: bool = False) -> list[float]:
    # The caller supplies the offset for an SMA seed.
    if seed == "sma":
        if len(values) < n:
            return []
        values = [sum(values[:n]) / n, *values[n:]]
    return (_wilder_smooth_series if wilder else _ema_series)(values, n) if values else []


def _tail(size: int, values: list[float]) -> Path:
    return [None] * (size - len(values)) + values


def _macd(c: list[float], plan: Selection) -> Paths:
    fast, slow, signal = plan.macd
    opt = plan.options
    short = _smooth(c, fast, opt.seed)
    long = _smooth(c, slow, opt.seed)
    delta = [a - b for a, b in zip(short[len(short) - len(long) :], long, strict=True)]
    if opt.signal_smoothing == "sma":
        # A simple signal requires a full window of published DIF values.
        line = delta[slow - 1 :] if opt.seed == "first" else delta
        avg = [sum(line[i - signal : i]) / signal for i in range(signal, len(line) + 1)]
    else:
        avg = _smooth(delta, signal, opt.seed)
    hist = [
        opt.histogram_multiplier * (a - b)
        for a, b in zip(delta[len(delta) - len(avg) :], avg, strict=True)
    ]
    return {
        key: _tail(len(c), values)
        for key, values in zip(GROUPS["macd"], (delta, avg, hist), strict=True)
    }


def _kdj(bars: list[PriceBar]) -> Paths:
    data: Paths = {name: [] for name in GROUPS["kdj9"]}
    k = d = 50.0
    for i in range(len(bars)):
        if i >= 8:
            window = bars[i - 8 : i + 1]
            lo, hi = min(b.low for b in window), max(b.high for b in window)
            rsv = 100 * (bars[i].close - lo) / (hi - lo) if hi > lo else 50.0
            k = (2 * k + rsv) / 3
            d = (2 * d + k) / 3
        for name, value in zip(GROUPS["kdj9"], (k, d, 3 * k - 2 * d), strict=True):
            data[name].append(value if i >= 8 else None)
    return data


def _bands(c: list[float], ddof: int) -> Paths:
    result: Paths = {key: [None] * len(c) for key in GROUPS["bands"]}
    for i in range(19, len(c)):
        bounds = _bollinger_bands(c[i - 19 : i + 1], 20, 2 * (20 / (20 - ddof)) ** 0.5)
        assert bounds
        hi, lo = bounds
        result["bb_upper"][i] = hi
        result["bb_lower"][i] = lo
        result["bb_bandwidth"][i] = 200 * (hi - lo) / (hi + lo)
    return result


def _atr(bars: list[PriceBar], c: list[float], n: int, opt: SeriesOptions) -> Paths:
    tr = _true_range([b.high for b in bars], [b.low for b in bars], c)
    raw = _smooth(tr, n, opt.seed, wilder=True)
    atr = _tail(len(c), raw)
    pct = [100 * v / x if v is not None else None for v, x in zip(atr, c, strict=True)]
    ranks: Path = [None] * len(c)
    for i in range(n + opt.atr_lookback, len(c)):
        current = pct[i]
        assert current is not None
        count = sum(x is not None and x <= current for x in pct[i - opt.atr_lookback : i])
        ranks[i] = 100 * count / opt.atr_lookback
    key = f"atr{n}"
    return {key: atr, key + "_pct": pct, key + "_pct_percentile": ranks}


def _valid_volumes(bars: list[PriceBar]) -> Iterator[tuple[int, int]]:
    start = 0
    for i, bar in enumerate(bars):
        if bar.volume == 0:
            if start < i:
                yield start, i
            start = i + 1
    if start < len(bars):
        yield start, len(bars)


def _volume(bars: list[PriceBar], kind: str, n: int, opt: SeriesOptions) -> Path:
    path: Path = [None] * len(bars)
    for start, end in _valid_volumes(bars):
        chunk = bars[start:end]
        volume = [float(b.volume) for b in chunk]
        if kind == "pvo":
            fast = _smooth(volume, 12, opt.seed)
            slow = _smooth(volume, 26, opt.seed)
            for j in range(25, len(chunk)):
                k = j - len(chunk)
                path[start + j] = 100 * (fast[k] / slow[k] - 1)
            continue
        typical = [(b.high + b.low + b.close) / 3 for b in chunk]
        if kind == "vwma":
            prices = typical if opt.vwma_price == "typical" else [b.close for b in chunk]
            weighted = [p * v for p, v in zip(prices, volume, strict=True)]
            for j in range(n, len(chunk) + 1):
                path[start + j - 1] = sum(weighted[j - n : j]) / sum(volume[j - n : j])
        else:
            flows = [
                typical[i]
                * volume[i]
                * ((typical[i] > typical[i - 1]) - (typical[i] < typical[i - 1]))
                for i in range(1, len(chunk))
            ]
            for j in range(n, len(chunk)):
                recent = flows[j - n : j]
                total = sum(abs(x) for x in recent)
                if total:
                    path[start + j] = 100 * sum(x for x in recent if x > 0) / total
    return path


def _path(bars: list[PriceBar], c: list[float], kind: str, n: int, opt: SeriesOptions) -> Path:
    if kind == "ema":
        return _tail(len(c), _smooth(c, n, opt.seed))
    if kind == "rsi":
        if opt.seed == "first":
            return _tail(len(c), _rsi_series(c, n))
        changes = [b - a for a, b in zip(c, c[1:])]
        up = _smooth([max(x, 0) for x in changes], n, "sma", wilder=True)
        down = _smooth([max(-x, 0) for x in changes], n, "sma", wilder=True)
        return _tail(
            len(c), [100 * a / (a + b) if b else 100.0 for a, b in zip(up, down, strict=True)]
        )
    if kind in ("vwma", "mfi"):
        return _volume(bars, kind, n, opt)
    result: Path = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1 : i + 1]
        if kind == "ma":
            result[i] = _sma(w, n)
        elif kind == "roc":
            if i >= n:
                result[i] = 100 * (c[i] / c[i - n] - 1)
        elif kind == "cci":
            recent = bars[i - n + 1 : i + 1]
            result[i] = _cci([b.high for b in recent], [b.low for b in recent], w, n)
        elif kind == "zscore":
            mean = sum(w) / n
            variance = sum((v - mean) ** 2 for v in w) / (n - opt.ddof)
            result[i] = (w[-1] - mean) / variance**0.5 if variance else None
        else:
            raise AssertionError(kind)
    return result


def calculate(bars: list[PriceBar], plan: Selection) -> Paths:
    c = [b.close for b in bars]
    paths: Paths = {"close": list(c)}
    for name in plan.fields:
        if name in paths:
            continue
        if name in GROUPS["macd"]:
            paths.update(_macd(c, plan))
        elif name in GROUPS["bands"]:
            paths.update(_bands(c, plan.options.ddof))
        elif name in GROUPS["kdj9"]:
            paths.update(_kdj(bars))
        elif name == "pvo":
            paths[name] = _volume(bars, name, 26, plan.options)
        else:
            kind, n = _period(name)
            if kind == "atr":
                paths.update(_atr(bars, c, n, plan.options))
            else:
                paths[name] = _path(bars, c, kind, n, plan.options)
    for key, needed in plan.warmup.items():
        count = min(len(c), needed - 1)
        paths[key][:count] = [None] * count
    return paths
