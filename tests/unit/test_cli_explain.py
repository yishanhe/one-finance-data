from collections.abc import Sequence
from typing import Any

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


def test_explain_uses_match_snapshot_when_cutoff_state_differs() -> None:
    result = dict(
        state="matched",
        current_state="no_pattern",
        daily_range=2.56,
        previous_min=4.46,
    )
    exp = explain_pattern("nr7", result, {})
    assert exp["state"] == "matched" and exp["matched"] is True
    assert exp["failed"] == []


def test_within_explain_keeps_cutoff_checks_on_ended_match() -> None:
    data: dict[str, Any] = dict(
        params={},
        patterns={
            "nr7": dict(
                state="matched",
                current_state="no_pattern",
                matched_on="2024-01-04",
                daily_range=2.56,
                previous_min=4.46,
                current=dict(state="no_pattern", daily_range=5.24, previous_min=3.69),
            )
        },
    )
    add_explanations(data)
    exp = data["patterns"]["nr7"]["explanation"]
    assert exp["matched"] is True and exp["failed"] == []
    assert exp["matched_on"] == "2024-01-04" and exp["current_state"] == "no_pattern"
    assert exp["current"]["matched"] is False
    assert exp["current"]["failed"] == ["Narrowest range of 7"]
    text = render_text(data)
    assert "NR7 — Matched" in text
    assert "Matched on 2024-01-04; cutoff no pattern" in text
    assert "Cutoff — No Pattern" in text
    assert "✗ Narrowest range of 7" in text


def test_other_detectors_report_evidence_only() -> None:
    exp = explain_pattern(
        "custom-detector", dict(state="matched", pivot_price=10.0, events=[1]), {}
    )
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


def test_rs_lead_reports_ratio_and_price_checks() -> None:
    result = dict(
        state="no_pattern",
        ratio=1.2,
        previous_ratio_high=1.25,
        previous_price_high=110.0,
        high=105.0,
    )
    exp = explain_pattern("rs-lead", result, {})
    assert exp["coverage"] == "rules" and exp["failed"] == ["RS ratio at new high"]
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["RS ratio at new high"]["actual"] == "1.2000 vs prior high 1.2500"
    assert checks["Price not at new high"]["passed"] is True
    leading = explain_pattern("rs-lead", {**result, "state": "leading", "ratio": 1.3}, {})
    assert leading["matched"] is True and leading["failed"] == []


def test_pocket_pivot_reports_failed_volume() -> None:
    result = dict(
        state="no_pattern",
        passed=False,
        prior_10_max_down_volume=2000,
        prior_depth_pct=10.0,
        ma10=100.0,
        ma50=95.0,
        volume=1500,
        close=104.0,
    )
    exp = explain_pattern("pocket-pivot", result, {})
    assert exp["failed"] == ["Pocket volume"]
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["Close above MA50"]["passed"] is True
    assert checks["Close near MA10"]["passed"] is True


def test_ma_reclaim_reports_each_average() -> None:
    from onefinance.indicators.continuation import scan_continuation

    result = scan_continuation(_bars([100] * 200 + [105], spread=0.1), ["ma-reclaim"])["ma-reclaim"]
    exp = explain_pattern("ma-reclaim", result, {})
    assert exp["matched"] is True and exp["failed"] == []
    assert {c["name"] for c in exp["checks"]} == {
        "Close recovers EMA21",
        "Close recovers MA50",
        "Close recovers MA200",
    }


def test_ema_pullback_and_ma50_bounce_checks() -> None:
    from onefinance.indicators.continuation import scan_continuation

    rows = _bars(list(range(100, 170)), spread=0.1)
    rows[-1] = rows[-1].model_copy(update={"low": 140})
    results = scan_continuation(rows, ["ema-pullback", "ma50-bounce"])
    ema_exp = explain_pattern("ema-pullback", results["ema-pullback"], {})
    assert ema_exp["matched"] is True and ema_exp["failed"] == []
    bounce_exp = explain_pattern("ma50-bounce", results["ma50-bounce"], {})
    assert bounce_exp["matched"] is True and bounce_exp["failed"] == []
    checks = {c["name"]: c for c in bounce_exp["checks"]}
    assert checks["Prior 10 bars above MA50"]["actual"] == "10/10 held"


