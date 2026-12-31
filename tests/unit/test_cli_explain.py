from collections.abc import Sequence

from onefinance.cli.explain import add_explanations, explain_pattern, render_text
from onefinance.core.models import PriceBar

VCP = dict(
    state="no_pattern",
    contractions=[
        dict(depth_pct=22.0, low=100.0),
        dict(depth_pct=15.0, low=105.0),
        dict(depth_pct=12.0, low=110.0),
    ],
    pivot_price=130.0,
    from_pivot_pct=-3.2,
    declining_leg_volume=True,
    trend_checks=dict(close_above_ma50=True, ma200_rising=None),
)


def test_vcp_reports_failed_final_depth() -> None:
    exp = explain_pattern("vcp", VCP, dict(min_contractions=2, max_final_depth_pct=10.0))
    assert exp["matched"] is False and exp["coverage"] == "rules"
    assert exp["failed"] == ["Final depth"]
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["Contractions"]["passed"] and checks["Contractions"]["actual"] == 3
    assert checks["Declining depth"]["actual"] == "22.0% -> 15.0% -> 12.0%"
    assert checks["Rising lows"]["passed"] is True
    assert "Holds last leg low" not in checks
    assert [c["passed"] for c in exp["supporting_checks"]] == [True, None]
    assert exp["evidence"]["trend_checks_passed"] == 1


def test_vcp_without_legs_is_unknown_not_failed() -> None:
    exp = explain_pattern("vcp", dict(state="no_pattern", contractions=[]), {})
    assert exp["failed"] == ["Contractions"]
    assert set(exp["unknown"]) == {"Declining depth", "Rising lows", "Final depth"}


def test_insufficient_data_has_null_matched() -> None:
    assert explain_pattern("nr7", dict(state="insufficient_data"), {})["matched"] is None


def test_other_detectors_report_evidence_only() -> None:
    exp = explain_pattern("hammer", dict(state="matched", pivot_price=10.0, events=[1]), {})
    assert exp["coverage"] == "evidence_only" and exp["checks"] == []
    assert exp["evidence"] == {"pivot_price": 10.0} and exp["matched"] is True


def test_batch_and_text_rendering() -> None:
    data = dict(
        results=dict(
            NVDA=dict(
                params=dict(max_final_depth_pct=10.0),
                patterns={"vcp": dict(VCP), "tight-closes": dict(state="matched", spread_pct=1.5)},
            )
        ),
        errors=dict(BAD=dict(code="INVALID_ARGUMENT", message="bad symbol")),
    )
    add_explanations(data)
    text = render_text(data)
    assert "NVDA VCP — No Pattern" in text
    assert "✗ Final depth" in text and "✓ 5-close spread" in text
    assert "BAD: INVALID_ARGUMENT" in text


def test_single_leg_cannot_show_contraction_sequence() -> None:
    result = dict(state="no_pattern", contractions=[dict(depth_pct=8.0, low=1.0)])
    exp = explain_pattern("vcp", result, {})
    assert exp["unknown"] == ["Declining depth", "Rising lows"]


def test_scan_explanation_lists_failed_filters() -> None:
    from onefinance.cli.explain import add_scan_explanations

    row = dict(
        matched=False,
        checks=dict(stage=True, rs=False, pivot=None),
        stage=2,
        rs_percentile=55.0,
        pivot_distance_pct=None,
        evidence={},
        trend_checks={},
    )
    data = add_scan_explanations(
        dict(results=dict(AAA=row)), dict(stage=2, rs_min=80, max_pivot_distance=5)
    )
    exp = data["results"]["AAA"]["explanation"]
    assert exp["failed"] == ["RS percentile"] and exp["unknown"] == ["Distance to pivot"]
    assert "_filters" not in data["results"]["AAA"]
    assert exp["checks"][1]["threshold"] == ">= 80"


def test_stage_explanation_shows_pending_transition() -> None:
    from onefinance.cli.explain import explain_stage

    row = dict(
        stage=4,
        phase="declining",
        transition="pending",
        candidate_phase="advancing",
        candidate_weeks=1,
        params=dict(slope_threshold_pct=1.0, flat_band_pct=10.0, confirmation_weeks=2),
        weinstein=dict(
            close=10.0,
            ma30w=9.0,
            ma30w_slope_4w_pct=2.0,
            distance_pct=11.0,
            last_directional_stage=4,
        ),
    )
    exp = explain_stage(row)
    checks = {c["name"]: c["passed"] for c in exp["checks"]}
    assert checks["Stage 2 candidate"] is True and checks["Candidate confirmed"] is False
    assert "pending" not in exp["summary"] and "still declining" in exp["summary"]


