"""Offline end-to-end tests of discovery, monitoring and recovery."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import PropertyMock, patch

import pytest
from freezegun import freeze_time
from typer.testing import CliRunner

from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.config import OneFinanceConfig, ProviderConfig
from onefinance.core.doctor import executable_check
from onefinance.core.errors import AllProvidersFailedError, ProviderError, RateLimitError
from onefinance.core.models import PriceBar
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_price_history_freshness import SessionProvider

YF = "onefinance.providers.yfinance_provider.yf"


def test_news_search_matches_only_exact_tickers_and_exposes_degradation(tmp_path: Path) -> None:
    with patch(f"{YF}.Ticker") as ticker, patch(f"{YF}.Search") as search:
        type(ticker.return_value).news = PropertyMock(
            side_effect=RuntimeError("*** YAHOO! FINANCE IS CURRENTLY DOWN! ***")
        )
        search.return_value.news = [
            {"title": "unrelated", "relatedTickers": ["NVDAX"]},
            {
                "title": "related",
                "relatedTickers": ["NVDA"],
                "link": "https://example.org",
                "providerPublishTime": 1704196800,
                "publisher": "Example",
            },
        ]
        with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
            result = invoke(client, ["news", "NVDA"])
            assert [item["title"] for item in result["data"]] == ["related"]
            assert result["metadata"]["fallback_used"]
            assert result["metadata"]["news_route"] == "yahoo_search"
        with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as reopened:
            report = reopened.check_providers()["endpoint_availability"]["news"]
            assert report["health"] == "degraded"
            assert report["last_failure_at"] and report["last_success_at"]
            search.return_value.news = []
            with pytest.raises(AllProvidersFailedError) as err:
                reopened.get_news("OTHER")
            assert err.value.cause == "PROVIDER_DOWN"
            assert err.value.retry_safe


def test_failure_causes_and_delays() -> None:
    outage = ProviderError(
        "NETWORK_ERROR", "upstream", provider="one", http_status=503, retry_safe=True
    )
    err = AllProvidersFailedError("news", [("one", outage)])
    assert err.retry_safe and err.retry_after_seconds is None
    assert err.to_dict()["cause"] == "PROVIDER_DOWN"
    assert "keys" not in (err.suggested_action or "")
    assert AllProvidersFailedError("news", []).cause == "ENDPOINT_NOT_CONFIGURED"
    unknown = ProviderError("SYMBOL_NOT_FOUND", "missing", provider="one")
    assert (
        AllProvidersFailedError(
            "quote", [("one", unknown)], unavailable_providers=[("two", "not supported (HTTP 402)")]
        ).cause
        == "SYMBOL_NOT_FOUND"
    )
    mixed = AllProvidersFailedError("quote", [("two", outage), ("one", unknown)])
    assert mixed.cause == "ALL_PROVIDERS_FAILED" and mixed.retry_safe
    assert len(mixed.to_dict()["failures"]) == 2


def test_invalid_ticker_does_not_block_next_valid_quote(tmp_path: Path) -> None:
    with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
        with patch(f"{YF}.Ticker") as ticker, patch(f"{YF}.Search") as search:
            ticker.return_value.info = {}
            search.return_value.response = {"quotes": []}
            with pytest.raises(AllProvidersFailedError) as err:
                client.get_quote("ZZZZQQ")
            assert err.value.cause == "SYMBOL_NOT_FOUND"
            assert not err.value.retry_safe
            search.return_value.response = {}
            with pytest.raises(AllProvidersFailedError) as err:
                client.get_quote("OTHER")
            assert err.value.cause == "DATA_NOT_FOUND"
            assert client.providers.endpoint_availability("quote")["health"] == "unknown"
            ticker.return_value.info = {"quoteType": "EQUITY", "currentPrice": 25.5, "volume": 50}
            assert client.get_quote("NVDA").price == 25.5


def test_health_survives_restart_resets_and_expires(tmp_path: Path) -> None:
    with patch(f"{YF}.Ticker") as ticker:
        type(ticker.return_value).info = PropertyMock(side_effect=TimeoutError("timeout"))
        for expected in ("degraded", "down"):
            with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
                with pytest.raises(AllProvidersFailedError) as err:
                    client.get_quote("NVDA", provider="yfinance")
                assert err.value.cause == "TIMEOUT"
                assert err.value.retry_safe
                assert client.providers.endpoint_availability("quote")["health"] == expected
        type(ticker.return_value).info = PropertyMock(
            return_value={"quoteType": "EQUITY", "currentPrice": 25.5, "volume": 50}
        )
        with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
            client.get_quote("NVDA", provider="yfinance")
        with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
            assert client.providers.endpoint_availability("quote")["health"] == "ok"
            state = client.providers.get_provider_state("yfinance", "quote")
            assert state and state.last_success_at and state.last_failure_at
            state.last_success_at -= 15000
            state.last_failure_at -= 15000
            assert state.health == "unknown"


def test_fallback_and_offline_provenance(tmp_path: Path) -> None:
    config = OneFinanceConfig(
        providers={"absent": ProviderConfig("absent", api_key_env="NO_SUCH_KEY")},
        tiers={"quote": ["absent", "yfinance", "range"]},
    )
    with (
        OneFinanceClient(
            [YFinanceProvider(), SessionProvider()], config=config, cache_dir=tmp_path, audit=False
        ) as client,
        patch(f"{YF}.Ticker") as ticker,
    ):
        type(ticker.return_value).info = PropertyMock(side_effect=TimeoutError())
        first = invoke(client, ["quote", "NVDA"])["metadata"]
        assert first["fallback_used"]
        assert {"endpoint": "quote", "name": "absent", "reason": "no_key"} in first[
            "providers_skipped"
        ]
        assert [a["name"] for a in first["provider_attempts"]] == ["yfinance", "range"]
        cached = invoke(client, ["quote", "NVDA"])["metadata"]
        assert cached["cache_hit"] and cached["provider_calls"] == 0
        assert not cached["fallback_used"] and not cached["providers_skipped"]


def test_manifest_reports_shapes_variants_and_nullability() -> None:
    commands = {cmd["name"]: cmd for cmd in build_capabilities(app)["commands"]}
    assert all("fields" in c and "data_shape" in c for c in commands.values())
    for command in ("quote", "info", "indicators"):
        assert commands[command]["data_shape"] == "dict"
    for command in ("quotes", "ratios", "price", "financials"):
        assert commands[command]["data_shape"] == "list"
    assert "price_age_seconds" in commands["quote"]["fields"]
    assert "revenue" in commands["financials"]["nullable_fields"]
    assert "total_assets" in commands["financials"]["by_statement"]["balance"]["fields"]
    assert "price_metadata" not in commands["indicators"]["fields"]
    assert commands["indicators"]["batch"]["item_data_shape"] == "dict"
    assert commands["options"]["with_expiration"]["data_shape"] == "dict"


@freeze_time("2026-09-22 21:00:00+00:00")
def test_basket_reuses_history_in_order(tmp_path: Path) -> None:
    symbols = [f"T{i}" for i in range(19)]
    arg = ",".join([*symbols, "t0"])
    with OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as client:
        dry = invoke(client, ["price", arg, "--dry-run"])
        assert len(dry["plan"]["symbols"]) == 19
        cold = invoke(client, ["price", arg, "--range", "6m"])
        assert cold["metadata"]["provider_calls"] == 19
        warm = invoke(client, ["indicators", arg, "--no-quote"])
        assert warm["metadata"]["provider_calls"] == 0
        assert warm["metadata"]["cache_hits"] == 19
        assert [r["data"]["symbol"] for r in warm["data"]] == symbols
        assert all(r["metadata"]["cache_status"] == "exact" for r in warm["data"])


@pytest.mark.parametrize("extra", [[], ["--provider", "range"]])
def test_basket_429_preserves_results_and_skips_later_requests(
    tmp_path: Path, extra: list[str]
) -> None:
    class Throttled(SessionProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            if symbol == "B":
                raise RateLimitError(self.name, "quota", retry_after_seconds=60, http_status=429)
            return super().get_price_history(symbol, start, end, interval)

    with OneFinanceClient(Throttled(), cache_dir=tmp_path, audit=False) as client:
        result = invoke(client, ["price", "A,B,C", "--max-workers", "1", *extra])
        assert result["metadata"]["failed"] == 2
        assert result["metadata"]["provider_calls"] == 2
        a, b, c = result["data"]
        assert a["status"] == "success"
        assert b["error"]["cause"] == "RATE_LIMITED"
        assert b["error"]["retry_after_seconds"] == 60
        assert c["error"]["cause"] == "COOLDOWN"
        assert c["error"]["retry_safe"] and c["error"]["retry_after_seconds"] > 0
        assert c["metadata"]["provider_calls"] == 0


def test_path_missing_shadowed_and_correct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.executable", str(tmp_path / "python"))
    monkeypatch.setenv("PATH", str(tmp_path))
    assert executable_check()["status"] == "missing"
    assert str(tmp_path / "python") in str(executable_check()["invocation"])
    launcher = tmp_path / "ofclient"
    launcher.touch(mode=0o755)
    assert executable_check()["status"] == "ok"
    monkeypatch.setattr("sys.executable", str(tmp_path / "other" / "python"))
    assert executable_check()["status"] == "shadowed"


def test_unconfigured_error_envelope(tmp_path: Path) -> None:
    with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
        with patch("onefinance.cli.app._make_client", return_value=client):
            result = CliRunner().invoke(app, ["sentiment"])
        assert result.exit_code == 2
        error = json.loads(result.stdout)["error"]
        assert error["code"] == "ALL_PROVIDERS_FAILED"
        assert error["cause"] == "ENDPOINT_NOT_CONFIGURED"
        assert not error["retry_safe"]


def test_all_failed_batch_keeps_symbol_errors(tmp_path: Path) -> None:
    with OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as client:
        with patch("onefinance.cli.app._make_client", return_value=client):
            result = CliRunner().invoke(app, ["price", "A,B", "--provider", "missing"])
    assert result.exit_code == 2
    envelope = json.loads(result.stdout)
    assert envelope["status"] == "error"
    assert list(envelope["error"]["by_symbol"]) == ["A", "B"]
    assert envelope["metadata"]["provider_calls"] == 0
