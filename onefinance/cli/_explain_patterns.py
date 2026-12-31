"""Rule-check explainers for threshold, event, level, candle, multi-TF and swing detectors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

Row = dict[str, Any]
Explainer = Callable[[Row, Row], tuple[list[Row], Row]]


def _check(name: str, passed: bool | None, actual: Any, threshold: Any = None) -> Row:
    return dict(name=name, passed=passed, actual=actual, threshold=threshold)


def _pct(value: float | None) -> str | None:
    return None if value is None else f"{value:.1f}%"


def _insufficient(result: Row) -> tuple[list[Row], Row]:
    return [], dict(
        required_bars=result.get("required_bars"),
        required_weeks=result.get("required_weeks"),
        required_prior_weeks=result.get("required_prior_weeks"),
        reason=result.get("reason"),
    )


def _first_pullback(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    retest = result.get("retest")
    ratio = result.get("volume_to_breakout")
    retest_today = bool(retest and retest.get("date") == result.get("date")) or ratio is not None
    checks = [
        _check(
            "Breakout retest today",
            retest_today,
            retest.get("date") if retest else "no retest",
            "first retest on latest bar",
        ),
        _check(
            "Lower volume than breakout",
            None if ratio is None else ratio < 1,
            f"{ratio:.2f}x" if ratio is not None else "not reached",
            "< 1.0x breakout volume",
        ),
    ]
    return checks, dict(pivot_price=result.get("pivot_price"), breakout=result.get("breakout"))


def _power_trend(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    close, ema21, ma50 = result["close"], result["ema21"], result["ma50"]
    checks = [
        _check("Close above EMA21", close > ema21, f"{close:.2f} vs {ema21:.2f}", "close > EMA21"),
        _check("EMA21 above MA50", ema21 > ma50, f"{ema21:.2f} vs {ma50:.2f}", "EMA21 > MA50"),
        _check(
            "MA50 rising (5 bars)",
            bool(result["ma50_rising"]),
            "rising" if result["ma50_rising"] else "not rising",
            "MA50 > MA50 5 bars ago",
        ),
    ]
    return checks, dict(sessions=result.get("sessions"))


def _ma_cross(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    ma50, ma200, prev = result["ma50"], result["ma200"], result["previous_spread"]
    crossed = (prev <= 0 and ma50 > ma200) or (prev >= 0 and ma50 < ma200)
    spread = ma50 - ma200
    checks = [
        _check(
            "MA50/MA200 crossover",
            crossed,
            f"spread {spread:+.2f} (prior {prev:+.2f})",
            "MA50 crosses MA200 on latest bar",
        )
    ]
    return checks, dict(ma50=ma50, ma200=ma200)


def _bb_squeeze(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    pct = result["percentile"]
    checks = [_check("Bandwidth percentile", pct <= 10, _pct(pct), "<= 10% over prior 126 bars")]
    return checks, dict(bandwidth_pct=result.get("bandwidth_pct"))


def _ttm_squeeze(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    bb_u, bb_l = result["bb_upper"], result["bb_lower"]
    kc_u, kc_l = result["kc_upper"], result["kc_lower"]
    checks = [
        _check("Upper BB inside Keltner", bb_u < kc_u, f"{bb_u:.2f} vs {kc_u:.2f}", "BB < KC"),
        _check("Lower BB inside Keltner", bb_l > kc_l, f"{bb_l:.2f} vs {kc_l:.2f}", "BB > KC"),
    ]
    return checks, {}


def _atr_contraction(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    ratio = result["ratio"]
    checks = [_check("ATR5/ATR20 ratio", ratio <= 0.8, f"{ratio:.2f}", "<= 0.80")]
    return checks, dict(atr5=result.get("atr5"), atr20=result.get("atr20"))


def _volatility_expansion(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    prior_ratio = result["prior_atr_ratio"]
    tr_ratio = result["true_range_to_prior_atr"]
    checks = [
        _check("Prior ATR compression", prior_ratio <= 0.8, f"{prior_ratio:.2f}", "<= 0.80"),
        _check("True range expansion", tr_ratio >= 1.5, f"{tr_ratio:.2f}x", ">= 1.5x prior ATR20"),
    ]
    return checks, {}


def _momentum_burst(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check("Daily gain", result["gain_pct"] >= 4, _pct(result["gain_pct"]), ">= 4%"),
        _check(
            "Range expansion",
            result["range_to_prior_20"] >= 1.5,
            f"{result['range_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
        _check(
            "Volume expansion",
            result["volume_to_prior_20"] >= 1.5,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
    ]
    return checks, dict(close_location_pct=result.get("close_location_pct"))


def _high_52w(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    close, prior, dist = result["close"], result["prior_high"], result["distance_pct"]
    checks = [
        _check(
            "Close above 52-week high",
            close > prior,
            f"{close:.2f} vs {prior:.2f} ({dist:+.1f}%)",
            "close > prior annual high",
        )
    ]
    return checks, dict(high_date=result.get("high_date"))


def _gap_and_go(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    loc = result.get("close_location_pct")
    checks = [
        _check("Opening gap", result["gap_pct"] >= 2, _pct(result["gap_pct"]), ">= 2%"),
        _check(
            "Close above open",
            result["close"] > result["open"],
            f"{result['close']:.2f} vs {result['open']:.2f}",
            "close > open",
        ),
        _check("Close near high", None if loc is None else loc >= 75, _pct(loc), ">= 75%"),
        _check(
            "Volume expansion",
            result["volume_to_prior_20"] >= 1.5,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
    ]
    return checks, {}


def _breakaway_gap(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "Prior 20-bar range depth",
            result["prior_depth_pct"] <= 15,
            _pct(result["prior_depth_pct"]),
            "<= 15%",
        ),
        _check(
            "Low clears prior high",
            result["low"] > result["prior_high"],
            f"{result['low']:.2f} vs {result['prior_high']:.2f}",
            "low > prior 20-bar high",
        ),
        _check(
            "Volume expansion",
            result["volume_to_prior_20"] >= 1.5,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
    ]
    return checks, dict(gap_pct=result.get("gap_pct"))


def _volume_climax(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    vol = result["volume_to_prior_20"]
    checks = [_check("Volume surge", vol >= 3, f"{vol:.2f}x", ">= 3.0x prior 20-bar mean")]
    return checks, dict(change_pct=result.get("change_pct"))


def _distribution_cluster(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    count = result["count"]
    checks = [
        _check(
            "Distribution days (10 bars)",
            count >= 3,
            count,
            ">= 3 days (close <= -0.2% on higher volume)",
        )
    ]
    return checks, dict(dates=result.get("dates"))


def _climax_top(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    g20, g5, p5 = result["gain_20_pct"], result["gain_5_pct"], result["prior_5_pct"]
    high, prior_high = result["high"], result["prior_20_high"]
    checks = [
        _check("20-bar advance", g20 >= 25, _pct(g20), ">= 25%"),
        _check("5-bar advance", g5 >= 10, _pct(g5), ">= 10%"),
        _check(
            "Accelerating 5-bar gain",
            g5 > p5,
            f"{_pct(g5)} vs prior {_pct(p5)}",
            "last 5d > prior 5d",
        ),
        _check(
            "Volume surge",
            result["volume_to_prior_20"] >= 2,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 2.0x prior 20-bar mean",
        ),
        _check(
            "Range expansion",
            result["range_ratio"] >= 2,
            f"{result['range_ratio']:.2f}x",
            ">= 2.0x prior 20-bar mean",
        ),
        _check(
            "New 20-bar high",
            high > prior_high,
            f"{high:.2f} vs {prior_high:.2f}",
            "high > prior 20-bar high",
        ),
    ]
    return checks, {}


def _buyable_gap_up(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        gaps = d.get("gaps_over_5pct", 0)
        max_vol = d.get("max_gap_volume_ratio")
        checks = [
            _check(
                "Opening gap (21 bars)",
                gaps > 0,
                f"max {_pct(d.get('max_gap_pct'))} ({gaps} >= 5%)",
                ">= 5%",
            ),
            _check(
                "Volume expansion on gap",
                None if not gaps or max_vol is None else max_vol >= 1.5,
                f"{max_vol:.2f}x" if max_vol is not None else "not reached",
                ">= 1.5x prior 20-bar mean",
            ),
        ]
        return checks, dict(bars_checked=d.get("bars_checked"))
    checks = [
        _check("Opening gap", result["gap_pct"] >= 5, _pct(result["gap_pct"]), ">= 5%"),
        _check(
            "Volume expansion",
            result["volume_to_prior_20"] >= 1.5,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
        _check(
            "Holds gap-day low",
            result["state"] != "invalidated",
            f"undercut on {result['undercut_on']}" if result.get("undercut_on") else "held",
            f"low >= {result['low']:.2f}",
        ),
    ]
    return checks, dict(date=result.get("date"))


def _late_stage_failure(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        checks = [
            _check(
                "Failed breakout today",
                False,
                f"breakout state {d.get('breakout_state')}",
                "failed_breakout on latest bar",
            ),
            _check("Prior 50-bar advance", None, "not reached", ">= 30%"),
            _check("Close below SMA50", None, "not reached", "close < SMA50"),
        ]
        return checks, dict(failure_date=d.get("failure_date"))
    close = result["failure"]["close"]
    sma50 = result["sma50"]
    checks = [
        _check("Failed breakout today", True, result["failure"]["date"], "failed on latest bar"),
        _check(
            "Prior 50-bar advance",
            result["advance_pct"] >= 30,
            _pct(result["advance_pct"]),
            ">= 30%",
        ),
        _check("Close below SMA50", close < sma50, f"{close:.2f} vs {sma50:.2f}", "close < SMA50"),
    ]
    return checks, dict(pivot=result.get("pivot"), breakout=result.get("breakout"))


def _rs_divergence(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "Benchmark breaks 20-bar low",
            result["benchmark_low"] < result["benchmark_prior_low"],
            f"{result['benchmark_low']:.2f} vs {result['benchmark_prior_low']:.2f}",
            "benchmark low < prior 20-bar low",
        ),
        _check(
            "Ticker holds above 20-bar low",
            result["low"] > result["prior_low"],
            f"{result['low']:.2f} vs {result['prior_low']:.2f}",
            "low > prior 20-bar low",
        ),
    ]
    return checks, {}


def _rs_breakdown(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "RS ratio at new low",
            result["ratio"] < result["previous_ratio_low"],
            f"{result['ratio']:.4f} vs prior low {result['previous_ratio_low']:.4f}",
            "ratio < prior 252-bar low",
        ),
        _check(
            "Price not at new low",
            result["low"] > result["previous_price_low"],
            f"{result['low']:.2f} vs prior low {result['previous_price_low']:.2f}",
            "low > prior 252-bar low",
        ),
    ]
    return checks, dict(ratio=result.get("ratio"))


def _bearish_rs_divergence(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "Benchmark breaks 20-bar high",
            result["benchmark_high"] > result["benchmark_prior_high"],
            f"{result['benchmark_high']:.2f} vs {result['benchmark_prior_high']:.2f}",
            "benchmark high > prior 20-bar high",
        ),
        _check(
            "Ticker stays below 20-bar high",
            result["high"] < result["prior_high"],
            f"{result['high']:.2f} vs {result['prior_high']:.2f}",
            "high < prior 20-bar high",
        ),
    ]
    return checks, {}


def _level_hold(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    close, level, sessions = result["close"], result["level"], result["sessions"]
    checks = [
        _check(
            "Close away from level",
            close != level,
            f"{close:.2f} vs {level:.2f}",
            "close strictly above or below level",
        ),
        _check(
            "Consecutive sessions on same side",
            sessions >= 3,
            sessions,
            ">= 3 sessions",
        ),
    ]
    return checks, dict(level=level)


def _horizontal(result: Row, params: Row, name: str) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    flip = name == "sr-flip"
    if d is not None:
        checked = d.get("levels_checked", 0)
        failed_test = d.get("failed_test", 0)
        tested_ok = checked - failed_test
        nearest = d.get("nearest_level")
        dist = d.get("nearest_distance_pct")
        actual = f"{checked} level(s)"
        if nearest is not None:
            actual += f", nearest {nearest:.2f} ({_pct(dist)})"
        checks = [
            _check(
                "Candidate level exists", checked > 0, actual, "confirmed pivot zone or --level"
            ),
            _check(
                "Retest and hold/reject",
                None if not checked else tested_ok > 0,
                f"{tested_ok} of {checked} passed" if checked else "not reached",
                "test within 1% and close back on active side",
            ),
        ]
        if flip:
            checks.append(
                _check(
                    "Prior role-reversal crossover",
                    None if not tested_ok else False,
                    f"{d.get('failed_cross', 0)} retest(s) lacked prior cross"
                    if tested_ok
                    else "not reached",
                    "role reversal within 20 bars",
                )
            )
        return checks, {}
    support = result["state"] == "held_support"
    lvl, prev, close = result["level"], result["previous_close"], result["close"]
    if support:
        checks = [
            _check(
                "Prior close on active side",
                prev > lvl,
                f"{prev:.2f} vs {lvl:.2f}",
                "prior close > level",
            ),
            _check(
                "Tested within 1% of level",
                result["low"] <= lvl * 1.01,
                f"low {result['low']:.2f} vs {lvl * 1.01:.2f}",
                "low <= 1.01x level",
            ),
            _check(
                "Closed back on active side",
                close > lvl,
                f"{close:.2f} vs {lvl:.2f}",
                "close > level",
            ),
        ]
    else:
        checks = [
            _check(
                "Prior close on active side",
                prev < lvl,
                f"{prev:.2f} vs {lvl:.2f}",
                "prior close < level",
            ),
            _check(
                "Tested within 1% of level",
                result["high"] >= lvl * 0.99,
                f"high {result['high']:.2f} vs {lvl * 0.99:.2f}",
                "high >= 0.99x level",
            ),
            _check(
                "Closed back on active side",
                close < lvl,
                f"{close:.2f} vs {lvl:.2f}",
                "close < level",
            ),
        ]
    if flip:
        checks.append(
            _check(
                "Prior role-reversal crossover",
                True,
                result.get("crossed_on"),
                "role reversal within 20 bars",
            )
        )
    return checks, dict(level=lvl, touches=result.get("touches"))


def _breakdown(result: Row, params: Row, retest: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if retest:
        if d is not None:
            active = bool(d.get("active_breakdown"))
            level = d.get("breakdown_level")
            if not active:
                second_actual = "not reached"
            elif d.get("retest_date"):
                second_actual = f"already retested on {d['retest_date']}"
            else:
                second_actual = f"high {d['high']:.2f} vs level {level:.2f}"
            checks = [
                _check(
                    "Active breakdown",
                    active,
                    f"{d.get('breakdown_state')} at {level:.2f}"
                    if active and level is not None
                    else "none active",
                    "prior breakdown within 20 bars",
                ),
                _check(
                    "First retest today",
                    None if not active else False,
                    second_actual,
                    "high >= level on latest bar",
                ),
            ]
            return checks, {}
        checks = [
            _check(
                "Active breakdown",
                True,
                f"level {result['level']:.2f} on {result['breakdown_date']}",
                "prior breakdown within 20 bars",
            ),
            _check(
                "First retest today",
                True,
                result.get("retest_date"),
                "high >= level on latest bar",
            ),
        ]
        return checks, dict(level=result.get("level"))
    if d is not None:
        checks = [
            _check(
                "Close below support",
                False,
                f"{d['close']:.2f} vs {d['support']:.2f} ({d['from_support_pct']:+.1f}%)",
                "close < support",
            )
        ]
        return checks, dict(support=d.get("support"))
    checks = [
        _check(
            "Close below support",
            True,
            f"{result['breakdown_close']:.2f} vs {result['level']:.2f}",
            "close < support",
        ),
        _check(
            "Breakdown still active",
            result["state"] != "invalidated",
            f"recovered {result['recovered_on']}"
            if result.get("recovered_on")
            else result["state"],
            "close stays below support",
        ),
    ]
    return checks, dict(level=result.get("level"), breakdown_date=result.get("breakdown_date"))


def _gap_level(result: Row, params: Row, support: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    label = "Open upward gap exists" if support else "Open prior gap exists"
    action = "Pulled into gap and closed above" if support else "Price enters or fills gap"
    need_gap = "unfilled prior upward gap" if support else "unfilled prior gap"
    need_action = "low inside gap and close above top" if support else "price overlaps gap"
    d = result.get("diagnostics")
    if d is not None:
        count = d.get("up_gaps", 0) if support else d.get("open_gaps", 0)
        nearest = d.get("nearest_gap")
        gap_desc = (
            f"nearest {nearest['direction']} {nearest['lower']:.2f}-{nearest['upper']:.2f}"
            if nearest
            else "none"
        )
        checks = [
            _check(label, count > 0, f"{count} gap(s); {gap_desc}", need_gap),
            _check(
                action,
                None if not count else False,
                "not reached"
                if not count
                else f"range {d['low']:.2f}-{d['high']:.2f}, close {d['close']:.2f} vs {gap_desc}",
                need_action,
            ),
        ]
        return checks, {}
    checks = [
        _check(label, True, f"{len(result['events'])} matching gap(s)", need_gap),
        _check(action, True, result["state"], need_action),
    ]
    return checks, dict(close=result.get("close"))


def _pin_bar(result: Row, params: Row, hammer: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    c = (result.get("diagnostics") or {}).get("candle") or result["candles"][-1]
    body = c["body_ratio"]
    long_wick = c["lower_ratio"] if hammer else c["upper_ratio"]
    short_wick = c["upper_ratio"] if hammer else c["lower_ratio"]
    long_label = "Long lower wick" if hammer else "Long upper wick"
    short_label = "Short upper wick" if hammer else "Short lower wick"
    checks = [
        _check(
            "Small real body",
            None if body is None else 0 < body <= 0.3,
            _pct(body * 100) if body is not None else "flat bar",
            "0% < body <= 30% of range",
        ),
        _check(
            long_label,
            None if body is None or long_wick is None else long_wick >= 2 * body,
            f"{long_wick:.2f} vs 2x body {2 * body:.2f}"
            if body is not None and long_wick is not None
            else None,
            "wick >= 2x body",
        ),
        _check(
            short_label,
            None if short_wick is None else short_wick <= 0.1,
            _pct(short_wick * 100) if short_wick is not None else None,
            "<= 10% of range",
        ),
    ]
    return checks, dict(date=c.get("date"))


def _star(result: Row, params: Row, morning: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    first, middle, third = (result.get("diagnostics") or {}).get("candles") or result["candles"]
    sign = 1 if morning else -1
    size = sign * (first["open"] - first["close"])
    span = first["high"] - first["low"]
    strong = size > 0 and size >= 0.5 * span
    mid_body = abs(middle["open"] - middle["close"])
    midpoint = (first["open"] + first["close"]) / 2
    mid_beyond = (
        None
        if size <= 0
        else max(sign * middle["open"], sign * middle["close"]) <= sign * first["close"]
    )
    third_ok = (
        sign * (third["close"] - third["open"]) > 0 and sign * (third["close"] - midpoint) > 0
    )
    checks = [
        _check(
            "First candle strong directional body",
            strong,
            f"body {size:.2f} of range {span:.2f}",
            "down body >= 50%" if morning else "up body >= 50%",
        ),
        _check(
            "Small middle body",
            None if size <= 0 else mid_body <= size / 3,
            f"{mid_body:.2f} vs limit {size / 3:.2f}" if size > 0 else "not reached",
            "<= 1/3 of first body",
        ),
        _check(
            "Middle body beyond first close",
            mid_beyond,
            f"mid [{middle['open']:.2f}, {middle['close']:.2f}] vs {first['close']:.2f}"
            if size > 0
            else "not reached",
            "at or below first close" if morning else "at or above first close",
        ),
        _check(
            "Third candle reverses past midpoint",
            third_ok,
            f"open {third['open']:.2f}, close {third['close']:.2f} vs midpoint {midpoint:.2f}",
            "up close > midpoint" if morning else "down close < midpoint",
        ),
    ]
    return checks, {}


def _engulfing(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    prev, curr = (result.get("diagnostics") or {}).get("candles") or result["candles"]
    prev_body = prev["close"] - prev["open"]
    curr_body = curr["close"] - curr["open"]
    opposite = prev_body * curr_body < 0
    bull = curr["open"] <= prev["close"] < prev["open"] <= curr["close"] and curr_body > -prev_body
    bear = curr["close"] <= prev["open"] < prev["close"] <= curr["open"] and -curr_body > prev_body
    checks = [
        _check(
            "Opposite candle bodies",
            opposite,
            f"prior {prev_body:+.2f}, current {curr_body:+.2f}",
            "opposite signs",
        ),
        _check(
            "Current body engulfs prior",
            None if not opposite else (bull or bear),
            f"[{curr['open']:.2f}, {curr['close']:.2f}] vs "
            f"[{prev['open']:.2f}, {prev['close']:.2f}]"
            if opposite
            else "not reached",
            "strictly larger body covering prior body",
        ),
    ]
    return checks, {}


def _outside_reversal(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    prev, curr = (result.get("diagnostics") or {}).get("candles") or result["candles"]
    outside = curr["low"] < prev["low"] and curr["high"] > prev["high"]
    beyond = curr["close"] > prev["high"] or curr["close"] < prev["low"]
    checks = [
        _check(
            "Outside prior range",
            outside,
            f"[{curr['low']:.2f}, {curr['high']:.2f}] vs [{prev['low']:.2f}, {prev['high']:.2f}]",
            "lower low and higher high",
        ),
        _check(
            "Reversal close beyond prior range",
            None if not outside else beyond,
            f"close {curr['close']:.2f}" if outside else "not reached",
            "close > prior high or < prior low",
        ),
    ]
    return checks, {}


def _key_reversal(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        c = result["candles"][-1]
        prev = result["previous_close"]
        if result["state"] == "bullish":
            checks = [
                _check(
                    "New 20-bar low",
                    c["low"] < result["prior_20_low"],
                    f"{c['low']:.2f} vs {result['prior_20_low']:.2f}",
                    "low < prior 20-bar low",
                ),
                _check(
                    "Reversal close above prior close",
                    c["close"] > prev,
                    f"{c['close']:.2f} vs {prev:.2f}",
                    "close > prior close",
                ),
            ]
        else:
            checks = [
                _check(
                    "New 20-bar high",
                    c["high"] > result["prior_20_high"],
                    f"{c['high']:.2f} vs {result['prior_20_high']:.2f}",
                    "high > prior 20-bar high",
                ),
                _check(
                    "Reversal close below prior close",
                    c["close"] < prev,
                    f"{c['close']:.2f} vs {prev:.2f}",
                    "close < prior close",
                ),
            ]
        return checks, {}
    c = d["candle"]
    new_low = c["low"] < d["prior_20_low"]
    new_high = c["high"] > d["prior_20_high"]
    new_ext = new_low or new_high
    opp = (
        None
        if not new_ext
        else (new_low and c["close"] > d["previous_close"])
        or (new_high and c["close"] < d["previous_close"])
    )
    checks = [
        _check(
            "New 20-bar extreme",
            new_ext,
            f"range [{c['low']:.2f}, {c['high']:.2f}] vs "
            f"[{d['prior_20_low']:.2f}, {d['prior_20_high']:.2f}]",
            "new 20-bar low or high",
        ),
        _check(
            "Opposite close vs prior close",
            opp,
            f"close {c['close']:.2f} vs prior {d['previous_close']:.2f}"
            if new_ext
            else "not reached",
            "close reverses past prior close",
        ),
    ]
    return checks, {}


def _island_reversal(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        cs = result["candles"]
        checks = [
            _check(
                "Opposing gaps isolate island",
                True,
                f"{len(cs) - 2} bar(s) ({cs[0]['date']}..{cs[-1]['date']})",
                "opposing gaps isolate 1-10 bars",
            )
        ]
        return checks, {}
    gap_today = bool(d.get("gap_today_up") or d.get("gap_today_down"))
    checks = [
        _check(
            "Today opens with isolating gap",
            gap_today,
            "gap up"
            if d.get("gap_today_up")
            else "gap down"
            if d.get("gap_today_down")
            else "none",
            "non-overlapping range vs prior bar",
        ),
        _check(
            "Matching opposite prior gap (1-10 bars)",
            None if not gap_today else False,
            f"none in {d.get('windows_tested')} windows" if gap_today else "not reached",
            "opposite gap isolating 1-10 bars",
        ),
    ]
    return checks, {}


def _earnings_gap(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    gap = result["gap_pct"]
    checks = [_check("Nonzero opening gap", gap != 0, _pct(gap), "gap != 0%")]
    return checks, dict(sessions_since=result.get("sessions_since"))


def _earnings_power_gap(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    ratio = (result.get("reaction") or {}).get("volume_to_prior_20")
    surprise = result["eps_surprise"]
    checks = [
        _check("Positive EPS surprise", surprise > 0, f"{surprise:+.2f}", "> 0"),
        _check("Opening gap", result["gap_pct"] >= 5, _pct(result["gap_pct"]), ">= 5%"),
        _check(
            "Volume expansion",
            None if ratio is None else ratio >= 2,
            f"{ratio:.2f}x" if ratio is not None else "missing volume",
            ">= 2.0x prior 20-bar mean",
        ),
    ]
    return checks, dict(report_date=result.get("report_date"))


def _pead(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    surprise = result["eps_surprise"]
    fwd5 = (result.get("forward_returns_pct") or {}).get("5")
    exc5 = (result.get("excess_returns_pp") or {}).get("5")
    checks = [
        _check("Nonzero EPS surprise", surprise != 0, f"{surprise:+.2f}", "surprise != 0"),
        _check(
            "5-session drift matches surprise",
            None if fwd5 is None or surprise == 0 else surprise * fwd5 > 0,
            _pct(fwd5) if fwd5 is not None else None,
            "same sign as EPS surprise",
        ),
        _check(
            "5-session excess return matches surprise",
            None if exc5 is None or surprise == 0 else surprise * exc5 > 0,
            f"{exc5:+.1f}pp" if exc5 is not None else None,
            "same sign as EPS surprise",
        ),
    ]
    return checks, dict(report_date=result.get("report_date"))


def _trend_pair(result: Row, params: Row, align: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d_tr, w_tr = result["daily"], result["weekly"]
    both = "mixed" not in (d_tr, w_tr)
    checks = [
        _check("Daily trend directional", d_tr != "mixed", d_tr, "up or down"),
        _check("Weekly trend directional", w_tr != "mixed", w_tr, "up or down"),
        _check(
            "Daily and weekly agree" if align else "Daily and weekly oppose",
            None if not both else (d_tr == w_tr if align else d_tr != w_tr),
            f"daily {d_tr}, weekly {w_tr}" if both else "not reached",
            "same trend" if align else "opposite trends",
        ),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _weekly_base_daily_breakout(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    base = result.get("base") or {}
    pivot = base.get("pivot_price")
    cons = base.get("state") == "consolidating"
    prev, close = result["previous_close"], result["close"]
    checks = [
        _check(
            "Weekly flat base consolidating",
            cons,
            base.get("state"),
            "consolidating",
        ),
        _check(
            "Daily close crosses base pivot",
            None if not cons or pivot is None else prev <= pivot < close,
            f"prior {prev:.2f}, close {close:.2f} vs pivot {pivot:.2f}"
            if cons and pivot is not None
            else "not reached",
            "prior close <= pivot < close",
        ),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _weekly_uptrend_daily_pullback(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    prev, close, low, sma20 = (
        result["previous_close"],
        result["close"],
        result["low"],
        result["sma20"],
    )
    checks = [
        _check("Weekly trend up", result["weekly"] == "up", result["weekly"], "up"),
        _check(
            "Daily close lower than prior",
            close < prev,
            f"{close:.2f} vs prior {prev:.2f}",
            "close < prior close",
        ),
        _check(
            "Low tests SMA20, close above",
            low <= sma20 < close,
            f"low {low:.2f}, SMA20 {sma20:.2f}, close {close:.2f}",
            "low <= SMA20 < close",
        ),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _mtf_compression(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "Daily range compression",
            result["daily"] <= 0.75,
            f"{result['daily']:.2f}x",
            "<= 0.75x prior 15-bar mean",
        ),
        _check(
            "Weekly range compression",
            result["weekly"] <= 0.75,
            f"{result['weekly']:.2f}x",
            "<= 0.75x prior 15-week mean",
        ),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _mtf_rs(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    daily_rs, weekly_rs = result["daily"], result["weekly"]
    nonzero = daily_rs != 0 and weekly_rs != 0
    same = (daily_rs > 0 and weekly_rs > 0) or (daily_rs < 0 and weekly_rs < 0)
    checks = [
        _check(
            "Both RS changes nonzero",
            nonzero,
            f"daily {daily_rs:+.2f}%, weekly {weekly_rs:+.2f}%",
            "both != 0%",
        ),
        _check(
            "Daily and weekly RS same sign",
            None if not nonzero else same,
            f"daily {daily_rs:+.2f}%, weekly {weekly_rs:+.2f}%" if nonzero else "not reached",
            "both positive or both negative",
        ),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _confluence_level(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        dp, wp = d.get("daily_pivot"), d.get("weekly_pivot")
        checks = [
            _check(
                "Daily pivot exists",
                dp is not None,
                f"{dp['price']:.2f} ({dp['date']})" if dp else "none",
                "pivot beyond close",
            ),
            _check(
                "Weekly pivot exists",
                wp is not None,
                f"{wp['price']:.2f} ({wp['date']})" if wp else "none",
                "pivot beyond close",
            ),
            _check("Daily and weekly levels agree", None, "not reached", "<= 1%"),
        ]
        return checks, dict(weekly_as_of=result.get("weekly_as_of"))
    dp, wp = result["daily"], result["weekly"]
    dist = result["distance_pct"]
    checks = [
        _check(
            "Daily pivot exists", True, f"{dp['price']:.2f} ({dp['date']})", "pivot beyond close"
        ),
        _check(
            "Weekly pivot exists", True, f"{wp['price']:.2f} ({wp['date']})", "pivot beyond close"
        ),
        _check("Daily and weekly levels agree", dist <= 1, _pct(dist), "<= 1%"),
    ]
    return checks, dict(weekly_as_of=result.get("weekly_as_of"))


def _exhaustion_hammer(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    lower, upper = result.get("lower_wick_pct"), result.get("upper_wick_pct")
    checks = [
        _check(
            "Prior 5-bar decline",
            result["prior_5_pct"] <= -5,
            _pct(result["prior_5_pct"]),
            "<= -5%",
        ),
        _check("Lower wick share", None if lower is None else lower >= 60, _pct(lower), ">= 60%"),
        _check("Upper wick share", None if upper is None else upper <= 15, _pct(upper), "<= 15%"),
        _check(
            "Volume expansion",
            result["volume_to_prior_20"] >= 1.5,
            f"{result['volume_to_prior_20']:.2f}x",
            ">= 1.5x prior 20-bar mean",
        ),
    ]
    return checks, {}


def _range_reversal(result: Row, params: Row, spring: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    close, lo, hi = result["close"], result["prior_low"], result["prior_high"]
    loc = result.get("close_location")
    checks = [
        _check(
            "Repeated range tests",
            result["touch_span"] >= 3,
            result["touch_span"],
            ">= 3 bars apart",
        ),
        _check(
            "One-sided range sweep",
            bool(result["sweep"]),
            f"extreme {result['extreme']:.2f} vs [{lo:.2f}, {hi:.2f}]",
            "sweeps one boundary without breaking the other",
        ),
        _check(
            "Close back inside range",
            lo < close < hi,
            f"{close:.2f} vs ({lo:.2f}, {hi:.2f})",
            "prior_low < close < prior_high",
        ),
        _check(
            "Reversal close location",
            None if loc is None else (loc >= 0.5 if spring else loc <= 0.5),
            f"{loc:.2f}" if loc is not None else None,
            ">= 0.50" if spring else "<= 0.50",
        ),
    ]
    return checks, dict(
        level=result.get("level"), volume_to_prior_20=result.get("volume_to_prior_20")
    )


def _anchored_vwap(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    if result.get("reason") == "no_breakout":
        return [_check("Breakout anchor exists", False, "no breakout found", "dated breakout")], {}
    prev_vwap, prev_close = result.get("previous_vwap"), result.get("previous_close")
    if prev_vwap is None or prev_close is None:
        return [
            _check(
                "Prior bar after anchor",
                False,
                f"{result.get('sessions')} session(s)",
                ">= 2 sessions since anchor",
            )
        ], dict(anchor_date=result.get("anchor_date"), vwap=result.get("vwap"))
    close, vwap = result["close"], result["vwap"]
    crossed = (prev_close <= prev_vwap and close > vwap) or (
        prev_close >= prev_vwap and close < vwap
    )
    checks = [
        _check(
            "Close crosses anchored VWAP",
            crossed,
            f"prior {prev_close:.2f} vs {prev_vwap:.2f}; close {close:.2f} vs {vwap:.2f}",
            "crosses VWAP on latest bar",
        )
    ]
    return checks, dict(
        anchor_date=result.get("anchor_date"), distance_pct=result.get("distance_pct")
    )


def _trap(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        breaches = d.get("breaches_found", 0)
        earlier = d.get("earlier_reversals", 0)
        second = (
            "not reached"
            if not breaches
            else f"{earlier} reversed earlier"
            if earlier
            else f"close {d['close']:.2f} has not reversed"
        )
        checks = [
            _check(
                "Channel breach in window",
                breaches > 0,
                f"{breaches} breach(es) in {d.get('window_bars')} bars",
                "prior close beyond 20-bar range",
            ),
            _check(
                "First close back inside today",
                None if not breaches else False,
                second,
                "first reversal close on latest bar",
            ),
        ]
        return checks, {}
    checks = [
        _check(
            "Channel breach in window",
            True,
            f"{result['breach_date']} close {result['breach_close']:.2f} vs {result['level']:.2f}",
            "prior close beyond 20-bar range",
        ),
        _check(
            "First close back inside today",
            True,
            f"{result['reversal_date']} ({result['sessions']} bars)",
            "first reversal close on latest bar",
        ),
    ]
    return checks, dict(level=result.get("level"))


def _undercut_rally(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        checks = [
            _check(
                "Undercut prior 20-bar low",
                False,
                f"closest {_pct(d.get('closest_margin_pct'))} over {d.get('bars_checked')} bars",
                "low < prior 20-bar low",
            )
        ]
        return checks, dict(prior_20_low=d.get("prior_20_low"))
    reclaim = result.get("reclaim")
    checks = [
        _check(
            "Undercut prior 20-bar low",
            True,
            f"{result['undercut_date']}: {result['low']:.2f} < {result['support']:.2f}",
            "low < prior 20-bar low",
        ),
        _check(
            "Reclaimed support close",
            reclaim is not None,
            reclaim.get("date") if reclaim else "not yet reclaimed",
            "close > support within 5 bars",
        ),
        _check(
            "Reclaim held",
            None if reclaim is None else result["state"] != "invalidated",
            f"invalidated {result['invalidated_on']}" if result.get("invalidated_on") else "held",
            "close stays >= support",
        ),
    ]
    return checks, dict(support=result.get("support"))


def _ascending_base(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        checks = [
            _check(
                "Alternating H/L/H/L/H/L pivots",
                False,
                d.get("pivot_kinds"),
                ["high", "low", "high", "low", "high", "low"],
            ),
            _check("Pullback depths 5-20%", None, "not reached", "each depth in 5-20%"),
            _check("Higher highs and lows", None, "not reached", "each high/low > prior"),
            _check("Close at or above final low", None, "not reached", "close >= last pivot low"),
        ]
        return checks, {}
    depths = result["depths_pct"]
    swings = result["swings"]
    rising = all(swings[i]["price"] > swings[i - 2]["price"] for i in range(2, 6))
    checks = [
        _check("Alternating H/L/H/L/H/L pivots", True, "6 alternating pivots", "H-L-H-L-H-L"),
        _check(
            "Pullback depths 5-20%",
            all(5 <= v <= 20 for v in depths),
            [_pct(v) for v in depths],
            "each depth in 5-20%",
        ),
        _check(
            "Higher highs and lows",
            rising,
            "rising" if rising else "not strictly rising",
            "HH + HL",
        ),
        _check(
            "Close at or above final low",
            result["close"] >= swings[-1]["price"],
            f"{result['close']:.2f} vs {swings[-1]['price']:.2f}",
            "close >= last pivot low",
        ),
    ]
    return checks, {}


def _base_on_base(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        breakouts = d.get("prior_base_breakouts", 0)
        depth = d.get("min_shelf_depth_pct")
        ext = d.get("min_extension_pct")
        checks = [
            _check(
                "Prior base breakout (10-31 bars ago)",
                breakouts > 0,
                f"{breakouts} of {d.get('candidates_tested')} candidates",
                "prior 20-bar range <= 15% deep, broken out",
            ),
            _check(
                "Higher tight shelf",
                None if not breakouts else False,
                f"min depth {_pct(depth)}, min extension {_pct(ext)}"
                if breakouts
                else "not reached",
                "shelf >= level, <= 20% extended, <= 10% deep",
            ),
        ]
        return checks, {}
    checks = [
        _check(
            "Prior base breakout (10-31 bars ago)",
            True,
            f"{result['breakout_date']} above {result['level']:.2f}",
            "prior 20-bar range <= 15% deep, broken out",
        ),
        _check(
            "Higher tight shelf",
            True,
            f"{result['sessions']} bars [{result['low']:.2f}, {result['high']:.2f}]",
            "shelf >= level, <= 20% extended, <= 10% deep",
        ),
    ]
    return checks, {}


def _swing_structure(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is not None:
        checks = [
            _check(
                "Enough alternating swings",
                False,
                f"{d.get('high_count')} highs, {d.get('low_count')} lows",
                ">= 2 highs and >= 2 lows",
            ),
            _check("Directional swing alignment", None, "not reached", "HH+HL or LH+LL"),
        ]
        return checks, {}
    hi, lo = result["high"], result["low"]
    aligned = (hi == "HH" and lo == "HL") or (hi == "LH" and lo == "LL")
    checks = [
        _check("Enough alternating swings", True, "2+ highs and lows", ">= 2 highs and >= 2 lows"),
        _check(
            "Directional swing alignment",
            aligned,
            f"{hi}, {lo}",
            "HH+HL (uptrend) or LH+LL (downtrend)",
        ),
    ]
    return checks, dict(confirmed_on=result.get("confirmed_on"))


def _trendline_breakout(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        ev = result["event"]
        checks = [
            _check(
                "Valid trendline anchors",
                True,
                result["anchors"][-1]["date"],
                "2 unviolated pivots",
            ),
            _check(
                "Confirmed crossing after pivot",
                True,
                f"{ev['direction']} on {ev['date']}: {ev['close']:.2f} vs {ev['level']:.2f}",
                "close crosses line on or after confirmation",
            ),
        ]
        return checks, {}
    checks = []
    for key, label in (
        ("up", "Descending resistance trendline"),
        ("down", "Ascending support trendline"),
    ):
        info = d.get(key) or {}
        reason = info.get("reason")
        if reason == "insufficient_pivots":
            checks.append(_check(label, None, f"{info.get('pivot_count')} pivot(s)", ">= 2 pivots"))
        elif reason == "no_crossing":
            checks.append(
                _check(
                    label,
                    False,
                    f"close {d['close']:.2f} vs line {info['current_level']:.2f}",
                    "close crosses trendline",
                )
            )
        else:
            checks.append(
                _check(label, False, str(reason).replace("_", " "), "unviolated confirmed break")
            )
    return checks, {}


def _convergence(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        checks = [
            _check(
                "Alternating 4 swings", True, "4 alternating pivots", "4 alternating H/L pivots"
            ),
            _check(
                "Boundary slopes match pattern", True, result.get("kind"), "matching slope signs"
            ),
            _check("Boundaries converge", True, "gap narrows", "0 < confirmed gap < initial gap"),
            _check(
                "No pre-confirmation break",
                True,
                result.get("confirmed_on"),
                "stays inside until confirmed",
            ),
        ]
        return checks, dict(event=result.get("event"))
    reason = d.get("reason")
    alt = reason != "not_alternating"
    slope_ok = None if not alt else reason != "slope_mismatch"
    conv_ok = None if not slope_ok else reason != "not_converging"
    break_ok = None if not conv_ok else False
    checks = [
        _check(
            "Alternating 4 swings",
            alt,
            f"{d.get('pivot_count')} pivot(s)",
            "4 alternating H/L pivots",
        ),
        _check(
            "Boundary slopes match pattern",
            slope_ok,
            f"upper {_pct(d.get('upper_change_pct'))}, lower {_pct(d.get('lower_change_pct'))}"
            if alt
            else "not reached",
            "matching slope signs",
        ),
        _check(
            "Boundaries converge",
            conv_ok,
            f"initial {d['initial_gap']:.2f} -> confirmed {d['confirmed_gap']:.2f}"
            if slope_ok and d.get("initial_gap") is not None
            else "not reached",
            "0 < confirmed gap < initial gap",
        ),
        _check(
            "No pre-confirmation break",
            break_ok,
            str(reason).replace("_", " ") if conv_ok else "not reached",
            "stays inside until confirmed",
        ),
    ]
    return checks, {}


def _head_and_shoulders(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        checks = [
            _check(
                "Alternating 5 swings", True, "5 alternating pivots", "5 alternating H/L pivots"
            ),
            _check(
                "Shoulders within 5% and head >= 3%",
                True,
                result.get("kind"),
                "shoulders <= 5%, head >= 3%",
            ),
            _check(
                "Head and shoulders beyond neckline",
                True,
                result.get("confirmed_on"),
                "all 3 past neckline",
            ),
            _check(
                "Head level held",
                result["state"] != "invalidated",
                f"invalidated {result['invalidated_on']}"
                if result.get("invalidated_on")
                else "held",
                "close stays inside head",
            ),
        ]
        return checks, dict(event=result.get("event"))
    reason = d.get("reason")
    alt = reason != "not_alternating"
    geom_ok = None if not alt else reason != "shoulder_or_head_geometry"
    neck_ok = None if not geom_ok else reason != "neckline_violation"
    checks = [
        _check(
            "Alternating 5 swings",
            alt,
            f"{d.get('pivot_count')} pivot(s)",
            "5 alternating H/L pivots",
        ),
        _check(
            "Shoulders within 5% and head >= 3%",
            geom_ok,
            f"shoulders {_pct(d.get('shoulder_diff_pct'))}, head {_pct(d.get('head_margin_pct'))}"
            if alt
            else "not reached",
            "shoulders <= 5%, head >= 3%",
        ),
        _check(
            "Head and shoulders beyond neckline",
            neck_ok,
            str(reason).replace("_", " ") if geom_ok else "not reached",
            "all 3 past neckline",
        ),
        _check(
            "No pre-confirmation break",
            None if not neck_ok else False,
            f"broke {d.get('broke_on')}" if neck_ok else "not reached",
            "holds neckline until confirmed",
        ),
    ]
    return checks, {}


def _channel_pattern(result: Row, params: Row, breakout_only: bool) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        checks = [
            _check(
                "Alternating 4 swings", True, "4 alternating pivots", "4 alternating H/L pivots"
            ),
            _check(
                "Rail directions match",
                True,
                result.get("direction"),
                "both flat or same slope sign",
            ),
            _check("Rails parallel (0.8-1.2x)", True, "parallel", "0.8 <= width ratio <= 1.2"),
            _check("Prior closes inside rails", True, "contained", "prior closes within rails"),
        ]
        if breakout_only:
            close, lo, hi = result["close"], result["lower"], result["upper"]
            checks.append(
                _check(
                    "Close beyond channel boundary",
                    close > hi or close < lo,
                    f"{close:.2f} vs [{lo:.2f}, {hi:.2f}]",
                    "close > upper or close < lower",
                )
            )
        return checks, dict(event=result.get("event"))
    reason = d.get("reason")
    alt = reason != "not_alternating"
    dir_ok = None if not alt else reason != "direction_mismatch"
    par_ok = None if not dir_ok else reason != "not_parallel"
    cont_ok = None if not par_ok else False
    checks = [
        _check(
            "Alternating 4 swings",
            alt,
            f"{d.get('pivot_count')} pivot(s)",
            "4 alternating H/L pivots",
        ),
        _check(
            "Rail directions match",
            dir_ok,
            f"upper {_pct(d.get('upper_change_pct'))}, lower {_pct(d.get('lower_change_pct'))}"
            if alt
            else "not reached",
            "both flat or same slope sign",
        ),
        _check(
            "Rails parallel (0.8-1.2x)",
            par_ok,
            f"{d['width_ratio']:.2f}x"
            if dir_ok and d.get("width_ratio") is not None
            else "not reached",
            "0.8 <= width ratio <= 1.2",
        ),
        _check(
            "Prior closes inside rails",
            cont_ok,
            "broken" if par_ok else "not reached",
            "prior closes within rails",
        ),
    ]
    return checks, {}


def _triple(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        checks = [
            _check(
                "Alternating 5 swings", True, "5 alternating pivots", "5 alternating H/L pivots"
            ),
            _check("Three tests within 3%", True, "within 3%", "<= 3% spread"),
            _check("Reactions >= 5%", True, "each >= 5%", ">= 5% from each test"),
            _check(
                "Extreme level held",
                result["state"] != "invalidated",
                "invalidated" if result["state"] == "invalidated" else result["state"],
                "close does not break outer tests",
            ),
        ]
        return checks, dict(neckline=result.get("neckline"), event=result.get("event"))
    reason = d.get("reason")
    alt = reason != "not_alternating"
    spread = d.get("spread_pct")
    reaction = d.get("min_reaction_pct")
    checks = [
        _check(
            "Alternating 5 swings",
            alt,
            f"{d.get('pivot_count')} pivot(s)",
            "5 alternating H/L pivots",
        ),
        _check(
            "Three tests within 3%",
            None if not alt or spread is None else spread <= 3,
            _pct(spread) if alt else "not reached",
            "<= 3% spread",
        ),
        _check(
            "Reactions >= 5%",
            None if not alt or reaction is None else reaction >= 5,
            _pct(reaction) if alt else "not reached",
            ">= 5% from each test",
        ),
    ]
    return checks, {}


def _divergence(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    d = result.get("diagnostics")
    if d is None:
        a, b = result["first"], result["second"]
        checks = [
            _check(
                "Price extends to new swing",
                True,
                f"{a['price']:.2f} -> {b['price']:.2f}",
                "higher high or lower low",
            ),
            _check(
                "Oscillator diverges",
                True,
                f"{a['oscillator']:.2f} -> {b['oscillator']:.2f}",
                "opposite move in oscillator",
            ),
        ]
        return checks, dict(confirmed_on=result.get("confirmed_on"))
    checks = []
    for key, label in (
        ("high_pair", "High swing pair divergence"),
        ("low_pair", "Low swing pair divergence"),
    ):
        info = d.get(key) or {}
        reason = info.get("reason")
        if reason in ("insufficient_pivots", "before_indicator_start"):
            checks.append(
                _check(label, None, str(reason).replace("_", " "), "2 swings after indicator start")
            )
        elif reason == "price_not_extending":
            checks.append(
                _check(
                    label,
                    False,
                    f"price change {_pct(info.get('price_change_pct'))}",
                    "new higher high or lower low",
                )
            )
        else:
            checks.append(
                _check(
                    label,
                    False,
                    f"osc {info['oscillator_first']:.2f} -> {info['oscillator_second']:.2f}",
                    "opposite move in oscillator",
                )
            )
    return checks, {}


EXTRA_EXPLAINERS: dict[str, Explainer] = {
    "first-pullback": _first_pullback,
    "power-trend": _power_trend,
    "ma-cross": _ma_cross,
    "bb-squeeze": _bb_squeeze,
    "ttm-squeeze": _ttm_squeeze,
    "atr-contraction": _atr_contraction,
    "volatility-expansion": _volatility_expansion,
    "momentum-burst": _momentum_burst,
    "52-week-high": _high_52w,
    "gap-and-go": _gap_and_go,
    "breakaway-gap": _breakaway_gap,
    "volume-climax": _volume_climax,
    "distribution-cluster": _distribution_cluster,
    "climax-top": _climax_top,
    "buyable-gap-up": _buyable_gap_up,
    "late-stage-failure": _late_stage_failure,
    "rs-divergence": _rs_divergence,
    "rs-breakdown": _rs_breakdown,
    "bearish-rs-divergence": _bearish_rs_divergence,
    "level-hold": _level_hold,
    "support-bounce": lambda r, p: _horizontal(r, p, "support-bounce"),
    "resistance-rejection": lambda r, p: _horizontal(r, p, "resistance-rejection"),
    "sr-flip": lambda r, p: _horizontal(r, p, "sr-flip"),
    "breakdown": lambda r, p: _breakdown(r, p, False),
    "breakdown-retest": lambda r, p: _breakdown(r, p, True),
    "gap-fill": lambda r, p: _gap_level(r, p, False),
    "gap-support": lambda r, p: _gap_level(r, p, True),
    "hammer": lambda r, p: _pin_bar(r, p, True),
    "shooting-star": lambda r, p: _pin_bar(r, p, False),
    "morning-star": lambda r, p: _star(r, p, True),
    "evening-star": lambda r, p: _star(r, p, False),
    "engulfing": _engulfing,
    "outside-reversal": _outside_reversal,
    "key-reversal": _key_reversal,
    "island-reversal": _island_reversal,
    "earnings-gap": _earnings_gap,
    "earnings-power-gap": _earnings_power_gap,
    "pead": _pead,
    "trend-alignment": lambda r, p: _trend_pair(r, p, True),
    "trend-conflict": lambda r, p: _trend_pair(r, p, False),
    "weekly-base-daily-breakout": _weekly_base_daily_breakout,
    "weekly-uptrend-daily-pullback": _weekly_uptrend_daily_pullback,
    "multi-timeframe-compression": _mtf_compression,
    "multi-timeframe-rs": _mtf_rs,
    "support-confluence": _confluence_level,
    "resistance-confluence": _confluence_level,
    "exhaustion-hammer": _exhaustion_hammer,
    "spring": lambda r, p: _range_reversal(r, p, True),
    "upthrust": lambda r, p: _range_reversal(r, p, False),
    "anchored-vwap": _anchored_vwap,
    "bull-trap": _trap,
    "bear-trap": _trap,
    "failed-breakdown": _trap,
    "undercut-rally": _undercut_rally,
    "ascending-base": _ascending_base,
    "base-on-base": _base_on_base,
    "swing-structure": _swing_structure,
    "trendline-breakout": _trendline_breakout,
    "triangle": _convergence,
    "rising-wedge": _convergence,
    "falling-wedge": _convergence,
    "head-and-shoulders": _head_and_shoulders,
    "price-channel": lambda r, p: _channel_pattern(r, p, False),
    "channel-breakout": lambda r, p: _channel_pattern(r, p, True),
    "rectangle": lambda r, p: _channel_pattern(r, p, False),
    "triple-top": _triple,
    "triple-bottom": _triple,
    "rsi-divergence": _divergence,
    "macd-divergence": _divergence,
    "obv-divergence": _divergence,
}
