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
from onefinance.core.series import PriceReference, PriceSeries, build_price_series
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
        assert series.metadata["data_quality"] == "partial"  # no interior gap, but truncated

    def test_missing_final_session_after_rollover_is_partial(self) -> None:
        """Feedback 2026-12-18: at 20:01 ET Yahoo returned bars through the prior day."""
        with freeze_time(datetime(2026, 12, 17, 1, 1, tzinfo=UTC)):  # 12-16 20:01 ET
            series = build_price_series(
                "AAPL", [_bar(d) for d in SESSIONS[:-1]], SESSIONS[0], SESSIONS[-1]
            )
        assert series.metadata["missing_trailing_sessions"] == ["2026-12-16"]
        assert series.metadata["data_quality"] == "partial"

    def test_open_session_and_holiday_are_not_missing(self) -> None:
        with freeze_time(datetime(2026, 12, 16, 18, 0, tzinfo=UTC)):  # 13:00 ET, open
            open_day = build_price_series(
                "AAPL", [_bar(d) for d in SESSIONS[:-1]], SESSIONS[0], SESSIONS[-1]
            )
        assert open_day.metadata["data_quality"] == "complete"
        with freeze_time(datetime(2026, 12, 28, 1, 0, tzinfo=UTC)):
            # Window ends on Christmas (Friday); the last bar is 12-24.
            days = [date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)]
            holiday = build_price_series(
                "AAPL",
                [_bar(d, fetched_at=datetime(2026, 12, 28, 1, 0, tzinfo=UTC)) for d in days],
                days[0],
                date(2026, 12, 25),
            )
        assert holiday.metadata["missing_trailing_sessions"] == []
        assert holiday.metadata["data_quality"] == "complete"
        assert holiday.metadata["stale"] is False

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


@freeze_time(AFTER_CLOSE)
class TestCrossCheck:
    def _series(self, reference: PriceReference) -> PriceSeries:
        bars = [_bar(d) for d in SESSIONS]
        return build_price_series("AAPL", bars, SESSIONS[0], SESSIONS[-1], reference=reference)

    def test_agree_within_tolerance(self) -> None:
        ref = PriceReference("nasdaq", [_bar(d, close=100.05) for d in SESSIONS])
        series = self._series(ref)
        check = series.metadata["cross_check"]
        assert (check["status"], check["compared"], check["matched"]) == ("agree", 6, 6)
        assert check["reference_source"] == "nasdaq"
        assert {r["cross_check"] for r in series.records()} == {"match"}

    def test_mismatch_missing_and_unchecked(self) -> None:
        early = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)  # before the 16th closed
        ref_bars = [_bar(SESSIONS[0])]  # 12/09 matches
        ref_bars.append(_bar(SESSIONS[1], close=101.0))  # 12/10 is 1% off
        # 12/11 absent from the reference; 12/14 and 12/15 match
        ref_bars += [_bar(d) for d in SESSIONS[3:5]]
        ref_bars.append(_bar(SESSIONS[5], fetched_at=early))  # provisional: not compared
        series = self._series(PriceReference("nasdaq", ref_bars))
        check = series.metadata["cross_check"]
        assert check["status"] == "disagree"
        assert check["mismatches"] == [
            {"date": "2026-12-10", "close": 100.0, "reference_close": 101.0, "diff_pct": 0.9901}
        ]
        assert check["missing_in_reference"] == ["2026-12-11"]
        # The reference's last settled bar is 12/15, so 12/16 is outside its range.
        assert (check["compared"], check["unchecked"]) == (4, 1)
        assert [r["cross_check"] for r in series.records()] == [
            "match",
            "mismatch",
            "missing",
            "match",
            "match",
            None,
        ]

    def test_unavailable_reference(self) -> None:
        failures = [{"provider": "nasdaq", "error": "NOT_SUPPORTED"}]
        series = self._series(PriceReference(None, failures=failures))
        check = series.metadata["cross_check"]
        assert (check["status"], check["reference_range"], check["unchecked"]) == (
            "unavailable",
            None,
            6,
        )
        assert check["reference_failures"] == failures
        assert {r["cross_check"] for r in series.records()} == {None}

    def test_not_requested(self) -> None:
        series = build_price_series("AAPL", [_bar(d) for d in SESSIONS], SESSIONS[0], SESSIONS[-1])
        assert series.metadata["cross_check"] is None
        assert {r["cross_check"] for r in series.records()} == {None}


class _Primary(_RangeProvider):
    name = "primary"


class _Reference(_RangeProvider):
    name = "reference"
    fail = False

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        if self.fail:
            self.calls += 1
            raise ProviderError("NETWORK_ERROR", "down", provider=self.name)
        bars = super().get_price_history(symbol, start, end, interval)
        # One wrong close, so the comparison provably used this provider's bars.
        return [b.model_copy(update={"close": 150.0}) if b.date == end else b for b in bars]


