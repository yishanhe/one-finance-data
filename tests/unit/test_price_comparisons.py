"""Comparable listings, adjustment modes, final sessions and source isolation."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from onefinance._clock import use_clock
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceReference, build_price_series, require_comparable
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_series import (
    AFTER_CLOSE,
    SESSIONS,
    _bar,
    _gap_client,
    _Primary,
    _Reference,
)

START, END = SESSIONS[0], SESSIONS[-1]


def history(symbol: str = "AAPL") -> list[PriceBar]:
    return [
        _bar(d, symbol=symbol).model_copy(
            update=dict(
                provider_symbol=symbol,
                exchange="NMS",
                quote_unit="USD",
                exchange_timezone="America/New_York",
                adj_close_basis="split_dividend",
            )
        )
        for d in SESSIONS
    ]


@freeze_time(AFTER_CLOSE)
def test_ohlc_and_volume_are_independent() -> None:
    bars = history()
    s = build_price_series("AAPL", bars, START, END, adjusted_ohlc=True)
    row = s.records()[0]
    assert [row[k] for k in ("open", "high", "low", "close")] == pytest.approx(
        [98, 98.98, 97.02, 98]
    )
    assert row["volume"] == 1000 and row["volume_basis"] == "provider_reported"
    assert row["adjustment_mode"] == "ohlc" and s.metadata["last_bar_final"] is True
    assert s.metadata["quote_scale"] == 1 and not s.metadata["comparison_issues"]
    assert bars[0].close == 100
    old = build_price_series("AAPL", bars, START, END, adjusted=True).records()[0]
    assert old["open"] == 100 and old["close"] == 98 and old["adjustment_mode"] == "close_only"
    with pytest.raises(InsufficientDataError):
        build_price_series(
            "AAPL", [bars[0].model_copy(update={"close": 0.0})], START, END, adjusted_ohlc=True
        )


@freeze_time(AFTER_CLOSE)
def test_quotation_scale_and_reference_identity() -> None:
    bars = history()
    pence = [b.model_copy(update={"quote_unit": "GBp"}) for b in bars]
    p = build_price_series(
        "AAPL",
        pence,
        START,
        END,
        reference=PriceReference("gbp", [b.model_copy(update={"quote_unit": "GBP"}) for b in bars]),
    )
    assert p.metadata["currency"] == "GBP" and p.metadata["quote_scale"] == 0.01
    assert p.metadata["cross_check"]["compared"] == 0
    assert p.metadata["cross_check"]["status"] == "unavailable"
    assert all(row["cross_check"] == "incompatible" for row in p.records())
    ref = build_price_series(
        "AAPL", bars, START, END, reference=PriceReference("test", history("MSFT"))
    )
    assert set(ref.metadata["cross_check"]["incompatible"].values()) == {"listing_mismatch"}


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("source", "nasdaq", "mixed_sources"),
        ("provider_symbol", "OTHER", "listing_mismatch"),
        ("quote_unit", "GBp", "mixed_quote_unit"),
        ("exchange", "NYQ", "mixed_exchange"),
        ("split_adjusted", False, "unverified_split_basis"),
        ("adj_close_basis", "close_fallback", "unverified_adjusted_close"),
        ("fetched_at", datetime(2026, 12, 16, 19, tzinfo=UTC), "unsettled_bars"),
    ],
)
@freeze_time(AFTER_CLOSE)
def test_reject_incompatible_legs(field: str, value: object, reason: str) -> None:
    bars = history()
    bars[-1] = bars[-1].model_copy(update={field: value})
    series = build_price_series("AAPL", bars, START, END, adjusted=True)
    assert series.metadata["last_bar_final"] == (field != "fetched_at")
    with pytest.raises(InsufficientDataError, match=reason):
        require_comparable(series, "yfinance")


@freeze_time(AFTER_CLOSE)
def test_missing_leading_and_trailing_are_distinct() -> None:
    s = build_price_series("AAPL", history()[1:-1], START, END)
    assert s.metadata["last_bar_final"] and s.metadata["stale"]
    assert s.metadata["missing_leading_sessions"] == [str(START)]
    assert s.metadata["missing_trailing_sessions"] == [str(END)]
    assert s.metadata["expected_last_session"] == str(END)
    with pytest.raises(InsufficientDataError):
        require_comparable(s, "yfinance")


@freeze_time(AFTER_CLOSE)
def test_forced_range_caches_and_dry_run_are_isolated(tmp_path: Path) -> None:
    primary, other = _Primary(), _Reference()
    with _gap_client(tmp_path, primary, other) as c:
        c.get_price_history("AAPL", START, END)
        args = [
            "price",
            "AAPL",
            "--start",
            str(START),
            "--end",
            str(END),
            "--provider",
            "reference",
            "--dry-run",
        ]
        assert not invoke(c, args)["plan"]["cache_hit_predicted"]
        alt = c.get_price_history("AAPL", START, END, provider="reference")
        assert invoke(c, args)["plan"]["cache_hit_predicted"]
        assert alt[-1].close == 150 and all(b.source == "reference" for b in alt)
        assert c.get_price_history("AAPL", START, END)[-1].source == "primary"
        assert (
            c.get_price_history("AAPL", START, SESSIONS[-2], provider="reference")[0].source
            == "reference"
        )
        assert primary.calls == other.calls == 1


@pytest.mark.asyncio
@freeze_time(AFTER_CLOSE)
async def test_strict_matrix_and_endpoints(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    with (
        _gap_client(tmp_path, _Primary(), _Reference()) as c,
        patch.object(c, "get_price_history", return_value=history()) as read,
    ):
        series = c.get_price_series("AAPL", START, END, strict=True, adjusted_ohlc=True)
        assert read.call_args.kwargs["provider"] == "yfinance"
        cli = invoke(
            c,
            [
                "price",
                "AAPL",
                "--start",
                str(START),
                "--end",
                str(END),
                "--strict",
                "--adjusted-ohlc",
            ],
        )
        server = build_server(c)
        mcp = await server.call_tool(
            "get_price_history",
            dict(symbol="AAPL", start=str(START), end=str(END), strict=True, adjusted_ohlc=True),
        )
        assert hasattr(mcp, "structured_content") and mcp.structured_content
        assert cli["data"] == mcp.structured_content["data"] == series.records()
        histories = {s: build_price_series(s, history(s), START, END) for s in ["AAPL", "SPY"]}
        with patch(
            "onefinance.indicators.universe.load_histories", return_value=(histories, {})
        ) as load:
            result = c.get_matrix(["AAPL"], as_of=str(END), strict=True)
            assert load.call_args.args[4] == "yfinance"
            assert result["data"]["pairs"]["AAPL"]["SPY"]["ratio"] == 1
            assert result["data"]["strict"] and result["data"]["sources"] == ["yfinance"]
            mcp = await server.call_tool(
                "get_matrix", dict(symbols=["AAPL"], as_of=str(END), strict=True)
            )
            assert hasattr(mcp, "structured_content") and mcp.structured_content
            assert (
                mcp.structured_content["data"]
                == invoke(c, ["matrix", "AAPL", "--strict", "--as-of", str(END)])["data"]
            )
            histories["SPY"] = build_price_series("SPY", history("SPY")[1:], SESSIONS[1], END)
            with pytest.raises(InsufficientDataError, match="sessions"):
                c.get_matrix(["AAPL"], as_of=str(END), strict=True)
            histories["SPY"] = build_price_series(
                "SPY",
                [b.model_copy(update={"quote_unit": "CAD"}) for b in history("SPY")],
                START,
                END,
            )
            result = c.get_matrix(["AAPL"], as_of=str(END))
            assert result["data"]["pairs"]["AAPL"]["SPY"] == {
                "state": "incompatible_listing_or_unit"
            }
            with pytest.raises(InsufficientDataError, match="unverified_usd_units"):
                c.get_matrix(["AAPL"], as_of=str(END), strict=True)


@pytest.mark.parametrize("rename", [True, False])
@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_dated_price_listing_and_strict_conflicts(tmp_path: Path, rename: bool) -> None:
    change, settled = SESSIONS[2:4]
    first: dict[str, object] = dict(
        issuer_id="a",
        symbol="OLD" if rename else "AAPL",
        exchange="NASDAQ" if rename else "NYSE",
        effective_from=START,
        known_from=START,
        effective_to=change,
        known_to=change,
        exit_reason="ticker_change" if rename else "exchange_change",
    )
    second = dict(issuer_id="a", symbol="AAPL", effective_from=change, known_from=change)
    if rename:
        first["settlement"] = dict(
            source="notice",
            settled_on=settled,
            known_from=change,
            currency="USD",
            cash_per_share=0,
            successor="AAPL",
            successor_exchange="NMS",
            conversion_ratio=1,
        )
    else:
        second.update(exchange="NASDAQ", known_from=settled)
    packet = dict(
        source="sample", coverage_start=START, coverage_end=SESSIONS[-2], intervals=[first, second]
    )
    with (
        _gap_client(tmp_path, _Primary(), _Reference()) as c,
        patch.object(c, "get_price_history", return_value=history()),
    ):
        series = c.get_price_series("AAPL", START, END, membership=packet)
        review = series.metadata["listing_history"]
        assert review["conflicting_sessions"] == [str(d) for d in SESSIONS[:2]]
        assert review["unverified_sessions"] == [str(change), str(END)]
        prior = review["by_session"][str(START)]
        assert prior["issues"] == ["symbol_conflict" if rename else "exchange_conflict"]
        assert review["by_session"][str(settled)]["exchange_source"] == (
            "notice" if rename else "sample"
        )
        assert series.records()[0]["provider_symbol"] == "AAPL"
        assert series.records()[0]["listed_symbol"] == first["symbol"]
        assert series.metadata["data_quality"] == "partial"
        with pytest.raises(InsufficientDataError, match="historical_listing_conflict"):
            c.get_price_series("AAPL", START, END, membership=packet, strict=True)
        assert "listing_history" not in c.get_price_series("AAPL", START, END).metadata
        if not rename:
            second.update(issuer_id="b")
            with pytest.raises(InvalidArgumentError, match="multiple issuers"):
                c.get_price_series("AAPL", START, END, membership=packet)
