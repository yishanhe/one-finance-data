"""Dated signals use information available through each completed session."""

from datetime import UTC, date, datetime
from pathlib import Path
from statistics import pstdev, stdev
from typing import Any

import pytest

from onefinance import AsyncOneFinanceClient, OneFinanceClient
from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.indicators.core import compute_indicators
from onefinance.indicators.series import select
from onefinance.indicators.series_history import IndicatorHistory, history
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_mcp_server import StubProvider


def bars(prices: list[float]) -> list[PriceBar]:
    dates = expected_sessions("ABC", date(2025, 1, 2), date(2025, 7, 31))
    assert dates and len(prices) <= len(dates)
    return [
        PriceBar(
            symbol="ABC",
            date=day,
            open=c,
            high=c + 1,
            low=c - 1,
            close=c,
            adj_close=c / 2,
            volume=100,
            source="test",
            fetched_at=datetime(2025, 8, 1, tzinfo=UTC),
            split_adjusted=True,
            split_ratio=0,
        )
        for day, c in zip(dates, prices)
    ]


def series(
    rows: list[PriceBar], fields: str, cross: str | None = None, **opts: Any
) -> IndicatorHistory:
    return history("ABC", rows, rows[0].date, rows[-1].date, select(fields, cross, opts))


def test_default_alignment_warmup_and_causal_percentile() -> None:
    rows = bars([20 + i for i in range(90)])
    names = "ema10,ema50,macd,rsi14,kdj9,cci14,atr5,zscore75,roc1,mfi14,vwma20,pvo"
    out = series(rows, names)
    assert out.warmup_bars["atr5_pct_percentile"] == 66
    for key, needed in out.warmup_bars.items():
        assert out.rows[needed - 2].missing[key] == "warmup"
        assert out.rows[needed - 1].values[key] is not None
    for stop in (26, 66, 75, 89):
        prefix = series(rows[:stop], names, window=1)
        assert prefix.rows[0] == out.rows[stop - 1]
        snapshot = compute_indicators(rows[:stop])
        for key in ("macd_dif", "macd_dea", "macd_bar", "rsi14"):
            assert prefix.rows[0].values[key] == pytest.approx(getattr(snapshot, key), abs=0.000051)
    last = out.rows[-1].values
    assert last["atr5_pct_percentile"] == 0 and last["atr5_pct"] == pytest.approx(200 / 109)
    assert last["roc1"] == pytest.approx(100 / 108)
    assert last["cci14"] == pytest.approx(6.5 / (0.015 * 3.5), abs=0.005)
    assert last["mfi14"] == 100 and last["pvo"] == 0
    assert last["zscore75"] == pytest.approx(37 / pstdev(range(75)))
    assert out.rows[8].values["kdj_k"] == pytest.approx((100 + 90) / 3)
    assert out.rows[8].values["kdj_j"] == pytest.approx(3 * (190 / 3) - 2 * (100 + 190 / 3) / 3)


@pytest.mark.parametrize(
    ("seed", "ema", "rsi"), [("first", 34 / 3, 100 * 17 / 19), ("sma", 11, 100 * 5 / 6)]
)
def test_short_history_seed(seed: str, ema: float, rsi: float) -> None:
    out = series(bars([10, 12, 11, 14]), "ema2,rsi3,macd,atr5", seed=seed)
    assert out.rows[1].values["ema2"] == pytest.approx(ema)
    assert out.rows[3].values["rsi3"] == pytest.approx(rsi)
    assert out.extrema["atr5"].valid == 0 and out.extrema["atr5"].minimum is None
    assert out.divergences["macd_bar"][0].state == "insufficient_data"


def test_bands_volume_weighting_and_lost_volume() -> None:
    rows = bars([10 + i for i in range(50)])
    rows[-1] = rows[-1].model_copy(update={"high": 63, "volume": 200})
    default = series(rows, "bands,vwma20,mfi14,pvo")
    sample = series(rows, "bands,vwma20,mfi14,pvo", ddof=1, vwma_price="typical")
    for result, std, extra in [(default, pstdev, 0), (sample, stdev, 2)]:
        v = result.rows[-1].values
        assert v["bb_bandwidth"] == pytest.approx(400 * std(range(40, 60)) / 49.5)
        assert v["vwma20"] == pytest.approx((sum(range(40, 60)) + 59 + extra) / 21)
        assert v["pvo"] == pytest.approx(100 * ((1 + 2 / 13) / (1 + 2 / 27) - 1))
    rows[23] = rows[23].model_copy(update={"volume": 0})
    lost = series(rows, "pvo,vwma20,mfi14,ema10")
    assert set(lost.rows[25].missing) == {"pvo", "vwma20", "mfi14"}
    assert lost.rows[48].missing == {"pvo": "missing_volume"}
    assert not lost.rows[49].missing


