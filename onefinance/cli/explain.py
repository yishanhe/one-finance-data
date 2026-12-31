"""Explain one symbol's detector result as rule checks and supporting evidence.

A check is a rule the detector applies to decide the state; evidence is context
the detector reports but does not use for the state (trend template, volume).
Each check holds ``passed`` as true, false or null (not evaluable).
"""

from typing import Any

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
}
_SKIP = {"state", "current_state", "trend", "trend_checks", "contractions", "explanation"}


def _scalar_evidence(result: Row) -> Row:
    return {
        k: v
        for k, v in result.items()
        if k not in _SKIP and (v is None or isinstance(v, bool | int | float | str))
    }


def explain_pattern(name: str, result: Row, params: Row) -> Row:
    state = result.get("current_state") or result.get("state")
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
                result["explanation"] = explain_pattern(name, result, params)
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
)


def _scan_actual(name: str, row: Row) -> tuple[Any, Any]:
    values = (row.get("fundamentals") or {}).get("values") or {}
    filters = row.get("_filters") or {}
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
    limits = dict(
        pe_ratio=f"0 < x <= {filters.get('max_pe')}",
        return_on_equity=f"x >= {filters.get('min_roe_pct')}%",
        net_margin=f"x >= {filters.get('min_net_margin_pct')}%",
        debt_to_equity=f"0 <= x <= {filters.get('max_debt_equity')}",
    )
    return values.get(name), limits.get(name)


def add_scan_explanations(data: Row, filters: Row) -> Row:
    """Attach ``explanation`` to each scan row, listing every filter that applied."""
    for row in data["results"].values():
        row["_filters"] = filters
        checks = [
            _check(_FILTER_LABELS.get(name, name), passed, *_scan_actual(name, row))
            for name, passed in row["checks"].items()
        ]
        row.pop("_filters")
        row["explanation"] = dict(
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
    rows = data["results"].items() if "results" in data else [(data.get("symbol"), data)]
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
        else:
            head = f"Stage {exp['stage']} ({exp['phase']})"
        lines.append(f"{symbol} — {head}")
        if exp.get("summary"):
            lines.append(f"  {exp['summary']}")
        _render_checks(lines, exp)
        lines.append("")
    for symbol, error in (data.get("errors") or {}).items():
        lines.append(f"{symbol}: {error.get('code')} {error.get('message')}")
    return "\n".join(lines).rstrip() or "No results."


def _mark(passed: bool | None) -> str:
    return "✓" if passed is True else "✗" if passed is False else "?"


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
            if exp["rule"]:
                lines.append(f"  {exp['rule']}")
            for c in exp["checks"]:
                actual = _show(c["actual"])
                text = (
                    f"{actual}"
                    if c["threshold"] is None
                    else f"{actual}  (need {_show(c['threshold'])})"
                )
                lines.append(f"  {_mark(c['passed'])} {c['name']:<22} {text}")
            if exp["coverage"] == "evidence_only":
                lines.append("  (detector reports evidence only; no per-rule checks)")
            if exp["supporting_checks"]:
                lines.append("  Trend template (not required)")
                for c in exp["supporting_checks"]:
                    lines.append(f"    {_mark(c['passed'])} {c['name']}")
            if exp["evidence"]:
                lines.append("  Evidence")
                for k, v in exp["evidence"].items():
                    lines.append(f"    {k:<22} {_show(v)}")
            lines.append("")
    for symbol, error in (data.get("errors") or {}).items():
        lines.append(f"{symbol}: {error.get('code')} {error.get('message')}")
    return "\n".join(lines).rstrip() or "No pattern results."
