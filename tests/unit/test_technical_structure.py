import json
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries, build_price_series
from onefinance.indicators.bases import BASE_RULES, scan_base
from onefinance.indicators.patterns import ftd, vcp
from onefinance.indicators.structure import pivots, structure


def bars(closes: Sequence[float]) -> list[PriceBar]:
    return [
        PriceBar(
            symbol="SPY",
            date=date(2024, 1, 2) + timedelta(days=i),
            open=c,
            high=c + 0.1,
            low=c - 0.1,
            close=c,
            adj_close=c,
            volume=100 + i,
            split_ratio=0,
            split_adjusted=True,
            source="test",
            fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
        for i, c in enumerate(closes)
    ]


def test_structure_windows_and_aligned_rs() -> None:
    rows = bars([100 + i for i in range(253)])
    result = structure(rows, rows, 3)
    assert result["trend"]["ma150"] == pytest.approx(277.5)
    assert result["trend"]["ma200_change_20_pct"] > 0
    assert result["relative_strength"]["ratio_change_pct"] == dict.fromkeys(["63", "126", "252"], 0)
    assert structure(rows, rows[:-1], 3)["relative_strength"]["ratio"] is None
    assert result["up_down_volume_50"] is None
    assert structure(rows[:10], [], 3)["adr20_pct"] is None


def test_confirmed_pivots_and_gap_fill() -> None:
    rows = bars([100, 105, 101, 99])
    assert not pivots(rows[:2], 1)
    assert pivots(rows[:3], 1)[0].confirmed_on == rows[2].date
    assert len(structure(rows[:2], [], 1)["open_gaps"]) == 1
    assert not any(g["direction"] == "up" for g in structure(rows, [], 1)["open_gaps"])


def test_ftd_window_volume_and_invalidation() -> None:
    rows = bars([100, 99, 98, 96, 97, 98, 98.5, 100, 100.5, 98])
    event = ftd(rows, 1.25, 4, 10)["events"][0]
    assert event["rally_day"] == 4
    assert event["date"] == rows[7].date
    assert event["invalidated_on"] == rows[-1].date
    assert not ftd(rows[:7], 1.25, 4, 10)["events"]
    rows[7] = rows[7].model_copy(update={"volume": 0})
    assert not ftd(rows, 1.25, 4, 10)["events"]


def test_vcp_contraction_then_breakout() -> None:
    rows = bars([90, 100, 80, 98, 92, 95, 101])
    assert vcp(rows[:5], 1, 2, 10)["state"] == "no_pattern"
    setup = vcp(rows[:6], 1, 2, 10)
    assert setup["state"] == "contracting"
    assert setup["contractions"][1]["depth_pct"] < setup["contractions"][0]["depth_pct"]
    assert vcp(rows, 1, 2, 10)["state"] == "broken_out"
    assert vcp(rows[:6], 1, 2, 5)["state"] == "no_pattern"


def test_cli_as_of_and_gap_quality() -> None:

    rows = bars([100, 101, 102, 103])
    client = Mock()
    with patch("onefinance.cli.app._make_client", return_value=client):
        for usable, status in [(rows, "success"), (rows[:1] + rows[2:], "error")]:
            client.get_price_series.return_value = build_price_series(
                "SPY", usable, rows[0].date, rows[-1].date
            )
            response = CliRunner().invoke(app, ["structure", "SPY", "--as-of", "2024-01-07"])
            envelope = json.loads(response.stdout)
            assert envelope["status"] == status
            if status == "success":
                assert envelope["data"]["as_of"] == "2024-01-05"
                assert client.get_price_series.call_count == 1
            else:
                assert envelope["error"]["code"] == "INSUFFICIENT_DATA"


def test_previous_windows_exclude_signal_bar() -> None:
    rows = bars([100] * 55 + [120])
    result = structure(rows, [], 3)
    assert result["prior_channels"]["55"]["high"] == 100.1
    assert result["prior_channels"]["20"]["from_high_pct"] > 0
    assert result["session"]["open_gap_pct"] == 20
    assert result["session"]["close_location_pct"] == pytest.approx(50)
    assert result["volume_to_prior_mean"]["5"] == pytest.approx(155 / 152)
    assert result["trend"]["from_ma20_pct"] == pytest.approx(100 * (120 / 101 - 1))
    assert result["atr14_pct"] > 0
    assert result["tightness_pct"] == vcp(rows, 3, 2, 10)["tightness_pct"]
    flat = rows[-1].model_copy(update={"high": 120, "low": 120, "volume": 0})
    short = structure([flat], [], 3)
    assert short["prior_channels"]["20"] is None
    assert short["session"]["close_location_pct"] is None
    assert short["atr14_pct"] is None
    assert structure([*rows[:-1], flat], [], 3)["volume_to_prior_mean"]["5"] is None


def test_excess_return_uses_matched_endpoints() -> None:
    rows = bars([100] * 63 + [120])
    ref = bars([100] * 63 + [110])
    rs = structure(rows, ref, 3)["relative_strength"]
    assert rs["excess_return_pp"]["63"] == pytest.approx(10)
    assert rs["ratio_change_pct"]["63"] == pytest.approx(100 * (1.2 / 1.1 - 1))
    assert structure(rows, ref[1:], 3)["relative_strength"]["excess_return_pp"]["63"] is None


def test_range_pivot_and_leg_volume() -> None:
    rows = bars([89] * 21 + [100, 80, 99, 89, 97, 93, 98, 102])
    rows = [b.model_copy(update={"volume": 1000 - i}) for i, b in enumerate(rows)]
    assert vcp(rows[:-1], 1, 3, 10)["state"] == "broken_out"
    setup = vcp(rows[:-1], 1, 3, 10, "range")
    assert setup["state"] == "contracting"
    assert setup["range_high"] == 100.1
    assert setup["declining_leg_volume"] is True
    assert setup["contractions"][-1]["volume_below_prior_20_min"] is True
    event = vcp(rows, 1, 3, 10, "range")["breakout"]
    assert event["date"] == rows[-1].date
    assert event["next_close"] is None


def test_distribution_inclusive_age_and_permanent_recovery() -> None:
    rows = bars([101, 100] + [100] * 25)
    pressure = ftd(rows, 1.25, 4, 10)["distribution_pressure"]
    assert pressure["d25_count"] == 1 and pressure["d15_count"] == 0
    rows[2] = rows[2].model_copy(update={"close": 105})
    rows[3] = rows[3].model_copy(update={"volume": 95})
    pressure = ftd(rows, 1.25, 4, 10)["distribution_pressure"]
    assert pressure["d25_count"] == 0
    assert pressure["events"][0]["recovered_on"] == rows[2].date
    assert ftd(rows[:-1], 1.25, 4, 10)["distribution_pressure"]["d25_count"] is None


def test_price_and_volume_patterns() -> None:
    rows = bars([100] * 55 + [99, 102])
    rows[-2] = rows[-2].model_copy(update={"open": 100, "high": 100})
    rows[-1] = rows[-1].model_copy(update={"open": 98, "low": 97})
    result = structure(rows, [], 3)
    assert result["pocket_pivot_volume"]["passed"] is True
    assert result["prior_channels"]["20"]["undercut_reclaimed"]
    assert result["recent_patterns"]["body_engulfing"][-1]["direction"] == "bullish"
    assert result["recent_patterns"]["channel_breaks"][-1]["level"] == 100.1
    assert result["trend"]["ema21"] > 100
    assert structure(rows[:20], [], 3)["pocket_pivot_volume"]["passed"] is None


@pytest.mark.parametrize(
    ("name", "closes"),
    [
        ("flat-base", [100, 99] * 12 + [100]),
        ("bull-flag", [80, 100, 99, 98, 97, 98]),
        ("high-tight-flag", [50 + i * 2.5 for i in range(21)] + [95, 90, 88, 93]),
    ],
)
def test_consolidation_and_prior_pivot(name: str, closes: list[float]) -> None:
    rule = BASE_RULES[name]
    setup = scan_base(bars(closes), rule)
    assert setup["state"] == "consolidating"
    assert scan_base(bars(closes[:-1]), rule)["state"] == "insufficient_data"
    breakout = scan_base(bars([*closes, 105]), rule)
    assert breakout["state"] == "broken_out"
    assert breakout["pivot_price"] == setup["pivot_price"]
    assert breakout["end"] < breakout["event"]["date"]
    assert scan_base(bars([*closes, 75]), rule)["state"] == "invalidated"


def test_flag_requires_advance_and_limits_retracement() -> None:
    assert (
        scan_base(bars([81, 100, 98, 97, 96, 95]), BASE_RULES["bull-flag"])["state"] == "no_pattern"
    )
    assert (
        scan_base(bars([80, 100, 98, 89, 96, 95]), BASE_RULES["bull-flag"])["state"] == "no_pattern"
    )
    assert (
        scan_base(bars([51] * 20 + [100, 99, 96, 94, 93]), BASE_RULES["high-tight-flag"])["state"]
        == "no_pattern"
    )


def test_patterns_fetch_once_and_skip_unrequested_benchmark() -> None:
    rows = bars([100, 101, 102, 103])
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = ["patterns", "SPY", "--as-of", "2024-01-05", "--benchmark", "QQQ"]
        runner = CliRunner()
        error = runner.invoke(app, [*args, "--include", "vcp,other"])
        assert json.loads(error.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()
        selected = runner.invoke(app, [*args, "--include", "flat-base,bull-flag"])
        assert list(json.loads(selected.stdout)["data"]["patterns"]) == ["flat-base", "bull-flag"]
        assert client.get_price_series.call_count == 1
        all_patterns = runner.invoke(app, [*args, "--pivot-width", "1"])
        results = json.loads(all_patterns.stdout)["data"]["patterns"]
        assert set(results) == {
            "vcp",
            *BASE_RULES,
            "breakout",
            "undercut-rally",
            "double-bottom",
            "cup-with-handle",
            "swing-structure",
            "trendline-breakout",
            "triangle",
            "head-and-shoulders",
            "rsi-divergence",
            "macd-divergence",
            "ema-pullback",
            "ma50-bounce",
            "ma-reclaim",
            "volume-dry-up",
            "first-pullback",
            "power-trend",
            "ma-cross",
            "nr4",
            "nr7",
            "inside-day",
            "inside-week",
            "bb-squeeze",
            "ttm-squeeze",
            "atr-contraction",
            "volatility-expansion",
            "rising-wedge",
            "falling-wedge",
            "double-top",
            "pocket-pivot",
            "momentum-burst",
            "52-week-high",
            "three-weeks-tight",
            "tight-closes",
            "ascending-base",
            "base-on-base",
            "buyable-gap-up",
            "climax-top",
            "late-stage-failure",
            "distribution-cluster",
            "price-channel",
            "channel-breakout",
            "rectangle",
            "triple-top",
            "triple-bottom",
            "obv-divergence",
            "volume-climax",
            "rs-breakdown",
            "bearish-rs-divergence",
            "support-bounce",
            "resistance-rejection",
            "sr-flip",
            "breakdown",
            "breakdown-retest",
            "gap-fill",
            "gap-support",
            "engulfing",
            "hammer",
            "shooting-star",
            "morning-star",
            "evening-star",
            "outside-reversal",
            "key-reversal",
            "island-reversal",
            "anchored-vwap",
            "rs-lead",
            "rs-divergence",
            "gap-and-go",
            "breakaway-gap",
            "failed-breakdown",
            "exhaustion-hammer",
            "spring",
            "upthrust",
            "bull-trap",
            "bear-trap",
        }
        assert results["flat-base"]["state"] == "insufficient_data"
        assert results["vcp"]["state"] == "no_pattern"
        assert client.get_price_series.call_count == 3


def test_breakout_retest_and_failure() -> None:
    from onefinance.indicators.formations import breakout, undercut_rally

    rows = bars([100] * 20 + [102, 104, 100.15, 99])
    assert breakout(rows[:21])["state"] == "broken_out"
    assert breakout(rows[:23])["state"] == "retested"
    result = breakout(rows)
    assert result["pivot_price"] == 100.1
    assert result["state"] == "failed_breakout"
    assert result["failure"]["date"] == rows[-1].date
    quality = result["quality"]
    assert quality["bars_to_retest"] == 2 and quality["bars_to_failure"] == 3
    assert quality["retest_low_vs_pivot_pct"] < 0
    assert quality["retest_volume_to_trigger"] == pytest.approx(122 / 120)
    assert breakout(rows[:21])["quality"]["bars_to_failure"] is None
    assert breakout(rows + [rows[-1]])["quality"] == quality
    rows[20] = rows[20].model_copy(update={"volume": 0, "high": 102, "low": 102})
    assert breakout(rows)["quality"]["close_location_pct"] is None
    assert breakout(rows)["quality"]["volume_expansion"] is None
    rows = bars([100] * 20 + [98, 101, 99])
    assert undercut_rally(rows[:21])["state"] == "undercut"
    assert undercut_rally(rows[:22])["state"] == "reclaimed"
    assert undercut_rally(rows)["state"] == "invalidated"


def test_bottom_needs_confirmed_second_low_and_neckline() -> None:
    from onefinance.indicators.formations import double_bottom

    rows = bars([95, 90, 93, 96, 99, 102, 100, 98, 96, 94, 92, 89, 92, 104])
    assert double_bottom(rows[:-2], 1)["state"] == "insufficient_data"
    assert double_bottom(rows[:-1], 1)["state"] == "forming"
    result = double_bottom(rows, 1)
    assert result["state"] == "broken_out"
    assert result["confirmed_on"] == rows[-2].date
    assert result["pivot_price"] == 102.1


def test_cup_needs_broad_bottom_and_shallow_handle() -> None:
    from onefinance.indicators.formations import cup_handle

    bowl = [100 - i * 2 for i in range(10)] + [80] * 10 + [82 + i * 2 for i in range(10)]
    rows = bars([97, *bowl, 99, 97, 96, 97, 98, 102])
    assert cup_handle(rows[:-2], 1)["state"] == "insufficient_data"
    assert cup_handle(rows[:-1], 1)["state"] == "forming"
    assert cup_handle(rows, 1)["state"] == "broken_out"
    assert cup_handle(bars([97, *bowl, 99, 92, 96, 97, 98, 102]), 1)["state"] == "no_pattern"


def test_earnings_drift_stops_at_cutoff() -> None:
    from onefinance.indicators.formations import earnings_gap

    rows = bars([100, 110, 121])
    result = earnings_gap(rows, rows[1].date)
    assert result["gap_pct"] == 10
    assert result["forward_returns_pct"]["1"] == 10
    assert result["forward_returns_pct"]["5"] is None
    assert earnings_gap(rows[:2], rows[1].date)["forward_returns_pct"]["1"] is None
    error = CliRunner().invoke(app, ["patterns", "NVDA", "--include", "earnings-gap"])
    assert json.loads(error.stdout)["error"]["code"] == "INVALID_ARGUMENT"


def test_triangle_and_trendline_confirmation() -> None:
    from onefinance.indicators.swings import scan_swings

    rows = bars([100, 110, 90, 106, 94, 98, 105])
    names = ["triangle", "trendline-breakout", "swing-structure"]
    setup = scan_swings(rows[:-1], 1, names)
    assert setup["triangle"]["kind"] == "symmetrical"
    assert setup["triangle"]["state"] == "forming"
    assert setup["swing-structure"]["high"] == "LH"
    assert setup["swing-structure"]["low"] == "HL"
    result = scan_swings(rows, 1, names)
    for name in names[:2]:
        assert result[name]["event"]["date"] == rows[-1].date
        assert result[name]["event"]["direction"] == "up"
        assert result[name]["event"]["level"] == pytest.approx(100.1)


@pytest.mark.parametrize(("side", "kind", "direction"), [(1, "top", "down"), (-1, "bottom", "up")])
def test_head_shoulders_confirmation(side: int, kind: str, direction: str) -> None:
    from onefinance.indicators.swings import scan_swings

    rows = bars([100 + side * x for x in [0, 10, 0, 20, 0, 10, 4, -2]])
    name = "head-and-shoulders"
    assert scan_swings(rows[:-2], 1, [name])[name]["state"] == "insufficient_data"
    assert scan_swings(rows[:-1], 1, [name])[name]["state"] == "forming"
    result = scan_swings(rows, 1, [name])[name]
    assert result["kind"] == kind
    assert result["event"]["direction"] == direction
    assert result["confirmed_on"] == rows[-2].date


@pytest.mark.parametrize(("side", "state"), [(1, "bearish"), (-1, "bullish")])
def test_divergence_uses_pivot_session_values(side: int, state: str) -> None:
    from onefinance.indicators.core import compute_indicators
    from onefinance.indicators.swings import scan_swings

    rows = bars([100 + side * x for x in [*range(31), 15, 16, 17, 19, 21, 23, 25, 27, 29, 31, 29]])
    for name, field, precision in [
        ("rsi-divergence", "rsi14", 2),
        ("macd-divergence", "macd_dif", 4),
    ]:
        assert scan_swings(rows[:-1], 1, [name])[name]["state"] == "no_pattern"
        signal = scan_swings(rows, 1, [name])[name]
        assert signal["state"] == state
        assert signal["confirmed_on"] == rows[-1].date
        assert round(signal["second"]["oscillator"], precision) == getattr(
            compute_indicators(rows[:-1]), field
        )


def test_ma_events_and_pullback_volume() -> None:
    from onefinance.indicators.continuation import scan_continuation

    rows = bars([100] * 200 + [105])
    result = scan_continuation(rows, ["ma-cross", "ma-reclaim"])
    assert result["ma-cross"]["state"] == "golden_cross"
    assert result["ma-reclaim"]["reclaimed"] == ["ema21", "ma50", "ma200"]
    rising = bars(list(range(100, 170)))
    rising[-1] = rising[-1].model_copy(update={"low": 140})
    result = scan_continuation(rising, ["ema-pullback", "ma50-bounce", "power-trend"])
    assert result["power-trend"]["sessions"] == 16
    assert result["ema-pullback"]["ema_periods"] == [10, 21]
    assert result["ma50-bounce"]["state"] == "matched"
    rows = bars([100] * 20 + [105, 104, 100.15, 100.15])
    rows[20] = rows[20].model_copy(update={"volume": 500})
    assert scan_continuation(rows[:-1], ["first-pullback"])["first-pullback"]["state"] == "matched"
    assert scan_continuation(rows, ["first-pullback"])["first-pullback"]["state"] == "no_pattern"
    rows = bars([100] * 20 + [99] * 5)
    rows[-5:] = [b.model_copy(update={"volume": 10}) for b in rows[-5:]]
    assert scan_continuation(rows, ["volume-dry-up"])["volume-dry-up"]["state"] == "matched"
    rows[-1] = rows[-1].model_copy(update={"volume": 0})
    assert (
        scan_continuation(rows, ["volume-dry-up"])["volume-dry-up"]["state"] == "insufficient_data"
    )


def test_compression_before_expansion() -> None:
    from onefinance.indicators.continuation import COMPRESSION, scan_continuation

    rows = bars([99, 101] * 64 + [100] * 20)
    rows[-1] = rows[-1].model_copy(update={"low": 99.95, "high": 100.05})
    result = scan_continuation(rows, list(COMPRESSION))
    for name in ("nr4", "nr7", "inside-day", "atr-contraction", "bb-squeeze", "ttm-squeeze"):
        assert result[name]["state"] == "matched", name
    assert result["volatility-expansion"]["state"] == "no_pattern"
    expanded = scan_continuation([*rows, bars([110])[0]], ["volatility-expansion"])
    assert expanded["volatility-expansion"]["state"] == "matched"


def test_inside_week_ignores_open_week_and_handles_holidays() -> None:
    from onefinance.indicators.continuation import scan_continuation

    # MLK Day closed the exchange on 2024-01-15.
    days = [8, 9, 10, 11, 12, 16, 17, 18, 19, 22]
    rows = [
        b.model_copy(update={"date": date(2024, 1, d)})
        for b, d in zip(bars([90, 110, 95, 100, 105, 99, 101, 98, 100, 130]), days, strict=True)
    ]
    assert (
        scan_continuation(rows[:8], ["inside-week"])["inside-week"]["state"] == "insufficient_data"
    )
    result = scan_continuation(rows, ["inside-week"])["inside-week"]
    assert result["end"] == date(2024, 1, 19)
    assert result["state"] == "matched"


def test_category_filter_empty_matches_and_invalid_selection() -> None:
    rows = bars([100] * 4)
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    args = [
        "patterns",
        "SPY",
        "--as-of",
        "2024-01-05",
        "--category",
        "compression",
        "--matched-only",
    ]
    runner = CliRunner()
    with patch("onefinance.cli.app._make_client", return_value=client):
        bad = runner.invoke(app, [*args, "--include", "vcp"])
        assert json.loads(bad.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()
        response = runner.invoke(app, [*args, "--include", "nr4,nr7,vcp"])
        payload = json.loads(response.stdout)
        assert payload["data"]["patterns"] == {}
        assert payload["data"]["params"]["include"] == ["nr4", "nr7"]
        assert payload["metadata"]["insufficient_data"] == ["nr7"]
        assert client.get_price_series.call_count == 1


def test_momentum_uses_prior_sessions_only() -> None:
    from onefinance.indicators.momentum import MOMENTUM, scan_momentum

    rows = bars([100] * 251 + [99, 104])
    rows[-1] = rows[-1].model_copy(update={"open": 102, "low": 101, "high": 104.5, "volume": 1000})
    results = scan_momentum(rows, list(MOMENTUM))
    assert all(item["state"] == "matched" for item in results.values())
    assert results["52-week-high"]["prior_high"] == 100.1
    assert scan_momentum(rows[1:], ["52-week-high"])["52-week-high"]["state"] == "insufficient_data"
    rows[-1] = rows[-1].model_copy(update={"volume": 0})
    results = scan_momentum(rows, list(MOMENTUM))
    assert results["52-week-high"]["state"] == "matched"
    assert all(results[k]["state"] == "insufficient_data" for k in MOMENTUM if k != "52-week-high")


def test_traps_and_hammer() -> None:
    from onefinance.indicators.momentum import REVERSALS, scan_momentum

    rows = bars([100] * 20 + [102, 99])
    assert scan_momentum(rows, list(REVERSALS))["bull-trap"]["state"] == "matched"
    rows = bars([100] * 20 + [98, 101])
    result = scan_momentum(rows, list(REVERSALS))
    assert result["bear-trap"]["state"] == result["failed-breakdown"]["state"] == "matched"
    late = scan_momentum(bars([100] * 20 + [98, 98, 98, 98, 101]), list(REVERSALS))
    assert late["bear-trap"]["state"] == "no_pattern"
    assert late["failed-breakdown"]["state"] == "matched"
    hammer = bars([100] * 19 + [94, 95])
    hammer[-1] = hammer[-1].model_copy(update={"open": 94, "low": 88, "volume": 500})
    assert scan_momentum(hammer, list(REVERSALS))["exhaustion-hammer"]["state"] == "matched"


def test_bear_flag_and_double_top() -> None:
    from onefinance.indicators.formations import double_bottom

    rows = bars([100, 75, 80, 82, 79, 81, 72])
    flag = scan_base(rows, BASE_RULES["bear-flag"])
    assert flag["state"] == "broken_out"
    assert flag["pivot_price"] == 74.9
    assert flag["direction"] == "down"
    rows = bars([105, 110, 107, 104, 101, 98, 100, 102, 104, 106, 108, 111, 108, 96])
    assert double_bottom(rows[:-1], 1, top=True)["state"] == "forming"
    assert double_bottom(rows, 1, top=True)["state"] == "broken_out"


@pytest.mark.parametrize(("name", "sign"), [("rising-wedge", 1), ("falling-wedge", -1)])
def test_wedges_require_convergence(name: str, sign: int) -> None:
    from onefinance.indicators.swings import scan_swings

    rows = bars([100 + sign * x for x in [0, 10, -10, 12, -4, 4, -6]])
    assert scan_swings(rows[:-1], 1, [name])[name]["state"] == "forming"
    event = scan_swings(rows, 1, [name])[name]["event"]
    assert event["direction"] == ("down" if sign == 1 else "up")
    parallel = bars([100 + sign * x for x in [0, 10, -10, 12, -8, 4]])
    assert scan_swings(parallel, 1, [name])[name]["state"] == "no_pattern"


def test_anchored_vwap_weights_and_crossings() -> None:
    from onefinance.indicators.events import anchored_vwap

    rows = bars([100, 90, 110])
    start = rows[0].date
    assert anchored_vwap(rows[:2], start)["state"] == "lost"
    result = anchored_vwap(rows, start)
    assert result["state"] == "reclaimed"
    assert result["vwap"] == pytest.approx((10000 + 9090 + 11220) / 303)
    rows[1] = rows[1].model_copy(update={"volume": 0})
    assert anchored_vwap(rows, start)["reason"] == "missing_volume"
    assert anchored_vwap(rows, rows[-1].date)["state"] == "no_pattern"
    series = bars([100] * 251 + [110, 105])
    assert anchored_vwap(series, "breakout")["anchor_date"] == series[-2].date
    assert anchored_vwap(series, "high")["anchor_date"] == series[-2].date
    assert anchored_vwap(series, "low")["anchor_date"] == series[1].date


def test_relative_patterns_require_aligned_benchmark() -> None:
    from onefinance.indicators.events import relative_signal

    rows = bars([110] + [100] * 251 + [105])
    ref = bars([100] * 252 + [90])
    assert relative_signal(rows, ref, "rs-lead")["state"] == "leading"
    assert relative_signal(rows, ref, "rs-divergence")["state"] == "bullish"
    for name in ("rs-lead", "rs-divergence"):
        assert relative_signal(rows, ref[:-1], name)["state"] == "insufficient_data"
        assert relative_signal(rows, rows, name)["state"] == "no_pattern"


def test_earnings_alignment_and_forward_cutoff() -> None:
    from onefinance.core.models import EarningsCalendarEntry
    from onefinance.indicators.events import EARNINGS, earnings_evidence

    rows = bars([100] * 20 + [105] + [110] * 5)
    rows[20] = rows[20].model_copy(update={"volume": 300})
    ref = bars([100] * 21 + [102] * 5)
    reaction = rows[20].date
    report = EarningsCalendarEntry(
        symbol="SPY",
        report_date=rows[19].date,
        eps_actual=2,
        eps_estimate=1,
        source="test",
        fetched_at=rows[0].fetched_at,
    )
    names = list(EARNINGS)
    for reports, day in [
        ([report], None),
        ([report, report], report.report_date),
        ([report.model_copy(update={"time_of_day": "bmo"})], report.report_date),
        ([report.model_copy(update={"date_is_estimate": True})], report.report_date),
    ]:
        result = earnings_evidence(rows, ref, reaction, reports, day, names)
        assert result["pead"]["state"] == "insufficient_data"
        assert result["earnings-gap"]["state"] == "gap_up"
    result = earnings_evidence(rows, ref, reaction, [report], report.report_date, names)
    assert result["earnings-power-gap"]["state"] == "matched"
    assert result["pead"]["state"] == "positive"
    assert result["pead"]["excess_returns_pp"]["5"] == pytest.approx(100 * 5 / 105 - 2)
    assert result["pead"]["excess_returns_pp"]["10"] is None
    timed = report.model_copy(update={"time_of_day": "amc"})
    early = earnings_evidence(rows[:-1], ref, reaction, [timed], None, names)
    assert early["pead"]["state"] == "insufficient_data"
    assert early["earnings-power-gap"]["state"] == "matched"


def test_earnings_cli_selection_and_anchor() -> None:
    rows = bars([100, 101, 102, 103])
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    client.get_earnings_calendar.return_value = []
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = ["patterns", "SPY", "--as-of", "2024-01-05", "--earnings-session", "2024-01-04"]
        runner = CliRunner()
        anchored = runner.invoke(app, [*args, "--include", "anchored-vwap", "--anchor", "earnings"])
        assert json.loads(anchored.stdout)["data"]["patterns"]["anchored-vwap"]["sessions"] == 2
        client.get_earnings_calendar.assert_not_called()
        result = runner.invoke(app, [*args, "--category", "earnings", "--matched-only"])
        payload = json.loads(result.stdout)
        assert list(payload["data"]["patterns"]) == ["earnings-gap"]
        assert set(payload["metadata"]["insufficient_data"]) == {"pead", "earnings-power-gap"}


@pytest.mark.parametrize(
    ("name", "ohlc", "expected"),
    [
        ("hammer", [(100, 101, 95, 101)], "bullish"),
        ("shooting-star", [(101, 106, 100, 100)], "bearish"),
        ("engulfing", [(102, 102, 100, 100), (99, 104, 99, 103)], "bullish"),
        ("outside-reversal", [(101, 102, 100, 102), (103, 104, 98, 99)], "bearish"),
        (
            "morning-star",
            [(105, 105, 100, 100), (99, 100, 98, 99), (100, 104, 100, 104)],
            "bullish",
        ),
        (
            "evening-star",
            [(100, 105, 100, 105), (106, 107, 105, 106), (105, 105, 101, 101)],
            "bearish",
        ),
        ("key-reversal", [(100, 104, 90, 103)], "bullish"),
        (
            "island-reversal",
            [(100, 101, 99, 100), (110, 112, 108, 111), (101, 103, 99, 100)],
            "bearish",
        ),
    ],
)
def test_candle_geometry(name: str, ohlc: list[tuple[int, int, int, int]], expected: str) -> None:
    from onefinance.indicators.candles import scan_candles

    rows = bars([100] * (20 + len(ohlc)))
    assert scan_candles(rows, [name])[name]["state"] == "no_pattern"
    for i, (o, h, low, c) in enumerate(ohlc, 20):
        rows[i] = rows[i].model_copy(update=dict(open=o, high=h, low=low, close=c))
    result = scan_candles(rows, [name])[name]
    assert result["state"] == expected
    assert result["volume_to_prior_20"] > 1
    assert result["candles"][-1]["date"] == rows[-1].date


def test_horizontal_retests_use_prior_confirmed_pivots() -> None:
    from onefinance.indicators.levels import scan_levels

    rows = bars([105, 100, 105, 100, 104, 100.5])
    hit = scan_levels(rows, ["support-bounce"], 1, None)["support-bounce"]
    assert hit["touches"] == [rows[1].date, rows[3].date]
    rows = bars([95, 100, 95, 100, 96, 99.5])
    assert (
        scan_levels(rows, ["resistance-rejection"], 1, None)["resistance-rejection"]["state"]
        == "rejected_resistance"
    )
    rows = bars([95, 100, 95, 100, 96, 102, 100.5])
    assert scan_levels(rows, ["sr-flip"], 1, None)["sr-flip"]["crossed_on"] == rows[-2].date
    assert scan_levels(rows, ["sr-flip"], 1, 110)["sr-flip"]["state"] == "no_pattern"


def test_breakdown_first_retest_and_recovery() -> None:
    from onefinance.indicators.levels import scan_levels

    rows = bars([100] * 20 + [96, 98, 98, 101])
    for i in (21, 22):
        rows[i] = rows[i].model_copy(update={"high": 100})
    names = ["breakdown", "breakdown-retest"]
    assert scan_levels(rows[:21], names, 1, None)["breakdown"]["state"] == "broken_down"
    assert scan_levels(rows[:22], names, 1, None)["breakdown-retest"]["level"] == 99.9
    assert scan_levels(rows[:23], names, 1, None)["breakdown-retest"]["state"] == "no_pattern"
    assert scan_levels(rows, names, 1, None)["breakdown"]["state"] == "invalidated"
    assert scan_levels(rows[:21], names, 1, 95)["breakdown"]["state"] == "no_pattern"


def test_first_partial_and_complete_gap_fill() -> None:
    from onefinance.indicators.levels import scan_levels

    rows = bars([100, 110, 111, 111, 100, 100])
    for i in (2, 3):
        rows[i] = rows[i].model_copy(update={"low": 105})
    names = ["gap-fill", "gap-support"]
    hit = scan_levels(rows[:3], names, 1, None)
    assert hit["gap-fill"]["state"] == "partial"
    assert hit["gap-support"]["state"] == "held_support"
    assert scan_levels(rows[:4], names, 1, None)["gap-fill"]["state"] == "no_pattern"
    assert scan_levels(rows[:5], names, 1, None)["gap-fill"]["state"] == "filled"
    assert scan_levels(rows, names, 1, None)["gap-fill"]["state"] == "no_pattern"
    assert scan_levels(bars([110, 100, 110]), names, 1, None)["gap-fill"]["state"] == "filled"


def test_level_cli_validation_and_streak() -> None:
    rows = bars([100, 101, 102, 103])
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    runner = CliRunner()
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = ["patterns", "SPY", "--as-of", "2024-01-05"]
        for invalid in [
            ["--include", "level-hold"],
            ["--level", "0"],
            ["--level", "nan"],
            ["--level", "1", "--category", "candlestick"],
        ]:
            assert (
                json.loads(runner.invoke(app, [*args, *invalid]).stdout)["error"]["code"]
                == "INVALID_ARGUMENT"
            )
        client.get_price_series.assert_not_called()
        hit = runner.invoke(app, [*args, "--category", "levels", "--level", "100"])
        data = json.loads(hit.stdout)["data"]
        assert data["params"]["level"] == 100
        assert data["patterns"]["level-hold"]["sessions"] == 3
        assert data["patterns"]["level-hold"]["state"] == "above"
        miss = runner.invoke(
            app, [*args, "--include", "level-hold", "--level", "101", "--matched-only"]
        )
        assert json.loads(miss.stdout)["data"]["patterns"] == {}
        client.get_earnings_calendar.assert_not_called()
        assert client.get_price_series.call_count == 2


def test_growth_tight_closes_and_holiday_weeks() -> None:
    from onefinance.indicators.growth import scan_growth

    days = [2, 3, 4, 5, 8, 9, 10, 11, 12, 16, 17, 18, 19, 22]
    rows = [
        b.model_copy(update={"date": date(2024, 1, d)})
        for b, d in zip(bars([100] * 13 + [130]), days, strict=True)
    ]
    names = ["three-weeks-tight", "tight-closes"]
    assert scan_growth(rows[:-2], names, 1)[names[0]]["state"] == "insufficient_data"
    assert scan_growth(rows[:-1], names, 1)[names[1]]["state"] == "matched"
    result = scan_growth(rows, names, 1)
    assert result[names[0]]["week_ends"][-1] == date(2024, 1, 19)
    assert result[names[0]]["state"] == "matched"
    assert result[names[1]]["state"] == "no_pattern"


@pytest.mark.parametrize(
    ("name", "prices"),
    [
        ("ascending-base", [90, 100, 92, 105, 97, 110, 101, 105]),
        ("base-on-base", [100] * 20 + [102] + [103] * 10),
        ("late-stage-failure", [70] * 29 + [100] * 21 + [105, 80]),
        ("distribution-cluster", list(range(100, 89, -1))),
    ],
)
def test_growth_setups(name: str, prices: list[int]) -> None:
    from onefinance.indicators.growth import scan_growth

    rows = bars(prices)
    assert scan_growth(rows, [name], 1)[name]["state"] == "matched"
    assert scan_growth(bars([100] * len(rows)), [name], 1)[name]["state"] == "no_pattern"


def test_growth_gap_climax_and_missing_volume() -> None:
    from onefinance.indicators.growth import scan_growth

    rows = bars([100] * 20 + [130, 120])
    names = ["buyable-gap-up", "climax-top", "volume-climax"]
    rows[20] = rows[20].model_copy(update=dict(volume=500, high=135))
    results = scan_growth(rows[:-1], names, 1)
    assert [results[k]["state"] for k in names] == ["holding", "matched", "matched"]
    assert scan_growth(rows, names, 1)[names[0]]["undercut_on"] == rows[-1].date
    rows[20] = rows[20].model_copy(update=dict(volume=0))
    assert all(r["state"] == "insufficient_data" for r in scan_growth(rows[:-1], names, 1).values())


@pytest.mark.parametrize(
    ("name", "prices", "state"),
    [
        ("price-channel", [95, 100, 90, 102, 92, 98, 99], "consolidating"),
        ("channel-breakout", [95, 100, 90, 102, 92, 98, 110], "broken_out"),
        ("rectangle", [95, 100, 90, 100, 90, 98, 85], "broken_down"),
        ("triple-top", [95, 100, 90, 100, 90, 100, 85], "broken_down"),
        ("triple-bottom", [95, 90, 100, 90, 100, 90, 105], "broken_out"),
    ],
)
def test_multiswing_patterns(name: str, prices: list[int], state: str) -> None:
    from onefinance.indicators.swings import scan_swings

    rows = bars(prices)
    result = scan_swings(rows, 1, [name])[name]
    assert result["state"] == state
    if "event" in result:
        assert result["event"]["date"] == rows[-1].date
    assert scan_swings(rows[:-1], 1, [name])[name]["state"] != state


def test_obv_divergence_and_relative_laggards() -> None:
    from onefinance.indicators.events import relative_signal
    from onefinance.indicators.swings import scan_swings

    rows = bars([100, 110, 100, 115, 105])
    rows[2] = rows[2].model_copy(update={"volume": 500})
    name = "obv-divergence"
    assert scan_swings(rows, 1, [name])[name]["state"] == "bearish"
    rows[2] = rows[2].model_copy(update={"volume": 0})
    assert scan_swings(rows, 1, [name])[name]["state"] == "insufficient_data"
    rows = bars([90] + [100] * 251 + [95])
    ref = bars([100] * 252 + [120])
    assert relative_signal(rows, ref, "rs-breakdown")["state"] == "lagging"
    assert relative_signal(rows, ref, "bearish-rs-divergence")["state"] == "bearish"
    for name in ("rs-breakdown", "bearish-rs-divergence"):
        assert relative_signal(rows, ref[:-1], name)["state"] == "insufficient_data"


@pytest.mark.parametrize("name", ["spring", "upthrust"])
def test_range_reversal_requires_one_sided_sweep_and_repeat_tests(name: str) -> None:
    from onefinance.indicators.momentum import scan_momentum

    rows = bars([100, 110] * 10 + [105])
    sweep = {"low": 98, "high": 106} if name == "spring" else {"low": 104, "high": 112}
    rows[-1] = rows[-1].model_copy(update={**sweep, "volume": 0})
    result = scan_momentum(rows, [name])[name]
    assert result["state"] == "matched"
    assert result["volume_to_prior_20"] is None
    assert scan_momentum(rows[1:], [name])[name]["state"] == "insufficient_data"
    single = bars(([105] * 19) + ([100] if name == "spring" else [110])) + [rows[-1]]
    assert scan_momentum(single, [name])[name]["state"] == "no_pattern"
    rows[-1] = rows[-1].model_copy(update={"low": 98, "high": 112})
    assert scan_momentum(rows, [name])[name]["state"] == "no_pattern"


def test_recent_matches_preserve_latest_evidence_and_current_state() -> None:
    rows = bars([101, 102, 103, 100])
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    runner = CliRunner()
    args = [
        "patterns",
        "SPY",
        "--include",
        "level-hold,rs-lead",
        "--benchmark",
        "QQQ",
        "--as-of",
        "2024-01-06",
        "--level",
        "100",
        "--matched-only",
    ]
    with patch("onefinance.cli.app._make_client", return_value=client):
        for bad in ["0", "61"]:
            res = runner.invoke(app, [*args, "--within", bad])
            assert json.loads(res.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()
        res = runner.invoke(app, [*args, "--within", "3"])
        payload = json.loads(res.stdout)
        assert client.get_price_series.call_count == 2
        assert payload["metadata"]["window_start"] == "2024-01-03"
        assert payload["metadata"]["unavailable_sessions"]["level-hold"] == ["2024-01-03"]
        assert payload["metadata"]["insufficient_data"] == ["rs-lead"]
        evidence = payload["data"]["patterns"]["level-hold"]
        assert evidence["state"] == "above"
        assert evidence["matched_on"] == "2024-01-04"
        assert evidence["match_dates"] == ["2024-01-04"]
        assert evidence["current_state"] == "no_pattern"
        assert evidence["close"] == 103
        assert evidence["current"]["state"] == "no_pattern"
        assert evidence["current"]["close"] == 100
        explained = json.loads(runner.invoke(app, [*args, "--within", "3", "--explain"]).stdout)
        explanation = explained["data"]["patterns"]["level-hold"]["explanation"]
        assert explanation["state"] == "above" and explanation["matched"] is True
        assert explanation["failed"] == []
        assert explanation["current_state"] == "no_pattern"
        assert explanation["current"]["matched"] is False
        assert "Close away from level" in explanation["current"]["failed"]
        assert json.loads(runner.invoke(app, args).stdout)["data"]["patterns"] == {}
        short = runner.invoke(app, [*args, "--within", "5"])
        assert json.loads(short.stdout)["error"]["code"] == "INSUFFICIENT_DATA"


def test_pattern_documentation_matches_cli_manifest() -> None:
    import re
    from pathlib import Path

    runner = CliRunner()
    manifest = json.loads(runner.invoke(app, ["capabilities"]).stdout)
    command = next(c for c in manifest["commands"] if c["name"] == "patterns")
    patterns = command["patterns"]
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text()
    table = readme.split("| Category | Detectors |")[1].split("\n\n")[0]
    documented = {}
    for line in table.splitlines():
        names = re.findall(r"`([a-z0-9][a-z0-9-]*)`", line)
        if names:
            documented[names[0]] = set(names[1:])
    assert documented == {k: set(v) for k, v in patterns["categories"].items()}
    assert set().union(*documented.values()) == set(patterns["default"]) | set(
        patterns["optional"]
    ) | set(patterns["both"]["default"])
    assert f"runs {len(patterns['default'])} detectors" in readme
    help_text = runner.invoke(app, ["patterns", "--help"], terminal_width=200).stdout
    weekly = patterns["weekly"]
    assert set(weekly["default"]) == set(patterns["default"]) - set(weekly["excluded"])
    assert f"Weekly mode runs {len(weekly['default'])} detectors" in readme
    assert "weekly" in help_text and "weekly" in runner.invoke(app, ["--help"]).stdout
    assert "matched_on" in help_text and "current_state" in help_text
    assert "explanation.current" in help_text
    for key in patterns["within"]["fields"]:
        assert key in readme and key in help_text


def test_weekly_aggregation_holidays_and_incomplete_edges() -> None:
    from onefinance.indicators.weekly import week_end, weekly_bars

    assert week_end(date(2024, 3, 28)) == date(2024, 3, 28)
    assert week_end(date(2024, 3, 27)) == date(2024, 3, 22)
    days = [11, 12, 16, 17, 18, 19, 22]
    rows = [
        b.model_copy(update={"date": date(2024, 1, d)})
        for b, d in zip(bars([200, 200, 100, 110, 95, 104, 250]), days, strict=True)
    ]
    (week,) = weekly_bars(rows, 4)
    assert week.date == date(2024, 1, 19)
    assert (week.open, week.high, week.low, week.close) == (100, 110.1, 94.9, 104)
    assert week.volume == sum(b.volume for b in rows[2:6])
    rows[3] = rows[3].model_copy(update={"volume": 0})
    assert weekly_bars(rows, 4)[0].volume == 0


def test_weekly_cli_replay_matches_standalone_and_skips_open_week() -> None:
    days = [2, 3, 4, 5, 8, 9, 10, 11, 12, 16, 17, 18, 19, 22, 23, 24, 25, 26]
    values = [90, 110, 100, 100, 95, 105, 101, 100, 100, 97, 102, 101, 101, 110, 120, 110, 115, 120]
    rows = [
        b.model_copy(update={"date": date(2024, 1, d)})
        for b, d in zip(bars(values), days, strict=True)
    ]
    client = Mock()

    def fetch(symbol: str, start: date, end: date, **kwargs: object) -> PriceSeries:
        return build_price_series(symbol, [b for b in rows if b.date <= end], rows[0].date, end)

    client.get_price_series.side_effect = fetch
    runner = CliRunner()
    args = [
        "patterns",
        "SPY",
        "--timeframe",
        "weekly",
        "--include",
        "inside-week,three-weeks-tight",
    ]
    with patch("onefinance.cli.app._make_client", return_value=client):
        replay = json.loads(
            runner.invoke(app, [*args, "--as-of", "2024-01-31", "--within", "2"]).stdout
        )
        assert client.get_price_series.call_count == 1
        assert replay["data"]["as_of"] == "2024-01-26"
        assert replay["data"]["bars_used"] == 4
        assert replay["metadata"]["daily_bars_used"] == 18
        assert replay["data"]["params"]["timeframe"] == "weekly"
        single = json.loads(runner.invoke(app, [*args, "--as-of", "2024-01-19"]).stdout)
        for name, match in replay["data"]["patterns"].items():
            assert match["matched_on"] == "2024-01-19"
            assert match["current_state"] == "no_pattern"
            assert match["current"]["state"] == "no_pattern"
            assert single["data"]["patterns"][name].items() <= match.items()


def test_weekly_rejects_daily_only_inputs_and_wrong_anchors() -> None:
    client = Mock()
    with patch("onefinance.cli.app._make_client", return_value=client):
        for extra in [
            ["--include", "inside-day"],
            ["--category", "earnings"],
            ["--anchor", "2024-01-17"],
            ["--earnings-session", "2024-01-17"],
        ]:
            r = CliRunner().invoke(
                app, ["patterns", "SPY", "--timeframe", "weekly", "--as-of", "2024-01-19", *extra]
            )
            assert json.loads(r.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()


def test_weekly_annual_windows() -> None:
    from onefinance.indicators.events import anchored_vwap
    from onefinance.indicators.momentum import scan_momentum

    rows = bars([140] + [100] * 52 + [120])
    name = "52-week-high"
    assert scan_momentum(rows, [name], weekly=True)[name]["state"] == "matched"
    assert scan_momentum(rows, [name])[name]["state"] == "insufficient_data"
    assert anchored_vwap(rows, "high", year_bars=52)["anchor_date"] == rows[-1].date


def test_confluence_uses_complete_weeks_and_prior_base() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.indicators.confluence import CONFLUENCE, scan_confluence

    days = [date(2024, 1, 2) + timedelta(days=i) for i in range(256)]
    days = [d for d in days if _is_trading_day(d)]
    assert days[-1] == date(2024, 9, 13)
    rows = [
        b.model_copy(update={"date": d})
        for b, d in zip(bars([100] * (len(days) - 1) + [110]), days, strict=True)
    ]
    results = scan_confluence(rows, [], list(CONFLUENCE), 1)
    assert results["weekly-base-daily-breakout"]["state"] == "matched"
    assert results["weekly-base-daily-breakout"]["base"]["end"] == date(2024, 9, 6)
    assert results["multi-timeframe-rs"]["state"] == "insufficient_data"
    up = [
        b.model_copy(update={"date": d})
        for b, d in zip(bars(list(range(100, 100 + len(days)))), days, strict=True)
    ]
    results = scan_confluence(up[:-1], rows[:-1], list(CONFLUENCE), 1)
    assert results["trend-alignment"]["weekly_as_of"] == date(2024, 9, 6)
    assert results["trend-alignment"]["state"] == "matched"
    assert results["trend-conflict"]["state"] == "no_pattern"
    assert results["multi-timeframe-rs"]["state"] == "matched"
    up[-1] = up[-1].model_copy(update={"close": up[-2].close - 1, "low": up[-20].low})
    assert (
        scan_confluence(up, [], list(CONFLUENCE), 1)["weekly-uptrend-daily-pullback"]["state"]
        == "matched"
    )
    for i in range(1, 11):
        c = up[-40].close + i if i != 6 else up[-12].close
        up[-i] = up[-i].model_copy(update=dict(open=c, close=c, low=c - 0.1, high=c + 0.1))
    assert scan_confluence(up[:-1], [], list(CONFLUENCE), 1)["trend-conflict"]["state"] == "matched"
    for i, b in enumerate(rows):
        radius = 10 if i < len(rows) - 30 else 2 if i < len(rows) - 5 else 1
        rows[i] = b.model_copy(
            update={"high": 100 + radius, "low": 100 - radius, "open": 100, "close": 100}
        )
    assert (
        scan_confluence(rows, [], list(CONFLUENCE), 1)["multi-timeframe-compression"]["state"]
        == "matched"
    )
    rows[-12] = rows[-12].model_copy(update={"low": 90})
    rows[-7] = rows[-7].model_copy(update={"high": 110})
    result = scan_confluence(rows, [], list(CONFLUENCE), 1)
    for name in ("support-confluence", "resistance-confluence"):
        assert result[name]["state"] == "matched"
        assert result[name]["distance_pct"] == 0


def test_pattern_statistics_count_runs_and_censor_incomplete_paths() -> None:
    from onefinance.indicators.replay import outcomes

    rows = bars([100, 120, 90, 99, 100, 110, 120])
    stats = outcomes(rows, [rows[i].date for i in (0, 1, 3, 6)])
    assert stats["runs"] == 3
    assert stats["horizons"]["1"]["samples"] == 2
    five = stats["horizons"]["5"]
    assert five["samples"] == 1
    assert five["worst_drawdown_pct"] == pytest.approx(-25)
    assert five["mean_return_pct"] == pytest.approx(10)
    assert stats["horizons"]["10"]["mean_return_pct"] is None


def test_patterns_batch_and_python_replay() -> None:
    from onefinance.core.client import OneFinanceClient

    rows = bars([101, 102, 103, 100])
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    runner = CliRunner()
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = [
            "patterns",
            "SPY",
            "QQQ",
            "spy",
            "BAD!",
            "--include",
            "level-hold,rs-lead",
            "--level",
            "100",
            "--within",
            "4",
            "--stats",
            "--lifecycle",
            "--as-of",
            "2024-01-05",
        ]
        payload = json.loads(runner.invoke(app, args).stdout)
        assert client.get_price_series.call_count == 2
        assert payload["metadata"]["partial"]
        assert payload["data"]["errors"]["BAD!"]["code"] == "INVALID_ARGUMENT"
        hit = payload["data"]["results"]["SPY"]["patterns"]["level-hold"]
        assert [row["state"] for row in hit["lifecycle"]] == [
            "insufficient_data",
            "above",
            "no_pattern",
        ]
        assert hit["stats"]["evaluated_bars"] == 2
        assert hit["stats"]["match_rate_pct"] == 50
        assert hit["stats"]["horizons"]["1"]["samples"] == 1
        scan = OneFinanceClient.get_patterns(
            client, "SPY", include="level-hold", level=100, within=4, stats=True, as_of="2024-01-05"
        )
        assert scan["data"]["patterns"]["level-hold"]["stats"] == hit["stats"]
        for invalid in [
            ["--timeframe", "both", "--include", "breakout"],
            ["--stats"],
            ["--lifecycle"],
            ["--stats", "--within", "1261"],
        ]:
            assert (
                json.loads(runner.invoke(app, ["patterns", "SPY", *invalid]).stdout)["error"][
                    "code"
                ]
                == "INVALID_ARGUMENT"
            )


@pytest.mark.parametrize(
    ("start", "step", "direction", "sideways"), [(100, 1, 2, 3), (200, -1, 4, 1)]
)
def test_stage_confirmations_and_sideways_context(
    start: int, step: int, direction: int, sideways: int
) -> None:
    from onefinance.indicators.stage import weekly_stage

    closes = [start + step * i for i in range(45)]
    rows = bars(closes + [closes[-1]] * 40)
    result = weekly_stage(rows, True)
    assert result["stage"] == sideways
    assert result["weinstein"]["last_directional_stage"] == direction
    assert result["history"][0]["date"] == rows[34].date
    assert result["history"][0]["stage"] == direction
    assert result["history"][-1]["stage"] == sideways
    for i in range(35, len(rows)):
        prefix = weekly_stage(rows[:i], True)
        assert prefix["history"] == [e for e in result["history"] if e["date"] <= rows[i - 1].date]
    assert weekly_stage(bars([100] * 40))["stage"] is None


def test_stage_does_not_backdate_or_flip_on_one_week() -> None:
    from onefinance.core.errors import InsufficientDataError
    from onefinance.indicators.stage import weekly_stage

    up = [100 + i * 0.35 for i in range(45)]
    with pytest.raises(InsufficientDataError):
        weekly_stage(bars(up[:34]))
    pending = weekly_stage(bars(up + [25]), True)
    assert pending["stage"] == 2
    assert pending["transition"] == "pending"
    assert pending["candidate_phase"] == "declining"
    confirmed = weekly_stage(bars(up + [25, 24]), True)
    assert confirmed["stage"] == 4
    assert confirmed["previous_stage"] == 2
    assert confirmed["weeks_in_stage"] == 1
    assert confirmed["stage_since"] == confirmed["history"][-1]["date"]


def test_stage_cli_cutoff_batch_and_benchmark_failure() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.errors import InsufficientDataError
    from onefinance.indicators.patterns import vcp
    from onefinance.indicators.structure import trend

    dates = [date(2023, 1, 3) + timedelta(days=i) for i in range(451)]
    days = [d for d in dates if _is_trading_day(d)]
    rows = [
        b.model_copy(update={"date": d})
        for b, d in zip(bars(list(range(100, 100 + len(days)))), days, strict=True)
    ]

    def fetch(symbol: str, start: date, end: date, **kwargs: object) -> PriceSeries:
        assert end == date(2024, 3, 28)
        if symbol == "QQQ":
            raise InsufficientDataError("missing")
        return build_price_series(symbol, rows, rows[0].date, end)

    runner = CliRunner()
    client = Mock()
    client.get_price_series.side_effect = fetch
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = ["stage", "SPY", "--as-of", "2024-04-03"]
        for flag in [["--stage", "5"], ["--as-of", "2099-01-01"]]:
            assert (
                json.loads(runner.invoke(app, [*args, *flag]).stdout)["error"]["code"]
                == "INVALID_ARGUMENT"
            )
        client.get_price_series.assert_not_called()
        single = json.loads(runner.invoke(app, [*args, "--benchmark", "QQQ", "--history"]).stdout)
        data = single["data"]
        assert data["as_of"] == "2024-03-28" and data["stage"] == 2
        assert data["relative_strength"]["ratio"] is None and data["warnings"]
        assert data["minervini"]["checks"] == vcp(rows, 3, 2, 10)["trend_checks"]
        assert data["minervini"]["trend"] == trend(rows)
        assert data["minervini"]["rs_rating"] is None
        assert data["minervini"]["passed"] == 6
        assert data["history"]
        client.get_price_series.reset_mock()
        batch = json.loads(
            runner.invoke(
                app, ["stage", "AAPL", "SPY", "QQQ", "--stage", "2", "--as-of", "2024-04-03"]
            ).stdout
        )
        assert set(batch["data"]["results"]) == {"SPY", "AAPL"}
        assert "QQQ" in batch["data"]["errors"] and batch["metadata"]["partial"]
        assert client.get_price_series.call_count == 3
        assert (
            json.loads(runner.invoke(app, [*args, "--stage", "4"]).stdout)["data"]["results"] == {}
        )


def test_stage_manifest_and_usage() -> None:
    from pathlib import Path

    from onefinance.indicators.stage import PHASES

    runner = CliRunner()
    manifest = json.loads(runner.invoke(app, ["capabilities"]).stdout)
    command = next(c for c in manifest["commands"] if c["name"] == "stage")
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text()
    assert command["stages"] == {str(k): v for k, v in PHASES.items()}
    assert all(name in readme for name in PHASES.values())
    assert "stage NVDA" in runner.invoke(app, ["--help"], terminal_width=200).stdout
    assert "candidate_phase" in runner.invoke(app, ["stage", "--help"], terminal_width=200).stdout
    assert {"stage", "transition", "minervini", "weinstein"} <= set(command["fields"])


def test_breakout_replay_distinguishes_events_and_runs() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.errors import InsufficientDataError

    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(50)]
    days = [d for d in dates if _is_trading_day(d)][:24]
    rows = [
        b.model_copy(update={"date": day})
        for b, day in zip(bars([100] * 20 + [102, 99, 104, 106]), days, strict=True)
    ]
    client = Mock()
    client.get_price_series.return_value = build_price_series("SPY", rows, days[0], days[-1])
    with patch("onefinance.cli.app._make_client", return_value=client):
        args = [
            "patterns",
            "SPY",
            "--include",
            "breakout",
            "--as-of",
            str(days[-1]),
            "--stats",
            "--lifecycle",
        ]
        result = CliRunner().invoke(app, [*args, "--within", "4"])
        hit = json.loads(result.stdout)["data"]["patterns"]["breakout"]
        assert hit["event_dates"] == [str(days[20]), str(days[22])]
        assert [e["state"] for e in hit["lifecycle"]] == [
            "broken_out",
            "failed_breakout",
            "broken_out",
        ]
        stats = hit["stats"]
        assert stats["runs"] == 1 and stats["event_count"] == 2
        assert stats["horizons"]["1"]["samples"] == 1
        assert stats["event_horizons"]["1"]["samples"] == 2
        assert stats["event_horizons"]["1"]["mean_return_pct"] == pytest.approx(
            50 * (-3 / 102 + 2 / 104)
        )
        assert stats["event_horizons"]["5"]["samples"] == 0
        assert stats["event_horizons"]["1"]["relative"]["mean_excess_return_pp"] == 0
        ref = [
            b.model_copy(update={"symbol": "QQQ", "date": day})
            for b, day in zip(bars([100] * 4), days[-4:], strict=True)
        ]
        args_qqq = [*args, "--within", "4", "--benchmark", "QQQ"]
        for benchmark in (
            build_price_series("QQQ", ref, days[-4], days[-1]),
            InsufficientDataError("missing benchmark"),
        ):
            with patch.object(
                client,
                "get_price_series",
                side_effect=[client.get_price_series.return_value, benchmark],
            ):
                response = json.loads(CliRunner().invoke(app, args_qqq).stdout)
            measured = response["data"]["patterns"]["breakout"]["stats"]
            assert measured["benchmark"] == "QQQ"
            h = measured["event_horizons"]["1"]
            assert h["samples"] == 2
            if isinstance(benchmark, InsufficientDataError):
                assert h["relative"]["samples"] == 0
                assert h["relative"]["mean_excess_return_pp"] is None
                assert response["metadata"]["benchmark"]["error"]
            else:
                assert h["relative"]["mean_excess_return_pp"] == h["mean_return_pct"]
                assert h["relative"]["outperformance_rate_pct"] == 50
                assert measured["horizons"]["1"]["relative"]["outperformance_rate_pct"] == 0
        partial = json.loads(CliRunner().invoke(app, [*args, "--within", "3"]).stdout)
        assert partial["data"]["patterns"]["breakout"]["event_dates"] == [str(days[22])]


def test_stage_base_count_resets_and_does_not_count_follow_on_highs() -> None:
    from onefinance.indicators.stage_bases import stage_bases

    prices: list[float] = []
    for i in range(5):
        price = 100 + 10 * i
        prices.extend([price] * 25 + [price + 3, price + 4, price + 5])
    rows = bars(prices)
    assert stage_bases(rows, None)["base_count"] is None
    for count, maturity in enumerate([None, "early", "early", "middle", "middle", "late"]):
        result = stage_bases(rows[: 28 * count], rows[0].date)
        assert result["base_count"] == count
        assert result["stage_2_maturity"] == maturity
        assert [b["date"] for b in result["bases"]] == [
            rows[28 * i + 25].date for i in range(count)
        ]
    reset = stage_bases(rows, rows[-3].date)
    assert reset["base_count"] == 1
    assert reset["bases"][0]["setups"][0]["pattern"] == "flat-base"
    assert stage_bases(rows, rows[-2].date)["base_count"] == 0


def test_same_day_flag_and_flat_base_count_once() -> None:
    from onefinance.indicators.stage_bases import stage_bases

    rows = bars([70, 100] + [99] * 24 + [105])
    result = stage_bases(rows, rows[-1].date)
    assert result["base_count"] == 1
    assert {s["pattern"] for s in result["bases"][0]["setups"]} == {"flat-base", "bull-flag"}


def test_maturity_filter_validation() -> None:
    client = Mock()
    with patch("onefinance.cli.app._make_client", return_value=client):
        for flags in [["--maturity", "invalid"], ["--stage", "3", "--maturity", "early"]]:
            res = CliRunner().invoke(app, ["stage", "SPY", *flags])
            assert json.loads(res.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()


def test_stage_transition_scan_uses_confirmation_dates_and_point_in_time_vcp() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.indicators.patterns import vcp

    days = [date(2023, 1, 2) + timedelta(days=i) for i in range(800)]
    days = [d for d in days if _is_trading_day(d)]
    days = days[: next(i + 1 for i, d in enumerate(days) if i > 480 and d.weekday() == 4)]
    closes = [
        150 - i / 5 if i < 200 else 110 if i < 375 else 110 + (i - 375) / 3
        for i in range(len(days))
    ]
    rows = [b.model_copy(update={"date": d}) for b, d in zip(bars(closes), days, strict=True)]
    client = Mock()
    client.get_price_series.return_value = build_price_series("SPY", rows, days[0], days[-1])
    runner = CliRunner()

    def run(*options: str) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(
            runner.invoke(app, ["stage", "SPY", "--as-of", str(days[-1]), *options]).stdout
        )
        return result

    with patch("onefinance.cli.app._make_client", return_value=client):
        initial = run("--history")["data"]
        assert [e["stage"] for e in initial["history"]] == [4, 1, 2]
        since = initial["history"][-1]["date"]
        assert "vcp" not in initial
        client.get_price_series.reset_mock()
        selected = run(
            "--from-stage", "1", "--to-stage", "2", "--within", "60", "--vcp", "--history"
        )
        assert client.get_price_series.call_count == 1
        item = selected["data"]["results"]["SPY"]
        assert item["history"] == initial["history"]
        (event,) = item["matched_transitions"]
        assert "transition_stats" not in item
        measured = run("--from-stage", "1", "--to-stage", "2", "--stats", "--vcp")
        assert measured["metadata"]["filters"]["within"] == 225
        measured_item = measured["data"]["results"]["SPY"]
        assert measured_item["matched_transitions"] == [event]
        stats = measured_item["transition_stats"]
        assert stats["count"] == 1
        assert list(stats["by_pair"]) == ["1->2"]
        assert stats["horizons"]["4"]["samples"] == 1
        assert stats["horizons"]["26"]["samples"] == 0
        assert stats["benchmark"] == "SPY"
        assert stats["horizons"]["4"]["relative"]["mean_excess_return_pp"] == 0
        from onefinance.core.errors import InsufficientDataError

        with patch.object(
            client,
            "get_price_series",
            side_effect=[client.get_price_series.return_value, InsufficientDataError("missing")],
        ):
            degraded = run("--stats", "--benchmark", "QQQ", "--from-stage", "1", "--to-stage", "2")
        result = degraded["data"]["results"]["SPY"]
        h = result["transition_stats"]["horizons"]["4"]
        assert h["samples"] == 1 and h["relative"]["samples"] == 0
        assert h["relative"]["mean_excess_return_pp"] is None
        assert any("Benchmark" in warning for warning in result["warnings"])
        assert not run("--stats", "--within", "1")["data"]["results"]
        assert event["date"] == since == event["vcp"]["as_of"]
        assert item["vcp"]["as_of"] == str(days[-1])
        dt = date.fromisoformat(since)
        prior = [b for b in rows if dt - timedelta(days=400) <= b.date <= dt]
        assert event["vcp"]["trend"] == vcp(prior, 3, 2, 10)["trend"]
        assert item["vcp"]["trend"]["close"] > event["vcp"]["trend"]["close"]
        assert run("--within", "225", "--to-stage", "4")["data"]["results"] == {}
        n = str(initial["weeks_in_stage"])
        assert "SPY" in run("--to-stage", "2", "--within", n)["data"]["results"]
        assert not run("--to-stage", "2", "--within", str(int(n) - 1))["data"]["results"]
        assert "SPY" in run("--to-stage", "1", "--within", "60")["data"]["results"]
        assert not run("--to-stage", "1", "--within", "60", "--stage", "1")["data"]["results"]
        assert not run("--transition", "pending")["data"]["results"]
        assert (
            run("--vcp-state", "no_pattern")["data"]["results"]["SPY"]["vcp"]["state"]
            == "no_pattern"
        )
        assert not run("--transition-vcp-state", "contracting", "--within", "60")["data"]["results"]


def test_stage_filter_validation_and_discovery() -> None:
    client = Mock()
    runner = CliRunner()
    with patch("onefinance.cli.app._make_client", return_value=client):
        for flags in [
            ["--within", "0"],
            ["--within", "226"],
            ["--from-stage", "-1"],
            ["--to-stage", "5"],
            ["--from-stage", "2", "--to-stage", "2"],
            ["--transition", "unknown"],
            ["--vcp-state", "unknown"],
            ["--transition-vcp-state", "unknown"],
        ]:
            response = runner.invoke(app, ["stage", "AAPL", *flags])
            assert json.loads(response.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        client.get_price_series.assert_not_called()
    commands = json.loads(runner.invoke(app, ["capabilities"]).stdout)["commands"]
    stage = next(c for c in commands if c["name"] == "stage")
    arguments = {a["name"]: a for a in stage["arguments"]}
    assert arguments["--within"]["maximum"] == 225
    assert arguments["--from-stage"]["allowed"] == [0, 1, 2, 3, 4]
    assert "broken_out" in arguments["--vcp-state"]["allowed"]


def test_stage_outcomes_keep_run_and_event_origins_separate() -> None:
    from onefinance.indicators.replay import stage_outcomes

    rows = bars([100, 110, 90, 120, 150])
    days = [b.date for b in rows]
    timeline = dict(zip(days, ["2", "3", "3", "0", "unknown"], strict=True))
    groups = stage_outcomes(
        rows, timeline, days[:3], days[3:4], [days[0], days[2]], {day: 100 for day in days}
    )
    assert groups["2"]["horizons"]["1"]["relative"]["mean_excess_return_pp"] == 10
    assert groups["3"]["event_horizons"]["1"]["relative"]["outperformance_rate_pct"] == 100
    assert groups["2"]["runs"] == 1
    assert groups["2"]["horizons"]["1"]["mean_return_pct"] == pytest.approx(10)
    assert groups["3"]["runs"] == 0
    assert groups["3"]["matching_bars"] == 2
    assert groups["3"]["event_count"] == 1
    assert groups["3"]["event_horizons"]["1"]["mean_return_pct"] == pytest.approx(100 / 3)
    assert groups["0"]["match_rate_pct"] is None
    assert groups["unknown"]["evaluated_bars"] == 1


def test_stage_timeline_uses_only_completed_weeks() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.indicators.stage import stage_timeline

    days = [date(2024, 1, 2) + timedelta(days=i) for i in range(256)]
    days = [d for d in days if _is_trading_day(d)]
    rows = [
        b.model_copy(update={"date": d})
        for b, d in zip(bars(list(range(100, 100 + len(days)))), days, strict=True)
    ]
    labels = stage_timeline(rows, days)
    assert labels[date(2024, 8, 29)] == "unknown"
    assert labels[date(2024, 8, 30)] == "2"
    assert labels[days[-1]] == "2"
    assert stage_timeline(rows[:-1], days[:-1]) == {d: labels[d] for d in days[:-1]}
    client = Mock()
    client.get_price_series.return_value = build_price_series("SPY", rows, days[0], days[-1])
    with patch("onefinance.cli.app._make_client", return_value=client):
        res = CliRunner().invoke(
            app,
            [
                "patterns",
                "SPY",
                "--include",
                "breakout",
                "--as-of",
                str(days[-1]),
                "--within",
                "20",
                "--by-stage",
            ],
        )
    data = json.loads(res.stdout)["data"]
    stats = data["patterns"]["breakout"]["stats"]
    assert data["params"]["stats"]
    assert sum(g["evaluated_bars"] for g in stats["by_stage"].values()) == 20
    assert sum(g["event_count"] for g in stats["by_stage"].values()) == stats["event_count"]
    assert client.get_price_series.call_count == 1


def test_transition_stats_use_confirmation_close_and_only_complete_paths() -> None:
    from onefinance.indicators.stage import transition_outcomes

    weeks = bars([50, 100, 125, 75, 100, 110, 110, 110, 110, 110])
    events = [
        dict(date=weeks[i].date, previous_stage=a, stage=b)
        for i, a, b in [(1, None, 2), (5, 2, None), (9, None, 2)]
    ]
    stats = transition_outcomes(weeks, events, "QQQ", {w.date: 100 for w in weeks[5:]})
    assert stats["benchmark"] == "QQQ"
    empty = dict(
        samples=0,
        mean_return_pct=None,
        mean_benchmark_return_pct=None,
        mean_excess_return_pp=None,
        outperformance_rate_pct=None,
    )
    assert stats["by_pair"]["0->2"]["horizons"]["4"]["relative"] == empty
    assert stats["count"] == 3
    assert stats["horizons"]["4"] == dict(
        samples=2,
        mean_return_pct=5,
        positive_rate_pct=50,
        worst_drawdown_pct=-40,
        relative=dict(
            samples=1,
            mean_return_pct=0,
            mean_benchmark_return_pct=0,
            mean_excess_return_pp=0,
            outperformance_rate_pct=0,
        ),
    )
    assert stats["by_pair"]["0->2"]["count"] == 2
    assert stats["by_pair"]["0->2"]["horizons"]["4"]["samples"] == 1
    assert stats["by_pair"]["2->0"]["horizons"]["4"]["mean_return_pct"] == 0
    assert stats["horizons"]["13"] == dict(
        samples=0,
        mean_return_pct=None,
        positive_rate_pct=None,
        worst_drawdown_pct=None,
        relative=empty,
    )


def test_transition_excess_uses_same_dates_and_counts_strict_wins() -> None:
    from onefinance.indicators.stage import transition_outcomes

    weeks = bars([100, 100, 100, 100, 110, 90])
    events = [dict(date=w.date, previous_stage=1, stage=2) for w in weeks[:2]]
    prices: dict[date, float] = {
        w.date: price for w, price in zip(weeks, [100, 100, 100, 100, 105, 95], strict=True)
    }
    stats = transition_outcomes(weeks, events, "QQQ", prices)
    group = stats["by_pair"]["1->2"]["horizons"]["4"]["relative"]
    assert group == dict(
        samples=2,
        mean_return_pct=0,
        mean_benchmark_return_pct=0,
        mean_excess_return_pp=0,
        outperformance_rate_pct=50,
    )
    del prices[weeks[-1].date]
    relative = transition_outcomes(weeks, events, "QQQ", prices)["horizons"]["4"]["relative"]
    assert relative["samples"] == 1 and relative["mean_excess_return_pp"] == 5


def test_stage_filter_and_stage_api_share_cutoff_without_changing_replay() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient

    days = [date(2023, 1, 3) + timedelta(days=i) for i in range(604)]
    days = [d for d in days if _is_trading_day(d)]
    rows = [
        b.model_copy(update={"date": d})
        for b, d in zip(bars([100 + i for i in range(len(days))]), days, strict=True)
    ]

    def fetch(symbol: str, start: date, end: date, **kwargs: object) -> PriceSeries:
        history = [b for b in rows if start <= b.date <= end]
        if symbol == "NEW":
            history = history[-40:]
        return build_price_series(symbol, history, start, end)

    client = Mock()
    client.get_price_series.side_effect = fetch
    cutoff = str(days[-1])
    snapshot = OneFinanceClient.get_stage(client, "SPY", as_of=cutoff)
    assert snapshot["data"]["stage"] == 2
    assert snapshot["data"]["as_of"] < days[-1]
    scan = OneFinanceClient.get_patterns(client, "SPY", include="breakout", stage=2, as_of=cutoff)
    plain = OneFinanceClient.get_patterns(client, "SPY", include="breakout", as_of=cutoff)
    assert scan["data"]["patterns"] == plain["data"]["patterns"]
    assert scan["data"]["bars_used"] == plain["data"]["bars_used"]
    assert scan["metadata"]["stage_matched"]
    with patch("onefinance.cli.app._make_client", return_value=client):
        runner = CliRunner()
        args = ["patterns", "SPY", "--as-of", cutoff, "--include", "breakout"]
        missed = json.loads(runner.invoke(app, [*args, "--stage", "4"]).stdout)
        assert missed["data"]["patterns"] == {}
        assert missed["metadata"]["cutoff_stage"] == "2"
        batch = json.loads(
            runner.invoke(app, ["patterns", "SPY", "NEW", *args[2:], "--stage", "2"]).stdout
        )
        assert list(batch["data"]["results"]) == ["SPY"]
        assert batch["metadata"]["by_symbol"]["NEW"]["cutoff_stage"] == "unknown"
        invalid = json.loads(runner.invoke(app, [*args, "--stage", "5"]).stdout)
        assert invalid["error"]["code"] == "INVALID_ARGUMENT"


def test_joint_filter_requires_same_bar_and_preserves_evidence() -> None:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InvalidArgumentError

    client = Mock()
    rows = bars([100] * 4)
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )

    def scan(**kwargs: Any) -> dict[str, Any]:
        data: dict[str, Any] = OneFinanceClient.get_patterns(
            client, "SPY", include="breakout,undercut-rally", as_of="2024-01-05", within=4, **kwargs
        )["data"]
        return data

    def detect(active: set[int]) -> list[dict[str, str]]:
        return [dict(state="hit" if i in active else "no_pattern", bar=str(i)) for i in range(4)]

    with (
        patch("onefinance.indicators.scanner.breakout", side_effect=detect({1, 3})),
        patch("onefinance.indicators.scanner.undercut_rally", side_effect=detect({2})),
    ):
        assert not scan(require_all=True)["patterns"]
    with (
        patch("onefinance.indicators.scanner.breakout", side_effect=detect({1, 3})),
        patch("onefinance.indicators.scanner.undercut_rally", side_effect=detect({1, 2})),
    ):
        result = scan(min_matches=2, stats=True)
        combo = result["combination"]
        assert combo["match_dates"] == [rows[1].date]
        assert combo["evidence"]["breakout"]["bar"] == "1"
        assert combo["stats"]["runs"] == 1
    with pytest.raises(InvalidArgumentError):
        scan(min_matches=3)
    with pytest.raises(InvalidArgumentError):
        scan(min_matches=1, require_all=True)


def test_excursions_exclude_entry_range_and_censor_incomplete_paths() -> None:
    from onefinance.indicators.replay import event_outcomes

    rows = bars([100, 95, 108, 100, 102, 101])
    rows[0] = rows[0].model_copy(update={"high": 200, "low": 20})
    rows[1] = rows[1].model_copy(update={"low": 90})
    rows[2] = rows[2].model_copy(update={"high": 110})
    result = event_outcomes(
        rows, [rows[0].date, rows[-1].date], target_pct=10, pivots={rows[0].date: 96}
    )
    h = result["event_horizons"]["5"]
    assert (h["samples"], h["mean_mfe_pct"], h["mean_mae_pct"]) == (1, 10, -10)
    assert h["median_bars_to_peak"] == 2
    assert h["failure_rate_pct"] == h["target_hit_rate_pct"] == 100
    assert h["median_return_pct"] == 1
    assert result["event_horizons"]["10"]["mean_mfe_pct"] is None


def test_earnings_context_respects_cutoff_and_gap_direction() -> None:
    from onefinance.indicators.events import earnings_context

    rows = bars([100] * 21 + [105, 104, 99])
    reaction = rows[21].date
    early = earnings_context(rows[:-1], reaction, 3, 2, 10, "last")
    late = earnings_context(rows, reaction, 3, 2, 10, "last")
    assert early["gap_filled_on"] is None and late["gap_filled_on"] == rows[-1].date
    assert early["before"] == late["before"] and early["reaction"] == late["reaction"]
    assert early["reaction"]["breakout_state"] == "broken_out"
    assert late["latest"]["breakout_state"] == "failed_breakout"
    assert late["anchored_vwap"]["sessions"] == 3
    down = bars([100, 90, 101])
    assert earnings_context(down, down[1].date, 3, 2, 10, "last")["gap_filled_on"] == down[-1].date
