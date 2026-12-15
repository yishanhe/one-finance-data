"""Regression coverage for failure handling across CLI, router and cache boundaries."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yfinance as yf  # type: ignore[import-untyped]
from freezegun import freeze_time
from typer.testing import CliRunner
from yfinance.scrapers.history import PriceHistory  # type: ignore[import-untyped]

from onefinance.cache.keys import make_key
from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.config import OneFinanceConfig
from onefinance.core.errors import AllProvidersFailedError, ProviderError, RateLimitError
from onefinance.core.models import CorporateAction, PriceBar, Quote
from onefinance.providers.alpha_vantage import AlphaVantageProvider
from onefinance.providers.base import BaseProvider
from onefinance.providers.finnhub import FinnhubProvider
from onefinance.providers.twelve_data import TwelveDataProvider
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_client import _RangeProvider
from tests.unit.test_price_history_freshness import SessionProvider

YAHOO = "onefinance.providers.yfinance_provider.yf.Ticker"


def test_split_in_gap_preserves_event_date_and_trims_indicators(tmp_path: Path) -> None:
    split = date(2025, 1, 8)

    class Gap(_RangeProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            return [
                b.model_copy(update={"close": 800 if b.date < split else 100})
                for b in super().get_price_history(symbol, start, end, interval)
                if b.date != split
            ]

    provider = Gap()
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client:
        action = CorporateAction(
            symbol="SNDK",
            date=split,
            action_type="split",
            split_ratio=8,
            source="test",
            fetched_at=datetime.now(UTC),
        )
        client.cache.set(make_key("corporate_actions", symbol="SNDK"), [action], ttl=3600)
        for _ in range(2):
            ind = client.get_indicators(
                "SNDK", start="2025-01-02", end="2025-01-10", with_quote=False
            )
            assert ind.price_metadata["split_events_in_window"] == [
                {"date": "2025-01-08", "ratio": 8}
            ]
            assert ind.price_metadata["bars_used"] == 2
            assert ind.ma5 is None
            assert ind.stale_reason == "missing_sessions: 2025-01-08, unsafe_split_window"
        assert provider.calls == 1


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_yahoo_transport_timeout_reaches_router_and_fallback(tmp_path: Path) -> None:
    transport = MagicMock()
    transport.get.side_effect = transport.cache_get.side_effect = TimeoutError("timed out")
    history = PriceHistory(transport, "NVDA", "America/New_York")
    config = OneFinanceConfig(tiers={"price_history": ["yfinance", "range"]}, fallback_order=[])
    with (
        patch(YAHOO) as ticker,
        OneFinanceClient(
            [YFinanceProvider(), SessionProvider()], config=config, cache_dir=tmp_path, audit=False
        ) as client,
    ):
        ticker.return_value.history.side_effect = history.history
        with pytest.raises(AllProvidersFailedError) as exc:
            client.get_price_history("NVDA", "2025-01-06", "2025-01-10", provider="yfinance")
        assert exc.value.cause == "TIMEOUT"
        assert ticker.return_value.history.call_args.kwargs["keepna"]
        assert transport.cache_get.called or transport.get.called
        bars = client.get_price_history("NVDA", "2025-01-06", "2025-01-10")
        assert bars and bars[0].source == "range"


@freeze_time("2026-09-22 21:00:00+00:00")
def test_late_success_does_not_erase_another_clients_rate_limit(tmp_path: Path) -> None:
    def limited(provider: BaseProvider) -> Quote:
        raise RateLimitError(provider.name, "slow down", retry_after_seconds=60, http_status=429)

    with (
        OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as a,
        OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as b,
    ):

        def old_request(provider: BaseProvider) -> Quote:
            with pytest.raises(AllProvidersFailedError) as failure:
                a.providers.dispatch("quote", limited)
            assert failure.value.retry_after_seconds == 60
            return provider.get_quote("GOOD")

        assert b.providers.dispatch("quote", old_request).price == 100
        state = b.providers.get_provider_state("range", "quote")
        assert state and state.cooldown_remaining == 60
        with pytest.raises(AllProvidersFailedError) as repeated:
            b.providers.dispatch("quote", limited, provider_name="range")
        assert repeated.value.retry_after_seconds == 120
    with OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as reopened:
        state = reopened.providers.get_provider_state("range", "quote")
        assert state and state.cooldown_remaining == 120


def test_alpha_overview_reports_actual_period_and_field_basis(tmp_path: Path) -> None:
    provider = AlphaVantageProvider(api_key="test")
    data = {"Symbol": "GOOG", "PERatio": "14", "ProfitMargin": "0.5", "DividendYield": "0.0033"}
    with (
        patch.object(provider, "_get", return_value=data),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        response = invoke(client, ["ratios", "GOOG", "--period", "quarterly"])
        assert response["data"][0]["period"] == "TTM"
        assert response["metadata"]["requested_period"] == "quarterly"
        metrics = response["metadata"]["metrics"]
        assert metrics["net_margin"]["basis"] == "TTM"
        assert metrics["dividend_yield"]["basis"] == "unknown"


def test_zero_finnhub_quote_is_negative_cached_for_symbol(tmp_path: Path) -> None:
    provider = FinnhubProvider(api_key="test")
    with (
        patch.object(provider, "_get", return_value={"c": 0, "t": 0}) as get,
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        for _ in range(2):
            with pytest.raises(AllProvidersFailedError) as exc:
                client.get_quote("VIX3M", no_cache=True)
            assert exc.value.cause != "SYMBOL_NOT_FOUND"
        assert client.cache.get_negative("finnhub", "quote", "VIX3M")
        get.assert_called_once()


def test_filler_and_enriched_workers_report_attempts(tmp_path: Path) -> None:
    class Primary(SessionProvider):
        name = "primary"

        def get_quote(self, symbol: str) -> Quote:
            return super().get_quote(symbol).model_copy(update={"volume": 0})

    config = OneFinanceConfig(tiers={"quote": ["primary", "range"]}, fallback_order=[])
    with OneFinanceClient(
        [Primary(), SessionProvider()], config=config, cache_dir=tmp_path, audit=False
    ) as client:
        one = invoke(client, ["quote", "A"])["metadata"]
        assert one["provider_calls"] == 2
        assert {a["status"] for a in one["provider_attempts"]} == {"success", "augment"}
        many = invoke(client, ["quotes", "B,C", "--enrich"])["metadata"]
        assert many["provider_calls"] == 4
        assert sorted(a["symbol"] for a in many["provider_attempts"]) == ["B", "B", "C", "C"]


@freeze_time("2026-09-22 21:00:00+00:00")
def test_indicator_dry_run_covers_history_and_compatible_quotes(tmp_path: Path) -> None:
    provider = SessionProvider()
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client:
        invoke(client, ["price", "A,B", "--range", "1y"])
        args = ["indicators", "A,B", "--range", "6m", "--dry-run"]
        plans = invoke(client, args)["plan"]["symbols"]
        assert all(p["would_fetch_quote"] and not p["would_fetch_history"] for p in plans)
        assert all(
            not p["would_fetch"] for p in invoke(client, [*args, "--no-quote"])["plan"]["symbols"]
        )
        client.get_quote("A", enrich=False)
        a, b = invoke(client, args)["plan"]["symbols"]
        assert a["cache_hit_predicted"] and b["would_fetch"]
        assert all(
            p["would_fetch_history"] and p["would_fetch_quote"]
            for p in invoke(client, [*args, "--no-cache"])["plan"]["symbols"]
        )
        assert provider.calls == 2 and provider.quote_calls == 1


def test_malformed_yahoo_feed_affects_endpoint_health(tmp_path: Path) -> None:
    with (
        patch(YAHOO) as ticker,
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client,
    ):
        ticker.return_value.news = [{"title": ""}]
        for expected in ("degraded", "down"):
            with pytest.raises(AllProvidersFailedError) as exc:
                client.get_news("NVDA", provider="yfinance", no_cache=True)
            assert exc.value.failures[0][1].code == "INVALID_RESPONSE"
            assert client.providers.endpoint_availability("news")["health"] == expected


@pytest.mark.parametrize("fallback", [False, True])
def test_partial_fanout_429_preserves_success_and_cooldown(tmp_path: Path, fallback: bool) -> None:
    class Limited(SessionProvider):
        name = "limited"

        def get_quote(self, symbol: str) -> Quote:
            if symbol == "BAD":
                raise RateLimitError(
                    self.name, "slow down", retry_after_seconds=60, http_status=429
                )
            return super().get_quote(symbol)

    providers: list[BaseProvider] = [Limited()]
    if fallback:
        providers.append(SessionProvider())
    with OneFinanceClient(
        providers, fallback_order=[p.name for p in providers], cache_dir=tmp_path, audit=False
    ) as client:
        result = invoke(client, ["quotes", "GOOD", "BAD"])
        assert result["data"][0]["symbol"] == "GOOD"
        state = client.providers.get_provider_state("limited", "quotes")
        assert state and not state.is_available
        if fallback:
            assert result["data"][1]["source"] == "range"
            assert not result["metadata"]["error_details"]
        else:
            error = result["metadata"]["error_details"]["BAD"]
            assert error["cause"] == "RATE_LIMITED"
            assert error["retry_after_seconds"] == 60
        assert invoke(client, ["quotes", "GOOD"])["metadata"]["cache_hit"]


def _announce_split(client: OneFinanceClient) -> None:
    action = CorporateAction(
        symbol="SNDK",
        date=date(2026, 9, 22),
        action_type="split",
        split_ratio=8,
        source="test",
        fetched_at=datetime.now(UTC),
    )
    client.cache.set(make_key("corporate_actions", symbol="SNDK"), [action], ttl=7 * 86400)


def test_announced_split_rotates_cached_prefix_on_ex_date(tmp_path: Path) -> None:
    class Adjusted(SessionProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            close = 800 if date.today() < date(2026, 9, 22) else 100
            return [
                bar.model_copy(update={"close": close, "split_adjusted": True})
                for bar in super().get_price_history(symbol, start, end, interval)
            ]

    provider = Adjusted()
    with (
        freeze_time("2026-09-21 21:00:00+00:00") as clock,
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        _announce_split(client)
        prefix = ("SNDK", "2026-09-14", "2026-09-18")
        assert client.get_price_history(*prefix)[0].close == 800
        clock.move_to("2026-09-22 21:00:00+00:00")
        assert client.get_price_history("SNDK", "2026-09-14", "2026-09-22")[0].close == 100
        assert client.get_price_history(*prefix)[0].close == 100
        assert provider.calls == 2


@freeze_time("2026-09-22 15:00:00+00:00")
@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_forming_ex_date_prevents_live_comparison(tmp_path: Path, missing: bool) -> None:
    provider = SessionProvider()
    provider.omit_end = missing
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client:
        _announce_split(client)
        args = ["SNDK", "--start", "2026-09-14", "--end", "2026-09-22"]
        for command in ("price", "indicators"):
            response = invoke(client, [command, *args])
            assert response["metadata"]["split_events_in_window"] == [
                {"date": "2026-09-22", "ratio": 8}
            ]
        assert response["metadata"]["split_after_last_bar"]
        assert response["data"]["resistance_levels_current"] is None
        assert response["data"]["support_levels_current"] is None
        assert response["data"]["stale_reason"] == "unsafe_split_window"


@pytest.mark.parametrize("cached", [False, True])
def test_every_uncached_quote_fails_differently(tmp_path: Path, cached: bool) -> None:
    class Mixed(SessionProvider):
        def get_quote(self, symbol: str) -> Quote:
            if symbol == "BAD":
                raise ProviderError("SYMBOL_NOT_FOUND", "unknown", provider=self.name)
            if symbol == "SLOW":
                raise RateLimitError(self.name, "wait", retry_after_seconds=60, http_status=429)
            return super().get_quote(symbol)

    with OneFinanceClient(Mixed(), cache_dir=tmp_path, audit=False) as client:
        if cached:
            client.get_quote("GOOD")
            errors = invoke(client, ["quotes", "GOOD", "BAD", "SLOW"])["metadata"]["error_details"]
        else:
            with patch("onefinance.cli.app._make_client", return_value=client):
                result = CliRunner().invoke(app, ["quotes", "BAD", "SLOW"])
            assert result.exit_code == 2
            error = json.loads(result.output)["error"]
            assert error["retry_safe"]
            errors = error["by_symbol"]
        assert errors["BAD"]["cause"] == "SYMBOL_NOT_FOUND"
        assert not errors["BAD"]["retry_safe"]
        assert errors["SLOW"]["cause"] == "RATE_LIMITED"
        assert errors["SLOW"]["retry_after_seconds"] == 60
        state = client.providers.get_provider_state("range", "quotes")
        assert state and not state.is_available


def test_native_partial_batch_also_preserves_429(tmp_path: Path) -> None:
    provider = TwelveDataProvider(api_key="test")
    payload = {"A": {"close": "2"}, "B": {"status": "error", "code": 429}}
    with (
        patch.object(provider, "_get", return_value=payload),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        response = invoke(client, ["quotes", "A", "B"])
        assert response["data"][0]["price"] == 2
        assert response["metadata"]["error_details"]["B"]["cause"] == "RATE_LIMITED"
        state = client.providers.get_provider_state("twelve_data", "quotes")
        assert state and not state.is_available


def test_filler_rate_limit_persists_between_clients(tmp_path: Path) -> None:
    class Primary(SessionProvider):
        name = "primary"

        def get_quote(self, symbol: str) -> Quote:
            return super().get_quote(symbol).model_copy(update={"volume": 0})

    class Filler(SessionProvider):
        def get_quote(self, symbol: str) -> Quote:
            self.quote_calls += 1
            raise RateLimitError(self.name, "wait", retry_after_seconds=60, http_status=429)

    filler = Filler()
    config = OneFinanceConfig(tiers={"quote": ["primary", "range"]}, fallback_order=[])
    for symbol, calls in [("A", 2), ("B", 1)]:
        with OneFinanceClient(
            [Primary(), filler], config=config, cache_dir=tmp_path, audit=False
        ) as client:
            response = invoke(client, ["quote", symbol])
            assert response["metadata"]["provider_calls"] == calls
            assert response["data"]["volume"] == 0
            state = client.providers.get_provider_state("range", "quote")
            assert state and not state.is_available
    assert filler.quote_calls == 1


def test_reentrant_rate_limit_while_primary_prefetches(tmp_path: Path) -> None:
    with OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as client:
        router = client.providers

        def limited(provider: BaseProvider) -> Quote:
            raise RateLimitError(provider.name, "wait", retry_after_seconds=60, http_status=429)

        def interleave(**kwargs: object) -> None:
            with (
                patch.object(router._augmenter, "maybe_prefetch", return_value=None),
                pytest.raises(AllProvidersFailedError),
            ):
                router.dispatch("quote", limited)

        with patch.object(router._augmenter, "maybe_prefetch", side_effect=interleave):
            assert router.dispatch("quote", lambda p: p.get_quote("GOOD")).price == 100
        state = router.get_provider_state("range", "quote")
        assert state and not state.is_available


def test_yahoo_invalid_json_cannot_replace_cached_news(tmp_path: Path) -> None:
    ticker = yf.Ticker("AAPL")
    response = MagicMock(text="Bad Gateway")
    response.json.side_effect = json.JSONDecodeError("bad", "", 0)
    with (
        OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client,
        patch(YAHOO) as factory,
        patch("onefinance.providers.yfinance_provider.yf.Search") as search,
    ):
        factory.return_value.news = [{"title": "Verified", "providerPublishTime": 1704196800}]
        original = client.get_news("AAPL")
        factory.return_value = ticker
        search.return_value.news = []
        with patch.object(ticker._data, "post", return_value=response) as post:
            recovered = client.get_news("AAPL", provider="yfinance", no_cache=True)
            assert post.called
            assert original == recovered
            assert client.get_news("AAPL") == original


def test_quote_dry_run_respects_compatible_hits_and_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with OneFinanceClient(SessionProvider(), cache_dir=tmp_path, audit=False) as client:
        client.get_quote("A", enrich=False)
        for command in ("quote", "quotes"):
            args = [command, "A", "--enrich", "--dry-run"]
            assert not invoke(client, args)["plan"]["would_fetch"]
            assert invoke(client, [*args, "--no-cache"])["plan"]["would_fetch"]
        monkeypatch.setenv("OFCLIENT_NO_CACHE", "1")
        assert invoke(client, ["quote", "A", "--no-enrich", "--dry-run"])["plan"]["would_fetch"]


def test_batch_indicators_isolate_failures_and_reuse_cached_bars(tmp_path: Path) -> None:
    class Mixed(_RangeProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            if symbol == "BAD":
                self.calls += 1
                raise ProviderError("SYMBOL_NOT_FOUND", "no such symbol", provider=self.name)
            if symbol == "NEW":
                # A recent listing: only the last 30 days exist.
                start = max(start, end - timedelta(days=30))
            return super().get_price_history(symbol, start, end, interval)

    provider = Mixed()
    symbols = [f"S{i}" for i in range(33)] + ["NEW", "BAD"]
    args = ["indicators", ",".join(symbols), "--range", "1y", "--no-quote", "--max-workers", "4"]
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client:
        with patch("onefinance.cli.app._make_client", return_value=client):
            first = json.loads(CliRunner().invoke(app, args).output)
            calls_after_first = provider.calls
            second = json.loads(CliRunner().invoke(app, args).output)

    rows = {row["symbol"]: row for row in first["data"]}
    assert first["metadata"]["rows"] == 35 and first["metadata"]["failed"] == 1
    assert rows["BAD"]["error"]["effective_code"] == "SYMBOL_NOT_FOUND"
    assert rows["S0"]["data"]["ma200"] is not None
    assert rows["NEW"]["data"]["ma50"] is None
    assert {"ma50", "ma200"} <= set(rows["NEW"]["data"]["insufficient_fields"])
    assert calls_after_first == 35
    # Settled bars come from the cache; only the failed symbol is retried.
    assert second["metadata"]["provider_calls"] == provider.calls - calls_after_first == 1