def test_volume_dry_up_reports_decline_and_ratio() -> None:
    from onefinance.indicators.continuation import scan_continuation

    rows = _bars([100] * 20 + [99] * 5, spread=0.1)
    rows[-5:] = [b.model_copy(update={"volume": 10}) for b in rows[-5:]]
    result = scan_continuation(rows, ["volume-dry-up"])["volume-dry-up"]
    exp = explain_pattern("volume-dry-up", result, {})
    assert exp["matched"] is True and exp["failed"] == []
    checks = {c["name"]: c for c in exp["checks"]}
    assert checks["5-bar decline"]["actual"] == "-1.0%"
    assert checks["Volume dry-up"]["actual"] == "0.01x"


def test_nr7_and_inside_day_checks() -> None:
    from onefinance.indicators.continuation import scan_continuation

    rows = _bars([99, 101] * 64 + [100] * 20, spread=0.1)
    rows[-1] = rows[-1].model_copy(update={"low": 99.95, "high": 100.05})
    results = scan_continuation(rows, ["nr7", "inside-day"])
    for name in ("nr7", "inside-day"):
        exp = explain_pattern(name, results[name], {})
        assert exp["matched"] is True and exp["failed"] == [], name
    failed = explain_pattern("nr7", dict(state="no_pattern", daily_range=5.0, previous_min=3.0), {})
    assert failed["failed"] == ["Narrowest range of 7"]


def test_rank_and_rotation_explanations() -> None:
    from onefinance.cli.explain import add_view_explanations

    rank_data: dict[str, Any] = dict(
        benchmark="SPY",
        ranked=2,
        results=dict(
            AAA=dict(score_pp=-1.5, percentile=0.0, rs_high_252=False, rank=2, rank_change_21=-1),
            BBB=dict(score_pp=3.0, percentile=100.0, rs_high_252=True, rank=1, rank_change_21=1),
        ),
    )
    add_view_explanations("rank", rank_data)
    aaa = rank_data["results"]["AAA"]["explanation"]
    assert aaa["summary"].startswith("Rank 2 of 2")
    assert aaa["failed"] == [
        "Weighted score positive",
        "Above median percentile",
        "RS ratio new 252 high",
    ]
    assert rank_data["results"]["BBB"]["explanation"]["failed"] == []

    rotation_data: dict[str, Any] = dict(
        benchmark="SPY",
        results=dict(
            XLK=dict(
                phase="weakening",
                excess_return_pp={"63": -2.0},
                momentum_pp=-0.5,
                rank=3,
                rank_change={"5": 0, "21": 1},
            )
        ),
    )
    add_view_explanations("rotation", rotation_data)
    exp = rotation_data["results"]["XLK"]["explanation"]
    assert exp["summary"].startswith("Weakening vs SPY")
    assert exp["failed"] == ["Outperforming benchmark (63d)", "Strength improving vs 21d ago"]


def _breadth_payload(
    ma50_pct: float, ma200_pct: float, advances: int, declines: int
) -> dict[str, Any]:
    return dict(
        current=dict(
            covered=10,
            advances=advances,
            declines=declines,
            unchanged=1,
            unknown_stage=0,
            participation=dict(
                above_ma50=dict(count=1, eligible=10, pct=ma50_pct),
                above_ma200=dict(count=1, eligible=10, pct=ma200_pct),
            ),
        ),
        previous={},
        changes_pp={"5": {"above_ma50": 2.0}, "20": {"above_ma50": -1.0}},
    )


