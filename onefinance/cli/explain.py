"""Explain one symbol's detector result as rule checks and supporting evidence.

A check is a rule the detector applies to decide the state; evidence is context
the detector reports but does not use for the state (trend template, volume).
Each check holds ``passed`` as true, false or null (not evaluable).
"""

from typing import Any

from onefinance.cli._explain_patterns import EXTRA_EXPLAINERS
from onefinance.cli.catalog import RULES

Row = dict[str, Any]

# Mirrors ``scanner._NON_MATCHES``: every other detector state counts as an
# active pattern (forming, leading, broken_out, ...).
_NON_MATCHED = {"no_pattern", "insufficient_data", "invalidated", "mixed", "flat"}
_TREND_LABELS = {
    "close_above_ma50": "Close above MA50",
    "ma50_above_ma150": "MA50 above MA150",
    "ma150_above_ma200": "MA150 above MA200",
    "ma200_rising": "MA200 rising (20 bars)",
    "within_25pct_of_high": "Within 25% of 52-week high",
    "above_low_by_30pct": "At least 30% above 52-week low",
}


def _check(name: str, passed: bool | None, actual: Any, threshold: Any = None) -> Row:
    return dict(name=name, passed=passed, actual=actual, threshold=threshold)


def _pct(value: float | None) -> str | None:
    return None if value is None else f"{value:.1f}%"


def _change(value: float, base: float) -> float:
    return (value - base) * 100 / base


def _vcp(result: Row, params: Row) -> tuple[list[Row], Row]:
    legs = result.get("contractions") or []
    minimum = params.get("min_contractions", 2)
    max_depth = params.get("max_final_depth_pct", 10.0)
    depths = [leg["depth_pct"] for leg in legs]
    lows = [leg["low"] for leg in legs]
    checks = [
        _check("Contractions", len(legs) >= minimum, len(legs), f">= {minimum}"),
        _check(
            "Declining depth",
            all(b < a for a, b in zip(depths, depths[1:], strict=False)) if len(legs) > 1 else None,
            " -> ".join(_pct(d) or "?" for d in depths) or None,
            "each leg shallower",
        ),
        _check(
            "Rising lows",
            all(b > a for a, b in zip(lows, lows[1:], strict=False)) if len(legs) > 1 else None,
            [round(v, 2) for v in lows] or None,
            "each low higher",
        ),
        _check(
            "Final depth",
            depths[-1] <= max_depth if depths else None,
            _pct(depths[-1]) if depths else None,
            f"<= {max_depth:g}%",
        ),
    ]
    if result.get("state") in ("contracting", "broken_out", "invalidated"):
        checks.append(
            _check(
                "Holds last leg low",
                result["state"] != "invalidated",
                "broke below" if result["state"] == "invalidated" else "held",
                f"low {lows[-1]:.2f}" if lows else None,
            )
        )
    trend_checks = result.get("trend_checks") or {}
    evidence = dict(
        pivot_price=result.get("pivot_price"),
        from_pivot_pct=result.get("from_pivot_pct"),
        breakout_date=(result.get("breakout") or {}).get("date"),
        declining_leg_volume=result.get("declining_leg_volume"),
        volume_5_to_prior_50=result.get("volume_5_to_prior_50"),
        tightness_pct=result.get("tightness_pct"),
        trend_checks_passed=sum(v is True for v in trend_checks.values()),
        trend_checks_total=len(trend_checks),
    )
    return checks, evidence


def _tight_closes(result: Row, params: Row) -> tuple[list[Row], Row]:
    spread = result.get("spread_pct")
    check = _check("5-close spread", None if spread is None else spread <= 2, _pct(spread), "<= 2%")
    return [check], dict(closes=result.get("closes"))


def _three_weeks_tight(result: Row, params: Row) -> tuple[list[Row], Row]:
    moves = result.get("changes_pct")
    checks = [
        _check(
            "Weekly close changes",
            None if not moves else all(abs(v) <= 1.5 for v in moves),
            [_pct(v) for v in moves] if moves else None,
            "each within ±1.5%",
        )
    ]
    return checks, dict(week_ends=result.get("week_ends"), closes=result.get("closes"))


def _base(result: Row, params: Row, name: str | None = None) -> tuple[list[Row], Row]:
    from onefinance.indicators.bases import BASE_RULES

    rule = BASE_RULES[name or ""]
    d = result.get("diagnostics")
    if result.get("state") == "insufficient_data":
        return [], dict(required_bars=result.get("required_bars"))
    if d is None:  # a base was found: report its measured values against the rule
        checks = [
            _check("Sessions", True, result["sessions"], f"{rule.min_sessions}-{rule.max_sessions}")
        ]
        if rule.max_depth_pct is not None:
            checks.append(
                _check("Depth", True, _pct(result["depth_pct"]), f"<= {rule.max_depth_pct:g}%")
            )
        if result.get("pole"):
            checks.append(
                _check(
                    "Pole gain",
                    True,
                    _pct(result["pole"]["gain_pct"]),
                    f">= {rule.min_gain_pct:g}%",
                )
            )
        if rule.max_retracement_pct is not None and result.get("retracement_pct") is not None:
            checks.append(
                _check(
                    "Retracement",
                    True,
                    _pct(result["retracement_pct"]),
                    f"<= {rule.max_retracement_pct:g}%",
                )
            )
        return checks, dict(
            pivot_price=result.get("pivot_price"),
            late_to_early_volume=result.get("late_to_early_volume"),
            event=result.get("event"),
        )
    tested = d.get("windows_tested", 0)
    checks = []
    if rule.max_depth_pct is not None:
        checks.append(
            _check(
                "Depth",
                None if not tested else d.get("failed_depth", 0) < tested,
                f"shallowest window {_pct(d.get('min_depth_pct'))}",
                f"<= {rule.max_depth_pct:g}%",
            )
        )
    if rule.min_pole_sessions:
        broke = d.get("failed_flag_below_peak", 0)
        checks.append(
            _check(
                "Flag closes stay below peak",
                None if not tested else broke < tested,
                f"{broke} of {tested} windows broke above",
                "some window stays below",
            )
        )
        gain = d.get("best_pole_gain_pct")
        checks.append(
            _check(
                "Pole gain",
                None if tested == 0 else gain is not None and abs(gain) >= rule.min_gain_pct,
                _pct(gain) if gain is not None else "no qualifying pole",
                f">= {rule.min_gain_pct:g}%",
            )
        )
        if rule.max_retracement_pct is not None:
            checks.append(
                _check(
                    "Retracement",
                    None
                    if d.get("min_retracement_pct") is None
                    else d["min_retracement_pct"] <= rule.max_retracement_pct,
                    _pct(d.get("min_retracement_pct")) or "no flag after a pole",
                    f"<= {rule.max_retracement_pct:g}%",
                )
            )
    else:
        checks.append(
            _check(
                "Halves overlap",
                False if d.get("failed_overlap") else None,
                f"{d['failed_overlap']} windows failed"
                if d.get("failed_overlap")
                else "not reached (an earlier rule failed)",
                "both directions",
            )
        )
    return checks, {k: v for k, v in d.items() if k != "min_depth_pct"}


