"""Intraday regular-session windows and provider evidence."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries
from onefinance.mcp_server import build_server
from onefinance.pandas import series_to_df
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_series import _bar


def bar(start: str) -> PriceBar:
    ts = datetime.fromisoformat(start)
    return _bar(ts.date()).model_copy(
        update=dict(
            timestamp=ts,
            provider_symbol="AAPL",
            exchange_timezone="America/New_York",
        )
    )


@pytest.mark.asyncio
async def test_page_across_early_close_and_holiday(tmp_path: Path) -> None:
    source = YFinanceProvider()
    bars = [bar(f"2026-11-27T{hour}:30:00Z") for hour in (14, 15, 16, 17)]
    prior = bar("2026-11-25T20:30:00Z")
    args = [
        "price",
        "AAPL",
        "--interval",
        "1h",
        "--start",
        "2026-11-25",
        "--end",
        "2026-11-27",
        "--limit",
        "2",
    ]
    with (
        use_clock(FixedClock(instant=datetime(2026, 12, 1, 22, tzinfo=UTC))),
        OneFinanceClient(source, cache_dir=tmp_path, audit=False) as client,
        patch.object(source, "get_price_history", return_value=[prior, *bars]),
    ):
        assert invoke(client, [*args, "--dry-run"])["plan"]["would_fetch"]
        latest = invoke(client, args)
        assert invoke(client, [*args, "--dry-run"])["plan"]["cache_hit_predicted"]
        alternate = ["15m" if arg == "1h" else arg for arg in args]
        assert not invoke(client, [*alternate, "--dry-run"])["plan"]["cache_hit_predicted"]
        assert latest["data"][-1]["end_utc"] == "2026-11-27T18:00:00Z"
        assert latest["metadata"]["truncation_reasons"] == ["page_limit"]
        previous = invoke(client, [*args, "--before", latest["metadata"]["next_before"]])
        joined = previous["data"] + latest["data"]
        assert [r["timestamp"] for r in joined] == [
            b.model_dump(mode="json")["timestamp"] for b in bars
        ]
        result = await build_server(client).call_tool(
            "get_price_history",
            dict(
                symbol="AAPL",
                start="2026-11-25",
                end="2026-11-27",
                interval="1h",
                limit=1,
                before=previous["metadata"]["next_before"],
            ),
        )
        assert hasattr(result, "structured_content") and result.structured_content
        assert result.structured_content["data"][0]["timestamp"] == "2026-11-25T20:30:00Z"


@use_clock(FixedClock(instant=datetime.fromisoformat("2026-11-04 20:00:00+00:00")))
def test_dst_and_missing_page_boundary(tmp_path: Path) -> None:
    opening = bar("2026-10-30T09:30:00-04:00")
    following = bar("2026-11-02T09:45:00-05:00")
    with (
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", return_value=[opening, following]),
    ):
        page = client.get_price_series("AAPL", "2026-10-30", "2026-11-02", interval="15m")
        assert page.metadata["expected_bars"] == 52
        assert page.metadata["data_quality"] == "partial"
        assert "2026-11-02T14:30:00+00:00" in page.metadata["missing_starts_utc"]
        frame = series_to_df(page)
        assert list(frame.index.hour) == [13, 14]
        assert frame.index.is_unique
        gap = client.get_price_series(
            "AAPL", "2026-10-30", "2026-11-02", interval="15m", limit=1, before=following.timestamp
        )
        assert not gap.bars and gap.metadata["next_before"] == "2026-11-02T14:30:00+00:00"
        prev = client.get_price_series(
            "AAPL", "2026-10-30", "2026-11-02", interval="15m", before=gap.metadata["next_before"]
        )
        assert prev.metadata["expected_bars"] == 26 and len(prev.bars) == 1


@use_clock(FixedClock(instant=datetime.fromisoformat("2026-12-16 15:18:00+00:00")))
def test_revision_and_provisional_bar(tmp_path: Path) -> None:
    tick = bar("2026-12-16T15:00:00Z")
    early = tick.model_copy(update={"fetched_at": datetime(2026, 12, 16, 15, 5, tzinfo=UTC)})
    with (
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client,
        patch.object(
            client,
            "get_price_history",
            side_effect=[[early], [tick], [tick.model_copy(update={"volume": 2000})], [tick, tick]],
        ),
    ):

        def latest() -> PriceSeries:
            return client.get_price_series(
                "AAPL", "2026-12-16", interval="15m", limit=1, before="2026-12-16T15:15Z"
            )

        interim = latest()
        assert (
            interim.metadata["provisional_starts_utc"]
            and not interim.records()[0]["complete_at_fetch"]
        )
        final = latest().records()[0]
        assert final["complete_at_fetch"] and final["revision"] == interim.records()[0]["revision"]
        assert latest().records()[0]["revision"] != final["revision"]
        with pytest.raises(InsufficientDataError, match="Duplicate"):
            latest()


@pytest.mark.parametrize("interval,first", [("15m", "2026-11-03"), ("1h", "2025-01-02")])
@use_clock(FixedClock(instant=datetime.fromisoformat("2027-01-02 00:10:00+00:00")))
def test_history_floor_and_invalid_cutoff(tmp_path: Path, interval: str, first: str) -> None:
    with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
        page = client.get_price_series("AAPL", "2023-01-01", "2024-12-31", interval=interval)
        assert not page.bars and page.metadata["history_start"] == first
        assert page.metadata["truncation_reasons"] == ["provider_history_limit"]
        assert page.metadata["next_before"] is None and page.metadata["data_quality"] == "partial"
        with pytest.raises(InvalidArgumentError, match="offset"):
            client.get_price_series(
                "AAPL", "2026-12-31", interval=interval, before="2026-12-31T15:00"
            )
