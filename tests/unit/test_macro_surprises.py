"""Macro release arithmetic, provenance and cache boundaries."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from onefinance import OneFinanceClient
from onefinance.cache.keys import make_key
from onefinance.cache.manager import CacheManager
from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app
from onefinance.core.models import EconomicEvent
from onefinance.mcp_server import build_server
from onefinance.providers.base import BaseProvider

NOW = datetime(2026, 7, 2, 1, 0, tzinfo=UTC)
DAY, TOMORROW = date(2026, 7, 1), date(2026, 7, 2)
BOGUS_TS = datetime(2099, 1, 1, 0, 0, tzinfo=UTC)


def _event(**overrides: Any) -> EconomicEvent:
    base: dict[str, Any] = dict(
        event="CPI YY", event_date=TOMORROW, event_time="13:30", source="other", fetched_at=NOW
    )
    base.update(overrides)
    return EconomicEvent(**base)


@pytest.mark.parametrize(
    ("actual", "estimate", "previous", "exp_est", "exp_prior"),
    [
        (2.9, 2.8, 2.7, 0.1, 0.2),
        (-0.3, -0.5, -0.1, 0.2, -0.2),
        (2.5, 2.5, 2.5, 0.0, 0.0),
        (0.0, 0.2, -0.2, -0.2, 0.2),
        (-0.0, 0.0, 0.0, 0.0, 0.0),
        (None, 2.8, 3.0, None, None),
        (2.9, None, None, None, None),
        (float("nan"), float("inf"), float("-inf"), None, None),
    ],
)
def test_signed_surprises_and_missing_vs_zero(
    actual: float | None,
    estimate: float | None,
    previous: float | None,
    exp_est: float | None,
    exp_prior: float | None,
) -> None:
    ev = _event(actual=actual, estimate=estimate, previous=previous)
    assert (ev.actual_minus_estimate, ev.actual_minus_prior) == (exp_est, exp_prior)
    if exp_est == 0.0:
        assert str(ev.actual_minus_estimate) == "0.0"
    if actual is not None and actual != actual:
        assert ev.actual is None and ev.prior_basis == "missing"


@pytest.mark.parametrize(
    (
        "prev",
        "orig",
        "rev",
        "exp_prev",
        "exp_basis",
        "exp_flag",
        "exp_status",
        "exp_diff",
        "exp_amp",
    ),
    [
        (None, 3.1, 3.0, 3.0, "revised", True, "revised", -0.1, -0.1),
        (None, 1.0, 0.0, 0.0, "revised", True, "revised", -1.0, 2.9),
        (None, 3.0, 3.0, 3.0, "revised", False, "unchanged", 0.0, -0.1),
        (None, None, 3.1, 3.1, "revised", True, "revised", None, -0.2),
        (0.2, 0.2, None, 0.2, "original", None, "unreported", None, 2.7),
        (None, 3.1, None, None, "missing", None, "unknown", None, None),
        (1.4, None, None, 1.4, "provider_unspecified", None, "unknown", None, 1.5),
        (None, None, None, None, "missing", None, "unknown", None, None),
    ],
)
def test_prior_basis_and_revision_evidence(
    prev: float | None,
    orig: float | None,
    rev: float | None,
    exp_prev: float | None,
    exp_basis: str,
    exp_flag: bool | None,
    exp_status: str,
    exp_diff: float | None,
    exp_amp: float | None,
) -> None:
    ev = _event(actual=2.9, previous=prev, previous_original=orig, previous_revised=rev)
    assert (
        ev.previous,
        ev.prior_basis,
        ev.previous_is_revised,
        ev.prior_revision_status,
        ev.prior_revision,
        ev.actual_minus_prior,
    ) == (exp_prev, exp_basis, exp_flag, exp_status, exp_diff, exp_amp)
    assert ev.previous_original == orig and ev.previous_revised == rev


@pytest.mark.parametrize(
    ("kwargs", "exp_tz", "exp_tz_basis", "exp_at", "exp_unit", "exp_unit_basis"),
    [
        (
            {"source": "yfinance", "unit": "  "},
            "UTC",
            "adapter_utc",
            datetime(2026, 7, 2, 13, 30, tzinfo=UTC),
            None,
            "unknown",
        ),
        ({"source": "fmp", "unit": "%"}, None, "unknown", None, "%", "provider"),
        ({"source": "fmp", "event_time": None}, None, "date_only", None, None, "unknown"),
        (
            {"source": "other", "timezone": "America/New_York", "event_time": "08:30"},
            "America/New_York",
            "provider",
            datetime(2026, 7, 2, 12, 30, tzinfo=UTC),
            None,
            "unknown",
        ),
    ],
)
def test_units_and_timezone_provenance_derives_scheduled_at(
    kwargs: dict[str, Any],
    exp_tz: str | None,
    exp_tz_basis: str,
    exp_at: datetime | None,
    exp_unit: str | None,
    exp_unit_basis: str,
) -> None:
    ev = _event(scheduled_at=BOGUS_TS, **kwargs)
    assert (ev.timezone, ev.timezone_basis, ev.scheduled_at) == (exp_tz, exp_tz_basis, exp_at)
    assert (ev.unit, ev.unit_basis) == (exp_unit, exp_unit_basis)


def test_calendar_cache_excludes_old_yahoo_revision_mapping(tmp_path: Path) -> None:
    cache = CacheManager(cache_dir=tmp_path / "cache")
    try:
        # Pre-fix key and covering index for July 1–2, with reversed prior values.
        endpoint = "economic_calendar"
        old_key = "economic_calendar:4e1284d3e10da194"
        old = _event(source="yfinance", previous_original=3.1, previous_revised=3.0)
        cache.set(old_key, [old], ttl=3600, tag=endpoint)
        with patch.object(
            CacheManager, "_calendar_index_key", return_value="calendar_index:economic_calendar"
        ):
            cache.record_calendar_range(endpoint, DAY, TOMORROW, old_key)

        key = make_key(endpoint, start=DAY, end=TOMORROW)
        assert cache.get(key) is None
        assert (
            cache.find_covering_calendar_range(endpoint, TOMORROW, TOMORROW, "event_date") is None
        )

        event = _event(
            source="yfinance", actual=2.9, estimate=2.8, previous_original=3.0, previous_revised=3.1
        )
        cache.set(key, [event], ttl=3600, tag=endpoint)
        cache.record_calendar_range(endpoint, DAY, TOMORROW, key)
        assert cache.get(key) == [event]
        assert cache.find_covering_calendar_range(endpoint, TOMORROW, TOMORROW, "event_date") == [
            event
        ]
        # Foreign releases on July 3 are possible despite the NYSE closure.
        assert (
            cache.find_covering_calendar_range(endpoint, TOMORROW, date(2026, 7, 3), "event_date")
            is None
        )
    finally:
        cache.close()


@pytest.mark.asyncio
async def test_macro_surprises_in_cli_and_mcp(tmp_path: Path) -> None:
    events = [
        _event(
            event="Revised",
            event_date=TOMORROW,
            event_time="00:30",
            country="US",
            source="yfinance",
            actual=1.5,
            estimate=1.2,
            previous_original=1.0,
            previous_revised=1.1,
        ),
    ]

    class _Stub(BaseProvider):
        name = "yfinance"
        supports_endpoints = ("economic_calendar",)

        def is_rate_limited(self, response: object) -> bool:
            return False

        def cooldown_for(self, response: object) -> float:
            return 0.0

        def get_economic_calendar(
            self, start: date | None = None, end: date | None = None
        ) -> list[EconomicEvent]:
            return events

    client = OneFinanceClient(
        providers=[_Stub()], fallback_order=["yfinance"], cache_dir=tmp_path / "cache", audit=False
    )
    try:
        server = build_server(client=client, profile="research")
        mcp = await server.call_tool(
            "get_economic_calendar", {"start": str(DAY), "end": str(TOMORROW), "country": "US"}
        )
        structured = getattr(mcp, "structured_content", None)
        assert isinstance(structured, dict)
        assert structured["data"][0]["actual_minus_estimate"] == 0.3

        with patch("onefinance.cli.app._make_client", return_value=client):
            out = CliRunner().invoke(
                app, ["macro", "--start", str(DAY), "--end", str(TOMORROW), "--country", "US"]
            )
        assert out.exit_code == 0 and json.loads(out.stdout)["data"][0]["prior_revision"] == 0.1

        cap = next(c for c in build_capabilities(app)["commands"] if c["name"] == "macro")
        assert cap["surprises"]["direction_interpretation"] == "caller"
        assert {"actual_minus_estimate", "prior_basis", "timezone_basis", "unit_basis"} <= set(
            cap["fields"]
        )
    finally:
        client.close()