def test_breadth_and_regime_explanations() -> None:
    from onefinance.cli.explain import explain_breadth, explain_regime

    exp = explain_breadth(_breadth_payload(40.0, 60.0, 3, 5))
    assert exp["failed"] == ["Majority above MA50", "Advances exceed declines"]
    assert "40.0% above MA50" in exp["summary"]

    regime_data = dict(
        universe=["XLK", "XLF"],
        ftd=dict(
            state="confirmed",
            rally_day=5,
            rally_start=None,
            rally_low=100.0,
            events=[dict(date="2026-12-01", gain_pct=1.5, volume_ratio=1.2, rally_day=5)],
            distribution_pressure=dict(d5_count=0, d15_count=0, d25_count=0),
            stalling_candidates_25=[],
            params={},
        ),
        breadth=_breadth_payload(70.0, 80.0, 8, 2),
        rotation=dict(
            results=dict(
                XLK=dict(phase="leading"),
                XLF=dict(phase="improving"),
            )
        ),
    )
    regime_exp = explain_regime(regime_data)
    assert "FTD state confirmed" in regime_exp["summary"]
    assert regime_exp["failed"] == []
    names = {c["name"] for c in regime_exp["checks"]}
    assert "Leading sectors outnumber lagging" in names and "FTD confirmed" in names


def test_frames_ftd_and_structure_explanations() -> None:
    from onefinance.cli.explain import explain_frames, explain_ftd, explain_structure, render_other
    from onefinance.cli.views import summarize

    frame = dict(
        trend="up",
        ma20=100.0,
        prior_ma20=98.0,
        bars=30,
        breakout=dict(state="broken_out"),
        vcp=dict(state="contracting"),
    )
    mixed = {**frame, "trend": "mixed", "vcp": dict(state="no_pattern")}
    frames_data = dict(
        symbol="AAA",
        frames=dict(daily=frame, weekly=frame, monthly=mixed),
        trend_alignment="mixed",
        aligned_patterns=["breakout"],
    )
    exp = explain_frames(frames_data)
    assert exp["failed"] == ["Monthly trend up", "Vcp aligned"]
    assert "Trend alignment: mixed" in exp["summary"]

    ftd_data = dict(
        symbol="SPY",
        state="confirmed",
        rally_day=5,
        rally_start="2026-11-24",
        rally_low=100.0,
        events=[dict(date="2026-12-01", gain_pct=1.5, volume_ratio=1.2, rally_day=5)],
        distribution_pressure=dict(d5_count=1, d15_count=2, d25_count=3),
        stalling_candidates_25=[dict(date="2026-12-02")],
        params=dict(gain_pct=1.25, first_day=4, last_day=10),
    )
    ftd_exp = explain_ftd(ftd_data)
    assert ftd_exp["failed"] == ["Active distribution days (25 sessions)"]
    assert "Confirmed follow-through day" in ftd_exp["summary"]
    ftd_data["explanation"] = ftd_exp
    assert summarize("ftd", ftd_data)["explanation"] is ftd_exp
    text = render_other("ftd", ftd_data)
    assert text.startswith("SPY — Confirmed follow-through day")
    assert "✓ FTD confirmed" in text

    structure_data = dict(
        trend=dict(
            close=110.0,
            ma50=100.0,
            ma150=99.0,
            ma200=98.0,
            ma200_change_20_pct=1.0,
            high_252=120.0,
            low_252=80.0,
            from_high_pct=-8.3,
            from_low_pct=37.5,
        ),
        pocket_pivot_volume=dict(passed=True, prior_10_max_down_volume=1000),
        relative_strength=dict(new_252_high=False, ratio=1.2345),
        up_down_volume_50=1.4,
        adr20_pct=3.0,
        atr14_pct=2.0,
        volume_5_to_prior_50=0.8,
    )
    structure_exp = explain_structure(structure_data)
    assert structure_exp["summary"] == "Trend template 6/6 passed"
    assert structure_exp["failed"] == ["RS ratio new 252 high"]


