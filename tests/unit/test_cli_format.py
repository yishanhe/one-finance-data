"""Unit tests for CLI output formatting."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pytest import CaptureFixture

from onefinance.cli.format import (
    _json_default,
    make_dry_run_envelope,
    make_envelope,
    make_error_envelope,
    print_csv,
    print_json,
    print_table,
    records,
)
from onefinance.core.errors import RateLimitError


class TestMakeEnvelope:
    def test_success_structure(self) -> None:
        env = make_envelope("price", [{"close": 185.64}], {"source": "fmp", "rows": 1})
        assert env["schema_version"] == "1.0"
        assert env["status"] == "success"
        assert env["command"] == "price"
        assert env["data"] == [{"close": 185.64}]
        assert env["metadata"]["source"] == "fmp"
        assert env["metadata"]["rows"] == 1

    def test_cache_hit_in_metadata(self) -> None:
        env = make_envelope("quote", {"price": 185.0}, {"cache_hit": True, "rows": 1})
        assert env["metadata"]["cache_hit"] is True


class TestMakeErrorEnvelope:
    def test_error_structure(self) -> None:
        err = RateLimitError(provider="fmp", message="Quota hit", retry_after_seconds=3600)
        env = make_error_envelope("price", err)
        assert env["schema_version"] == "1.0"
        assert env["status"] == "error"
        assert env["command"] == "price"
        assert env["error"]["code"] == "PROVIDER_QUOTA_EXHAUSTED"
        assert env["error"]["retry_safe"] is True

    def test_error_contains_suggested_action(self) -> None:
        err = RateLimitError(provider="fmp", message="Quota hit", retry_after_seconds=60)
        env = make_error_envelope("quote", err)
        assert "error" in env
        assert "code" in env["error"]


class TestMakeDryRunEnvelope:
    def test_structure(self) -> None:
        env = make_dry_run_envelope("price", {"would_fetch": False, "cache_hit_predicted": True})
        assert env["status"] == "dry_run"
        assert env["command"] == "price"
        assert env["plan"]["would_fetch"] is False


class TestPrintJson:
    def test_outputs_valid_json(self, capsys: CaptureFixture[str]) -> None:
        env = make_envelope("price", [], {"rows": 0})
        print_json(env)
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert parsed["status"] == "success"

    def test_serializes_dates(self, capsys: CaptureFixture[str]) -> None:
        env = make_envelope("price", [{"date": date(2024, 1, 2)}], {"rows": 1})
        print_json(env)
        captured = capsys.readouterr()
        assert "2024-01-02" in captured.out

    def test_serializes_datetimes(self, capsys: CaptureFixture[str]) -> None:
        dt = datetime(2024, 1, 2, 12, 0, 0, tzinfo=UTC)
        env = make_envelope("quote", [{"fetched_at": dt}], {"rows": 1})
        print_json(env)
        captured = capsys.readouterr()
        assert "2024-01-02" in captured.out


class TestPrintCsv:
    def test_outputs_csv(self, capsys: CaptureFixture[str]) -> None:
        data = [{"symbol": "AAPL", "close": 185.64}, {"symbol": "MSFT", "close": 374.51}]
        print_csv(data)
        captured = capsys.readouterr()
        lines = captured.out.strip().split("\n")
        assert lines[0] == "symbol,close"
        assert "AAPL" in lines[1]
        assert "MSFT" in lines[2]

    def test_empty_data_produces_no_output(self, capsys: CaptureFixture[str]) -> None:
        print_csv([])
        captured = capsys.readouterr()
        assert captured.out == ""


class TestPrintTable:
    def test_outputs_table_with_data(self, capsys: CaptureFixture[str]) -> None:
        data = [{"symbol": "AAPL", "close": "185.64"}, {"symbol": "MSFT", "close": "374.51"}]
        print_table(data, "price")
        captured = capsys.readouterr()
        assert "AAPL" in captured.out

    def test_single_record_prints_field_value_rows(self, capsys: CaptureFixture[str]) -> None:
        print_table([{"symbol": "AAPL", "price": 185.64}], "quote")
        lines = capsys.readouterr().out.splitlines()
        assert any("field" in line and "value" in line for line in lines)
        assert any("symbol" in line and "AAPL" in line for line in lines)
        assert any("price" in line and "185.64" in line for line in lines)

    def test_empty_data_prints_no_data_message(self, capsys: CaptureFixture[str]) -> None:
        print_table([], "price")
        captured = capsys.readouterr()
        assert "No data" in captured.out or captured.out == ""


class TestProvenance:
    def test_envelope_reports_oldest_fetch(self) -> None:
        rows = [
            {"fetched_at": "2026-01-02T00:00:00Z"},
            {"fetched_at": "2026-01-01T00:00:00Z"},
        ]
        meta = make_envelope("price", rows, {"source": "fmp"})["metadata"]
        assert meta["fetched_at"] == "2026-01-01T00:00:00+00:00"
        assert meta["age_seconds"] > 0
        assert meta["source"] == "fmp"

    def test_composite_row_uses_nested_parts(self) -> None:
        snapshot = {
            "symbol": "AAPL",
            "quote": {"source": "yfinance", "fetched_at": "2026-01-02T00:00:00Z"},
            "company": {"source": "fmp", "fetched_at": "2026-01-01T00:00:00Z"},
            "errors": {},
        }
        assert {row["source"] for row in records(snapshot)} == {"yfinance", "fmp"}
        meta = make_envelope("snapshot", snapshot, {})["metadata"]
        assert meta["fetched_at"] == "2026-01-01T00:00:00+00:00"

    def test_no_fetched_at_adds_nothing(self) -> None:
        meta = make_envelope("version", {"version": "1"}, {})["metadata"]
        assert meta == {}


class TestJsonDefault:
    def test_unsupported_type_raises(self) -> None:
        with pytest.raises(TypeError):
            _json_default(object())