def test_crossing_window_no_bridge_over_gap_or_unsettled_bar() -> None:
    rows = bars([10, 10, 10, 12, 11, 8, 7, 9, 12, 15])
    out = series(rows, "ma2,roc1", "close:ma2,close:10", window=7)
    assert [(c.date, c.direction) for c in out.crossings if c.right == 10] == [
        (rows[3].date, "above"),
        (rows[5].date, "below"),
        (rows[8].date, "above"),
    ]
    assert out.extrema["ma2"].minimum_date == rows[6].date and len(out.rows) == 7
    rows[-1] = rows[-1].model_copy(
        update={"fetched_at": datetime.combine(rows[-1].date, datetime.min.time(), tzinfo=UTC)}
    )
    broken = series(rows[:4] + rows[5:], "ma2,roc1", "close:10")
    assert broken.as_of == rows[-2].date and broken.price_metadata["stale"]
    assert broken.rows[4].reset == "missing_sessions"
    assert broken.rows[4].missing == {"ma2": "warmup", "roc1": "warmup"}
    assert [x.direction for x in broken.crossings] == ["above", "above"]
    rows[5] = rows[5].model_copy(update={"split_ratio": 2, "split_adjusted": False})
    cut = series(rows, "ma2", "close:10")
    assert cut.rows[0].date == rows[5].date and cut.rows[0].reset == "unsafe_split"
    assert not any(e.date <= rows[5].date for e in cut.crossings)


def test_hong_kong_half_day_holiday_and_missing_session() -> None:
    plan = select("ma2", "close:10", {})
    rows = [
        row.model_copy(
            update=dict(
                symbol="0700.HK",
                provider_symbol="0700.HK",
                source="yfinance",
                exchange="HKG",
                exchange_timezone="Asia/Hong_Kong",
                date=date(2025, 12, day),
                fetched_at=datetime(2025, 12, day, hour, 10, tzinfo=UTC),
            )
        )
        for row, (day, hour) in zip(bars([12, 9, 13, 8]), [(23, 8), (24, 4), (29, 8), (31, 4)])
    ]
    result = history("0700.HK", rows, rows[0].date, rows[-1].date, plan)
    assert result.price_metadata["session_calendar"] == "XHKG"
    assert result.price_metadata["missing_sessions"] == ["2025-12-30"]
    assert result.price_metadata["unsettled_bars"] == []
    assert [c.direction for c in result.crossings] == ["below", "above"]
    assert result.rows[-1].reset == "missing_sessions"
    assert result.rows[-1].missing == {"ma2": "warmup"}

    rows[-1] = rows[-1].model_copy(update={"fetched_at": datetime(2025, 12, 31, 4, 9, tzinfo=UTC)})
    early = history("0700.HK", rows, rows[0].date, rows[-1].date, plan)
    assert early.as_of == date(2025, 12, 29) and early.price_metadata["stale"]
    assert early.price_metadata["missing_trailing_sessions"] == ["2025-12-30", "2025-12-31"]


@pytest.mark.parametrize(
    "bad",
    [
        {"exchange": "HKG"},
        {"exchange_timezone": None},
        {"provider_symbol": None},
        {"source": "other"},
    ],
)
def test_unverified_exchange_suppresses_signals(bad: dict[str, Any]) -> None:
    rows = [
        row.model_copy(
            update=dict(
                symbol="7203.T",
                provider_symbol="7203.T",
                source="yfinance",
                exchange="JPX",
                exchange_timezone="Asia/Tokyo",
            )
        )
        for row in bars([9, 12, 9, 15])
    ]
    rows[1] = rows[1].model_copy(update=bad)
    out = history("7203.T", rows, rows[0].date, rows[-1].date, select("rsi2", "close:10", {}))
    assert out.rows[-1].values["rsi2"] is not None
    assert out.price_metadata["session_calendar"] is None
    assert out.price_metadata["missing_sessions"] is None and not out.crossings
    assert {d.reason for d in out.divergences["rsi2"]} == {"unknown_calendar"}


