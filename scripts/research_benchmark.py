"""Offline research regression cases. Run with uv run python -m scripts.research_benchmark."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import tempfile
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import Mock, patch

from typer.testing import CliRunner

from onefinance._clock import use_clock
from onefinance.cli.app import app
from onefinance.core.async_client import AsyncOneFinanceClient
from onefinance.core.client import OneFinanceClient
from onefinance.core.models import EarningsCalendarEntry, EarningsRecord, ForwardEstimates
from onefinance.mcp_server import build_server
from tests.unit.test_clock import FixedClock
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, QUOTE, SHEET

# Each case scores specific numeric claims and period labels. Nulls are deliberate.
_CASES: dict[
    str, tuple[str, list[str], dict[str, Any], dict[str, float | None], dict[str, str]]
] = {
    "peers": (
        "get_comps",
        ["comps", "ABC", "--peers", "XYZ"],
        {"symbol": "ABC", "peers": ["XYZ"]},
        {
            "rows.0.metrics.revenue_growth.value": 0.25,
            "rows.0.metrics.fcf_margin.value": 0.12,
            "rows.0.metrics.ev_to_ebitda.value": 11.65,
            "statistics.ev_to_ebitda.count": 1,
            "statistics.ev_to_ebitda.median": 11.65,
            "statistics.net_income_growth.median": None,
        },
        {
            "rows.0.fiscal_date": "2025-12-15",
            "rows.0.metrics.revenue_growth.basis": "FY_YoY",
            "rows.0.metrics.ev_to_ebitda.basis": "current_ev/FY",
        },
    ),
    "earnings": (
        "get_earnings",
        ["earnings", "ABC"],
        {"symbol": "ABC"},
        {"0.eps_actual": 2.5, "0.eps_estimate": 2, "0.revenue_actual": None},
        {"0.fiscal_date": "2025-09-30", "0.report_date": "2025-10-22"},
    ),
    "morning": (
        "get_quotes",
        ["quotes", "ABC", "XYZ"],
        {"symbols": ["ABC", "XYZ"]},
        {"0.price": 25, "0.pre_market_price": 27, "1.pre_market_price": None},
        {"0.timestamp": "2025-12-31T21:00:00Z", "0.pre_market_time": "2026-01-02T13:00:00Z"},
    ),
}
_SURFACES = ("python", "async", "cli", "mcp")


def _fixture(path: Path) -> OneFinanceClient:
    from datetime import datetime

    client = research_client(path)
    sample = row_fixture()

    def financials(symbol: str, kind: str, *args: Any, **kwargs: Any) -> list[Any]:
        statements: dict[str, list[Any]] = {
            "income": sample.income,
            "balance": [SHEET],
            "cashflow": [sample.cashflow],
        }
        rows = statements[kind]
        return [r.model_copy(update={"symbol": symbol}) for r in rows if r]

    def quotes(symbols: list[str], **kwargs: Any) -> list[Any]:
        return [
            QUOTE.model_copy(
                update={
                    "symbol": s,
                    "timestamp": datetime.fromisoformat("2025-12-31T21:00:00Z"),
                    "pre_market_price": 27.0 if s == "ABC" else None,
                    "pre_market_time": datetime.fromisoformat("2026-01-02T13:00:00Z")
                    if s == "ABC"
                    else None,
                }
            )
            for s in symbols
        ]

    earnings = EarningsRecord(
        symbol="ABC",
        period="2025-Q3",
        fiscal_date=date(2025, 9, 30),
        report_date=date(2025, 10, 22),
        eps_actual=2.5,
        eps_estimate=2,
        source="fixture",
        fetched_at=NOW,
    )
    client.get_financials = Mock(side_effect=financials)  # type: ignore[method-assign]
    client.get_quotes = Mock(side_effect=quotes)  # type: ignore[method-assign]
    client.get_earnings = Mock(return_value=[earnings])  # type: ignore[method-assign]
    client.get_next_earnings = Mock(  # type: ignore[method-assign]
        return_value=EarningsCalendarEntry(
            symbol="ABC",
            report_date=date(2026, 1, 22),
            time_of_day="amc",
            date_is_estimate=False,
            source="fixture",
            fetched_at=NOW,
        )
    )
    client.get_forward_estimates = Mock(  # type: ignore[method-assign]
        return_value=[
            ForwardEstimates(
                symbol="ABC",
                period="2025-Q4",
                frequency="quarterly",
                fiscal_date=date(2025, 12, 31),
                eps_estimate=3,
                source="fixture",
                fetched_at=NOW,
            )
        ]
    )
    client.get_options_expirations = Mock(return_value=[])  # type: ignore[method-assign]
    return client


def score(case: str, data: Any) -> dict[str, int]:
    _, _, _, numbers, periods = _CASES[case]

    def read(path: str) -> Any:
        item = data
        try:
            for key in path.split("."):
                item = item[int(key)] if isinstance(item, list) else item[key]
            return item
        except (IndexError, KeyError, TypeError):
            return object()

    errors = missing = 0
    for field, wanted in numbers.items():
        actual = read(field)
        if not isinstance(actual, (int, float)) or isinstance(actual, bool):
            missing += int(actual is not None or wanted is not None)
        elif wanted is None or not math.isclose(actual, wanted, rel_tol=1e-9):
            errors += 1
    return dict(
        unsupported_numbers=errors,
        missing_fields=missing,
        period_mistakes=sum(read(k) != v for k, v in periods.items()),
    )


def _bytes(data: Any) -> int:
    return len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode())


def _read_count(calls: list[Mock]) -> tuple[int, int]:
    """Equal fixture endpoint and arguments indicate a repeated client read."""
    reads = [
        (index, repr(call.args), repr(sorted(call.kwargs.items())))
        for index, mock in enumerate(calls)
        for call in mock.call_args_list
    ]
    return len(reads), len(reads) - len(set(reads))


async def _profiles(client: OneFinanceClient, calls: list[Mock]) -> list[dict[str, Any]]:
    """Run both access patterns on both catalogs to isolate schema savings."""
    profiles = []
    for profile in ("full", "research"):
        server = build_server(client, profile=profile)
        catalog = [
            t.model_dump(mode="json", by_alias=True, exclude_none=True)
            for t in await server.list_tools()
        ]
        plans = []
        for reuse in (False, True):
            for mock in calls:
                mock.reset_mock()
            sizes: list[int] = []

            async def read(name: str, **kwargs: Any) -> Any:
                output = await server.call_tool(name, kwargs)
                payload = getattr(output, "structured_content", None)
                sizes.append(_bytes(payload))
                if not payload or payload.get("status") != "success":
                    raise ValueError("missing benchmark output")
                return payload["data"]

            failure = None
            scores = {}
            try:
                comps = await read("get_comps", symbol="ABC", peers=["XYZ"], include_research=reuse)
                raw = (
                    comps["research"]
                    if reuse
                    else await read("get_research", symbols=["ABC", "XYZ"])
                )
                scores["peers"] = score("peers", comps)
                scores["peers"]["missing_fields"] += int(
                    [r["symbol"] for r in raw["rows"]] != ["ABC", "XYZ"]
                    or raw["rows"][0]["income"][0]["revenue"] != 500
                    or raw["rows"][0]["income"][0]["fiscal_date"] != "2025-12-15"
                )
                if reuse:
                    preview = await read("get_earnings_preview", symbol="ABC", peers=[])
                    event, forecast, history = (
                        preview["upcoming"],
                        preview["consensus"],
                        preview["history"],
                    )
                else:
                    event = await read("get_next_earnings", symbol="ABC")
                    forecast = await read("get_forward_estimates", symbol="ABC")
                    history = await read("get_earnings", symbol="ABC")
                scores["earnings"] = score("earnings", history)
                scores["earnings"]["period_mistakes"] += int(
                    event["report_date"] != "2026-01-22"
                    or forecast[0]["fiscal_date"] != "2025-12-31"
                )
                scores["earnings"]["unsupported_numbers"] += int(forecast[0]["eps_estimate"] != 3)
                scores["morning"] = score(
                    "morning", await read("get_quotes", symbols=["ABC", "XYZ"])
                )
            except Exception as exc:
                failure = type(exc).__name__
            count, duplicates = _read_count(calls)
            plans.append(
                dict(
                    workflow="reuse" if reuse else "separate",
                    tool_calls=len(sizes),
                    client_calls=count,
                    duplicate_reads=duplicates,
                    response_bytes=sum(sizes),
                    correct=failure is None
                    and not any(v for case in scores.values() for v in case.values()),
                    scores=scores,
                    error=failure,
                )
            )
        profiles.append(
            dict(
                profile=profile,
                tool_count=len(catalog),
                schema_bytes=_bytes(catalog),
                workflows=plans,
            )
        )
    return profiles


async def benchmark(cost_per_call: float = 0) -> dict[str, Any]:
    if not math.isfinite(cost_per_call) or cost_per_call < 0:
        raise ValueError("Expected a finite, nonnegative per-call cost.")
    results = []
    with (
        use_clock(FixedClock(instant=NOW)),
        tempfile.TemporaryDirectory() as directory,
        _fixture(Path(directory)) as client,
    ):
        server = build_server(client)
        async_client = AsyncOneFinanceClient(sync_client=client)
        calls = [
            getattr(client, name)
            for name in (
                "get_quotes",
                "get_infos",
                "get_price_history",
                "get_earnings",
                "get_next_earnings",
                "get_forward_estimates",
                "get_options_expirations",
                "get_ratios",
                "get_financials",
            )
        ]
        for case, (method, argv, params, _, _) in _CASES.items():
            for surface in _SURFACES:
                for mock in calls:
                    mock.reset_mock()
                start = perf_counter()
                payload: Any = None
                failure = None
                try:
                    if surface == "cli":
                        with patch("onefinance.cli.app._make_client", return_value=client):
                            result = CliRunner().invoke(app, [*argv, "--format", "json"])
                        if result.exit_code:
                            raise RuntimeError("CLI failure")
                        payload = json.loads(result.stdout)
                    elif surface == "mcp":
                        output = await server.call_tool(method, params)
                        payload = getattr(output, "structured_content", None)
                    else:
                        raw = (
                            await getattr(async_client, method)(**params)
                            if surface == "async"
                            else getattr(client, method)(**params)
                        )
                        payload = (
                            [r.model_dump(mode="json") for r in raw]
                            if isinstance(raw, list)
                            else raw.model_dump(mode="json")
                        )
                    if payload is None:
                        failure = "empty_result"
                except Exception as exc:
                    failure = type(exc).__name__
                elapsed = (perf_counter() - start) * 1000
                data = (
                    payload.get("data")
                    if isinstance(payload, dict) and surface in {"cli", "mcp"}
                    else payload
                )
                quality = score(case, data)
                count = sum(m.call_count for m in calls)
                size = _bytes(payload)
                results.append(
                    dict(
                        case=case,
                        surface=surface,
                        completed=not failure and not any(quality.values()),
                        **quality,
                        error=failure,
                        client_calls=count,
                        latency_ms=round(elapsed, 3),
                        response_bytes=size,
                        modeled_cost_usd=count * cost_per_call,
                    )
                )
        profiles = await _profiles(client, calls)
    completed = sum(r["completed"] for r in results)
    return dict(
        fixture_version=2,
        mcp_profiles=profiles,
        workflows_correct=all(w["correct"] for p in profiles for w in p["workflows"]),
        offline=True,
        cost_per_client_call_usd=cost_per_call,
        completed=completed,
        attempts=len(results),
        cost_per_completed_analysis_usd=sum(r["modeled_cost_usd"] for r in results) / completed
        if completed
        else None,
        results=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cost-per-call", type=float, default=0.0, help="Modeled USD per fixture endpoint call."
    )
    report = asyncio.run(benchmark(parser.parse_args().cost_per_call))
    print(json.dumps(report, indent=2))
    raise SystemExit(
        int(report["completed"] != report["attempts"] or not report["workflows_correct"])
    )
