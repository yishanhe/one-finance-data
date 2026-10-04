"""CLI cache metadata comes from real requests, even with audit disabled."""

from __future__ import annotations

import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import patch

import pytest
from freezegun import freeze_time
from typer.testing import CliRunner

from onefinance.audit._capture import capture_cache_activity
from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from tests.unit.test_price_history_freshness import SessionProvider


@pytest.fixture
def client(tmp_path: Path) -> Generator[OneFinanceClient]:
    with OneFinanceClient(providers=SessionProvider(), cache_dir=tmp_path, audit=False) as client:
        yield client


def invoke(client: OneFinanceClient, args: list[str]) -> dict[str, Any]:
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)  # type: ignore[no-any-return]


@freeze_time("2026-09-22 21:00:00+00:00")
def test_price_miss_exact_covering_and_extension(client: OneFinanceClient) -> None:
    args = ["price", "QQQ", "--start", "2026-09-01", "--end", "2026-09-21"]
    first = invoke(client, args)["metadata"]
    assert first["cache_hit"] is False
    assert first["cache_status"] == "miss"
    second = invoke(client, args)["metadata"]
    assert second["cache_hit"] is True
    assert second["cache_status"] == "exact"
    covering = invoke(client, ["price", "QQQ", "--start", "2026-09-02", "--end", "2026-09-21"])[
        "metadata"
    ]
    assert covering["cache_hit"] is True
    assert covering["cache_status"] == "range_reuse"
    extended = invoke(client, args[:-1] + ["2026-09-22"])["metadata"]
    assert extended["cache_hit"] is False
    assert extended["cache_status"] == "range_extension"


@pytest.mark.parametrize("bypass", ["flag", "env"])
@freeze_time("2026-09-22 21:00:00+00:00")
def test_quote_bypass_reports_real_outcome(
    client: OneFinanceClient,
    monkeypatch: pytest.MonkeyPatch,
    bypass: str,
) -> None:
    args = ["quote", "QQQ"]
    assert invoke(client, args)["metadata"]["cache_hit"] is False
    assert invoke(client, args)["metadata"]["cache_hit"] is True
    if bypass == "env":
        monkeypatch.setenv("OFCLIENT_NO_CACHE", "1")
    else:
        args.append("--no-cache")
    metadata = invoke(client, args)["metadata"]
    assert metadata["cache_hit"] is False
    assert metadata["cache_status"] == "bypass"


@freeze_time("2026-09-22 21:00:00+00:00")
def test_indicators_track_calculation_not_metadata_lookup(client: OneFinanceClient) -> None:
    args = ["indicators", "QQQ", "--start", "2026-09-01", "--end", "2026-09-21"]
    first = invoke(client, args)["metadata"]
    assert first["cache_hit"] is False
    assert first["cache_requests"] == [
        {"endpoint": "price_history", "status": "miss"},
        {"endpoint": "quote", "status": "miss"},
    ]
    client.cache.invalidate_by_type("quote")
    partial = invoke(client, args)["metadata"]
    assert partial["cache_hit"] is False
    assert partial["cache_status"] == "partial"
    assert invoke(client, args)["metadata"]["cache_hit"] is True


@freeze_time("2026-09-22 21:00:00+00:00")
def test_capture_scopes_do_not_leak(client: OneFinanceClient) -> None:
    with capture_cache_activity() as first:
        client.get_quote("QQQ")
        with capture_cache_activity() as nested:
            client.get_quote("QQQ")
        client.get_quote("AAPL")
    with capture_cache_activity() as empty:
        pass
    assert first.metadata["cache_status"] == "miss"
    assert len(first.requests) == 2
    assert nested.metadata["cache_hit"] is True
    assert empty.metadata["cache_status"] == "unknown"


def test_concurrent_captures_are_isolated(client: OneFinanceClient) -> None:
    barrier = Barrier(2)

    def fetch(symbol: str) -> dict[str, Any]:
        with capture_cache_activity() as activity:
            barrier.wait(timeout=5)
            client.get_quote(symbol)
            barrier.wait(timeout=5)
        return activity.metadata

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(fetch, ["AAPL", "QQQ"]))
    assert all(result["cache_status"] == "miss" for result in results)
    assert all(len(result["cache_requests"]) == 1 for result in results)


@pytest.mark.parametrize("enrich", [False, True])
def test_compatible_quote_is_a_cache_hit(client: OneFinanceClient, enrich: bool) -> None:
    client.get_quote("QQQ", enrich=not enrich)
    args = ["quote", "QQQ"]
    if not enrich:
        args.append("--no-enrich")
    metadata = invoke(client, args)["metadata"]
    assert metadata["cache_hit"] is True
    assert metadata["cache_status"] == "compatible_quote"
