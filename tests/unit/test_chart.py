"""Automatic chart selection, settled inputs, option coverage and PNG delivery."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from freezegun import freeze_time
from typer.testing import CliRunner

from onefinance.cache.manager import completed_sessions
from onefinance.charts.analysis import analyze, averages
from onefinance.cli.app import app
from onefinance.core.errors import ProviderError
from onefinance.core.models import OptionChain, OptionContract, PriceBar
from onefinance.core.series import build_price_series
from onefinance.options.walls import Wall, option_walls

_NOW = datetime(2026, 12, 29, 23, tzinfo=UTC)


def _bars(values: list[float], symbol: str = "QQQ") -> list[PriceBar]:
    return [
        PriceBar(
            symbol=symbol,
            date=d,
            open=v,
            high=v + 1,
            low=v - 1,
            close=v,
            adj_close=v / 2,
            volume=500,
            split_adjusted=True,
            split_ratio=0,
            source="test",
            fetched_at=_NOW,
        )
        for d, v in zip(completed_sessions(len(values)), values, strict=True)
    ]


def _client(rows: list[PriceBar]) -> Mock:
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        rows[0].symbol, rows, rows[0].date, rows[-1].date
    )
    return client


def test_average_warmup_precedes_display_and_uses_close() -> None:
    rows = _bars([100.0] * 50 + [150.0] * 20)
    result = averages(rows, 20)
    for span in (9, 21, 50):
        assert result[f"ema{span}"][0] == pytest.approx(100 + 100 / (span + 1))
    assert result["ma20"] == pytest.approx([100 + 2.5 * i for i in range(1, 21)])
    assert averages(rows[:10], 20)["ema21"] == [None] * 10


@pytest.mark.parametrize("direction", [1, -1])
def test_swing_fib_trend_and_close_breach(direction: int) -> None:
    # Confirmed lows at 3, 11 and a confirmed intervening high at 7.
    changes = [6, 4, 2, 0, 4, 8, 9, 12, 8, 7, 6, 4, 6, 7, 8, 9, 1]
    rows = _bars([100 + direction * x for x in changes])
    result = analyze(rows)
    assert result.swing
    a, b = result.swing
    assert (a.index, b.index) == (3, 7)
    assert b.confirmed_on == rows[10].date
    fib = [level.price for level in result.levels if level.kind == "fib"]
    assert fib == pytest.approx([100 + direction * (13 - 14 * r) for r in (0.382, 0.5, 0.618)])
    (line,) = result.trendlines
    assert line.start.index == 3 and line.end.index == 11
    assert line.at(11) == line.end.price
    assert line.broken_on == rows[-1].date
    assert line.through == 16
    assert line.slope == 0.5 * direction
    if direction > 0:
        assert line.parallel == b
        assert line.at(7, parallel=True) == b.price
    assert analyze(rows[:-1]).trendlines[0].broken_on is None


def test_no_fabricated_lines_or_unconfirmed_pivots() -> None:
    result = analyze(_bars([100.0] * 20 + [95.0, 102.0, 101.0]))
    assert not result.swing and not result.trendlines and not result.levels
    # A close under the line between the only two eligible lows disqualifies it.
    rows = _bars([105, 104, 103, 100, 100.1, 100.2, 101, 115, 112, 109, 108, 107, 109, 110, 111])
    assert len(analyze(rows).pivots) == 3
    assert not analyze(rows).trendlines


def _chain(exp: date, oi: int = 200) -> OptionChain:
    def contract(strike: float, count: int) -> OptionContract:
        return OptionContract(contract_symbol=str(strike), strike=strike, open_interest=count)

    return OptionChain(
        symbol="QQQ",
        expiration_date=exp,
        source="test",
        fetched_at=_NOW,
        calls=[contract(100, 900), contract(95, 900), contract(105, oi), contract(110, 200)],
        puts=[contract(100, 900), contract(90, oi), contract(95, 100), contract(105, 900)],
    )


@freeze_time("2026-12-29 23:00:00")
def test_walls_select_nearest_active_dates_and_aggregate_by_side() -> None:
    client = Mock()
    dates = [_NOW.date() + timedelta(days=i) for i in range(8)]
    client.get_options_expirations.return_value = [*reversed(dates), dates[1]]
    client.get_option_chain.side_effect = lambda sym, exp, **kw: _chain(
        exp, 500 if exp == dates[1] else 150
    )
    result = option_walls(client, "QQQ", 100)
    assert result.expirations == tuple(dates[1:7])
    assert result.call == Wall(105, 1250)
    assert result.put == Wall(90, 1250)
    assert result.status == "ok"


@freeze_time("2026-12-29 23:00:00")
def test_incomplete_unreliable_and_missing_chains() -> None:
    client = Mock()
    exp = _NOW.date() + timedelta(days=1)
    client.get_options_expirations.return_value = []
    assert option_walls(client, "QQQ", 100).status == "unavailable"
    client.get_options_expirations.return_value = [exp, exp + timedelta(days=1)]

    def partial(sym: str, day: date, **kwargs: object) -> OptionChain:
        if day == exp:
            return _chain(day)
        raise RuntimeError("private failure")

    client.get_option_chain.side_effect = partial
    partial_result = option_walls(client, "QQQ", 100)
    assert partial_result.call is None and partial_result.put is None
    assert (
        partial_result.status == "partial"
        and partial_result.wall_status == "incomplete"
        and "private" not in repr(partial_result)
    )
    client.get_options_expirations.return_value = [exp]
    client.get_option_chain.side_effect = None
    bad = OptionContract(contract_symbol="x", strike=102, volume=15000, open_interest=1)
    client.get_option_chain.return_value = _chain(exp).model_copy(
        update={"calls": [bad], "puts": [bad]}
    )
    unreliable = option_walls(client, "QQQ", 100)
    assert unreliable.status == "unavailable" and unreliable.wall_status == "unreliable"


@freeze_time("2026-12-29 15:00:00")
def test_intraday_proxy_and_missing_options() -> None:
    rows = _bars([100.0] * 100)
    client = _client(rows)
    client.get_options_expirations.side_effect = ProviderError(
        code="NETWORK_ERROR", message="private", provider="test"
    )
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(app, ["chart", "tqqq", "--inspect"])
    assert result.exit_code == 0 and "private" not in result.stdout
    data = json.loads(result.stdout)["data"]
    assert data["as_of"] == "2026-12-28" and data["symbol"] == "QQQ"
    assert len(data["bars"]) == len(data["averages"]["ema50"]) == 90
    assert data["walls"]["status"] == "unavailable" and "file" not in data
    assert any("Market open" in warning for warning in data["warnings"])
    assert client.get_price_series.call_args_list[0].args[0] == "QQQ"
    assert client.get_options_expirations.call_args.args[0] == "QQQ"


@freeze_time("2026-12-29 23:00:00")
def test_cli_png_plan_and_no_historical_options(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    rows = _bars(
        [100.0] * 90 + [105, 104, 103, 100, 104, 108, 109, 112, 108, 107, 106, 104, 106, 107, 108],
        "SOXX",
    )
    client = _client(rows)
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app,
            [
                "chart",
                "SOXL",
                "--lang",
                "en",
                "--as-of",
                "2026-12-29",
                "-o",
                str(tmp_path),
                "--entry",
                "100",
                "101",
                "--stop",
                "99",
                "--target",
                "110",
                "--target",
                "112",
            ],
        )
    assert result.exit_code == 0, result.exception
    data = json.loads(result.stdout)["data"]
    path = Path(data["file"])
    assert path.parent == tmp_path and path.name.startswith("SOXX_1D_")
    assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert data["entry"] == [100, 101] and data["layout"]["merged_labels"]
    assert [v["price"] for v in data["levels"] if v["kind"] == "target"] == [110, 112]
    assert data["warnings"] and data["walls"]["status"] == "unavailable"
    labels = data["layout"]["trend_labels"]
    assert {label["kind"] for label in labels} == {"ascending", "channel_upper"}
    assert labels[1]["y_fraction"] - labels[0]["y_fraction"] > 0.06
    (line,) = data["trendlines"]
    for label in labels:
        p = line["start"] if label["kind"] == "ascending" else line["parallel"]
        assert label["price"] == pytest.approx(
            p["price"] + (label["index"] - p["index"]) * line["slope"]
        )
    assert int.from_bytes(path.read_bytes()[16:20], "big") == 2000
    client.get_options_expirations.assert_not_called()


@freeze_time("2026-12-29 23:00:00")
def test_unsettled_gap_stale_and_invalid_input(tmp_path: Path) -> None:
    rows = _bars([100.0] * 60)
    early = rows[-1].model_copy(update={"fetched_at": _NOW - timedelta(hours=4)})
    for bars in [rows[:-1], rows[:3] + rows[4:], rows[:-1] + [early]]:
        with patch("onefinance.cli.app._make_client", return_value=_client(bars)):
            result = CliRunner().invoke(app, ["chart", "QQQ", "-o", str(tmp_path)])
            assert json.loads(result.stdout)["error"]["code"] == "INSUFFICIENT_DATA"
    assert not list(tmp_path.iterdir())
    with patch("onefinance.cli.app._make_client") as make:
        result = CliRunner().invoke(app, ["chart", "QQQ", "--entry", "200", "100"])
        assert json.loads(result.stdout)["error"]["code"] == "INVALID_ARGUMENT"
        make.return_value.get_price_series.assert_not_called()


@freeze_time("2026-12-29 23:00:00")
def test_repeated_renders_at_same_time_keep_both_files(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    from onefinance.charts import render_chart

    client = _client(_bars([100.0] * 20))
    paths = []
    for _ in range(2):
        data, _ = render_chart(client, "QQQ", no_walls=True, output_dir=tmp_path)
        paths.append(Path(data["file"]))
    assert paths[0] != paths[1] and all(p.is_file() for p in paths)


def test_ma200_and_volume_use_pre_window_history() -> None:
    from onefinance.charts.metrics import summary, volume_series

    rows = _bars([float(i) for i in range(10, 230)])
    rows[-1] = rows[-1].model_copy(update={"volume": 1500})
    curves = averages(rows, 20)
    assert curves["ma200"][0] == pytest.approx(110.5)
    assert curves["ma200"][-1] == pytest.approx(129.5)
    volume = volume_series(rows, 20)
    assert volume.ma20[-1] == 550
    assert volume.rvol[-1] == 3
    assert volume.spikes == [19]
    stats = summary(rows, curves, volume, 2)
    assert stats["stage"] == 2 and stats["alignment"] == "bullish"
    assert stats["atr14_pct"] == pytest.approx(200 / 229)
    rows[-2] = rows[-2].model_copy(update={"volume": 0})
    assert volume_series(rows, 20).rvol[-1] is None


@freeze_time("2026-12-29 23:00:00")
def test_profile_runners_up_and_pain_reuse_same_chain() -> None:
    client = Mock()
    day = _NOW.date() + timedelta(days=1)
    client.get_options_expirations.return_value = [day]
    client.get_option_chain.return_value = _chain(day)
    walls = option_walls(client, "QQQ", 100, profile=True, max_pain=True, gamma_flip=True)
    assert walls.call == Wall(105, 200) and walls.secondary_call == Wall(110, 200)
    assert walls.put == Wall(90, 200) and walls.secondary_put == Wall(95, 100)
    assert (100, 900, 900) in walls.profile and (105, 200, 900) in walls.profile
    assert walls.gamma_flip is None and walls.max_pain is not None
    client.get_option_chain.assert_called_once()


@freeze_time("2026-12-29 23:00:00")
def test_benchmark_alignment_and_failure_isolation() -> None:
    from onefinance.charts import render_chart

    prices = _bars([100.0] * 219 + [110.0], "NVDA")
    benchmark = _bars([100.0] * 219 + [105.0], "SPY")
    client = Mock()
    client.get_price_series.side_effect = [
        build_price_series(rows[0].symbol, rows, rows[0].date, rows[-1].date)
        for rows in (prices, benchmark)
    ] + [ProviderError(code="TEST", message="private", provider="test")]
    data, _ = render_chart(client, "NVDA", inspect=True, no_walls=True)
    assert [call.args[0] for call in client.get_price_series.call_args_list] == [
        "NVDA",
        "SPY",
        "SOXX",
    ]
    (comp,) = data["relative_strength"]
    assert comp["symbol"] == "SPY" and comp["values"][0] == 100
    assert comp["values"][-1] == pytest.approx(110 / 105 * 100)
    assert comp["change_20_pct"] == pytest.approx((110 / 105 - 1) * 100)
    assert any("SOXX unavailable" in w for w in data["warnings"])
    assert "private" not in repr(data)
    client = _client(prices)
    compact, _ = render_chart(client, "NVDA", inspect=True, compact=True, no_walls=True)
    assert not compact["relative_strength"] and client.get_price_series.call_count == 1


def test_distinct_rebound_manual_dates_and_breach_extension() -> None:
    from onefinance.core.errors import InvalidArgumentError

    rows = _bars(
        [
            104,
            103,
            102,
            100,
            104,
            108,
            112,
            116,
            114,
            112,
            110,
            106,
            109,
            113,
            117,
            119,
            116,
            115,
            114,
            113,
            116,
            117,
            118,
            114,
        ]
    )
    geometry = analyze(rows)
    rising = next(t for t in geometry.trendlines if t.kind == "ascending")
    rebound = next(t for t in geometry.trendlines if t.kind == "rebound")
    assert (rising.start.index, rising.end.index) == (3, 11)
    assert (rebound.start.index, rebound.end.index) == (11, 19)
    assert rebound.projected_price == pytest.approx(rebound.at(len(rows) - 1))
    assert rebound.beyond_now and rebound.broken_on == rows[-1].date
    pair = (rows[3].date.isoformat(), rows[19].date.isoformat())
    alternate = analyze(rows, ascending=pair)
    assert any(t.manual and t.end.index == 19 for t in alternate.trendlines)
    with pytest.raises(InvalidArgumentError):
        analyze(rows, descending=pair)


def test_atr_tolerance_only_applies_between_anchors() -> None:
    rows = _bars(
        [
            105,
            104,
            103,
            100,
            100.1,
            100.2,
            101,
            115,
            112,
            109,
            108,
            107,
            109,
            110,
            111,
            109,
            108,
            113,
            114,
            116,
            118,
        ]
    )
    assert [t.kind for t in analyze(rows, atr=0.1).trendlines] == ["rebound"]
    line = next(t for t in analyze(rows, atr=5).trendlines if t.kind == "ascending")
    assert (line.start.index, line.end.index) == (3, 11)
    assert line.broken_on == rows[15].date


def test_daily_anchored_vwap_is_volume_weighted_and_never_bridges_missing_volume() -> None:
    from onefinance.charts.analysis import anchored_vwap
    from onefinance.core.errors import InvalidArgumentError

    rows = _bars([200, 100, 120, 109])
    rows[2] = rows[2].model_copy(update={"volume": 1500, "high": 124})
    when = rows[1].date.isoformat()
    index, values = anchored_vwap(rows, None, when)
    assert index == 1 and values[:2] == [None, 100]
    assert values[2] == pytest.approx((100 + 3 * 121) / 4)
    assert values[3] == pytest.approx((100 + 3 * 121 + 109) / 5)
    assert anchored_vwap(rows, None, "swing")[0] is None
    with pytest.raises(InvalidArgumentError):
        anchored_vwap(rows, None, "2024-12-25")
    rows[2] = rows[2].model_copy(update={"volume": 0})
    assert anchored_vwap(rows, None, "start") == (0, [None] * 4)


@freeze_time("2026-12-29 23:00:00")
def test_vwap_defaults_to_latest_endpoint_and_can_be_disabled() -> None:
    rows = _bars(
        [100.0] * 10 + [105, 104, 103, 100, 104, 108, 109, 112, 108, 107, 106, 104, 106, 107, 108]
    )
    client = _client(rows)
    with patch("onefinance.cli.app._make_client", return_value=client):
        for flags in ([], ["--no-vwap"], ["--vwap-anchor", "low"]):
            resp = CliRunner().invoke(
                app, ["chart", "QQQ", "--compact", "--inspect", "--no-walls", *flags]
            )
            d = json.loads(resp.stdout)["data"]
            if "--no-vwap" in flags:
                assert "avwap" not in d["averages"]
            else:
                selected = d["swing"][0 if flags else 1]
                assert d["summary"]["avwap"]["anchor"] == selected["date"]
                assert d["averages"]["avwap"][selected["index"] - 1] is None
                assert d["averages"]["avwap"][-1] == d["indicators"]["avwap"]


def _partial(rows: list[PriceBar], now: datetime, volume: int = 180) -> PriceBar:
    return rows[-1].model_copy(
        update=dict(
            date=now.date(),
            fetched_at=now,
            open=100,
            high=105,
            low=99,
            close=103,
            adj_close=103,
            volume=volume,
        )
    )


@freeze_time("2026-12-29 17:45:00")
def test_intraday_uses_actuals_and_median_of_complete_profiles() -> None:
    rows = _bars([100.0] * 100)
    now = datetime.now(UTC)
    bar = _partial(rows, now)
    client = _client(rows)
    # Half the time elapsed, but 75% of the volume. Exclude the short day,
    # a duplicate timestamp and a missing bucket. One outlier should not matter.
    profile = []
    for j, row in enumerate(rows[-10:]):
        for i in range(77 if j == 1 else 78):
            ts = datetime.combine(row.date, datetime.min.time(), tzinfo=UTC) + timedelta(
                hours=14, minutes=30 + 5 * (0 if j == 0 and i == 1 else i)
            )
            profile.append(
                row.model_copy(update={"timestamp": ts, "volume": 3 if i < 39 and j != 2 else 1})
            )
    client.get_price_history.side_effect = [[bar], profile]
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app,
            [
                "chart",
                "TQQQ",
                "--intraday",
                "--compact",
                "--no-walls",
                "--inspect",
                "--vwap-anchor",
                "start",
            ],
        )
    assert result.exit_code == 0, result.exception
    payload = json.loads(result.stdout)
    data = payload["data"]
    assert data["as_of"] == "2026-12-29" and data["close"] == 103
    assert data["bars"][-1]["volume"] == 180 == data["summary"]["volume"]
    assert data["summary"]["rvol20"] == pytest.approx(0.36)
    assert data["indicators"]["avwap"] == pytest.approx(
        (89 * 500 * 100 + 180 * (105 + 99 + 103) / 3) / (89 * 500 + 180)
    )
    assert len(data["bars"]) == 90
    live = data["intraday"]
    assert live["method"] == "median_5m" and live["sample_sessions"] == 7
    assert live["estimated_volume"] == 240
    assert live["estimated_rvol20"] == pytest.approx(0.48)
    assert live["volume_fraction"] == 0.75
    assert payload["metadata"]["data_quality"] == "partial"
    assert payload["metadata"]["unsettled_bars"] == ["2026-12-29"]
    current, past = client.get_price_history.call_args_list
    assert current.args == ("QQQ", bar.date, bar.date) and current.kwargs["no_cache"]
    assert past.kwargs["interval"] == "5m" and past.args[2] == bar.date


@freeze_time("2026-12-24 16:15:00")
def test_short_day_volume_fallback_and_png(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    from onefinance.charts import render_chart

    rows = _bars([100.0] * 100)
    client = _client(rows)
    bar = _partial(rows, datetime.now(UTC))
    client.get_price_history.side_effect = [
        [bar],
        ProviderError(code="NETWORK_ERROR", message="private", provider="test"),
    ]
    from onefinance.charts import renderer

    with patch.object(renderer, "_volume", wraps=renderer._volume) as plot:
        data, _ = render_chart(
            client,
            "QQQ",
            intraday=True,
            no_walls=True,
            compact=True,
            output_dir=tmp_path,
            lang="en",
        )
    axis = plot.call_args.args[0]
    assert not any(line.get_gid() == "volume-interval-80" for line in axis.lines)
    actual, estimate = axis.patches[-2:]
    assert actual.get_height() == estimate.get_y() == 180
    assert estimate.get_hatch() and not actual.get_hatch()
    assert estimate.get_height() + estimate.get_y() == 360
    assert any(t.get_text() == "EST  360  ·  RVOL 0.72×" for t in axis.texts)
    assert data["intraday"]["method"] == "linear"
    assert data["intraday"]["estimated_volume"] == 360
    assert "private" not in str(data["warnings"])
    assert Path(data["file"]).is_file()


@pytest.mark.parametrize(
    "clock",
    ["2026-12-29 13:00:00", "2026-12-29 21:00:00", "2026-12-25 17:00:00", "2026-12-24 18:00:00"],
)
def test_intraday_outside_regular_hours(clock: str) -> None:
    from onefinance.charts import render_chart

    with freeze_time(clock):
        rows = _bars([100.0] * 90)
        client = _client(rows)
        data, _ = render_chart(
            client, "QQQ", intraday=True, inspect=True, compact=True, no_walls=True
        )
        assert data["intraday"] is None and data["as_of"] == rows[-1].date
        assert not any("Market open" in w for w in data["warnings"])
        client.get_price_history.assert_not_called()


@freeze_time("2026-12-29 14:32:00")
def test_intraday_opening_and_invalid_snapshots() -> None:
    from onefinance.charts import render_chart

    rows = _bars([100.0] * 90)
    client = _client(rows)
    bar = _partial(rows, datetime.now(UTC))
    client.get_price_history.side_effect = [
        [bar],
        [rows[-1]],
        [bar.model_copy(update={"low": 110})],
        [],
    ]
    for i in range(4):
        data, _ = render_chart(
            client, "QQQ", intraday=True, compact=True, no_walls=True, inspect=True
        )
        if i == 0:
            assert data["intraday"]["estimated_volume"] is None
            assert data["intraday"]["estimated_rvol20"] is None
            assert data["as_of"] == bar.date
        else:
            assert data["intraday"] is None
            assert data["as_of"] == rows[-1].date
    assert client.get_price_history.call_count == 4
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(app, ["chart", "QQQ", "--intraday", "--as-of", "2026-12-18"])
    assert result.exit_code and "--as-of" in result.stdout


def test_partial_candle_cannot_confirm_pivot_or_trend_break() -> None:
    rows = _bars(
        [106, 104, 102, 100, 104, 108, 109, 112, 108, 107, 106, 104, 106, 107, 108, 109, 101]
    )
    assert len(analyze(rows[:15], provisional=True).pivots) == 2
    assert len(analyze(rows[:15]).pivots) == 3
    line = analyze(rows, provisional=True).trendlines[0]
    assert line.beyond_now and line.broken_on is None


@freeze_time("2026-12-29 17:45:00")
@pytest.mark.parametrize("count", [19, 20])
def test_estimated_rvol_requires_complete_baseline(count: int) -> None:
    from onefinance.charts import render_chart

    rows = _bars([100.0] * count)
    if count == 20:
        rows[0] = rows[0].model_copy(update={"volume": 0})
    client = _client(rows)
    client.get_price_history.side_effect = [[_partial(rows, datetime.now(UTC))], []]
    data, _ = render_chart(client, "QQQ", intraday=True, no_walls=True, compact=True, inspect=True)
    assert data["intraday"]["estimated_volume"] == 360
    assert data["intraday"]["estimated_rvol20"] is None
    assert data["summary"]["rvol20"] is None
    assert any("Estimated RVOL" in w for w in data["warnings"])


def _hourly_history(rows: list[PriceBar]) -> list[PriceBar]:
    from onefinance.charts.intraday import _hours

    out = []
    for i, row in enumerate(rows):
        start, end = _hours(row.date)
        if end - start == timedelta(minutes=390):
            for j in range(7):
                out.append(
                    row.model_copy(
                        update={
                            "timestamp": start + timedelta(hours=j),
                            "volume": 40 + (i * 7 + j * 11) % 19,
                        }
                    )
                )
    return out


@freeze_time("2026-12-29 17:30:00")
def test_chart_dynamic_volume_and_interval(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    from onefinance.charts import render_chart, renderer
    from onefinance.charts.forecast import project

    rows = [
        r.model_copy(update={"volume": 500 + (i * 23) % 79})
        for i, r in enumerate(_bars([100.0] * 200))
    ]
    current = _partial(rows, datetime.now(UTC))
    hourly = _hourly_history(rows[-150:])
    fine = [
        current.model_copy(
            update={
                "timestamp": datetime.now(UTC) - timedelta(minutes=i * 5),
                "volume": 4 if i > 0 else 1000000,
            }
        )
        for i in range(13)
    ]
    client = _client(rows)
    client.get_price_history.side_effect = [[current], fine, hourly]
    with patch.object(renderer, "_volume", wraps=renderer._volume) as plot:
        data, _ = render_chart(
            client,
            "QQQ",
            intraday=True,
            compact=True,
            no_walls=True,
            lang="en",
            output_dir=tmp_path,
        )
    live = data["intraday"]
    assert live["method"] == "remaining_pace"
    assert live["sample_sessions"] == live["calibration_sessions"] == 60
    assert live["recent_volume_60m"] == 48
    assert live["volume_fraction"] is None
    assert live["estimated_rvol20"] == live["estimated_volume"] / (
        sum(r.volume for r in rows[-20:]) / 20
    )
    lo, hi = live["volume_interval_80"]
    assert current.volume <= lo < hi
    axis = plot.call_args.args[0]
    (whisker,) = [line for line in axis.lines if line.get_gid() == "volume-interval-80"]
    assert whisker.get_marker() == "_"
    assert list(whisker.get_ydata()) == [lo, hi]
    assert list(whisker.get_xdata()) == [data["bars_displayed"] - 1] * 2
    assert axis.get_ylim()[1] > hi
    assert next(t for t in axis.texts if t.get_text().startswith("EST")).xy[1] >= hi
    assert live["estimated_volume"] >= current.volume == data["summary"]["volume"]
    assert any(t.get_text().startswith("80% PI") for t in plot.call_args.args[0].figure.texts)
    assert client.get_price_history.call_args.kwargs["interval"] == "60m"
    assert client.get_price_history.call_args.args[2] == rows[-1].date
    # Today's leftover candles or an untrusted future session cannot change training.
    clean = project(rows, hourly, timedelta(hours=3), 180, 48)
    assert clean and clean.total == live["estimated_volume"]
    assert clean == project(rows, [*hourly, *fine], timedelta(hours=3), 180, 48)
    # Only 70 historical matches are insufficient for a walk-forward interval.
    short = project(rows, hourly[-70 * 7 :], timedelta(hours=3), 180, 48)
    assert short and short.lower is short.upper is None
    assert project(rows, hourly[-59 * 7 :], timedelta(hours=3), 180, 48) is None


@freeze_time("2026-12-29 17:30:00")
def test_dynamic_volume_rejects_bad_pace_and_handles_split() -> None:
    from onefinance.charts.forecast import _observations, recent_volume
    from onefinance.charts.intraday import _hours

    rows = [
        r.model_copy(update={"source": "yfinance", "volume": 1500}) for r in _bars([100.0] * 110)
    ]
    rows[-1] = rows[-1].model_copy(update={"split_ratio": 3.0})
    hourly = _hourly_history(rows)
    at = timedelta(minutes=150)
    obs = _observations(rows, hourly, at)
    assert obs[-2].cumulative == 3 * (
        hourly[-14].volume + hourly[-13].volume + hourly[-12].volume / 2
    )
    assert obs[-1].cumulative == hourly[-7].volume + hourly[-6].volume + hourly[-5].volume / 2
    # One anomalous or duplicated hour invalidates that day's whole curve.
    assert len(_observations(rows, [*hourly, hourly[-1]], at)) == len(obs) - 1
    bad = hourly[-1].model_copy(update={"volume": 2000})
    assert len(_observations(rows, [*hourly[:-1], bad], at)) == len(obs) - 1
    current = _partial(rows, datetime.now(UTC))
    start, _ = _hours(current.date)
    samples = [
        current.model_copy(update={"timestamp": start + at - timedelta(minutes=i * 5), "volume": 4})
        for i in range(1, 13)
    ]
    assert recent_volume(samples, current, start, at) == 48
    assert recent_volume(samples[:-1], current, start, at) is None
    assert recent_volume(samples, current.model_copy(update={"volume": 32}), start, at) is None
    assert recent_volume([*samples, samples[1]], current, start, at) is None
    samples[3] = samples[3].model_copy(update={"volume": 0})
    assert recent_volume(samples, current, start, at) is None


def test_chart_weekly_segments_and_first_visible_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("onefinance._clock.SystemClock.now", lambda self: _NOW)
    from onefinance.charts import _stage_band

    rows = _bars([100.0] * 10)
    labels = dict(zip([r.date for r in rows[-5:]], ["1", "2", "2", "0", "0"], strict=True))
    with patch("onefinance.indicators.stage.stage_timeline", return_value=labels):
        band = _stage_band(rows, rows[-4:])
    assert [(s["first_index"], s["last_index"], s["phase"]) for s in band["segments"]] == [
        (0, 1, "advancing"),
        (2, 3, "transitional"),
    ]
    assert band["transitions"] == [
        dict(date=rows[-4].date, index=0, from_stage="1", to_stage="2"),
        dict(date=rows[-2].date, index=2, from_stage="2", to_stage="0"),
    ]


def test_chart_cli_weekly_warmup_and_short_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("onefinance._clock.SystemClock.now", lambda self: _NOW)
    rows = _bars([100 + i / 10 for i in range(420)])

    def inspect(history: list[PriceBar], *flags: str) -> dict[str, Any]:
        with patch("onefinance.cli.app._make_client", return_value=_client(history)):
            result = CliRunner().invoke(
                app, ["chart", "QQQ", "--compact", "--inspect", "--no-walls", *flags]
            )
        assert result.exit_code == 0, result.exception
        payload: dict[str, Any] = json.loads(result.stdout)["data"]
        return payload

    plain = inspect([b for b in rows if b.date >= rows[-1].date - timedelta(days=480)])
    assert "stages" not in plain
    weekly = inspect(rows, "--stages")
    assert weekly["averages"] == plain["averages"]
    assert weekly["stages"]["segments"][-1]["stage"] == "2"
    short = inspect(rows[-80:], "--stages")
    assert short["stages"]["segments"][0]["stage"] == "unknown"
    assert not short["stages"]["transitions"]
    assert any("35 complete weeks" in w for w in short["warnings"])
