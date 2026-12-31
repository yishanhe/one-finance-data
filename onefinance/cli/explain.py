"""Explain one symbol's detector result as rule checks and supporting evidence.

A check is a rule the detector applies to decide the state; evidence is context
the detector reports but does not use for the state (trend template, volume).
Each check holds ``passed`` as true, false or null (not evaluable).
"""

from typing import Any

from onefinance.cli.catalog import RULES

Row = dict[str, Any]

_MATCHED = {"matched", "contracting", "broken_out", "active", "confirmed"}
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


_EXPLAINERS = {"vcp": _vcp, "tight-closes": _tight_closes, "three-weeks-tight": _three_weeks_tight}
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
    if explainer is not None:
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
        matched=None if state in (None, "insufficient_data") else state in _MATCHED,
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