def _bars(closes: Sequence[float], spread: float = 1.0) -> list[PriceBar]:
    from datetime import UTC, date, datetime, timedelta

    from onefinance.core.models import PriceBar

    start = date(2026, 1, 1)
    return [
        PriceBar(
            symbol="T",
            date=start + timedelta(days=i),
            open=c,
            high=c + spread,
            low=c - spread,
            close=c,
            adj_close=c,
            volume=1000,
            source="test",
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        for i, c in enumerate(closes)
    ]


def test_flat_base_near_miss_reports_depth_diagnostics() -> None:
    from onefinance.indicators.bases import BASE_RULES, scan_base

    result = scan_base(_bars([100 + (i % 2) * 40 for i in range(60)]), BASE_RULES["flat-base"])
    assert result["state"] == "no_pattern" and result["diagnostics"]["failed_depth"] > 0
    exp = explain_pattern("flat-base", result, {})
    assert exp["coverage"] == "rules" and exp["failed"] == ["Depth"]


def test_found_base_reports_passing_checks() -> None:
    from onefinance.indicators.bases import BASE_RULES, scan_base

    result = scan_base(_bars([100 + (i % 2) * 3 for i in range(60)]), BASE_RULES["flat-base"])
    exp = explain_pattern("flat-base", result, {})
    assert result["state"] == "consolidating" and exp["matched"] is True
    assert exp["failed"] == [] and {c["name"] for c in exp["checks"]} == {"Sessions", "Depth"}


def test_breakout_reports_distance_to_prior_high() -> None:
    from onefinance.indicators.formations import breakout

    result = breakout(_bars([100.0] * 25))
    exp = explain_pattern("breakout", result, {})
    assert exp["failed"] == ["Close above prior 20-bar high"]


def test_double_bottom_near_miss_reports_rebound_diagnostics() -> None:
    from onefinance.indicators.formations import double_bottom

    closes = [95, 90, 94, *[92] * 8, 90, 92, 94]
    result = double_bottom(_bars(closes, spread=0.1), 1)
    assert result["state"] == "no_pattern" and result["diagnostics"]["failed_neckline"] == 1
    exp = explain_pattern("double-bottom", result, {})
    assert exp["coverage"] == "rules" and exp["failed"] == ["Neckline rebound"]
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["Neckline rebound"]["actual"] == "4.7%"
    assert checks["Troughs within 5%"]["passed"] is True


def test_forming_double_bottom_counts_as_matched() -> None:
    from onefinance.indicators.formations import double_bottom

    closes = [95, 90, 93, 96, 99, 102, 100, 98, 96, 94, 92, 89, 92]
    result = double_bottom(_bars(closes, spread=0.1), 1)
    exp = explain_pattern("double-bottom", result, {})
    assert result["state"] == "forming" and exp["matched"] is True
    assert exp["failed"] == [] and all(c["passed"] for c in exp["checks"])


def _cup_closes(handle: list[float]) -> list[float]:
    bowl = [100 - i * 2 for i in range(10)] + [80] * 10 + [82 + i * 2 for i in range(10)]
    return [97, *bowl, 99, *handle]


def test_cup_near_miss_reports_handle_diagnostics() -> None:
    from onefinance.indicators.formations import cup_handle

    result = cup_handle(_bars(_cup_closes([92, 96, 97, 98, 102]), spread=0.1), 1)
    assert result["state"] == "no_pattern" and result["diagnostics"]["failed_handle"] == 1
    exp = explain_pattern("cup-with-handle", result, {})
    assert exp["coverage"] == "rules" and exp["failed"] == ["Handle pullback"]
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["Handle pullback"]["actual"] == "8.2% (limit 6.7% for that cup)"
    assert checks["Cup depth and containment"]["passed"] is True


def test_found_cup_reports_passing_checks() -> None:
    from onefinance.indicators.formations import cup_handle

    result = cup_handle(_bars(_cup_closes([97, 96, 97, 98]), spread=0.1), 1)
    exp = explain_pattern("cup-with-handle", result, {})
    assert result["state"] == "forming" and exp["matched"] is True
    assert exp["failed"] == []
    assert {c["name"] for c in exp["checks"]} == {
        "Rims within 5%",
        "Cup depth",
        "Handle pullback",
    }
