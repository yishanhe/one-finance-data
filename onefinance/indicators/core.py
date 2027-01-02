"""Core technical indicator computations.

All functions operate on plain Python lists — no pandas or numpy
required.  Input is a ``list[PriceBar]`` (sorted oldest-first);
output is a frozen ``TechnicalIndicators`` Pydantic model.

Indicators ported from invest/ ``fetch_stock_data.py`` with
identical math so results are cross-compatible.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from onefinance.cache.manager import _has_trading_days_in_gap, missing_sessions
from onefinance.core.models import PriceBar

_EASTERN = ZoneInfo("America/New_York")

# Bar-to-bar RSI moves smaller than this (in RSI points) are reported as
# "flat" — day-to-day noise in RSI(14) is routinely well under a point.
_RSI_FLAT_BAND = 1.0

# ---------------------------------------------------------------------------
# Output model
# ---------------------------------------------------------------------------


class TechnicalIndicators(BaseModel):
    """Snapshot of all technical indicators for the most recent bar.

    Freshness contract: every value is computed from the last **completed**
    daily bar (``as_of``, ``last_close``) — intraday price action is never
    included. ``support_levels``/``resistance_levels`` are therefore
    classified relative to ``last_close``, and after a sharp move they can
    invert meaning versus the live quote (an "MA5 support" above spot is
    really overhead resistance). When a live reference price is supplied
    (``OneFinanceClient.get_indicators`` passes the current quote by
    default), the ``*_current`` fields re-classify levels against it and
    ``indicator_stale``/``stale_reason`` flag bars that miss one or more
    completed trading sessions.
    """

    model_config = ConfigDict(frozen=True)

    price_metadata: dict[str, Any] = Field(default_factory=dict, exclude=True)
    reference_bar: PriceBar | None = Field(default=None, exclude=True)
    ma50_fetched_at: datetime | None = Field(default=None, exclude=True)

    # Freshness metadata
    as_of: date | None = None  # date of the last bar the values are computed from
    computed_at: datetime | None = None  # UTC wall-clock time of computation
    last_close: float | None = None  # close of the last bar — basis for MAs/bias/levels

    # Live-quote-aware view (None when no reference price was supplied)
    reference_price: float | None = None
    reference_time: datetime | None = None
    reference_source: str | None = None
    support_levels_current: list[float] | None = None
    resistance_levels_current: list[float] | None = None
    indicator_stale: bool | None = None
    stale_reason: str | None = None

    # Moving averages
    ma5: float | None = None
    ma10: float | None = None
    ma20: float | None = None
    ma50: float | None = None
    ma60: float | None = None
    ma200: float | None = None  # needs 200 completed bars: request --range 1y or longer

    # Bias (deviation of close from MA, in %)
    bias_ma5: float | None = None
    bias_ma10: float | None = None
    bias_ma20: float | None = None
    bias_status: Literal["safe", "caution", "danger", "unknown"] = "unknown"

    # MA alignment & trend
    ma_alignment: Literal["bullish", "bearish", "mixed", "unknown"] = "unknown"
    trend_status: Literal["STRONG_BULL", "BULL", "NEUTRAL", "BEAR", "STRONG_BEAR"] = "NEUTRAL"

    # Volume
    volume_ratio: float | None = None

    # MACD (12, 26, 9)
    macd_dif: float | None = None
    macd_dea: float | None = None
    macd_bar: float | None = None

    # RSI
    rsi14: float | None = None
    rsi14_prev: float | None = None  # RSI of the previous completed bar
    rsi14_change: float | None = None  # rsi14 - rsi14_prev, in RSI points
    # "flat" when |rsi14_change| <= 1.0 RSI point; "unknown" when the prior
    # bar's RSI cannot be computed (needs period + 2 closes).
    rsi_direction: Literal["rising", "falling", "flat", "unknown"] = "unknown"

    # ATR (Wilder, 14)
    atr14: float | None = None
    atr_pct: float | None = None

    # Stochastic Oscillator (14, 3) — %K raw, %D = 3-period SMA of %K
    stoch_k: float | None = None
    stoch_d: float | None = None

    # Williams %R (14) — range -100 (oversold) .. 0 (overbought)
    williams_r: float | None = None

    # CCI (20) — commonly overbought > +100, oversold < -100
    cci20: float | None = None

    # ADX / DMI (14, Wilder) — trend strength (ADX) and direction (+DI/-DI)
    adx14: float | None = None
    plus_di14: float | None = None
    minus_di14: float | None = None

    # On-Balance Volume — cumulative from the supplied bars (not a
    # standalone level; compare its slope/trend across calls or bars)
    obv: float | None = None

    # Support / Resistance
    support_levels: list[float] = []
    resistance_levels: list[float] = []

    # Bollinger Bands (20, 2)
    bb_upper: float | None = None
    bb_lower: float | None = None
    bb_pct_b: float | None = None  # (close - lower) / (upper - lower)
    bb_bandwidth: float | None = None  # (upper - lower) / middle * 100

    # True when fewer than 5 bars were supplied — most fields above will be
    # None rather than computed. Distinguishes "new listing, not enough
    # history yet" from "computation genuinely failed."
    insufficient_history: bool = False
    # Indicator fields left null because the window has too few bars for them
    # (or the series is degenerate, e.g. a zero high-low range).
    insufficient_fields: list[str] = []


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def price_metadata(bars: list[PriceBar], *, adjusted: bool = False) -> dict[str, Any]:
    """Describe the actual input window. An absent event feed is not an empty feed."""
    sources = {b.source for b in bars}
    bases = {b.split_adjusted for b in bars}
    events = []
    unsafe_from = None
    for i, bar in enumerate(bars):
        for event_date, event_ratio in bar.splits_before:
            events.append({"date": event_date.isoformat(), "ratio": event_ratio})
            # No ex-date bar to verify the adjustment against.
            if i:
                unsafe_from = i
        ratio = bar.split_ratio
        if ratio is None or ratio in (0, 1):
            continue
        events.append({"date": bar.date.isoformat(), "ratio": ratio})
        if i:
            # Even split-adjusted feeds sometimes still show the mechanical jump.
            # Reject a discontinuity closer to the raw split than to continuity.
            before, after = bars[i - 1].close, bar.open
            if (
                bases != {True}
                or after <= 0
                or before <= 0
                or abs(before / after - ratio) < abs(before / after - 1)
            ):
                unsafe_from = i
    gaps = missing_sessions(bars)
    # Bars from a provider other than the main one fill sessions it lacked.
    main = max(sources, key=lambda s: sum(b.source == s for b in bars)) if sources else None
    filled = [{"date": b.date.isoformat(), "source": b.source} for b in bars if b.source != main]
    trailing = bars[-1].splits_after if bars else ()
    events.extend({"date": d.isoformat(), "ratio": r} for d, r in trailing)
    return {
        "source": next(iter(sources)) if len(sources) == 1 else "mixed" if sources else "none",
        "bars": len(bars),
        "adjusted": adjusted,
        "close_field": "adj_close" if adjusted else "close",
        "split_adjusted": False
        if bases == {False}
        else True
        if bases == {True} and unsafe_from is None
        else None,
        "split_events_in_window": events,
        "split_coverage": "known"
        if bars and all(b.split_ratio is not None for b in bars)
        else "unknown",
        "unsafe_split_index": unsafe_from,
        "split_after_last_bar": bool(trailing),
        # NYSE sessions with no bar inside the window; None = not an NYSE symbol.
        "session_calendar": "NYSE" if gaps is not None else None,
        "missing_sessions": [d.isoformat() for d in gaps] if gaps is not None else None,
        "filled_sessions": filled,
        "data_quality": "partial" if gaps else "complete" if gaps is not None else "unknown",
    }


def compute_indicators(
    bars: list[PriceBar],
    *,
    reference_price: float | None = None,
    reference_time: datetime | None = None,
    reference_source: str | None = None,
) -> TechnicalIndicators:
    """Compute technical indicators from a chronological list of bars.

    Parameters
    ----------
    bars:
        OHLCV bars sorted oldest-first.  Needs ≥ 20 bars for basic
        indicators; ≥ 60 for MA60.  Fewer than 5 bars (e.g. a stock/ETF
        that just listed) still returns a result — most fields come back
        None and ``insufficient_history`` is set — rather than raising,
        since a caller can legitimately want whatever partial signal
        exists (last close, support/resistance from the available highs).
    reference_price:
        Optional live price (e.g. the current quote). When supplied,
        ``support_levels_current``/``resistance_levels_current`` classify
        MA and recent high/low candidates against *this* price instead of
        the last bar close — so an MA above spot is reported as resistance,
        never support.
    reference_time:
        Timestamp of *reference_price*. When it falls on a later trading
        day than the last bar (NYSE calendar, US/Eastern date), the result
        is flagged ``indicator_stale`` with a ``stale_reason`` — the bars
        are missing one or more completed sessions relative to the quote.

    Returns
    -------
    TechnicalIndicators
        Frozen model with all computed values.

    Raises
    ------
    ValueError
        If *bars* is empty — there's nothing to compute from at all.
    """
    if not bars:
        raise ValueError("Need at least 1 bar, got 0")

    metadata = price_metadata(bars)
    if (cut := metadata["unsafe_split_index"]) is not None:
        bars = bars[cut:]
    metadata["bars_used"] = len(bars)
    closes = [b.close for b in bars]
    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    volumes = [b.volume for b in bars]

    last_close = closes[-1]

    # ── Moving Averages ───────────────────────────────────────────────
    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma50 = _sma(closes, 50)
    ma60 = _sma(closes, 60)
    ma200 = _sma(closes, 200)

    # ── Bias ──────────────────────────────────────────────────────────
    bias_ma5 = _bias(last_close, ma5)
    bias_ma10 = _bias(last_close, ma10)
    bias_ma20 = _bias(last_close, ma20)

    if bias_ma5 is not None:
        if abs(bias_ma5) < 2:
            bias_status: Literal["safe", "caution", "danger", "unknown"] = "safe"
        elif abs(bias_ma5) < 5:
            bias_status = "caution"
        else:
            bias_status = "danger"
    else:
        bias_status = "unknown"

    # ── MA Alignment & Trend ──────────────────────────────────────────
    if ma5 is not None and ma10 is not None and ma20 is not None:
        if ma5 >= ma10 >= ma20:
            ma_alignment: Literal["bullish", "bearish", "mixed", "unknown"] = "bullish"
        elif ma5 <= ma10 <= ma20:
            ma_alignment = "bearish"
        else:
            ma_alignment = "mixed"
    else:
        ma_alignment = "unknown"

    if ma_alignment == "bullish":
        trend_status = "STRONG_BULL" if (bias_ma5 is not None and bias_ma5 < 2) else "BULL"
    elif ma_alignment == "bearish":
        trend_status = "STRONG_BEAR" if (bias_ma5 is not None and bias_ma5 > -2) else "BEAR"
    else:
        trend_status = "NEUTRAL"

    # ── Volume Ratio ──────────────────────────────────────────────────
    volume_ratio = None
    if len(volumes) >= 6:
        # 5-day MA of volume shifted by 1 (exclude current bar)
        vol_ma5 = sum(volumes[-6:-1]) / 5
        if vol_ma5 > 0:
            volume_ratio = round(volumes[-1] / vol_ma5, 2)

    # ── MACD (12, 26, 9) ─────────────────────────────────────────────
    macd_dif, macd_dea, macd_bar = None, None, None
    if len(closes) >= 26:
        ema12 = _ema_series(closes, 12)
        ema26 = _ema_series(closes, 26)
        dif_series = [a - b for a, b in zip(ema12, ema26)]
        dea_series = _ema_series(dif_series, 9)
        macd_dif = round(dif_series[-1], 4)
        macd_dea = round(dea_series[-1], 4)
        macd_bar = round(2 * (dif_series[-1] - dea_series[-1]), 4)

    # ── RSI (Wilder, 14) + direction ─────────────────────────────────
    # Direction needs one extra close: 15 closes give a single RSI value,
    # 16 give the prior bar's value to compare against.
    rsi_series = _rsi_series(closes, 14)
    rsi14 = round(rsi_series[-1], 2) if rsi_series else None
    rsi14_prev = round(rsi_series[-2], 2) if len(rsi_series) >= 2 else None
    rsi14_change: float | None = None
    rsi_direction: Literal["rising", "falling", "flat", "unknown"] = "unknown"
    if rsi14 is not None and rsi14_prev is not None:
        rsi14_change = round(rsi14 - rsi14_prev, 2)
        if rsi14_change > _RSI_FLAT_BAND:
            rsi_direction = "rising"
        elif rsi14_change < -_RSI_FLAT_BAND:
            rsi_direction = "falling"
        else:
            rsi_direction = "flat"

    # ── ATR (Wilder, 14) ─────────────────────────────────────────────
    atr14, atr_pct = None, None
    if len(closes) >= 15:
        tr_vals = _true_range(highs, lows, closes)
        atr_val = _wilder_smooth(tr_vals, 14)
        if atr_val is not None and last_close > 0:
            atr14 = round(atr_val, 4)
            atr_pct = round(atr_val / last_close * 100, 2)

    # ── Stochastic Oscillator (14, 3) ─────────────────────────────────
    stoch_k, stoch_d = _stochastic(highs, lows, closes, 14, 3)

    # ── Williams %R (14) ──────────────────────────────────────────────
    williams_r = _williams_r(highs, lows, closes, 14)

    # ── CCI (20) ───────────────────────────────────────────────────────
    cci20 = _cci(highs, lows, closes, 20)

    # ── ADX / DMI (14, Wilder) ────────────────────────────────────────
    adx14, plus_di14, minus_di14 = _adx(highs, lows, closes, 14)

    # ── OBV (cumulative) ──────────────────────────────────────────────
    obv = _obv(closes, volumes)

    # ── Bollinger Bands (20, 2) ───────────────────────────────────────
    bb_upper, bb_lower, bb_pct_b, bb_bandwidth = None, None, None, None
    bb_result = _bollinger_bands(closes, 20, 2.0)
    if bb_result is not None:
        bb_upper_val, bb_lower_val = bb_result
        bb_upper = _r4(bb_upper_val)
        bb_lower = _r4(bb_lower_val)
        middle = (bb_upper_val + bb_lower_val) / 2
        bandwidth = bb_upper_val - bb_lower_val
        bb_bandwidth = round(bandwidth / middle * 100, 4) if middle != 0 else 0.0
        bb_pct_b = round((last_close - bb_lower_val) / bandwidth, 4) if bandwidth > 0 else None

    # ── Support / Resistance (classified vs the last bar close) ──────
    support_levels = sorted(
        [round(v, 4) for v in [ma5, ma10, ma20] if v is not None and v < last_close],
        reverse=True,
    )
    recent_highs = sorted(highs[-20:], reverse=True)[:5]
    resistance_levels = sorted(
        [round(h, 2) for h in recent_highs if h > last_close],
    )[:3]

    # ── Live-quote-aware view + staleness ─────────────────────────────
    as_of = bars[-1].date
    support_levels_current: list[float] | None = None
    resistance_levels_current: list[float] | None = None
    indicator_stale: bool | None = None
    stale_reason: str | None = None
    if metadata["split_after_last_bar"]:
        # No completed post-split bar to compare with a current quote.
        reference_price = None
    if reference_price is not None and reference_price > 0:
        ma_candidates = [v for v in (ma5, ma10, ma20) if v is not None]
        recent_lows = sorted(lows[-20:])[:5]
        support_levels_current = sorted(
            {round(v, 4) for v in ma_candidates + recent_lows if v < reference_price},
            reverse=True,
        )[:3]
        resistance_levels_current = sorted(
            {round(v, 4) for v in ma_candidates + recent_highs if v > reference_price},
        )[:3]
        indicator_stale = False
        if reference_time is not None:
            # NYSE trades on US/Eastern dates; a UTC date would flip to
            # "tomorrow" at 8pm ET and false-flag same-evening quotes.
            ref_date = reference_time.astimezone(_EASTERN).date()
            if ref_date > as_of and _has_trading_days_in_gap(as_of, ref_date):
                indicator_stale = True
                stale_reason = (
                    f"bars end {as_of.isoformat()} but quote is from {ref_date.isoformat()};"
                    " MA/support levels exclude the most recent session(s)"
                )

    if cut is not None or metadata["split_after_last_bar"]:
        indicator_stale = True
        stale_reason = "unsafe_split_window" + (f", {stale_reason}" if stale_reason else "")
    if metadata["missing_sessions"]:
        # Averages over a series with a hole are not the published values.
        indicator_stale = True
        gap_reason = "missing_sessions: " + ", ".join(metadata["missing_sessions"])
        stale_reason = gap_reason + (f", {stale_reason}" if stale_reason else "")

    values: dict[str, Any] = {
        "ma5": _r4(ma5),
        "ma10": _r4(ma10),
        "ma20": _r4(ma20),
        "ma50": _r4(ma50),
        "ma60": _r4(ma60),
        "ma200": _r4(ma200),
        "bias_ma5": bias_ma5,
        "bias_ma10": bias_ma10,
        "bias_ma20": bias_ma20,
        "volume_ratio": volume_ratio,
        "macd_dif": macd_dif,
        "macd_dea": macd_dea,
        "macd_bar": macd_bar,
        "rsi14": rsi14,
        "rsi14_prev": rsi14_prev,
        "rsi14_change": rsi14_change,
        "atr14": atr14,
        "atr_pct": atr_pct,
        "stoch_k": stoch_k,
        "stoch_d": stoch_d,
        "williams_r": williams_r,
        "cci20": cci20,
        "adx14": adx14,
        "plus_di14": plus_di14,
        "minus_di14": minus_di14,
        "obv": obv,
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "bb_pct_b": bb_pct_b,
        "bb_bandwidth": bb_bandwidth,
    }
    return TechnicalIndicators(
        price_metadata=metadata,
        reference_bar=bars[-1],
        ma50_fetched_at=min(b.fetched_at for b in bars[-50:]) if ma50 is not None else None,
        as_of=as_of,
        computed_at=datetime.now(UTC),
        last_close=round(last_close, 4),
        reference_price=reference_price,
        reference_time=reference_time if reference_price is not None else None,
        reference_source=reference_source if reference_price is not None else None,
        support_levels_current=support_levels_current,
        resistance_levels_current=resistance_levels_current,
        indicator_stale=indicator_stale,
        stale_reason=stale_reason,
        bias_status=bias_status,
        ma_alignment=ma_alignment,
        trend_status=trend_status,
        rsi_direction=rsi_direction,
        support_levels=support_levels,
        resistance_levels=resistance_levels,
        insufficient_fields=[name for name, value in values.items() if value is None],
        **values,
        insufficient_history=len(bars) < 5,
    )


# ---------------------------------------------------------------------------
# Internal helpers — pure Python, no dependencies
# ---------------------------------------------------------------------------


def _r4(v: float | None) -> float | None:
    """Round to 4 decimals, or None."""
    return round(v, 4) if v is not None else None


def _sma(values: list[float], period: int) -> float | None:
    """Simple moving average of the last *period* values."""
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def _ema_series(values: list[float], span: int) -> list[float]:
    """Compute EMA over the entire series, returning a list of same length.

    Uses the standard ``alpha = 2 / (span + 1)`` multiplier.
    """
    alpha = 2 / (span + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(alpha * v + (1 - alpha) * result[-1])
    return result


def _bias(price: float, ma: float | None) -> float | None:
    """Price deviation from MA, in percent."""
    if ma is not None and ma > 0:
        return round((price - ma) / ma * 100, 2)
    return None


def _rsi_series(closes: list[float], period: int = 14) -> list[float]:
    """RSI series using Wilder smoothing (EMA with alpha = 1/period).

    Returns one unrounded value per bar from ``closes[period:]`` onward
    (empty when there is not enough history), so the caller can read both
    the current RSI (``[-1]``) and the previous bar's (``[-2]``) from a
    single pass. Values are not rounded — the caller rounds for output.
    """
    if len(closes) < period + 1:
        return []

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0) for d in deltas]
    losses = [max(-d, 0) for d in deltas]

    alpha = 1 / period
    avg_gain = gains[0]
    avg_loss = losses[0]
    series = []
    for i in range(1, len(gains)):
        avg_gain = alpha * gains[i] + (1 - alpha) * avg_gain
        avg_loss = alpha * losses[i] + (1 - alpha) * avg_loss
        if i >= period - 1:
            series.append(100.0 if avg_loss == 0 else 100 - (100 / (1 + avg_gain / avg_loss)))
    return series


def _true_range(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    """Compute True Range series (length = len - 1)."""
    tr = []
    for i in range(1, len(closes)):
        hl = highs[i] - lows[i]
        hc = abs(highs[i] - closes[i - 1])
        lc = abs(lows[i] - closes[i - 1])
        tr.append(max(hl, hc, lc))
    return tr


def _wilder_smooth_series(values: list[float], period: int) -> list[float]:
    """Wilder smoothing (EMA with alpha = 1/period) over the full series."""
    alpha = 1 / period
    result = [values[0]]
    for v in values[1:]:
        result.append(alpha * v + (1 - alpha) * result[-1])
    return result


def _wilder_smooth(values: list[float], period: int) -> float | None:
    """Wilder smoothing (EMA with alpha = 1/period), returns last value."""
    if len(values) < period:
        return None
    return _wilder_smooth_series(values, period)[-1]


def _stochastic(
    highs: list[float], lows: list[float], closes: list[float], period: int, d_period: int
) -> tuple[float | None, float | None]:
    """Fast Stochastic Oscillator: %K raw, %D = *d_period*-SMA of %K."""
    if len(closes) < period:
        return None, None
    k_series = []
    for i in range(period - 1, len(closes)):
        window_high = max(highs[i - period + 1 : i + 1])
        window_low = min(lows[i - period + 1 : i + 1])
        rng = window_high - window_low
        k = 100 * (closes[i] - window_low) / rng if rng > 0 else 50.0
        k_series.append(k)
    stoch_k = round(k_series[-1], 2)
    stoch_d = round(sum(k_series[-d_period:]) / d_period, 2) if len(k_series) >= d_period else None
    return stoch_k, stoch_d


def _williams_r(
    highs: list[float], lows: list[float], closes: list[float], period: int
) -> float | None:
    """Williams %R over the trailing *period* bars — range -100..0."""
    if len(closes) < period:
        return None
    window_high = max(highs[-period:])
    window_low = min(lows[-period:])
    rng = window_high - window_low
    if rng == 0:
        return 0.0
    return round((window_high - closes[-1]) / rng * -100, 2)


def _cci(highs: list[float], lows: list[float], closes: list[float], period: int) -> float | None:
    """Commodity Channel Index over the trailing *period* bars."""
    if len(closes) < period:
        return None
    typical = [(h + lo + c) / 3 for h, lo, c in zip(highs, lows, closes)]
    window = typical[-period:]
    sma_tp = sum(window) / period
    mean_dev = sum(abs(tp - sma_tp) for tp in window) / period
    if mean_dev == 0:
        return 0.0
    return round((typical[-1] - sma_tp) / (0.015 * mean_dev), 2)


def _adx(
    highs: list[float], lows: list[float], closes: list[float], period: int
) -> tuple[float | None, float | None, float | None]:
    """Wilder ADX/+DI/-DI. Needs >= 2*period+1 bars for the smoothing to settle."""
    if len(closes) < 2 * period + 1:
        return None, None, None

    tr = _true_range(highs, lows, closes)
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    for i in range(1, len(highs)):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)

    tr_smooth = _wilder_smooth_series(tr, period)
    plus_dm_smooth = _wilder_smooth_series(plus_dm, period)
    minus_dm_smooth = _wilder_smooth_series(minus_dm, period)

    plus_di_series = [
        100 * pdm / trv if trv > 0 else 0.0 for pdm, trv in zip(plus_dm_smooth, tr_smooth)
    ]
    minus_di_series = [
        100 * mdm / trv if trv > 0 else 0.0 for mdm, trv in zip(minus_dm_smooth, tr_smooth)
    ]
    dx_series = [
        100 * abs(p - m) / (p + m) if (p + m) > 0 else 0.0
        for p, m in zip(plus_di_series, minus_di_series)
    ]

    adx14 = round(_wilder_smooth_series(dx_series, period)[-1], 2)
    return adx14, round(plus_di_series[-1], 2), round(minus_di_series[-1], 2)


def _obv(closes: list[float], volumes: list[int]) -> float | None:
    """On-Balance Volume: cumulative running total over the supplied bars."""
    if len(closes) < 2:
        return None
    total = 0.0
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            total += volumes[i]
        elif closes[i] < closes[i - 1]:
            total -= volumes[i]
    return round(total, 2)


def _bollinger_bands(
    closes: list[float], period: int = 20, num_std: float = 2.0
) -> tuple[float, float] | None:
    """Return (upper, lower) Bollinger Bands or None if not enough data."""
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    variance = sum((x - mean) ** 2 for x in window) / period
    std = variance**0.5
    return mean + num_std * std, mean - num_std * std
