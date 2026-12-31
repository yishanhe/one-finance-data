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
