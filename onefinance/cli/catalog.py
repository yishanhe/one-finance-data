"""Offline discovery for the same detectors used by the technical scanner."""

from difflib import get_close_matches
from typing import Any

from onefinance.core.errors import InvalidArgumentError
from onefinance.indicators.confluence import CONFLUENCE
from onefinance.indicators.events import EARNINGS
from onefinance.indicators.scanner import CATEGORIES, DAILY_ONLY, PATTERN_NAMES

RULES = {
    "vcp": (
        "Volatility contraction pattern. Confirm successively shallower pullbacks with "
        "rising lows. By default require at least two legs and a final depth of at most "
        "10%."
    ),
    "flat-base": "Find 25–50 bars with overlapping halves and depth at most 15%.",
    "bull-flag": "After a gain of at least 25%, look for a 5–25 bar flag retracing at most half.",
    "bear-flag": (
        "After a loss of at least 25%, look for a 5–25 bar flag recovering at most half."
    ),
    "high-tight-flag": (
        "Look for a doubling in 20–40 bars followed by a 5–20 bar flag at most 25% deep."
    ),
    "cup-with-handle": (
        "Find rims within 5% over 29+ bars, a 12-35% deep bowl with a broad centred "
        "trough, and a handle pullback of at most a third of the cup depth (12% max)."
    ),
    "triangle": "Check for converging swing highs and lows.",
    "rising-wedge": "Look for rising boundaries that converge as the range narrows.",
    "falling-wedge": "Look for falling boundaries that converge as the range narrows.",
    "breakout": "Track a close above the prior 20-bar high, its first retest and any failure.",
    "trendline-breakout": "Check for a break of a trendline drawn from confirmed swings.",
    "three-weeks-tight": "Both changes across three completed weekly closes are within 1.5%.",
    "tight-closes": "The last five closes span at most 2% of the lowest close.",
    "ascending-base": "Three 5–20% pullbacks form higher highs and higher lows.",
    "base-on-base": "Look for a second consolidation above a prior base.",
    "buyable-gap-up": "Check the size, volume and intraday hold of a gap higher.",
    "climax-top": (
        "Check for accelerating gains with a new high and at least twice normal range and volume."
    ),
    "late-stage-failure": "Look for a failed breakout following a sustained advance.",
    "distribution-cluster": "At least three of ten bars fall 0.2% or more on increasing volume.",
    "price-channel": "Fit parallel boundaries to confirmed swing highs and lows.",
    "channel-breakout": "Check the latest close against previously confirmed channel boundaries.",
    "rectangle": "Look for repeated tests of nearly horizontal support and resistance.",
    "volume-climax": "Volume reaches at least three times the preceding 20-bar mean.",
    "obv-divergence": "Compare price swings with on-balance volume at the same points.",
    "support-bounce": "Look for a test of support with a recovery above it.",
    "resistance-rejection": "Look for a test of resistance with a close back below it.",
    "sr-flip": "Check whether former support or resistance reverses role on a retest.",
    "breakdown": "Track a downside break of support.",
    "breakdown-retest": "Check for a return to broken support from below.",
    "gap-fill": "Check whether price has traversed an earlier gap.",
    "gap-support": "Look for an earlier gap acting as support on a pullback.",
    "level-hold": (
        "Require at least three consecutive closes strictly on the same side of --level."
    ),
    "engulfing": "Compare opposite candle bodies for a full engulfing reversal.",
    "hammer": "Look for a candle with a long lower wick and body near its high.",
    "shooting-star": "Look for a candle with a long upper wick and body near its low.",
    "morning-star": "Check for a small middle candle between a selloff and a bullish recovery.",
    "evening-star": "Check for a small middle candle between a rally and a bearish reversal.",
    "outside-reversal": (
        "Look for a range extending beyond both prior extremes with a reversal close."
    ),
    "key-reversal": "Look for a new extreme followed by a close in the opposite direction.",
    "island-reversal": "Look for opposing gaps isolating a price range.",
    "rs-lead": "RS ratio at a new high while price remains below its prior high.",
    "rs-divergence": (
        "The benchmark breaks its prior 20-bar low while the ticker holds above its own."
    ),
    "rs-breakdown": "Check for a breakdown in the price-to-benchmark ratio.",
    "bearish-rs-divergence": (
        "The benchmark breaks its prior 20-bar high while the ticker stays below its own."
    ),
    "earnings-gap": "Measure the price gap on the first session opening after the report.",
    "earnings-power-gap": (
        "Combine a report-driven gap with volume and earnings surprise evidence."
    ),
    "pead": (
        "Measure post-earnings announcement drift against the benchmark after an EPS surprise."
    ),
    "pocket-pivot": (
        "An up close on volume above the prior 10 down-bar maximum, within a 15% "
        "base, above MA50 and near MA10."
    ),
    "momentum-burst": (
        "A gain of at least 4% with range and volume at least 1.5 times prior 20-bar means."
    ),
    "52-week-high": "Check for a close above the prior annual high.",
    "gap-and-go": "Look for an opening gap of at least 2% with a strong close on volume.",
    "breakaway-gap": "Check for a volume-backed gap beyond the previous range.",
    "ema-pullback": "Test a rising 10 or 21 EMA and close back above it.",
    "ma50-bounce": "Test the 50-bar moving average and rebound above it.",
    "ma-reclaim": (
        "A close recovering the EMA21, MA50 or MA200 from at/below it the prior session."
    ),
    "volume-dry-up": (
        "Price declines over five bars while average volume falls below 75% of the "
        "preceding 20-bar mean."
    ),
    "first-pullback": "The first breakout retest occurs on less volume than the trigger.",
    "nr4": "The high-low range is strictly smaller than each of the previous three ranges.",
    "nr7": "The high-low range is strictly smaller than each of the previous six ranges.",
    "inside-day": "Compare the latest daily range with the previous day's range for containment.",
    "inside-week": "Compare the last two complete weekly ranges for containment.",
    "bb-squeeze": (
        "Bollinger bandwidth ranks at or below the tenth percentile over 126 prior observations."
    ),
    "ttm-squeeze": "Bollinger bands lie inside a channel of EMA20 plus or minus 1.5 ATR20.",
    "atr-contraction": "Compare short-term ATR5 with the slower ATR20 for compression.",
    "volatility-expansion": (
        "After ATR5/ATR20 at most 0.8, true range reaches 1.5 times prior ATR20."
    ),
    "swing-structure": "Classify confirmed swing highs and lows as rising, falling or mixed.",
    "anchored-vwap": "Compare price with volume-weighted average price since a chosen anchor.",
    "power-trend": "Check sustained moving-average alignment and price strength.",
    "ma-cross": "Inspect moving averages for a bullish or bearish crossover.",
    "undercut-rally": "Track a break below a prior low and a possible reclaim.",
    "double-bottom": (
        "Look for two troughs within 5% over 10-65 bars with a rebound of at least "
        "10% between them, and track the neckline."
    ),
    "double-top": (
        "Look for two peaks within 5% over 10-65 bars with a pullback of at least "
        "10% between them, and track the neckline."
    ),
    "spring": "Look for a brief drop through range support followed by a recovery.",
    "upthrust": "Look for a brief push above range resistance followed by rejection.",
    "bull-trap": "Check for a failed upside range break.",
    "bear-trap": "Check for a failed downside range break.",
    "failed-breakdown": "Look for a breakdown followed by a recovery above lost support.",
    "exhaustion-hammer": (
        "After a five-bar fall of at least 5%, look for a long lower wick and elevated volume."
    ),
    "triple-top": "Compare three swing highs for repeated resistance.",
    "triple-bottom": "Compare three swing lows for repeated support.",
    "head-and-shoulders": "Check three peaks for a higher central head and a neckline.",
    "rsi-divergence": "Compare successive price swings with RSI at the swing dates.",
    "macd-divergence": "Compare successive price swings with MACD at the swing dates.",
    "trend-alignment": (
        "Daily and weekly closes, SMA10 and SMA30 have the same directional ordering."
    ),
    "trend-conflict": (
        "Daily and weekly closes, SMA10 and SMA30 have opposite directional orderings."
    ),
    "weekly-base-daily-breakout": (
        "A daily close crosses the pivot of a completed weekly flat base."
    ),
    "weekly-uptrend-daily-pullback": (
        "In a weekly uptrend a lower daily close holds above a tested SMA20."
    ),
    "multi-timeframe-compression": (
        "On both scales the last five ranges average at most 75% of the prior 15-bar mean."
    ),
    "multi-timeframe-rs": (
        "Relative changes over 20 days and 13 weeks have the same nonzero sign."
    ),
    "support-confluence": "Nearest daily and weekly confirmed support levels agree within 1%.",
    "resistance-confluence": (
        "Nearest daily and weekly confirmed resistance levels agree within 1%."
    ),
}