def test_client_rank_explain_flag() -> None:
    from datetime import UTC, date, datetime, timedelta
    from unittest.mock import Mock

    from onefinance.core.client import OneFinanceClient
    from onefinance.core.models import PriceBar
    from onefinance.core.series import build_price_series

    bars = [
        PriceBar(
            symbol="SPY",
            date=date(2024, 1, 5) - timedelta(days=279 - i),
            open=c,
            high=c + 0.1,
            low=c - 0.1,
            close=c,
            adj_close=c,
            volume=100,
            source="test",
            split_adjusted=True,
            fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
        for i, c in enumerate(100 + i * 0.1 for i in range(280))
    ]
    client = Mock()
    client.get_rank = OneFinanceClient.get_rank.__get__(client)
    client.get_price_series.return_value = build_price_series(
        "SPY", bars, bars[0].date, bars[-1].date
    )
    plain = client.get_rank(["SPY", "AAPL"], as_of="2024-01-05")
    assert "explanation" not in plain["data"]["results"]["SPY"]
    explained = client.get_rank(["SPY", "AAPL"], as_of="2024-01-05", explain=True)
    assert explained["metadata"]["explain"] is True
    exp = explained["data"]["results"]["SPY"]["explanation"]
    assert exp["summary"].startswith("Rank ")
    assert {c["name"] for c in exp["checks"]} == {
        "Weighted score positive",
        "Above median percentile",
        "RS ratio new 252 high",
    }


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


def test_vcp_command_and_client_explain() -> None:
    from datetime import UTC, date, datetime, timedelta
    from unittest.mock import Mock

    from onefinance.cli.explain import add_vcp_explanation, render_other
    from onefinance.cli.views import summarize
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.models import PriceBar
    from onefinance.core.series import build_price_series

    data: dict[str, Any] = dict(symbol="NVDA", params=dict(max_final_depth_pct=10.0), **VCP)
    add_vcp_explanation(data)
    assert data["explanation"]["failed"] == ["Final depth"]
    assert summarize("vcp", data)["explanation"] is data["explanation"]
    text = render_other("vcp", data)
    assert text.startswith("NVDA VCP — No Pattern")
    assert "✗ Final depth" in text

    bars = [
        PriceBar(
            symbol="SPY",
            date=date(2024, 1, 5) - timedelta(days=279 - i),
            open=c,
            high=c + 0.1,
            low=c - 0.1,
            close=c,
            adj_close=c,
            volume=100,
            source="test",
            split_adjusted=True,
            fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
        for i, c in enumerate(100 + i * 0.1 for i in range(280))
    ]
    client = Mock()
    client.get_vcp = OneFinanceClient.get_vcp.__get__(client)
    client.get_price_series.return_value = build_price_series(
        "SPY", bars, bars[0].date, bars[-1].date
    )
    plain = client.get_vcp("SPY", as_of="2024-01-05")
    assert "explanation" not in plain["data"]
    explained = client.get_vcp("SPY", as_of="2024-01-05", explain=True)
    assert explained["metadata"]["explain"] is True
    assert explained["data"]["explanation"]["coverage"] == "rules"


def test_threshold_and_event_detectors_explain() -> None:
    from onefinance.indicators.continuation import scan_continuation
    from onefinance.indicators.events import relative_signal
    from onefinance.indicators.growth import scan_growth
    from onefinance.indicators.levels import scan_levels
    from onefinance.indicators.momentum import scan_momentum

    flat = _bars([100.0] * 260, spread=0.5)
    cont_names = [
        "first-pullback",
        "power-trend",
        "ma-cross",
        "bb-squeeze",
        "ttm-squeeze",
        "atr-contraction",
        "volatility-expansion",
    ]
    cont = scan_continuation(flat, cont_names)
    for name in cont_names:
        exp = explain_pattern(name, cont[name], {})
        assert exp["coverage"] == "rules", name
        assert exp["checks"], name

    up = _bars([100 + i * 0.5 for i in range(260)], spread=0.5)
    mom_names = ["momentum-burst", "52-week-high", "gap-and-go", "breakaway-gap"]
    mom = scan_momentum(up, mom_names)
    for name in mom_names:
        exp = explain_pattern(name, mom[name], {})
        assert exp["coverage"] == "rules", name
        assert (exp["matched"] is True) == (exp["failed"] == []), (name, exp)

    # Triggered gap-and-go and ma-cross have no failed checks
    burst = list(flat)
    burst[-1] = burst[-1].model_copy(
        update=dict(open=103, low=102.5, high=106, close=105.8, volume=3000)
    )
    assert (
        explain_pattern("gap-and-go", scan_momentum(burst, ["gap-and-go"])["gap-and-go"], {})[
            "failed"
        ]
        == []
    )
    cross_rows = _bars([100.0] * 200 + [110.0], spread=0.1)
    assert (
        explain_pattern("ma-cross", scan_continuation(cross_rows, ["ma-cross"])["ma-cross"], {})[
            "failed"
        ]
        == []
    )

    growth_names = [
        "volume-climax",
        "distribution-cluster",
        "climax-top",
        "buyable-gap-up",
        "late-stage-failure",
    ]
    growth = scan_growth(flat, growth_names, 2)
    for name in growth_names:
        exp = explain_pattern(name, growth[name], {})
        assert exp["coverage"] == "rules", name
        assert exp["failed"], (name, exp)

    bgu_rows = list(flat)
    bgu_rows[-1] = bgu_rows[-1].model_copy(
        update=dict(open=106, low=105.5, high=108, close=107, volume=2500)
    )
    bgu = scan_growth(bgu_rows, ["buyable-gap-up"], 2)["buyable-gap-up"]
    bgu_exp = explain_pattern("buyable-gap-up", bgu, {})
    assert bgu["state"] == "holding" and bgu_exp["failed"] == []

    for name in ("rs-divergence", "rs-breakdown", "bearish-rs-divergence"):
        exp = explain_pattern(name, relative_signal(flat, flat, name), {})
        assert exp["coverage"] == "rules" and exp["failed"], (name, exp)

    hold_ok = scan_levels(_bars([105.0] * 5), ["level-hold"], 1, 100.0)["level-hold"]
    assert explain_pattern("level-hold", hold_ok, {})["failed"] == []
    hold_no = scan_levels(_bars([105.0, 105.0]), ["level-hold"], 1, 100.0)["level-hold"]
    assert explain_pattern("level-hold", hold_no, {})["checks"] == []
    hold_short = scan_levels(_bars([99.0, 101.0, 101.0]), ["level-hold"], 1, 100.0)["level-hold"]
    assert explain_pattern("level-hold", hold_short, {})["failed"] == [
        "Consecutive sessions on same side"
    ]


def test_level_detectors_explain() -> None:
    from onefinance.indicators.levels import scan_levels

    sup_rows = _bars([105, 100, 105, 100, 104, 100.5], spread=0.1)
    sup_hit = scan_levels(sup_rows, ["support-bounce"], 1, None)["support-bounce"]
    assert explain_pattern("support-bounce", sup_hit, {})["failed"] == []

    res_rows = _bars([95, 100, 95, 100, 96, 99.5], spread=0.1)
    res_hit = scan_levels(res_rows, ["resistance-rejection"], 1, None)["resistance-rejection"]
    assert explain_pattern("resistance-rejection", res_hit, {})["failed"] == []

    flip_rows = _bars([95, 100, 95, 100, 96, 102, 100.5], spread=0.1)
    flip_hit = scan_levels(flip_rows, ["sr-flip"], 1, None)["sr-flip"]
    assert explain_pattern("sr-flip", flip_hit, {})["failed"] == []
    flip_miss = scan_levels(flip_rows, ["sr-flip"], 1, 110.0)["sr-flip"]
    flip_exp = explain_pattern("sr-flip", flip_miss, {})
    assert flip_exp["failed"] == ["Retest and hold/reject"]
    assert flip_exp["unknown"] == ["Prior role-reversal crossover"]

    bd_rows = _bars([100] * 20 + [96, 98, 98, 101], spread=0.1)
    for i in (21, 22):
        bd_rows[i] = bd_rows[i].model_copy(update={"high": 100})
    bd_hit = scan_levels(bd_rows[:21], ["breakdown"], 1, None)["breakdown"]
    assert explain_pattern("breakdown", bd_hit, {})["failed"] == []
    bd_inv = scan_levels(bd_rows, ["breakdown"], 1, None)["breakdown"]
    assert explain_pattern("breakdown", bd_inv, {})["failed"] == ["Breakdown still active"]
    bd_miss = scan_levels(bd_rows[:21], ["breakdown"], 1, 95.0)["breakdown"]
    assert explain_pattern("breakdown", bd_miss, {})["failed"] == ["Close below support"]
    ret_hit = scan_levels(bd_rows[:22], ["breakdown-retest"], 1, None)["breakdown-retest"]
    assert explain_pattern("breakdown-retest", ret_hit, {})["failed"] == []
    ret_miss = scan_levels(bd_rows[:23], ["breakdown-retest"], 1, None)["breakdown-retest"]
    assert explain_pattern("breakdown-retest", ret_miss, {})["failed"] == ["First retest today"]

    gap_rows = _bars([100, 110, 111, 111, 100, 100], spread=0.1)
    for i in (2, 3):
        gap_rows[i] = gap_rows[i].model_copy(update={"low": 105})
    gap_hit = scan_levels(gap_rows[:3], ["gap-fill", "gap-support"], 1, None)
    assert explain_pattern("gap-fill", gap_hit["gap-fill"], {})["failed"] == []
    assert explain_pattern("gap-support", gap_hit["gap-support"], {})["failed"] == []
    gap_miss = scan_levels(gap_rows[:4], ["gap-fill", "gap-support"], 1, None)
    assert explain_pattern("gap-fill", gap_miss["gap-fill"], {})["failed"] == [
        "Price enters or fills gap"
    ]
    assert explain_pattern("gap-support", gap_miss["gap-support"], {})["failed"] == []
    no_gap = scan_levels(_bars([100, 101, 102, 103], spread=0.5), ["gap-support"], 1, None)[
        "gap-support"
    ]
    assert explain_pattern("gap-support", no_gap, {})["failed"] == ["Open upward gap exists"]


def test_candlestick_detectors_explain() -> None:
    from onefinance.indicators.candles import scan_candles

    cases = [
        ("hammer", [(100, 100, 90, 99)]),
        ("shooting-star", [(99, 110, 99, 100)]),
        ("engulfing", [(102, 102, 99, 99), (98, 104, 98, 104)]),
        ("outside-reversal", [(101, 102, 100, 102), (103, 104, 98, 99)]),
        ("morning-star", [(105, 105, 100, 100), (99, 100, 98, 99), (100, 104, 100, 104)]),
        ("evening-star", [(100, 105, 100, 105), (106, 107, 105, 106), (105, 105, 101, 101)]),
        ("key-reversal", [(100, 104, 90, 103)]),
        ("island-reversal", [(100, 101, 99, 100), (110, 112, 108, 111), (101, 103, 99, 100)]),
    ]
    for name, ohlc in cases:
        base = _bars([100] * (20 + len(ohlc)), spread=0.5)
        miss = scan_candles(base, [name])[name]
        miss_exp = explain_pattern(name, miss, {})
        assert miss_exp["coverage"] == "rules" and miss_exp["failed"], (name, miss_exp)
        for i, (o, h, lo, c) in enumerate(ohlc, 20):
            base[i] = base[i].model_copy(update=dict(open=o, high=h, low=lo, close=c))
        hit = scan_candles(base, [name])[name]
        hit_exp = explain_pattern(name, hit, {})
        assert hit_exp["matched"] is True and hit_exp["failed"] == [], (name, hit_exp)


def test_earnings_and_mtf_detectors_explain() -> None:
    from datetime import date

    from onefinance.cache.manager import _is_trading_day
    from onefinance.indicators.confluence import scan_confluence

    assert explain_pattern("earnings-gap", dict(state="gap_up", gap_pct=4.0), {})["failed"] == []
    assert explain_pattern("earnings-gap", dict(state="flat", gap_pct=0.0), {})["failed"] == [
        "Nonzero opening gap"
    ]
    epg = dict(
        state="matched",
        eps_surprise=0.2,
        gap_pct=6.0,
        reaction=dict(volume_to_prior_20=2.5),
    )
    assert explain_pattern("earnings-power-gap", epg, {})["failed"] == []
    epg_miss = {**epg, "state": "no_pattern", "gap_pct": 2.0}
    assert explain_pattern("earnings-power-gap", epg_miss, {})["failed"] == ["Opening gap"]
    pead = dict(
        state="positive",
        eps_surprise=0.2,
        forward_returns_pct={"5": 3.0},
        excess_returns_pp={"5": 1.5},
    )
    assert explain_pattern("pead", pead, {})["failed"] == []
    pead_miss = {**pead, "state": "no_pattern", "excess_returns_pp": {"5": -1.0}}
    assert explain_pattern("pead", pead_miss, {})["failed"] == [
        "5-session excess return matches surprise"
    ]

    daily = [
        b for b in _bars([100 + i * 0.2 for i in range(420)], spread=0.5) if _is_trading_day(b.date)
    ]
    names = [
        "trend-alignment",
        "trend-conflict",
        "weekly-base-daily-breakout",
        "weekly-uptrend-daily-pullback",
        "multi-timeframe-compression",
        "multi-timeframe-rs",
        "support-confluence",
        "resistance-confluence",
    ]
    res = scan_confluence(daily, daily, names, 2)
    for name in names:
        exp = explain_pattern(name, res[name], {})
        assert exp["coverage"] == "rules" and exp["checks"], (name, exp)
        if exp["matched"] is True:
            assert exp["failed"] == [], (name, exp)
        elif exp["matched"] is False:
            assert exp["failed"] or exp["unknown"], (name, exp)
    miss_conf = dict(
        state="no_pattern",
        diagnostics=dict(daily_pivot=dict(price=95.0, date=date(2026, 1, 2)), weekly_pivot=None),
    )
    mc_exp = explain_pattern("support-confluence", miss_conf, {})
    assert mc_exp["failed"] == ["Weekly pivot exists"]
    assert mc_exp["unknown"] == ["Daily and weekly levels agree"]


def test_swing_reversal_and_nested_detectors_explain() -> None:
    from onefinance.indicators.events import anchored_vwap
    from onefinance.indicators.formations import undercut_rally
    from onefinance.indicators.growth import scan_growth
    from onefinance.indicators.momentum import scan_momentum
    from onefinance.indicators.swings import scan_swings

    flat = _bars([100.0] * 60, spread=0.5)
    for name in (
        "exhaustion-hammer",
        "spring",
        "upthrust",
        "bull-trap",
        "bear-trap",
        "failed-breakdown",
    ):
        res = scan_momentum(flat, [name])[name]
        exp = explain_pattern(name, res, {})
        assert exp["coverage"] == "rules" and exp["checks"], (name, exp)
        assert exp["failed"], (name, exp)

    vwap_res = anchored_vwap(flat, flat[-1].date)
    vwap_exp = explain_pattern("anchored-vwap", vwap_res, {})
    assert vwap_exp["coverage"] == "rules" and vwap_exp["failed"] == ["Prior bar after anchor"]
    assert explain_pattern("anchored-vwap", dict(state="no_pattern", reason="no_breakout"), {})[
        "failed"
    ] == ["Breakout anchor exists"]

    ur_miss = undercut_rally(flat)
    assert explain_pattern("undercut-rally", ur_miss, {})["failed"] == ["Undercut prior 20-bar low"]

    growth = scan_growth(flat, ["ascending-base", "base-on-base"], 2)
    for name in ("ascending-base", "base-on-base"):
        exp = explain_pattern(name, growth[name], {})
        assert exp["coverage"] == "rules" and exp["failed"], (name, exp)

    swing_names = [
        "swing-structure",
        "trendline-breakout",
        "triangle",
        "rising-wedge",
        "falling-wedge",
        "head-and-shoulders",
        "price-channel",
        "channel-breakout",
        "rectangle",
        "triple-top",
        "triple-bottom",
        "rsi-divergence",
        "macd-divergence",
        "obv-divergence",
    ]
    swings = scan_swings(flat, 2, swing_names)
    for name in swing_names:
        exp = explain_pattern(name, swings[name], {})
        assert exp["coverage"] == "rules" and exp["checks"], (name, exp)
        assert exp["failed"] or exp["unknown"], (name, exp)

    hs_inv = dict(
        state="invalidated", kind="top", confirmed_on="2026-01-10", invalidated_on="2026-01-12"
    )
    assert explain_pattern("head-and-shoulders", hs_inv, {})["failed"] == ["Head level held"]
    tt_inv = dict(state="invalidated", neckline=90.0)
    assert explain_pattern("triple-top", tt_inv, {})["failed"] == ["Extreme level held"]


def test_all_catalog_patterns_have_rule_coverage() -> None:
    from onefinance.cli.catalog import RULES

    missing = [
        name
        for name in sorted(RULES)
        if explain_pattern(name, dict(state="insufficient_data"), {})["coverage"] != "rules"
    ]
    assert missing == []
