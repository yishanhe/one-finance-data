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
}