def catalog(args: list[str], category: str | None, timeframe: str | None) -> dict[str, Any]:
    if category is not None and category not in CATEGORIES:
        raise InvalidArgumentError("Choose --category from " + ", ".join(CATEGORIES))
    if timeframe not in (None, "daily", "weekly", "both"):
        raise InvalidArgumentError("Choose --timeframe daily, weekly or both.")
    rows = []
    for name in sorted(RULES):
        categories = [key for key, names in CATEGORIES.items() if name in names]
        frames = (
            ["both"]
            if name in CONFLUENCE
            else ["daily"]
            if name in DAILY_ONLY
            else ["daily", "weekly"]
        )
        if (category and category not in categories) or (timeframe and timeframe not in frames):
            continue
        requires = (
            ["--earnings-session"]
            if name in EARNINGS
            else ["--level"]
            if name == "level-hold"
            else []
        )
        rows.append(
            dict(
                name=name,
                categories=categories,
                timeframes=frames,
                requires=requires,
                scan_supported=name in PATTERN_NAMES and name != "inside-week",
            )
        )
    if args == ["list"]:
        return dict(count=len(rows), patterns=rows)
    if len(args) != 2 or args[0] != "describe" or category or timeframe:
        raise InvalidArgumentError(
            "Use patterns list [--category NAME] [--timeframe FRAME] or patterns describe NAME."
        )
    name = args[1].lower()
    if name not in RULES:
        matches = get_close_matches(name, RULES, n=1)
        hint = f"Did you mean {matches[0]}?" if matches else "Try patterns list."
        raise InvalidArgumentError("Unknown pattern. " + hint)
    row = next(r for r in rows if r["name"] == name)
    example = f"ofclient patterns NVDA --include {name}"
    if name in EARNINGS:
        example += " --earnings-session 2026-11-02"
    if name == "level-hold":
        example += " --level 100"
    if name == "vcp":
        row.update(
            defaults=dict(
                pivot_width=3, pivot_basis="last", min_contractions=2, max_final_depth_pct=10
            ),
            states=dict(
                contracting="Qualifying legs are intact.",
                broken_out="Close above the pivot from confirmation onward.",
                invalidated="Price fell below the last leg low.",
                no_pattern="Contraction criteria not met.",
                insufficient_data="Not enough usable history.",
            ),
        )
    return dict(
        **row, description=RULES[name], example=example, result_path="data.patterns." + name
    )
