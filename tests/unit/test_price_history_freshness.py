"""Price-history boundary, cache migration, and session-transition regressions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from freezegun import freeze_time

from onefinance._clock import get_clock
from onefinance.audit._capture import capture_cache_activity
from onefinance.cache.keys import make_key
from onefinance.cache.manager import _is_trading_day, ttl_for_price_bars
from onefinance.core.client import OneFinanceClient
from onefinance.core.models import PriceBar, Quote
from tests.unit.test_client import _RangeProvider


class SessionProvider(_RangeProvider):
    omit_end = False
    empty = False
    quote_calls = 0

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        bars = super().get_price_history(symbol, start, end, interval)
        now = get_clock().now()
        if self.empty:
            return []
        return [
            bar.model_copy(update={"fetched_at": now, "close": float(now.hour)})
            for bar in bars
            if _is_trading_day(bar.date) and not (self.omit_end and bar.date == end)
        ]

    def get_quote(self, symbol: str) -> Quote:
        self.quote_calls += 1
        now = get_clock().now()
        return Quote(
            symbol=symbol,
            timestamp=now,
            price=100,
            volume=100,
            source=self.name,
            fetched_at=now,
        )


@pytest.fixture
def session_client(tmp_path: Path) -> Generator[tuple[OneFinanceClient, SessionProvider]]:
    provider = SessionProvider()
    with OneFinanceClient(providers=provider, cache_dir=tmp_path / "cache", audit=False) as client:
        yield client, provider


@freeze_time("2026-09-22 21:00:00+00:00")
def test_extension_repairs_missing_requested_boundary(
    session_client: tuple[OneFinanceClient, SessionProvider],
) -> None:
    client, provider = session_client
    provider.omit_end = True
    first = client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
    assert first[-1].date == date(2026, 9, 18)
    provider.omit_end = False
    with capture_cache_activity() as activity:
        result = client.get_price_history("QQQ", "2026-09-14", "2026-09-22")
    assert provider.requests[-1][0] == date(2026, 9, 19)
    assert result[-2].date == date(2026, 9, 21)
    assert result[-1].date == date(2026, 9, 22)
    assert activity.metadata["cache_hit"] is False
    assert activity.metadata["cache_status"] == "range_extension"


@pytest.mark.parametrize("lookup", ["exact", "covering", "extension"])
@freeze_time("2026-09-22 21:00:00+00:00")
def test_legacy_price_cache_is_not_reused(
    session_client: tuple[OneFinanceClient, SessionProvider],
    lookup: str,
) -> None:
    client, provider = session_client
    start, end = date(2026, 9, 14), date(2026, 9, 21)
    params = {"symbol": "QQQ", "start": start.isoformat(), "end": end.isoformat(), "interval": "1d"}
    legacy_hash = hashlib.sha256(
        json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]
    legacy_key = f"price_history:{legacy_hash}"
    client.cache.set(legacy_key, [], ttl=86400, tag="price_history")
    client.cache._cache.set(
        "price_index:QQQ:1d",
        json.dumps([{"start": start.isoformat(), "end": end.isoformat(), "key": legacy_key}]),
    )
    if lookup == "covering":
        start += timedelta(days=1)
    elif lookup == "extension":
        end += timedelta(days=1)
    bars = client.get_price_history("QQQ", start, end)
    assert provider.requests == [(start, end, "1d")]
    assert bars[-1].date == end
    assert make_key("price_history", **params) != legacy_key


@pytest.mark.parametrize("covering", [False, True])
def test_cache_expires_at_close_and_refreshes_forming_bar(
    session_client: tuple[OneFinanceClient, SessionProvider],
    covering: bool,
) -> None:
    client, provider = session_client
    with freeze_time("2026-09-21 19:59:30+00:00"):
        bars = client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
        assert bars[-1].close == 19
    with freeze_time("2026-09-21 20:00:01+00:00"):
        bars = client.get_price_history(
            "QQQ", "2026-09-15" if covering else "2026-09-14", "2026-09-21"
        )
        assert bars[-1].close == 20
        assert provider.calls == 2


def test_extension_replaces_unfinished_bar(
    session_client: tuple[OneFinanceClient, SessionProvider],
) -> None:
    client, provider = session_client
    with freeze_time("2026-09-21 19:00:00+00:00"):
        bars = client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
        # Seed an unfinished source range with a longer lifetime to exercise
        # extension independently of the corrected session-boundary TTL.
        key = make_key(
            "price_history", symbol="QQQ", start="2026-09-14", end="2026-09-21", interval="1d"
        )
        client.cache.set(key, bars, ttl=86400, tag="price_history")
    with freeze_time("2026-09-22 21:00:00+00:00"):
        # Keep the source alive beyond its deliberately synthetic expiry.
        client.cache.set(key, bars, ttl=86400, tag="price_history")
        result = client.get_price_history("QQQ", "2026-09-14", "2026-09-22")
        monday = next(bar for bar in result if bar.date == date(2026, 9, 21))
        assert monday.close == 21
        assert provider.requests[-1][0] == date(2026, 9, 19)


@pytest.mark.parametrize("empty", [False, True])
def test_missing_close_retries_after_one_minute(
    session_client: tuple[OneFinanceClient, SessionProvider],
    empty: bool,
) -> None:
    client, provider = session_client
    with freeze_time("2026-09-21 20:00:05+00:00"):
        provider.omit_end = True
        provider.empty = empty
        client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
        client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
        assert provider.calls == 1
    with freeze_time("2026-09-21 20:01:06+00:00"):
        provider.omit_end = False
        provider.empty = False
        bars = client.get_price_history("QQQ", "2026-09-14", "2026-09-21")
        assert provider.calls == 2
        assert bars[-1].date == date(2026, 9, 21)


@pytest.mark.parametrize("end", ["2026-09-20", "2026-09-07"])
@freeze_time("2026-09-22 21:00:00+00:00")
def test_nontrading_end_remains_cacheable(
    session_client: tuple[OneFinanceClient, SessionProvider],
    end: str,
) -> None:
    client, provider = session_client
    bars = client.get_price_history("QQQ", "2026-09-01", end)
    assert ttl_for_price_bars(date(2026, 9, 1), date.fromisoformat(end), bars, 86400) == 86400
    client.get_price_history("QQQ", "2026-09-01", end)
    assert provider.calls == 1


def test_indicators_exclude_unfinished_inclusive_end(
    session_client: tuple[OneFinanceClient, SessionProvider],
) -> None:
    client, _ = session_client
    with freeze_time("2026-09-21 19:00:00+00:00"):
        result = client.get_indicators("QQQ", "2026-09-01", "2026-09-21", with_quote=False)
        assert result.as_of == date(2026, 9, 18)
    with freeze_time("2026-09-21 20:01:00+00:00"):
        result = client.get_indicators("QQQ", "2026-09-01", "2026-09-21", with_quote=False)
        assert result.as_of == date(2026, 9, 21)


@pytest.mark.parametrize("instant", ["2026-09-21 07:59:30+00:00", "2026-09-21 13:29:30+00:00"])
def test_daily_cache_does_not_span_premarket_or_open(
    session_client: tuple[OneFinanceClient, SessionProvider],
    instant: str,
) -> None:
    _, provider = session_client
    with freeze_time(instant):
        start, end = date(2026, 9, 1), date(2026, 9, 21)
        bars = provider.get_price_history("QQQ", start, end)
        assert ttl_for_price_bars(start, end, bars, 86400) == 30


def _daily(symbol: str, days: list[date]) -> list[PriceBar]:
    return [
        PriceBar(
            symbol=symbol,
            date=d,
            open=10.0,
            high=11.0,
            low=9.0,
            close=10.5,
            adj_close=10.5,
            volume=0,
            source="test",
            fetched_at=datetime(2026, 9, 22, tzinfo=UTC),
        )
        for d in days
    ]


@freeze_time("2026-09-22 21:00:00+00:00")
def test_interior_session_gap_is_partial_and_short_lived() -> None:
    from onefinance.indicators.core import compute_indicators, price_metadata

    days = [date(2026, 9, 14), date(2026, 9, 15), date(2026, 9, 17), date(2026, 9, 18)]
    bars = _daily("^VIX", days)
    metadata = price_metadata(bars)
    assert metadata["missing_sessions"] == ["2026-09-16"]
    assert metadata["data_quality"] == "partial"
    assert ttl_for_price_bars(date(2026, 9, 14), date(2026, 9, 18), bars, 86400) == 60
    indicators = compute_indicators(bars)
    assert indicators.indicator_stale is True
    assert indicators.stale_reason is not None
    assert indicators.stale_reason.startswith("missing_sessions: 2026-09-16")


def test_session_gaps_are_unknown_off_the_nyse_calendar() -> None:
    from onefinance.indicators.core import price_metadata

    bars = _daily("7203.T", [date(2026, 9, 14), date(2026, 9, 18)])
    metadata = price_metadata(bars)
    assert metadata["missing_sessions"] is None
    assert metadata["data_quality"] == "unknown"


@pytest.mark.parametrize(
    "instant,expected",
    [
        # Friday after Christmas, before the close: the 26th is not complete yet.
        ("2025-12-26 20:00:00+00:00", [date(2025, 12, 23), date(2025, 12, 24)]),
        # Same day after the close: the 26th counts, Christmas is skipped.
        ("2025-12-26 21:30:00+00:00", [date(2025, 12, 24), date(2025, 12, 26)]),
        # Monday morning: last completed sessions are Thursday and Friday.
        ("2026-09-21 13:00:00+00:00", [date(2026, 9, 17), date(2026, 9, 18)]),
    ],
)
def test_completed_sessions_skip_open_session_and_holidays(
    instant: str, expected: list[date]
) -> None:
    from onefinance.cache.manager import completed_sessions

    with freeze_time(instant):
        assert completed_sessions(2) == expected


@freeze_time("2026-09-22 21:00:00+00:00")
def test_price_session_range_returns_n_plus_one_closes(
    session_client: tuple[OneFinanceClient, SessionProvider],
) -> None:
    import json
    from unittest.mock import patch

    from typer.testing import CliRunner

    from onefinance.cli.app import app

    client, _ = session_client
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(app, ["price", "QQQ", "--range", "5d"])
    envelope = json.loads(result.output)
    dates = [bar["date"] for bar in envelope["data"]]
    assert dates[0] == "2026-09-15" and dates[-1] == "2026-09-22"
    assert envelope["metadata"]["bars_expected"] == 6
    assert envelope["metadata"]["short_history"] is (len(dates) < 6)