def _breakout(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return [], dict(required_bars=result.get("required_bars"))
    q = result.get("quality") or {}
    d = result.get("diagnostics")
    if d:
        checks = [
            _check(
                "Close above prior 20-bar high",
                d["close"] > d["prior_20_high"],
                f"{d['close']:.2f} vs {d['prior_20_high']:.2f} ({d['from_prior_high_pct']:+.1f}%)",
                "close > high",
            )
        ]
        return checks, dict(volume_to_prior_20=d.get("volume_to_prior_20"))
    checks = [
        _check(
            "Close above prior 20-bar high",
            True,
            f"{result['pivot_price']:.2f} cleared",
            "close > high",
        )
    ]
    if q.get("volume_expansion") is not None:
        checks.append(
            _check(
                "Volume expansion",
                q["volume_expansion"],
                f"{q['volume_to_prior_20']:.2f}x",
                ">= 1.5x",
            )
        )
    checks.append(
        _check(
            "Pivot held",
            result["state"] != "failed_breakout",
            f"{q.get('end_extension_pct', 0):+.1f}% from pivot",
            "close >= pivot",
        )
    )
    return checks, dict(retest=bool(result.get("retest")), bars_observed=q.get("bars_observed"))


def _double(result: Row, params: Row, top: bool) -> tuple[list[Row], Row]:
    level_name = "Peaks within 5%" if top else "Troughs within 5%"
    middle_name = "No higher high between peaks" if top else "No lower low between troughs"
    neck_name = "Neckline pullback" if top else "Neckline rebound"
    if result.get("state") == "insufficient_data":
        return [], dict(required_bars=result.get("required_bars"))
    d = result.get("diagnostics")
    if d is None:  # a pair was found: report its measured values against the rule
        first = result["first_high" if top else "first_low"]
        second = result["second_high" if top else "second_low"]
        diff = abs(_change(second, first))
        if top:
            move = -_change(result["pivot_price"], min(first, second))
        else:
            move = _change(result["pivot_price"], max(first, second))
        checks = [
            _check(level_name, diff <= 5, _pct(diff), "<= 5%"),
            _check(neck_name, move >= 10, _pct(move), ">= 10%"),
        ]
        return checks, dict(
            first_date=result.get("first_date"),
            second_date=result.get("second_date"),
            neckline_date=result.get("neckline_date"),
            pivot_price=result.get("pivot_price"),
            confirmed_on=result.get("confirmed_on"),
        )
    tested = d.get("candidates_tested", 0)
    level_passed = tested - d.get("failed_level", 0)
    middle_passed = level_passed - d.get("failed_middle", 0)
    best = d.get("best_neckline_pct")
    checks = [
        _check(
            level_name,
            None if not tested else level_passed > 0,
            f"closest {_pct(d.get('closest_level_pct'))}" if tested else None,
            "<= 5%",
        ),
        _check(
            middle_name,
            None if not level_passed else middle_passed > 0,
            f"{middle_passed} of {level_passed} pairs held"
            if level_passed
            else "not reached (no pair within 5%)"
            if tested
            else None,
            "some pair holds",
        ),
        _check(
            neck_name,
            None if not middle_passed else best is not None and best >= 10,
            _pct(best) if middle_passed else "not reached (an earlier rule failed)",
            ">= 10%",
        ),
    ]
    evidence = {k: v for k, v in d.items() if k not in ("closest_level_pct", "best_neckline_pct")}
    return checks, evidence


def _cup(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return [], dict(required_bars=result.get("required_bars"))
    d = result.get("diagnostics")
    if d is None:  # a cup was found: report its measured values against the rule
        diff = abs(_change(result["pivot_price"], result["left_high"]))
        depth = result["cup_depth_pct"]
        limit = min(12, depth / 3)
        checks = [
            _check("Rims within 5%", diff <= 5, _pct(diff), "<= 5%"),
            _check("Cup depth", 12 <= depth <= 35, _pct(depth), "12-35%"),
            _check(
                "Handle pullback",
                0 < result["handle_depth_pct"] <= limit,
                _pct(result["handle_depth_pct"]),
                f"0% < pullback <= {_pct(limit)}",
            ),
        ]
        return checks, dict(
            left_date=result.get("left_date"),
            bottom_date=result.get("bottom_date"),
            rim_date=result.get("rim_date"),
            bottom=result.get("bottom"),
            pivot_price=result.get("pivot_price"),
            confirmed_on=result.get("confirmed_on"),
        )
    tested = d.get("candidates_tested", 0)
    level_passed = tested - d.get("failed_level", 0)
    bowl_passed = level_passed - d.get("failed_bowl", 0)
    trough_passed = bowl_passed - d.get("failed_trough", 0)
    checks = [
        _check(
            "Rims within 5%",
            None if not tested else level_passed > 0,
            f"closest {_pct(d.get('closest_level_pct'))}" if tested else None,
            "<= 5% over 29+ bars",
        ),
        _check(
            "Cup depth and containment",
            None if not level_passed else bowl_passed > 0,
            (
                f"closest depth {_pct(d.get('closest_depth_pct'))}"
                + (
                    f", {d['failed_containment']} cups broke above a rim"
                    if d.get("failed_containment")
                    else ""
                )
            )
            if level_passed
            else "not reached (no pair within 5%)"
            if tested
            else None,
            "12-35%, no higher high",
        ),
        _check(
            "Broad centred trough",
            None if not bowl_passed else trough_passed > 0,
            f"{trough_passed} of {bowl_passed} cups"
            if bowl_passed
            else "not reached (an earlier rule failed)",
            "trough spans 5+ bars, centred",
        ),
        _check(
            "Handle pullback",
            None if not trough_passed else False,
            f"{_pct(d.get('min_handle_pullback_pct'))} "
            f"(limit {_pct(d.get('min_handle_limit_pct'))} for that cup)"
            if trough_passed and d.get("min_handle_pullback_pct") is not None
            else "not reached (an earlier rule failed)",
            "0% < pullback <= min(12%, cup depth / 3)",
        ),
    ]
    evidence = {
        k: v
        for k, v in d.items()
        if k
        not in (
            "closest_level_pct",
            "closest_depth_pct",
            "closest_depth_distance_pct",
            "min_handle_pullback_pct",
            "min_handle_limit_pct",
        )
    }
    return checks, evidence


def _insufficient(result: Row) -> tuple[list[Row], Row]:
    return [], dict(
        required_bars=result.get("required_bars"),
        required_weeks=result.get("required_weeks"),
        reason=result.get("reason"),
    )


def _rs_lead(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    ratio, prior = result["ratio"], result["previous_ratio_high"]
    checks = [
        _check(
            "RS ratio at new high",
            ratio > prior,
            f"{ratio:.4f} vs prior high {prior:.4f}",
            "ratio > prior high",
        ),
        _check(
            "Price not at new high",
            result["high"] < result["previous_price_high"],
            f"{result['high']:.2f} vs prior high {result['previous_price_high']:.2f}",
            "high < prior high",
        ),
    ]
    return checks, dict(ratio=ratio)


def _pocket(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    close, ma10, ma50 = result["close"], result["ma10"], result["ma50"]
    checks = [
        _check(
            "Pocket volume",
            result.get("passed"),
            f"volume {result['volume']} vs max down-bar {result['prior_10_max_down_volume']}",
            "up close above prior 10 down-bar max volume",
        ),
        _check(
            "Prior depth",
            result["prior_depth_pct"] <= 15,
            _pct(result["prior_depth_pct"]),
            "<= 15%",
        ),
        _check(
            "Close above MA50",
            close > ma50,
            f"close {close:.2f} vs MA50 {ma50:.2f}",
            "close > MA50",
        ),
        _check(
            "Close near MA10",
            ma10 <= close <= 1.05 * ma10,
            f"close {close:.2f} vs MA10 {ma10:.2f}",
            "MA10 <= close <= 1.05x MA10",
        ),
    ]
    evidence = dict(
        volume=result.get("volume"),
        prior_10_max_down_volume=result.get("prior_10_max_down_volume"),
        close=close,
        ma10=ma10,
        ma50=ma50,
    )
    return checks, evidence


def _ma_reclaim(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    labels = dict(ema21="EMA21", ma50="MA50", ma200="MA200")
    checks = []
    for key, label in labels.items():
        level = (result.get("levels") or {}).get(key)
        if level is None:
            continue
        passed = (
            result["previous_close"] <= level["previous"] and result["close"] > level["current"]
        )
        checks.append(
            _check(
                f"Close recovers {label}",
                passed,
                f"close {result['close']:.2f} vs {label} {level['current']:.2f}; "
                f"prior close {result['previous_close']:.2f} vs {level['previous']:.2f}",
                "prior close at/below level, close above it",
            )
        )
    evidence = dict(
        close=result.get("close"),
        previous_close=result.get("previous_close"),
        reclaimed=result.get("reclaimed"),
    )
    return checks, evidence


def _ema_pullback(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = []
    for span in (10, 21):
        facts = (result.get("emas") or {}).get(f"ema{span}")
        if facts is None:
            continue
        passed = (
            facts["rising"]
            and facts["previous_close_above"]
            and result["low"] <= facts["value"] < result["close"]
        )
        note = ""
        if not facts["rising"]:
            note = "; EMA not rising"
        elif not facts["previous_close_above"]:
            note = "; prior close below EMA"
        checks.append(
            _check(
                f"EMA{span} pullback",
                passed,
                f"low {result['low']:.2f} vs EMA{span} {facts['value']:.2f}, "
                f"close {result['close']:.2f}{note}",
                "rising EMA, low touches, close above",
            )
        )
    evidence = dict(
        low=result.get("low"), close=result.get("close"), ema_periods=result.get("ema_periods")
    )
    return checks, evidence


def _ma50_bounce(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    held = result.get("prior_10_above_count")
    checks = [
        _check(
            "Prior 10 bars above MA50",
            result.get("prior_10_above"),
            f"{held}/10 held" if held is not None else None,
            "all 10 lows above their MA50",
        ),
        _check(
            "Low touches MA50, close above",
            result["low"] <= result["ma50"] < result["close"],
            f"low {result['low']:.2f} vs MA50 {result['ma50']:.2f}, close {result['close']:.2f}",
            "low <= MA50 < close",
        ),
    ]
    return checks, dict(ma50=result.get("ma50"))


def _volume_dry_up(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check("5-bar decline", result["change_5_pct"] < 0, _pct(result["change_5_pct"]), "< 0%"),
        _check(
            "Volume dry-up",
            result["volume_5_to_prior_20"] < 0.75,
            f"{result['volume_5_to_prior_20']:.2f}x",
            "< 0.75x prior 20-bar mean volume",
        ),
    ]
    return checks, {}


def _nr(result: Row, params: Row, name: str) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    periods = int(name[-1])
    checks = [
        _check(
            f"Narrowest range of {periods}",
            result["daily_range"] < result["previous_min"],
            f"{result['daily_range']:.2f} vs prior min {result['previous_min']:.2f}",
            f"strictly below prior {periods - 1} ranges",
        )
    ]
    evidence = dict(daily_range=result.get("daily_range"), previous_min=result.get("previous_min"))
    return checks, evidence


def _inside(result: Row, params: Row) -> tuple[list[Row], Row]:
    if result.get("state") == "insufficient_data":
        return _insufficient(result)
    checks = [
        _check(
            "Inside prior high",
            result["high"] < result["prior_high"],
            f"{result['high']:.2f} vs prior high {result['prior_high']:.2f}",
            "high < prior high",
        ),
        _check(
            "Above prior low",
            result["low"] > result["prior_low"],
            f"{result['low']:.2f} vs prior low {result['prior_low']:.2f}",
            "low > prior low",
        ),
    ]
    evidence = dict(end=result.get("end"), prior_end=result.get("prior_end"))
    return checks, evidence


_EXPLAINERS = {
    "breakout": _breakout,
    "vcp": _vcp,
    "tight-closes": _tight_closes,
    "three-weeks-tight": _three_weeks_tight,
    "rs-lead": _rs_lead,
    "pocket-pivot": _pocket,
    "ma-reclaim": _ma_reclaim,
    "ema-pullback": _ema_pullback,
    "ma50-bounce": _ma50_bounce,
    "volume-dry-up": _volume_dry_up,
    **EXTRA_EXPLAINERS,
}
_SKIP = {
    "state",
    "current_state",
    "current",
    "trend",
    "trend_checks",
    "contractions",
    "explanation",
}


def _scalar_evidence(result: Row) -> Row:
    return {
        k: v
        for k, v in result.items()
        if k not in _SKIP and (v is None or isinstance(v, bool | int | float | str))
    }


def explain_pattern(name: str, result: Row, params: Row) -> Row:
    # ``state`` and evidence describe one snapshot: the latest --within match,
    # or the cutoff session. ``current_state`` is the cutoff and can differ.
    state = result.get("state")
    explainer = _EXPLAINERS.get(name)
    if name in ("flat-base", "bull-flag", "bear-flag", "high-tight-flag"):
        checks, evidence = _base(result, params, name)
        coverage = "rules"
    elif name == "cup-with-handle":
        checks, evidence = _cup(result, params)
        coverage = "rules"
    elif name in ("double-bottom", "double-top"):
        checks, evidence = _double(result, params, name == "double-top")
        coverage = "rules"
    elif name in ("nr4", "nr7"):
        checks, evidence = _nr(result, params, name)
        coverage = "rules"
    elif name in ("inside-day", "inside-week"):
        checks, evidence = _inside(result, params)
        coverage = "rules"
    elif explainer is not None:
        checks, evidence = explainer(result, params)
        coverage = "rules"
    else:
        checks, evidence, coverage = [], _scalar_evidence(result), "evidence_only"
    if "trend_checks" in result and name != "vcp":
        evidence["trend_checks"] = result["trend_checks"]
    supporting = [
        _check(_TREND_LABELS.get(k, k), v, None)
        for k, v in (result.get("trend_checks") or {}).items()
    ]
    return dict(
        state=state,
        matched=None if state in (None, "insufficient_data") else state not in _NON_MATCHED,
        rule=RULES.get(name),
        coverage=coverage,
        checks=checks,
        failed=[c["name"] for c in checks if c["passed"] is False],
        unknown=[c["name"] for c in checks if c["passed"] is None],
        supporting_checks=supporting,
        evidence={k: v for k, v in evidence.items() if v is not None},
    )


def add_explanations(data: Row) -> Row:
    """Attach ``explanation`` to each pattern of a single or batch patterns result."""
    rows = data["results"].values() if "results" in data else [data]
    for row in rows:
        params = row.get("params") or {}
        for name, result in (row.get("patterns") or {}).items():
            if isinstance(result, dict):
                explanation = explain_pattern(name, result, params)
                if "matched_on" in result:
                    explanation["matched_on"] = result["matched_on"]
                    explanation["current_state"] = result.get("current_state")
                cutoff = result.get("current")
                if isinstance(cutoff, dict):
                    explanation["current"] = explain_pattern(name, cutoff, params)
                result["explanation"] = explanation
    return data


def _show(value: Any) -> Any:
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, list):
        return ", ".join(str(_show(v)) for v in value)
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_show(v)}" for k, v in value.items())
    return value


_FILTER_LABELS = dict(
    stage="Weekly stage",
    rs="RS percentile",
    trend_template="Trend template (6 checks)",
    rvol="Relative volume",
    pattern="Pattern match",
    pivot="Distance to pivot",
    earnings="Days to earnings",
    pe_ratio="P/E",
    return_on_equity="ROE",
    net_margin="Net margin",
    debt_to_equity="Debt/equity",
    pb_ratio="P/B",
    roic="FY ROIC",
    revenue_yoy="FY revenue growth",
    dividend_yield="Dividend yield",
    short_float_pct="Short interest / float",
)


def _scan_actual(name: str, row: Row, filters: Row) -> tuple[Any, Any]:
    values = (row.get("fundamentals") or {}).get("values") or {}
    if name == "stage":
        return row.get("stage"), f"== {filters.get('stage')}"
    if name == "rs":
        return row.get("rs_percentile"), f">= {filters.get('rs_min')}"
    if name == "trend_template":
        template = row.get("trend_checks") or {}
        return f"{sum(v is True for v in template.values())}/{len(template)}", "all pass"
    if name == "rvol":
        return row.get("rvol"), f">= {filters.get('min_rvol')}"
    if name == "pattern":
        states = {k: v.get("state") for k, v in (row.get("evidence") or {}).items()}
        return states or None, "any selected pattern active"
    if name == "pivot":
        distance = row.get("pivot_distance_pct")
        if distance is None:
            distance = "no active pattern pivot"
        return distance, f"|d| <= {filters.get('max_pivot_distance')}%"
    if name == "earnings":
        report = (row.get("earnings") or {}).get("report_date")
        return report, f"> {filters.get('exclude_earnings_days')} days away"

    def bound(key: str) -> str:
        # Python accepts integer inputs where CLI and MCP supply floats.
        return str(filters.get(key)).removesuffix(".0")

    limits = dict(
        pe_ratio=f"0 < x <= {filters.get('max_pe')}",
        return_on_equity=f"x >= {filters.get('min_roe_pct')}%",
        net_margin=f"x >= {filters.get('min_net_margin_pct')}%",
        debt_to_equity=f"0 <= x <= {filters.get('max_debt_equity')}",
        pb_ratio=f"0 < x <= {bound('max_pb')}",
        roic=f"x >= {bound('min_roic_pct')}%",
        revenue_yoy=f"x >= {bound('min_revenue_growth_pct')}%",
        dividend_yield=f"x >= {bound('min_dividend_yield_pct')}%",
        short_float_pct=f"x >= {bound('min_short_float_pct')}%",
    )
    if name in ("roic", "revenue_yoy", "dividend_yield", "short_float_pct"):
        value = values.get(name)
        if value is not None:
            pct = value if name == "short_float_pct" else value * 100
            return f"{pct:.10g}%", limits[name]
    return values.get(name), limits.get(name)


def explain_scan_row(row: Row, filters: Row) -> Row:
    checks = [
        _check(_FILTER_LABELS.get(name, name), passed, *_scan_actual(name, row, filters))
        for name, passed in row["checks"].items()
    ]
    return dict(
        matched=row["matched"],
        checks=checks,
        failed=[c["name"] for c in checks if c["passed"] is False],
        unknown=[c["name"] for c in checks if c["passed"] is None],
        evidence=dict(
            pattern_states={k: v.get("state") for k, v in (row.get("evidence") or {}).items()},
            trend_checks=row.get("trend_checks"),
            pivot=row.get("pivot"),
        ),
    )


def add_scan_explanations(data: Row, filters: Row) -> Row:
    """Attach ``explanation`` to each scan row, listing every filter that applied."""
    for row in data["results"].values():
        if "explanation" not in row:
            row["explanation"] = explain_scan_row(row, filters)
    return data


def _stage_rules(week: Row, last_directional: int | None, slope: float, band: float) -> list[Row]:
    s, d = week["ma30w_slope_4w_pct"], week["distance_pct"]
    base = last_directional in (2, 4)
    return [
        _check(
            "Stage 2 candidate",
            None if s is None else s > slope and d > 0,
            f"slope {s:.2f}%, close {d:+.1f}% vs MA30w",
            f"slope > {slope:g}% and close above MA30w",
        ),
        _check(
            "Stage 4 candidate",
            None if s is None else s < -slope and d < 0,
            f"slope {s:.2f}%, close {d:+.1f}% vs MA30w",
            f"slope < -{slope:g}% and close below MA30w",
        ),
        _check(
            "Stage 1/3 candidate",
            None if s is None else base and abs(s) <= slope and abs(d) <= band,
            f"slope {s:.2f}%, distance {d:+.1f}%, prior trend {last_directional}",
            f"|slope| <= {slope:g}%, |distance| <= {band:g}%, after a stage 2 or 4",
        ),
    ]


def explain_stage(row: Row) -> Row:
    week = row["weinstein"]
    params = row.get("params") or {}
    weeks = params.get("confirmation_weeks", 2)
    checks = _stage_rules(
        dict(
            ma30w_slope_4w_pct=week["ma30w_slope_4w_pct"],
            distance_pct=week["distance_pct"],
        ),
        week.get("last_directional_stage"),
        params.get("slope_threshold_pct", 1.0),
        params.get("flat_band_pct", 10.0),
    )
    checks.append(
        _check(
            "Candidate confirmed",
            row["transition"] == "confirmed",
            f"{row['candidate_phase']} for {row['candidate_weeks']} week(s)",
            f"same candidate for {weeks} consecutive weeks",
        )
    )
    reasons = {
        "confirmed": f"Confirmed {row['phase']}.",
        "pending": f"Latest week looks {row['candidate_phase']}; the confirmed stage "
        f"is still {row['phase']} until {weeks} consecutive weeks agree.",
        "unresolved": "No candidate has been confirmed yet (transitional).",
    }
    mv = (row.get("minervini") or {}).get("checks") or {}
    return dict(
        stage=row["stage"],
        phase=row["phase"],
        summary=reasons.get(row["transition"]),
        checks=checks,
        failed=[c["name"] for c in checks if c["passed"] is False],
        unknown=[c["name"] for c in checks if c["passed"] is None],
        supporting_checks=[_check(_TREND_LABELS.get(k, k), v, None) for k, v in mv.items()],
        evidence=dict(
            close=week["close"],
            ma30w=week["ma30w"],
            range_event=week.get("range_event"),
            volume_to_prior_20w=week.get("volume_to_prior_20w"),
            structure=(week.get("structure") or {}).get("state"),
            stage_since=row.get("stage_since"),
            weeks_in_stage=row.get("weeks_in_stage"),
            base_count=row.get("base_count"),
        ),
    )


def add_stage_explanations(data: Row) -> Row:
    rows = data["results"].values() if "results" in data else [data]
    for row in rows:
        row["explanation"] = explain_stage(row)
    return data


def add_vcp_explanation(data: Row) -> Row:
    """Attach ``explanation`` to a standalone ``vcp`` result."""
    data["explanation"] = explain_pattern("vcp", data, data.get("params") or {})
    return data


def _view_explanation(summary: str, checks: list[Row], evidence: Row) -> Row:
    return dict(
        summary=summary,
        checks=checks,
        failed=[c["name"] for c in checks if c["passed"] is False],
        unknown=[c["name"] for c in checks if c["passed"] is None],
        supporting_checks=[],
        evidence={k: v for k, v in evidence.items() if v is not None},
    )


def explain_rank_row(row: Row, data: Row) -> Row:
    score, percentile = row.get("score_pp"), row.get("percentile")
    checks = [
        _check(
            "Weighted score positive",
            None if score is None else score > 0,
            f"{score:+.1f}pp" if score is not None else None,
            "> 0pp weighted excess vs benchmark",
        ),
        _check(
            "Above median percentile",
            None if percentile is None else percentile >= 50,
            _pct(percentile),
            ">= 50th percentile of this list",
        ),
        _check(
            "RS ratio new 252 high",
            row.get("rs_high_252"),
            "at 252 high"
            if row.get("rs_high_252")
            else "below 252 high"
            if row.get("rs_high_252") is False
            else None,
            "close/benchmark ratio at its 252-session high",
        ),
    ]
    rank, ranked = row.get("rank"), data.get("ranked")
    summary = (
        f"Rank {rank} of {ranked} by weighted RS score"
        if rank
        else "Not ranked (insufficient history)"
    )
    return _view_explanation(
        summary,
        checks,
        dict(
            benchmark=data.get("benchmark"),
            score_pp=score,
            excess_return_pp=row.get("excess_return_pp"),
            rank_change_21=row.get("rank_change_21"),
        ),
    )


def _majority_checks(current: Row) -> list[Row]:
    checks = []
    for key, label in (("above_ma50", "MA50"), ("above_ma200", "MA200")):
        pct = ((current.get("participation") or {}).get(key) or {}).get("pct")
        checks.append(
            _check(
                f"Majority above {label}",
                None if pct is None else pct >= 50,
                _pct(pct),
                ">= 50% of eligible symbols",
            )
        )
    return checks


def explain_breadth(data: Row) -> Row:
    current = data["current"]
    checks = _majority_checks(current)
    advances, declines = current.get("advances"), current.get("declines")
    checks.append(
        _check(
            "Advances exceed declines",
            None if advances is None or declines is None else advances > declines,
            f"{advances} advances vs {declines} declines"
            if advances is not None and declines is not None
            else None,
            "advances > declines on the latest session",
        )
    )
    ma50 = ((current.get("participation") or {}).get("above_ma50") or {}).get("pct")
    ma200 = ((current.get("participation") or {}).get("above_ma200") or {}).get("pct")
    summary = (
        f"{_pct(ma50) or 'n/a'} above MA50 and {_pct(ma200) or 'n/a'} above MA200 "
        f"across {current.get('covered')} symbols"
    )
    changes = data.get("changes_pp") or {}
    return _view_explanation(
        summary,
        checks,
        dict(
            advances=advances,
            declines=declines,
            unchanged=current.get("unchanged"),
            unknown_stage=current.get("unknown_stage"),
            above_ma50_change_5d_pp=(changes.get("5") or {}).get("above_ma50"),
            above_ma50_change_20d_pp=(changes.get("20") or {}).get("above_ma50"),
        ),
    )


def explain_rotation_row(row: Row, data: Row) -> Row:
    excess = (row.get("excess_return_pp") or {}).get("63")
    momentum = row.get("momentum_pp")
    checks = [
        _check(
            "Outperforming benchmark (63d)",
            None if excess is None else excess > 0,
            _pct(excess),
            "> 0% excess return over 63 sessions",
        ),
        _check(
            "Strength improving vs 21d ago",
            None if momentum is None else momentum > 0,
            f"{momentum:+.1f}pp" if momentum is not None else None,
            "> 0pp change in 63d excess return",
        ),
    ]
    summary = (
        f"{str(row.get('phase')).replace('_', ' ').title()} vs {data.get('benchmark', 'benchmark')}"
        f" — rank {row.get('rank')} by 63-session excess return"
    )
    return _view_explanation(
        summary,
        checks,
        dict(
            excess_63d_pp=excess,
            momentum_pp=momentum,
            rank_change=row.get("rank_change"),
            ratio=row.get("ratio"),
            ratio_roc_63d_pct=(row.get("ratio_roc_pct") or {}).get("63"),
            ratio_z20=row.get("ratio_z20"),
        ),
    )


def explain_ftd(data: Row) -> Row:
    params = data.get("params") or {}
    gain = params.get("gain_pct", 1.25)
    first, last = params.get("first_day", 4), params.get("last_day", 10)
    events = data.get("events") or []
    latest = events[-1] if events and isinstance(events[-1], dict) else None
    confirmed = data.get("state") == "confirmed"
    if confirmed and latest:
        actual = (
            f"{latest.get('date')}: {latest.get('gain_pct', 0):+.2f}% on "
            f"{latest.get('volume_ratio', 0):.2f}x volume, rally day {latest.get('rally_day')}"
        )
    else:
        actual = f"state {data.get('state')}"
    rally_day = data.get("rally_day")
    pressure = data.get("distribution_pressure") or {}
    dist25 = pressure.get("d25_count")
    checks = [
        _check(
            "FTD confirmed",
            confirmed,
            actual,
            f">= {gain:g}% gain on >1x volume, rally day {first}-{last}",
        ),
        _check(
            "Rally day in window",
            None if rally_day is None else first <= rally_day <= last,
            rally_day,
            f"rally day {first}-{last}",
        ),
        _check(
            "Active distribution days (25 sessions)",
            None if dist25 is None else dist25 == 0,
            dist25,
            "0 active distribution days",
        ),
    ]
    if confirmed and latest:
        summary = f"Confirmed follow-through day on {latest.get('date')}"
    elif data.get("rally_start") is not None:
        summary = (
            f"No confirmed FTD (state {data.get('state')}); "
            f"rally attempt from {data.get('rally_start')}, day {rally_day}"
        )
    else:
        summary = f"No confirmed FTD (state {data.get('state')})"
    return _view_explanation(
        summary,
        checks,
        dict(
            rally_start=data.get("rally_start"),
            rally_low=data.get("rally_low"),
            distribution_5d=pressure.get("d5_count"),
            distribution_15d=pressure.get("d15_count"),
            distribution_25d=dist25,
            stalling_candidates=len(data.get("stalling_candidates_25") or []),
        ),
    )


def explain_regime(data: Row) -> Row:
    ftd_exp = explain_ftd(data["ftd"])
    checks = [*ftd_exp["checks"], *_majority_checks(data["breadth"]["current"])]
    rotation = (data.get("rotation") or {}).get("results") or {}
    phases = [r.get("phase") for r in rotation.values()]
    leading = sum(p in ("leading", "improving") for p in phases)
    lagging = sum(p in ("weakening", "lagging") for p in phases)
    checks.append(
        _check(
            "Leading sectors outnumber lagging",
            leading > lagging,
            f"{leading} leading/improving vs {lagging} weakening/lagging of {len(phases)}",
            "leading side larger than lagging side",
        )
    )
    current = data["breadth"]["current"]
    ma50 = ((current.get("participation") or {}).get("above_ma50") or {}).get("pct")
    summary = (
        f"FTD state {data['ftd'].get('state')}; {_pct(ma50) or 'n/a'} above MA50; "
        f"{leading} of {len(phases)} sectors leading or improving"
    )
    return _view_explanation(
        summary,
        checks,
        dict(
            universe_size=len(data.get("universe") or []),
            advances=current.get("advances"),
            declines=current.get("declines"),
        ),
    )


def explain_frames(data: Row) -> Row:
    checks = []
    for key in ("daily", "weekly", "monthly"):
        frame = (data.get("frames") or {}).get(key) or {}
        trend = frame.get("trend")
        ma20, prior = frame.get("ma20"), frame.get("prior_ma20")
        checks.append(
            _check(
                f"{key.title()} trend up",
                None if trend in (None, "unknown") else trend == "up",
                f"trend {trend}, MA20 {ma20:.2f} vs prior {prior:.2f}"
                if ma20 is not None and prior is not None
                else f"trend {trend} ({frame.get('bars')} bars)",
                "close > MA20 > prior MA20",
            )
        )
    aligned = data.get("aligned_patterns") or []
    for pattern in ("breakout", "vcp"):
        states = {
            key: ((data.get("frames") or {}).get(key) or {}).get(pattern, {}).get("state")
            for key in ("daily", "weekly", "monthly")
        }
        checks.append(
            _check(
                f"{pattern.title()} aligned",
                pattern in aligned,
                ", ".join(f"{k} {v}" for k, v in states.items()),
                "active in all three frames",
            )
        )
    summary = f"Trend alignment: {data.get('trend_alignment')}"
    if aligned:
        summary += f"; aligned patterns: {', '.join(aligned)}"
    evidence = {
        key: (data.get("frames") or {}).get(key, {}).get("trend")
        for key in ("daily", "weekly", "monthly")
    }
    return _view_explanation(summary, checks, evidence)


def explain_structure(data: Row) -> Row:
    trend = data.get("trend") or {}

    def cmp_check(name: str, left: float | None, right: float | None, threshold: str) -> Row:
        return _check(
            name,
            None if left is None or right is None else left > right,
            f"{left:.2f} vs {right:.2f}" if left is not None and right is not None else None,
            threshold,
        )

    close = trend.get("close")
    slope = trend.get("ma200_change_20_pct")
    high252, low252 = trend.get("high_252"), trend.get("low_252")
    checks = [
        cmp_check("Close above MA50", close, trend.get("ma50"), "close > MA50"),
        cmp_check("MA50 above MA150", trend.get("ma50"), trend.get("ma150"), "MA50 > MA150"),
        cmp_check("MA150 above MA200", trend.get("ma150"), trend.get("ma200"), "MA150 > MA200"),
        _check(
            "MA200 rising (20 bars)",
            None if slope is None else slope > 0,
            _pct(slope),
            "MA200 higher than 20 bars ago",
        ),
        _check(
            "Within 25% of 52-week high",
            None if close is None or not high252 else close >= high252 * 0.75,
            _pct(trend.get("from_high_pct")),
            "close >= 75% of 252-session high",
        ),
        _check(
            "At least 30% above 52-week low",
            None if close is None or not low252 else close >= low252 * 1.3,
            _pct(trend.get("from_low_pct")),
            "close >= 130% of 252-session low",
        ),
    ]
    passed_count = sum(c["passed"] is True for c in checks)
    pocket = data.get("pocket_pivot_volume") or {}
    pocket_max = pocket.get("prior_10_max_down_volume")
    checks.append(
        _check(
            "Pocket pivot volume",
            pocket.get("passed"),
            f"max down-bar volume {pocket_max}" if pocket_max is not None else None,
            "up close on volume above prior down-bar maximum",
        )
    )
    rs = data.get("relative_strength") or {}
    ratio = rs.get("ratio")
    checks.append(
        _check(
            "RS ratio new 252 high",
            rs.get("new_252_high"),
            f"ratio {ratio:.4f}" if ratio is not None else None,
            "close/benchmark ratio at its 252-session high",
        )
    )
    up_down = data.get("up_down_volume_50")
    checks.append(
        _check(
            "Up/down volume above 1 (50d)",
            None if up_down is None else up_down > 1,
            f"{up_down:.2f}" if up_down is not None else None,
            "> 1 over 50 sessions",
        )
    )
    summary = f"Trend template {passed_count}/6 passed"
    return _view_explanation(
        summary,
        checks,
        dict(
            adr20_pct=data.get("adr20_pct"),
            atr14_pct=data.get("atr14_pct"),
            volume_5_to_prior_50=data.get("volume_5_to_prior_50"),
            up_down_volume_50=up_down,
        ),
    )


def add_view_explanations(command: str, data: Row) -> Row:
    """Attach ``explanation`` for rank, breadth, rotation, regime, frames, ftd, structure."""
    if command in ("rank", "rotation"):
        explainer = explain_rank_row if command == "rank" else explain_rotation_row
        for row in (data.get("results") or {}).values():
            row["explanation"] = explainer(row, data)
    elif command == "breadth":
        data["explanation"] = explain_breadth(data)
    elif command == "regime":
        data["explanation"] = explain_regime(data)
    elif command == "frames":
        data["explanation"] = explain_frames(data)
    elif command == "ftd":
        data["explanation"] = explain_ftd(data)
    elif command == "structure":
        data["explanation"] = explain_structure(data)
    return data


def _render_checks(lines: list[str], exp: Row) -> None:
    for c in exp["checks"]:
        actual = _show(c["actual"])
        text = (
            f"{actual}" if c["threshold"] is None else f"{actual}  (need {_show(c['threshold'])})"
        )
        lines.append(f"  {_mark(c['passed'])} {c['name']:<26} {text}")
    if exp.get("supporting_checks"):
        lines.append("  Trend template (not required)")
        lines.extend(f"    {_mark(c['passed'])} {c['name']}" for c in exp["supporting_checks"])
    if exp.get("evidence"):
        lines.append("  Evidence")
        lines.extend(
            f"    {k:<22} {_show(v)}" for k, v in exp["evidence"].items() if v not in (None, {})
        )


def render_other(command: str, data: Row) -> str:
    rows = (
        data["results"].items()
        if "results" in data
        else [(data.get("symbol") or command.upper(), data)]
    )
    lines: list[str] = []
    for symbol, row in rows:
        exp = row["explanation"]
        if command == "scan":
            head = (
                "Matched"
                if exp["matched"]
                else "Not matched"
                if exp["matched"] is False
                else "Unknown"
            )
        elif command == "stage":
            head = f"Stage {exp['stage']} ({exp['phase']})"
        elif command == "vcp":
            head = f"VCP — {str(exp['state']).replace('_', ' ').title()}"
        else:
            head = exp.get("summary") or ""
        if command == "vcp":
            lines.append(f"{symbol} {head}")
            if exp.get("rule"):
                lines.append(f"  {exp['rule']}")
        else:
            lines.append(f"{symbol} — {head}" if head else f"{symbol}")
            if exp.get("summary") and exp["summary"] != head:
                lines.append(f"  {exp['summary']}")
        _render_checks(lines, exp)
        lines.append("")
    if command == "scan":
        _render_scan_history(lines, data)
    for symbol, error in (data.get("errors") or {}).items():
        lines.append(f"{symbol}: {error.get('code')} {error.get('message')}")
    return "\n".join(lines).rstrip() or "No results."


def _scan_status(matched: bool | None) -> str:
    return "Matched" if matched else "Not matched" if matched is False else "Unknown"


def _render_scan_history(lines: list[str], data: Row) -> None:
    diff = data.get("diff") or {}
    changed = diff.get("changed") or {}
    if any(
        isinstance(item, dict)
        and (
            "explanation" in (item.get("before") or {})
            or "explanation" in (item.get("after") or {})
        )
        for item in changed.values()
    ):
        lines.append(f"Diff vs {diff.get('as_of')} ({diff.get('sessions')} sessions)")
        for label in ("entered", "exited"):
            if diff.get(label):
                lines.append(f"  {label.title()}: {', '.join(diff[label])}")
        for symbol, item in changed.items():
            before = item.get("before") or {}
            after = item.get("after") or {}
            if "explanation" in before:
                exp = before["explanation"]
                lines.append(f"  {symbol} Before — {_scan_status(exp['matched'])}")
                _render_checks(lines, exp)
            if "explanation" in after:
                exp = after["explanation"]
                lines.append(f"  {symbol} After — {_scan_status(exp['matched'])}")
                _render_checks(lines, exp)
        lines.append("")
    replay = data.get("replay") or {}
    cohorts = replay.get("cohorts") or []
    if any("explanations" in c for c in cohorts):
        lines.append(
            f"Replay ({replay.get('sessions')} sessions, {replay.get('holding_days')}d hold)"
        )
        for cohort in cohorts:
            selected = ", ".join(cohort.get("selected") or []) or "none"
            ret = cohort.get("return_pct")
            ret_text = (
                f", return {ret:+.2f}%"
                if ret is not None
                else (" (unavailable)" if cohort.get("end") else " (open)")
            )
            lines.append(f"  {cohort.get('as_of')} — selected: {selected}{ret_text}")
            for symbol, exp in (cohort.get("explanations") or {}).items():
                lines.append(f"    {symbol} — {_scan_status(exp['matched'])}")
                _render_checks(lines, exp)
        lines.append("")


def _mark(passed: bool | None) -> str:
    return "✓" if passed is True else "✗" if passed is False else "?"


def _render_pattern_checks(lines: list[str], exp: Row, *, indent: str) -> None:
    if indent == "  " and exp.get("rule"):
        lines.append(f"{indent}{exp['rule']}")
    for c in exp["checks"]:
        actual = _show(c["actual"])
        text = (
            f"{actual}" if c["threshold"] is None else f"{actual}  (need {_show(c['threshold'])})"
        )
        lines.append(f"{indent}{_mark(c['passed'])} {c['name']:<22} {text}")
    if exp["coverage"] == "evidence_only":
        lines.append(f"{indent}(detector reports evidence only; no per-rule checks)")
    if exp["supporting_checks"]:
        lines.append(f"{indent}Trend template (not required)")
        for c in exp["supporting_checks"]:
            lines.append(f"{indent}  {_mark(c['passed'])} {c['name']}")
    if exp["evidence"]:
        lines.append(f"{indent}Evidence")
        pad = indent + "  "
        for k, v in exp["evidence"].items():
            lines.append(f"{pad}{k:<22} {_show(v)}")


def render_text(data: Row) -> str:
    """Human checklist for --explain --format table."""
    rows = data["results"].items() if "results" in data else [(data.get("symbol"), data)]
    lines: list[str] = []
    for symbol, row in rows:
        for name, result in (row.get("patterns") or {}).items():
            exp = result.get("explanation")
            if not exp:
                continue
            lines.append(f"{symbol} {name.upper()} — {str(exp['state']).replace('_', ' ').title()}")
            if exp.get("matched_on"):
                note = f"  Matched on {exp['matched_on']}"
                current_state = exp.get("current_state")
                if current_state and current_state != exp["state"]:
                    note += f"; cutoff {str(current_state).replace('_', ' ')}"
                lines.append(note)
            _render_pattern_checks(lines, exp, indent="  ")
            cutoff = exp.get("current")
            if cutoff:
                title = str(cutoff["state"]).replace("_", " ").title()
                lines.append(f"  Cutoff — {title}")
                _render_pattern_checks(lines, cutoff, indent="    ")
            lines.append("")
    for symbol, error in (data.get("errors") or {}).items():
        lines.append(f"{symbol}: {error.get('code')} {error.get('message')}")
    return "\n".join(lines).rstrip() or "No pattern results."
