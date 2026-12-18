"""Annotated daily price series: CLI CSV, Python API and DataFrame export."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from freezegun import freeze_time
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import ProviderError
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series
from onefinance.pandas import series_to_df, to_df
from tests.unit.test_client import _RangeProvider

# Wednesday 2026-12-16, 17:00 US/Eastern: that day's session has closed.
AFTER_CLOSE = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
SETTLED = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
SESSIONS = [date(2026, 12, d) for d in (9, 10, 11, 14, 15, 16)]


def _bar(
    day: date, *, symbol: str = "AAPL", fetched_at: datetime = SETTLED, **kw: float
) -> PriceBar:
    values = {
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.0,
        "adj_close": 98.0,
        "split_ratio": 0.0,
    }
    values.update(kw)
    return PriceBar(
        symbol=symbol,
        date=day,
        volume=1_000,
        split_adjusted=True,
        source="yfinance",
        fetched_at=fetched_at,
        **values,
    )


@freeze_time(AFTER_CLOSE)
class TestAnnotations:
    def test_complete_series(self) -> None:
        series = build_price_series("AAPL", [_bar(d) for d in SESSIONS], SESSIONS[0], SESSIONS[-1])
        meta = series.metadata
        assert (meta["data_quality"], meta["stale"]) == ("complete", False)
        assert meta["missing_trailing_sessions"] == []
        rows = series.records()
        assert {(r["missing_before"], r["stale"], r["split_safe"]) for r in rows} == {
            (0, False, True)
        }
        assert rows[0]["close_basis"] == "close"

    def test_interior_gap_counts_on_the_next_bar(self) -> None:
        bars = [_bar(d) for d in SESSIONS if d != date(2026, 12, 11)]
        rows = build_price_series("AAPL", bars, SESSIONS[0], SESSIONS[-1]).records()
        assert [r["missing_before"] for r in rows] == [0, 0, 1, 0, 0]

    def test_trailing_gap_marks_last_bar_stale(self) -> None:
        series = build_price_series(
            "AAPL", [_bar(d) for d in SESSIONS[:-2]], SESSIONS[0], SESSIONS[-1]
        )
        assert series.metadata["missing_trailing_sessions"] == ["2026-12-15", "2026-12-16"]
        assert series.metadata["stale"] is True
        assert [r["stale"] for r in series.records()] == [False, False, False, True]

    def test_bar_fetched_before_close_is_stale(self) -> None:
        early = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)  # 13:00 ET
        bars = [_bar(d) for d in SESSIONS[:-1]] + [_bar(SESSIONS[-1], fetched_at=early)]
        series = build_price_series("AAPL", bars, SESSIONS[0], SESSIONS[-1])
        assert series.metadata["unsettled_bars"] == ["2026-12-16"]
        assert series.records()[-1]["stale"] is True

    def test_unverified_split_marks_earlier_bars(self) -> None:
        bars = [_bar(d, close=400.0) for d in SESSIONS[:3]]
        bars.append(_bar(SESSIONS[3], split_ratio=4.0, open=100.0))
        bars += [_bar(d) for d in SESSIONS[4:]]
        series = build_price_series("AAPL", bars, SESSIONS[0], SESSIONS[-1])
        assert series.metadata["unsafe_split_index"] == 3
        assert [r["split_safe"] for r in series.records()] == [False] * 3 + [True] * 3

    def test_adjusted_close(self) -> None:
        rows = build_price_series(
            "AAPL", [_bar(d) for d in SESSIONS], SESSIONS[0], SESSIONS[-1], adjusted=True
        ).records()
        assert (rows[0]["close"], rows[0]["close_basis"]) == (98.0, "adj_close")

    def test_off_calendar_symbol_is_unknown(self) -> None:
        bars = [_bar(d, symbol="7203.T") for d in SESSIONS]
        series = build_price_series("7203.T", bars, SESSIONS[0], SESSIONS[-1])
        assert series.metadata["stale"] is None
        rows = series.records()
        assert rows[0]["missing_before"] is None
        assert rows[-1]["stale"] is None

    def test_dataframe_keeps_annotations(self) -> None:
        series = build_price_series("AAPL", [_bar(d) for d in SESSIONS], SESSIONS[0], SESSIONS[-1])
        df = series_to_df(series)
        assert list(df.index) == SESSIONS
        assert {"missing_before", "stale", "split_safe", "close_basis"} <= set(df.columns)
        assert df.attrs["data_quality"] == "complete"
        generic = to_df(series)
        assert not isinstance(generic, tuple) and generic.equals(df)


@freeze_time(AFTER_CLOSE)
def test_client_get_price_series(tmp_path: Path) -> None:
    with OneFinanceClient(
        providers=_RangeProvider(), cache_dir=tmp_path / "cache", audit=False
    ) as client:
        series = client.get_price_series("aapl", "2026-12-09", "2026-12-16", adjusted=True)
    assert series.symbol == "AAPL"
    assert series.bars
    assert series.metadata["close_field"] == "adj_close"
    assert len(series.records()) == len(series.bars)


@freeze_time(AFTER_CLOSE)
def test_batch_csv_is_long_format_with_errors_on_stderr() -> None:
    def history(sym: str, **_: object) -> list[PriceBar]:
        if sym == "BAD":
            raise ProviderError("DATA_NOT_FOUND", "no data", provider="yfinance")
        return [_bar(d, symbol=sym) for d in SESSIONS]

    client = MagicMock()
    client.get_price_history.side_effect = history
    client.batch.side_effect = lambda fn, symbols, max_workers: {s: fn(s) for s in symbols}
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app,
            [
                "price",
                "AAPL,MSFT,BAD",
                "--start",
                "2026-12-09",
                "--end",
                "2026-12-16",
                "--format",
                "csv",
            ],
        )
    assert result.exit_code == 0
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert len(rows) == 12
    assert {r["symbol"] for r in rows} == {"AAPL", "MSFT"}
    assert {r["stale"] for r in rows} == {"False"}
    error = json.loads(result.stderr.strip())
    assert error["symbol"] == "BAD"


@freeze_time(AFTER_CLOSE)
def test_cli_json_rows_carry_annotations() -> None:
    client = MagicMock()
    client.get_price_history.return_value = [_bar(d) for d in SESSIONS[:-1]]
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app, ["price", "AAPL", "--start", "2026-12-09", "--end", "2026-12-16"]
        )
    envelope = json.loads(result.stdout)
    assert envelope["metadata"]["missing_trailing_sessions"] == ["2026-12-16"]
    assert envelope["data"][-1]["stale"] is True