def test_batch_uses_local_cutoffs_on_us_holiday(tmp_path: Path) -> None:
    class Listings(StubProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            tokyo = symbol == "7203.T"
            return [
                row.model_copy(
                    update=dict(
                        symbol=symbol,
                        provider_symbol=symbol,
                        date=date(2025, 12, day),
                        source="yfinance",
                        fetched_at=datetime(2025, 12, 25, 6, 30, tzinfo=UTC),
                        exchange="JPX" if tokyo else "NMS",
                        exchange_timezone="Asia/Tokyo" if tokyo else "America/New_York",
                    )
                )
                for row, day in zip(bars([9, 10, 12]), (23, 24, 25))
                if start <= date(2025, 12, day) <= end
            ]

    args = ["indicators", "ABC,7203.T", "--series", "ma2", "--cross", "close:10", "--range", "1d"]
    with OneFinanceClient(Listings(), cache_dir=tmp_path, audit=False) as client:
        with use_clock(FixedClock(instant=datetime(2025, 12, 25, 6, 29, tzinfo=UTC))):
            before = invoke(client, args)
        with use_clock(FixedClock(instant=datetime(2025, 12, 25, 6, 30, tzinfo=UTC))):
            after = invoke(client, args)
            dry = invoke(client, args + ["--dry-run"])
    assert [r["data"]["as_of"] for r in before["data"]] == ["2025-12-24"] * 2
    us, japan = after["data"]
    assert us["data"]["as_of"] == "2025-12-24"
    assert japan["data"]["as_of"] == "2025-12-25"
    assert japan["metadata"]["session_calendar"] == "XTKS"
    assert japan["data"]["crossings"][0]["direction"] == "above"
    assert all(row["cache_hit_predicted"] for row in dry["plan"]["symbols"])


def test_macd_independent_pivots_and_confirmation() -> None:
    rows = bars([20, 16, 16, 13, 15, 11, 17, 18, 12, 19, 15, 17, 17, 11, 18, 17, 20, 10])
    before = series(rows[:-1], "macd", macd="2,4,3", pivot_width=1)
    final = series(rows, "macd", macd="2,4,3", pivot_width=1)
    assert final.rows[:-1] == before.rows
    assert before.divergences["macd_bar"][0].price_pivots[-1].date != rows[-2].date
    line = final.divergences["macd_dif"][0]
    hist = final.divergences["macd_bar"][0]
    assert line.state == "no_divergence" and hist.state == "bearish"
    assert hist.price_pivots[-1].date == hist.indicator_pivots[-1].date == rows[-2].date
    assert hist.confirmed_on == hist.indicator_pivots[-1].confirmed_on == rows[-1].date
    custom = series(rows, "macd", macd="2,4,3", signal_smoothing="sma", histogram_multiplier=1)
    assert custom.rows[4].missing == {"macd_dea": "warmup", "macd_bar": "warmup"}
    last = custom.rows[-1].values
    mean = sum(float(r.values["macd_dif"] or 0) for r in final.rows[-3:]) / 3
    assert last["macd_dea"] == pytest.approx(mean)
    assert last["macd_bar"] == pytest.approx(float(last["macd_dif"] or 0) - mean)


@pytest.mark.parametrize(
    ("fields", "cross", "options"),
    [
        ("ema0", None, {}),
        ("rsi14", "rsi14:NaN", {}),
        ("ema10", "ema10:ema50", {}),
        ("macd", None, {"macd": "26,12,9"}),
        ("bands", None, {"ddof": 2}),
        ("atr5", None, {"window": 0}),
    ],
)
def test_reject_bad_selection(fields: str, cross: str | None, options: dict[str, Any]) -> None:
    with pytest.raises(InvalidArgumentError):
        select(fields, cross, options)


@pytest.mark.asyncio
async def test_series_cli_async_and_mcp(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    provider = StubProvider()
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as c:
        args = [
            "indicators",
            "XYZ",
            "--series",
            "kdj9,atr5,macd",
            "--start",
            "2025-01-02",
            "--end",
            "2025-05-01",
            "--window",
            "2",
            "--seed",
            "sma",
        ]
        dry = invoke(c, args + ["--dry-run"])
        assert not dry["plan"]["would_fetch_quote"]
        cli = invoke(c, args)
        params = dict(
            symbol="XYZ",
            series="kdj9,atr5,macd",
            start="2025-01-02",
            end="2025-05-01",
            seed="sma",
            window=2,
        )
        result = await build_server(c).call_tool("get_indicators", params)
        assert hasattr(result, "structured_content") and result.structured_content
        other = await AsyncOneFinanceClient(sync_client=c).get_indicator_series(
            "XYZ", "kdj9,atr5,macd", "2025-01-02", "2025-05-01", seed="sma", window=2
        )
        assert cli["data"] == result.structured_content["data"] == other.model_dump(mode="json")
        assert cli["metadata"]["bars_used"] > 2 and len(other.rows) == 2
        assert not provider.quote_calls
