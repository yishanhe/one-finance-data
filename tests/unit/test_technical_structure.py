from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series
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
    import json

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