@freeze_time(AFTER_CLOSE)
def test_client_cross_check_uses_its_own_cache(tmp_path: Path) -> None:
    primary, reference = _Primary(), _Reference()
    with OneFinanceClient(
        providers=[primary, reference],
        fallback_order=["primary", "reference"],
        cache_dir=tmp_path / "cache",
        audit=False,
    ) as client:
        client.get_price_history("AAPL", "2026-12-09", "2026-12-16")  # warm the shared cache
        series = client.get_price_series("AAPL", "2026-12-09", "2026-12-16", cross_check=True)
        again = client.get_price_series("AAPL", "2026-12-09", "2026-12-16", cross_check=True)
    check = series.metadata["cross_check"]
    assert check["reference_source"] == "reference"
    assert [m["date"] for m in check["mismatches"]] == ["2026-12-16"]
    assert again.metadata["cross_check"] == check
    assert (primary.calls, reference.calls) == (1, 1)


@freeze_time(AFTER_CLOSE)
def test_client_cross_check_reports_reference_failure(tmp_path: Path) -> None:
    reference = _Reference()
    reference.fail = True
    with OneFinanceClient(
        providers=[_Primary(), reference],
        fallback_order=["primary", "reference"],
        cache_dir=tmp_path / "cache",
        audit=False,
    ) as client:
        series = client.get_price_series("AAPL", "2026-12-09", "2026-12-16", cross_check=True)
    check = series.metadata["cross_check"]
    assert check["status"] == "unavailable"
    assert check["reference_failures"] == [{"provider": "reference", "error": "NETWORK_ERROR"}]
    assert series.bars  # the primary series is still returned


@freeze_time(AFTER_CLOSE)
def test_cli_cross_check_flag() -> None:
    client = MagicMock()
    client.get_price_history.return_value = [_bar(d) for d in SESSIONS]
    client.get_reference_price_history.return_value = PriceReference(
        "nasdaq", [_bar(d) for d in SESSIONS]
    )
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app,
            ["price", "AAPL", "--start", "2026-12-09", "--end", "2026-12-16", "--cross-check"],
        )
    envelope = json.loads(result.stdout)
    assert envelope["metadata"]["cross_check"]["status"] == "agree"
    assert {r["cross_check"] for r in envelope["data"]} == {"match"}
    kwargs = client.get_reference_price_history.call_args.kwargs
    assert kwargs["exclude"] == {"yfinance"}


GAP = date(2026, 12, 14)  # a Monday session the primary feed lacks


class _GappyPrimary(_RangeProvider):
    """Drops GAP, like Yahoo's all-NaN row on 2026-12-22. Adj factor 0.98."""

    name = "primary"
    factor_after_gap = 0.98

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        bars = super().get_price_history(symbol, start, end, interval)
        return [
            b.model_copy(
                update={"adj_close": b.close * (0.98 if b.date < GAP else self.factor_after_gap)}
            )
            for b in bars
            if b.date != GAP
        ]


class _Filler(_RangeProvider):
    name = "reference"

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        bars = super().get_price_history(symbol, start, end, interval)
        return [b.model_copy(update={"close": 120.0, "adj_close": 120.0}) for b in bars]


def _gap_client(
    tmp_path: Path, primary: _RangeProvider, filler: _RangeProvider
) -> OneFinanceClient:
    return OneFinanceClient(
        providers=[primary, filler],
        fallback_order=["primary", "reference"],
        cache_dir=tmp_path / "cache",
        audit=False,
    )


@freeze_time(AFTER_CLOSE)
def test_missing_session_filled_from_next_provider(tmp_path: Path) -> None:
    filler = _Filler()
    with _gap_client(tmp_path, _GappyPrimary(), filler) as client:
        series = client.get_price_series("AAPL", "2026-12-09", "2026-12-16")
    fill = next(b for b in series.bars if b.date == GAP)
    assert (fill.source, fill.close) == ("reference", 120.0)
    assert abs(fill.adj_close - 120.0 * 0.98) < 1e-9  # the primary's factor, not the filler's
    meta = series.metadata
    assert (meta["missing_sessions"], meta["data_quality"], meta["source"]) == (
        [],
        "complete",
        "mixed",
    )
    assert meta["filled_sessions"] == [{"date": "2026-12-14", "source": "reference"}]
    assert filler.requests == [(GAP, GAP, "1d")]


@freeze_time(AFTER_CLOSE)
def test_gap_next_to_a_dividend_stays_missing(tmp_path: Path) -> None:
    primary = _GappyPrimary()
    primary.factor_after_gap = 0.99  # an ex-date at or after the gap: factor unknown
    with _gap_client(tmp_path, primary, _Filler()) as client:
        series = client.get_price_series("AAPL", "2026-12-09", "2026-12-16")
    assert GAP not in {b.date for b in series.bars}
    assert series.metadata["missing_sessions"] == ["2026-12-14"]


@freeze_time(AFTER_CLOSE)
def test_forced_provider_is_not_filled(tmp_path: Path) -> None:
    filler = _Filler()
    with _gap_client(tmp_path, _GappyPrimary(), filler) as client:
        bars = client.get_price_history("AAPL", "2026-12-09", "2026-12-16", provider="primary")
    assert GAP not in {b.date for b in bars}
    assert filler.calls == 0
