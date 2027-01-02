"""Unit tests for the MCP server."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from typer.testing import CliRunner

from onefinance.cache.manager import _is_trading_day
from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import NotSupportedError
from onefinance.core.models import (
    CompanyInfo,
    FinancialRatios,
    IncomeStatement,
    InstitutionalHolder,
    PriceBar,
    Quote,
)
from onefinance.mcp_server import _keep_nearest, build_server
from onefinance.providers.base import BaseProvider

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class StubProvider(BaseProvider):
    name = "yfinance"

    def __init__(self) -> None:
        super().__init__()
        self.quote_calls = 0

    def is_rate_limited(self, response: object) -> bool:
        return False

    def cooldown_for(self, response: object) -> float:
        return 0.0

    def get_quote(self, symbol: str) -> Quote:
        self.quote_calls += 1
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=150.0,
            change_pct=0.5,
            volume=5000,
            source="yfinance",
            fetched_at=NOW,
        )

    def get_info(self, symbol: str) -> CompanyInfo:
        raise NotSupportedError(self.name, "info")

    def get_price_history(
        self, symbol: str, start: date, end: date, interval: str = "1d"
    ) -> list[PriceBar]:
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        return [
            PriceBar(
                symbol=symbol,
                date=d,
                open=10.0,
                high=11.0,
                low=9.0,
                close=10.0,
                adj_close=9.5,
                volume=100,
                source="yfinance",
                fetched_at=NOW,
            )
            for d in days
            if _is_trading_day(d)
        ]

    def _holder(self, symbol: str, name: str) -> list[InstitutionalHolder]:
        return [
            InstitutionalHolder(
                symbol=symbol, holder_name=name, shares=1, source="yfinance", fetched_at=NOW
            )
        ]

    def get_institutional_holders(self, symbol: str) -> list[InstitutionalHolder]:
        return self._holder(symbol, "Institution")

    def get_mutual_fund_holders(self, symbol: str) -> list[InstitutionalHolder]:
        return self._holder(symbol, "Fund")


@pytest.fixture
def provider() -> StubProvider:
    return StubProvider()


@pytest.fixture
def server(tmp_path: Path, provider: StubProvider) -> Generator[MCPServer]:
    client = OneFinanceClient(
        providers=[provider],
        fallback_order=["yfinance"],
        cache_dir=tmp_path / "cache",
        audit_log_path=tmp_path / "audit.jsonl",
    )
    yield build_server(client)
    client.close()


@pytest.mark.asyncio
async def test_tools_are_read_only(server: MCPServer) -> None:
    tools = await server.list_tools()
    names = {tool.name for tool in tools}
    assert {"get_quote", "get_price_history", "search_symbols", "check_providers"} <= names
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True


@pytest.mark.asyncio
async def test_quote_envelope_carries_provenance(server: MCPServer, provider: StubProvider) -> None:
    result = await server.call_tool("get_quote", {"symbol": "AAPL"})
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope is not None
    assert envelope["status"] == "success"
    assert envelope["data"]["price"] == 150.0
    assert envelope["data"]["price_age_seconds"] > 0
    meta = envelope["metadata"]
    assert meta["sources"] == ["yfinance"]
    assert meta["fetched_at"] == NOW.isoformat()
    assert meta["age_seconds"] > 0
    assert meta["cache_hit"] is False

    again = await server.call_tool("get_quote", {"symbol": "AAPL"})
    assert isinstance(again, CallToolResult)
    assert again.structured_content is not None
    assert again.structured_content["metadata"]["cache_hit"] is True
    assert provider.quote_calls == 1


@pytest.mark.asyncio
async def test_finance_error_becomes_tool_error_with_code(server: MCPServer) -> None:
    with pytest.raises(ToolError) as excinfo:
        await server.call_tool("get_company_info", {"symbol": "AAPL"})
    message = str(excinfo.value)
    error = json.loads(message[message.index("{") :])
    assert error["code"] == "ALL_PROVIDERS_FAILED"
    assert error["retry_safe"] is False


def test_keep_nearest_trims_rows_around_center() -> None:
    rows = [{"strike": float(k)} for k in range(100, 201, 10)]
    envelope = {"data": {"strikes": rows}, "metadata": {}}
    result = _keep_nearest(envelope, "strikes", 152.0, 3)
    assert [row["strike"] for row in result["data"]["strikes"]] == [140.0, 150.0, 160.0]
    assert result["metadata"]["strikes_omitted"] == 8


@pytest.mark.asyncio
async def test_new_analytics_tools_are_listed(server: MCPServer) -> None:
    names = {tool.name for tool in await server.list_tools()}
    assert {
        "get_gex",
        "get_max_pain",
        "get_iv_rank",
        "get_market_sentiment",
        "get_fund_holdings",
        "get_peers",
        "screen_stocks",
        "get_sector_overview",
        "get_industry_overview",
        "get_economic_calendar",
        "get_treasury_rates",
        "get_corporate_actions",
        "get_dcf",
        "get_ipo_calendar",
        "get_splits_calendar",
    } <= names


@pytest.mark.asyncio
@pytest.mark.parametrize(("mutual_funds", "holder"), [(False, "Institution"), (True, "Fund")])
async def test_holders_tool_selects_holder_kind(
    server: MCPServer, mutual_funds: bool, holder: str
) -> None:
    result = await server.call_tool(
        "get_institutional_holders", {"symbol": "AAPL", "mutual_funds": mutual_funds}
    )
    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    assert result.structured_content["data"][0]["holder_name"] == holder


@pytest.mark.asyncio
async def test_daily_price_history_carries_annotations(server: MCPServer) -> None:
    # 2025-12-29..31 are NYSE sessions; NOW (2026-01-01) is after all of them closed.
    result = await server.call_tool(
        "get_price_history",
        {"symbol": "AAPL", "start": "2025-12-29", "end": "2025-12-31", "adjusted": True},
    )
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope is not None
    rows = envelope["data"]
    assert [r["close"] for r in rows] == [9.5, 9.5, 9.5]
    assert {(r["missing_before"], r["stale"], r["close_basis"]) for r in rows} == {
        (0, False, "adj_close")
    }
    meta = envelope["metadata"]
    assert (meta["data_quality"], meta["stale"], meta["rows"]) == ("complete", False, 3)


@pytest.mark.asyncio
async def test_patterns_tool_returns_replay(server: MCPServer) -> None:
    result = await server.call_tool(
        "get_patterns",
        {
            "symbol": "AAPL",
            "include": "tight-closes",
            "as_of": "2024-01-05",
            "within": 3,
            "stats": True,
        },
    )
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope is not None
    assert envelope["command"] == "patterns"
    hit = envelope["data"]["patterns"]["tight-closes"]
    assert hit["matched_on"] == "2024-01-05"
    assert hit["stats"]["runs"] == 1


@pytest.mark.asyncio
async def test_stage_tool_and_pattern_stage_filter(server: MCPServer) -> None:
    args = {"symbol": "SPY", "as_of": "2025-12-31"}
    result = await server.call_tool("get_stage", args)
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope is not None and envelope["command"] == "stage"
    assert envelope["data"]["as_of"] == "2025-12-26"
    stage = envelope["data"]["stage"] or 0
    scan = await server.call_tool(
        "get_patterns",
        {**args, "stage": stage, "include": "tight-closes", "within": 5, "stats": True},
    )
    assert isinstance(scan, CallToolResult)
    payload = scan.structured_content
    assert payload is not None and payload["metadata"]["stage_matched"]
    stats = payload["data"]["patterns"]["tight-closes"]["stats"]
    assert stats["horizons"]["1"]["relative"]["mean_excess_return_pp"] == 0


@pytest.mark.asyncio
async def test_explain_tool_adds_checks(server: MCPServer) -> None:
    args = {"symbol": "SPY", "as_of": "2025-12-31", "explain": True}
    result = await server.call_tool("get_structure", args)
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope is not None and envelope["metadata"]["explain"] is True
    exp = envelope["data"]["explanation"]
    assert exp["summary"].startswith("Trend template") and exp["checks"]
    plain = await server.call_tool("get_structure", {"symbol": "SPY", "as_of": "2025-12-31"})
    assert isinstance(plain, CallToolResult) and plain.structured_content is not None
    assert "explanation" not in plain.structured_content["data"]

    vcp_res = await server.call_tool("get_vcp", args)
    assert isinstance(vcp_res, CallToolResult)
    vcp_env = vcp_res.structured_content
    assert vcp_env is not None and vcp_env["metadata"]["explain"] is True
    assert vcp_env["data"]["explanation"]["coverage"] == "rules"


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["structure", "ftd", "vcp"])
async def test_technical_envelopes(server: MCPServer, command: str) -> None:
    args: dict[str, object] = dict(symbol="SPY", as_of="2025-12-31")
    if command == "ftd":
        args.update(first_day=5, last_day=9)
    else:
        args["pivot_width"] = 4
    result = await server.call_tool("get_" + command, args)
    assert isinstance(result, CallToolResult)
    envelope = result.structured_content
    assert envelope and envelope["command"] == command
    assert envelope["data"]["as_of"] == "2025-12-31"
    params = envelope["data"]["params"]
    if command == "ftd":
        assert (params["first_day"], params["last_day"]) == (5, 9)
    else:
        assert params["pivot_width"] == 4


@pytest.mark.asyncio
async def test_technical_tool_defaults_match_client_and_cli(server: MCPServer) -> None:
    import inspect

    from onefinance.cli._capabilities import build_capabilities
    from onefinance.cli.app import app

    tools = {tool.name: tool for tool in await server.list_tools()}
    for command in build_capabilities(app)["commands"]:
        if not command["mcp_tool"] or not command["python_method"]:
            continue
        params = inspect.signature(getattr(OneFinanceClient, command["python_method"])).parameters
        schema = tools[command["mcp_tool"]].input_schema
        properties = schema["properties"]
        if set(properties) != set(params) - {"self"}:
            # Subset/renamed MCP signatures are deliberate; only exact
            # mirrors get the default-for-default comparison.
            continue
        cli = {a["name"].removeprefix("--").replace("-", "_"): a for a in command["arguments"]}
        for key, param in params.items():
            if key == "self":
                continue
            if param.default == inspect.Parameter.empty:
                assert key in schema["required"]
                continue
            option = {"with_vcp": "vcp", "inputs": "input"}.get(key, key)
            if option not in cli:
                option = key
            if option in cli:
                assert cli[option].get("default") == param.default, (command["name"], key)
            assert properties[key].get("default") == param.default, (command["name"], key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command", ["rank", "breadth", "rotation", "regime", "matrix", "profile", "frames"]
)
async def test_technical_views_share_data(
    command: str, tmp_path: Path, provider: StubProvider
) -> None:
    from unittest.mock import patch

    from pydantic_core import to_jsonable_python
    from typer.testing import CliRunner

    from onefinance import AsyncOneFinanceClient
    from onefinance.cli.app import app

    cutoff = "2025-12-31"
    args: dict[str, object] = {"as_of": cutoff}
    if command in ("profile", "frames"):
        args["symbol"] = "QQQ"
    else:
        args["symbols"] = ["QQQ"]
    name = "get_" + command
    with OneFinanceClient(
        providers=[provider], fallback_order=["yfinance"], cache_dir=tmp_path / "cache", audit=False
    ) as client:
        expected = to_jsonable_python(getattr(client, name)(**args)["data"])
        async_client = AsyncOneFinanceClient(sync_client=client)
        result = await getattr(async_client, name)(**args)
        assert to_jsonable_python(result["data"]) == expected
        tool_result = await build_server(client).call_tool(name, args)
        assert isinstance(tool_result, CallToolResult)
        envelope = tool_result.structured_content
        assert envelope and envelope["data"] == expected
        with patch("onefinance.cli.app._make_client", return_value=client):
            response = CliRunner().invoke(app, [command, "QQQ", "--as-of", cutoff])
            assert json.loads(response.stdout)["data"] == expected


@pytest.mark.asyncio
async def test_financial_quality_matches_cli() -> None:
    with patch("onefinance.cli.app._make_client") as factory:
        client = factory.return_value
        client.get_financials.return_value = [
            IncomeStatement(
                symbol="TEST",
                period="2025-FY",
                fiscal_date=date(2025, 12, 31),
                revenue=120,
                cost_of_revenue=80,
                gross_profit=None,
                operating_income=None,
                net_income=None,
                eps_basic=None,
                eps_diluted=None,
                currency="USD",
                source="edgar",
                fetched_at=NOW,
            )
        ]
        client.get_ratios.return_value = [
            FinancialRatios(
                symbol="TEST",
                period="current",
                enterprise_value=1_100_000_000,
                raw_values={"enterprise_value": 1100},
                source_fields={"enterprise_value": "enterpriseValue"},
                source="finnhub",
                fetched_at=NOW,
            )
        ]
        server = build_server(client)
        for command, fields in [
            (
                "financials",
                ("data_quality", "quality_issues", "missing_fields", "derived_candidates"),
            ),
            ("ratios", ("requested_period", "metrics")),
        ]:
            cli = CliRunner().invoke(app, [command, "TEST", "--period", "quarterly"])
            assert cli.exit_code == 0, cli.output
            expected = json.loads(cli.output)
            result = await server.call_tool(
                "get_" + command, {"symbol": "TEST", "period": "quarterly"}
            )
            assert isinstance(result, CallToolResult)
            actual = result.structured_content
            assert actual is not None
            assert actual["data"] == expected["data"]
            for field in fields:
                assert actual["metadata"][field] == expected["metadata"][field]
            if command == "financials":
                assert actual["metadata"]["derived_candidates"][0]["value"] == 40
            else:
                ev = actual["metadata"]["metrics"]["enterprise_value"]
                assert ev["unit"] == "currency" and ev["source_unit"] == "millions"


@pytest.mark.asyncio
async def test_mcp_statement_citations_are_opt_in(tmp_path: Path) -> None:
    from onefinance.providers.edgar import SecEdgarProvider
    from tests.unit.test_edgar_provider import _fake_get

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=_fake_get),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        server = build_server(client)
        for show in (False, True):
            result = await server.call_tool("get_financials", {"symbol": "AAPL", "citations": show})
            assert isinstance(result, CallToolResult) and result.structured_content is not None
            row = result.structured_content["data"][0]
            if show:
                assert row["citations"]["revenue"]["tag"] == "us-gaap:Revenues"
            else:
                assert "citations" not in row


@pytest.mark.asyncio
async def test_mcp_statement_vintages(tmp_path: Path) -> None:
    from onefinance.providers.edgar import SecEdgarProvider
    from tests.unit.test_edgar_provider import _versions

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=_versions),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        result = await build_server(client).call_tool(
            "get_financials", {"symbol": "AAPL", "as_of": "2024-11-03", "vintages": True}
        )
        assert isinstance(result, CallToolResult) and result.structured_content
        data = result.structured_content
        assert data["metadata"]["as_of"] == "2024-11-01"
        row = data["data"][0]
        assert row["revenue"] == 100
        assert row["vintages"]["revenue"] == [row["citations"]["revenue"]]


@pytest.mark.asyncio
async def test_mcp_ltm_cashflow(tmp_path: Path) -> None:
    from onefinance.providers.edgar import SecEdgarProvider
    from tests.unit.test_edgar_provider import _TICKERS, _cumulative_facts

    provider = SecEdgarProvider()
    facts = {"facts": {"us-gaap": _cumulative_facts()}}
    with (
        patch.object(provider, "_get_json", side_effect=[_TICKERS, facts, {}]),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        result = await build_server(client).call_tool(
            "get_financials", {"symbol": "AAPL", "period": "ltm", "statement": "cashflow"}
        )
        assert isinstance(result, CallToolResult) and result.structured_content
        row = result.structured_content["data"][0]
        assert row["free_cash_flow"] == 96
        assert row["ltm_coverage"]["operating_cash_flow"]["method"] == "four_quarters"
        assert "vintages" not in row and "citations" not in row


@pytest.mark.asyncio
async def test_bridge_cli_and_mcp() -> None:
    from unittest.mock import Mock

    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_valuation import PROFILE, QUOTE, RATIOS, SHEET

    client = Mock(spec=OneFinanceClient)
    client.providers.candidates.side_effect = lambda endpoint: ["fmp", "yfinance"]
    client.get_quote.return_value = QUOTE
    client.get_info.return_value = PROFILE
    client.get_financials.return_value = [SHEET]
    client.get_ratios.return_value = [RATIOS]
    client.get_enterprise_value.side_effect = lambda *args, **kwargs: (
        OneFinanceClient.get_enterprise_value(client, *args, **kwargs)
    )
    cli = invoke(client, ["ev", "abc", "--no-cache"])
    assert cli["data"]["enterprise_value"] == 1165
    assert cli["metadata"]["data_quality"] == "complete"
    response = await build_server(client).call_tool(
        "get_enterprise_value", {"symbol": "ABC", "no_cache": True}
    )
    assert isinstance(response, CallToolResult) and response.structured_content
    assert response.structured_content["data"] == cli["data"]


@pytest.mark.asyncio
async def test_research_cli_and_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        cli = invoke(client, ["research", "ABC,BAD", "--request-budget", "2"])
        response = await build_server(client).call_tool(
            "get_research", {"symbols": ["ABC", "BAD"], "request_budget": 2}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert response.structured_content["data"] == cli["data"]
        assert response.structured_content["metadata"]["data_quality"] == "partial"


@pytest.mark.asyncio
async def test_comps_cli_and_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        cli = invoke(client, ["comps", "ABC", "--peers", "DEF"])
        response = await build_server(client).call_tool(
            "get_comps", {"symbol": "ABC", "peers": ["DEF"]}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert response.structured_content["data"] == cli["data"]


@pytest.mark.asyncio
async def test_statement_check_cli_and_mcp(tmp_path: Path) -> None:
    from unittest.mock import Mock

    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client
    from tests.unit.test_valuation import SHEET

    with research_client(tmp_path) as client:
        rows = [[SHEET.model_copy(update={"source": "edgar"})], [SHEET]]
        client.get_financials = Mock(side_effect=rows * 2)  # type: ignore[method-assign]
        cli = invoke(
            client, ["statement-check", "ABC", "--statement", "balance", "--secondary", "fmp"]
        )
        response = await build_server(client).call_tool(
            "get_statement_check", {"symbol": "ABC", "statement": "balance", "secondary": "fmp"}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert response.structured_content["data"] == cli["data"]
        assert response.structured_content["metadata"]["compared"] > 0


@pytest.mark.asyncio
async def test_identity_cli_and_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_identity import identity_client

    with identity_client(tmp_path) as client:
        cli = invoke(client, ["identity", "ABC"])
        response = await build_server(client).call_tool("get_identity", {"symbols": ["ABC"]})
        assert isinstance(response, CallToolResult) and response.structured_content
        assert response.structured_content["data"] == cli["data"]


@pytest.mark.asyncio
async def test_replay_comps_offline(tmp_path: Path) -> None:
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        server = build_server(client)
        run = await server.call_tool(
            "get_comps", {"symbol": "ABC", "peers": ["XYZ"], "manifest": True}
        )
        assert isinstance(run, CallToolResult) and run.structured_content
        data = run.structured_content["data"]
        replay = await server.call_tool("replay_comps", {"manifest": data["manifest"]})
        assert isinstance(replay, CallToolResult) and replay.structured_content
        assert replay.structured_content["data"] == data
        assert replay.structured_content["metadata"]["offline"]


@pytest.mark.asyncio
async def test_compact_statement_page_and_evidence(tmp_path: Path) -> None:
    from unittest.mock import Mock

    from tests.unit.test_comps import row_fixture
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        client.get_financials = Mock(return_value=row_fixture().income)  # type: ignore[method-assign]
        server = build_server(client)
        args = {"symbol": "ABC", "metrics": ["revenue"], "limit": 1}
        page = await server.call_tool("get_financials", args)
        assert isinstance(page, CallToolResult) and page.structured_content
        output = page.structured_content
        assert output["metadata"]["total_rows"] == 2 and output["metadata"]["next_offset"] == 1
        first = output["data"][0]
        assert first["revenue"] == 500 and "net_income" not in first and "citations" not in first
        second = await server.call_tool("get_financials", {**args, "offset": 1, "citations": True})
        assert isinstance(second, CallToolResult) and second.structured_content
        assert second.structured_content["metadata"]["next_offset"] is None
        assert list(second.structured_content["data"][0]["citations"]) == ["revenue"]
        drill = {"symbol": "ABC", "evidence_id": first["evidence_id"]}
        full = await server.call_tool("get_financials", drill)
        assert isinstance(full, CallToolResult) and full.structured_content
        assert full.structured_content["data"][0]["citations"]["net_income"]["raw_value"] == 40
        client.get_financials.return_value = row_fixture().income[1:]
        for bad in (drill, {**args, "offset": -1}, {**args, "metrics": ["unknown"]}):
            with pytest.raises(ToolError, match="INVALID_ARGUMENT"):
                await server.call_tool("get_financials", bad)


@pytest.mark.asyncio
async def test_compact_comps_keep_exclusions_and_failures(tmp_path: Path) -> None:
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        server = build_server(client)
        args = {"symbol": "ABC", "peers": ["BAD"]}
        page = await server.call_tool(
            "get_comps", {**args, "metrics": ["excess_return_pp"], "limit": 1}
        )
        assert isinstance(page, CallToolResult) and page.structured_content
        out = page.structured_content
        assert out["metadata"]["errors_by_symbol"]["BAD"]["quote"] == "DATA_NOT_FOUND"
        assert out["metadata"]["next_offset"] == 1
        assert list(out["data"]["statistics"]) == ["excess_return_pp"]
        row = out["data"]["rows"][0]
        assert "pe_ratio" in row["exclusions"]
        assert list(row["metrics"]) == ["excess_return_pp"]
        full = await server.call_tool("get_comps", {**args, "evidence_id": row["evidence_id"]})
        assert isinstance(full, CallToolResult) and full.structured_content
        assert full.structured_content["data"]["rows"][0]["symbol"] == "ABC"


@pytest.mark.asyncio
async def test_documented_agent_workflows(server: MCPServer) -> None:
    import re

    path = Path(__file__).resolve().parents[2] / "docs" / "agent-workflows.md"
    examples = re.findall(r"```json\n(.*?)\n```", path.read_text(), re.S)
    assert len(examples) == 3
    tools = {tool.name: tool for tool in await server.list_tools()}
    compact = {t.name: t for t in await build_server(profile="research").list_tools()}
    assert compact.keys() < tools.keys()
    assert {
        "get_financials",
        "get_earnings_review",
        "get_trends",
        "get_sec_filing_section",
        "get_exhibits",
        "get_guidance",
        "replay_comps",
    } <= compact.keys()
    for name, spec in compact.items():
        assert spec == tools[name]
    for block in examples:
        calls = json.loads(block)
        assert calls
        for call in calls:
            tool = compact[call["tool"]]
            schema = tool.input_schema
            assert (
                set(schema.get("required", []))
                <= set(call["arguments"])
                <= set(schema["properties"])
            )
            assert tool.annotations and tool.annotations.read_only_hint


@pytest.mark.asyncio
async def test_shares_cli_and_mcp(tmp_path: Path) -> None:
    from unittest.mock import Mock

    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_comps import row_fixture
    from tests.unit.test_research import research_client
    from tests.unit.test_valuation import SHEET

    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [row_fixture().income, [SHEET]] * 2
        client.get_corporate_actions = Mock(return_value=[])  # type: ignore[method-assign]
        cli = invoke(client, ["shares", "ABC", "--limit", "1"])
        response = await build_server(client).call_tool(
            "get_share_bridge", {"symbol": "ABC", "limit": 1}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert response.structured_content["data"] == cli["data"]


@pytest.mark.asyncio
async def test_adjustments_cli_mcp(tmp_path: Path) -> None:
    from unittest.mock import Mock

    from tests.unit.test_adjustments import disclosure
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_comps import row_fixture
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [row_fixture().income, []] * 2
        path = tmp_path / "adjustments.json"
        path.write_text(json.dumps([disclosure()]))
        result = invoke(client, ["adjustments", "ABC", "--disclosures", str(path)])
        response = await build_server(client).call_tool(
            "get_adjustments", {"symbol": "ABC", "disclosures": [disclosure()]}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]
        assert result["data"]["periods"][0]["issuer"]["ebitda"]["status"] == "reconciled"


@pytest.mark.asyncio
async def test_trends_cli_mcp(tmp_path: Path) -> None:
    from unittest.mock import Mock

    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client
    from tests.unit.test_trends import income

    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [
            [income(2025, 120), income(2024, 100)],
            [],
            [],
            [],
            [],
            [],
        ] * 2
        result = invoke(client, ["trends", "ABC", "--limit", "1", "--quality", "--allocation"])
        response = await build_server(client).call_tool(
            "get_trends", {"symbol": "ABC", "limit": 1, "quality": True, "allocation": True}
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]
        assert result["data"]["periods"][0]["metrics"]["revenue_yoy"] == pytest.approx(0.2)
        assert "missing_latest_quarter" in result["data"]["quality"]["coverage"]
        assert result["data"]["allocation"][0]["metrics"]["buybacks"] is None


@pytest.mark.asyncio
async def test_dcf_model_cli_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_dcf_model import PARAMS
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        result = invoke(
            client,
            [
                "dcf-model",
                "ABC",
                "--base-fcf",
                "100",
                "--growth",
                "0.08",
                "--growth",
                "0.06",
                "--wacc",
                "0.1",
                "--terminal-growth",
                "0.02",
                "--net-debt",
                "50",
                "--shares",
                "10",
                "--price",
                "120",
            ],
        )
        response = await build_server(client).call_tool(
            "get_dcf_model", dict(symbol="ABC", **PARAMS)
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]
        assert len(result["data"]["projections"]) == 2


@pytest.mark.asyncio
async def test_ntm_input_cli_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_ntm import snapshot
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        path = tmp_path / "input.json"
        path.write_text(json.dumps({"data": snapshot()}))
        result = invoke(
            client, ["ntm", "ABC", "--last-reported", "2025-12-31", "--input", str(path)]
        )
        response = await build_server(client).call_tool(
            "get_ntm", dict(symbol="ABC", last_reported="2025-12-31", estimates=snapshot())
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]
        assert result["metadata"]["cache_status"] == "bypass"


@pytest.mark.asyncio
async def test_revisions_cli_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client
    from tests.unit.test_revisions import row

    with research_client(tmp_path) as client:
        current = [row("2027-04-01", 4)]
        before = [row("2027-03-25", 2)]
        file = tmp_path / "input.json"
        file.write_text(json.dumps(before))
        saved = invoke(
            client,
            ["revisions", "ABC", "--input", str(file), "--archive", str(tmp_path), "--record"],
        )
        file.write_text(json.dumps(current))
        result = invoke(
            client, ["revisions", "ABC", "--input", str(file), "--archive", str(tmp_path)]
        )
        response = await build_server(client).call_tool(
            "get_revisions",
            dict(symbol="ABC", estimates=current, history=[saved["data"]["snapshot"]]),
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]
        assert result["data"]["revisions"][0]["changes"]["7d"]["change_pct"] == 100


@pytest.mark.asyncio
async def test_guidance_cli_mcp(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_guidance import packet
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as client:
        path = tmp_path / "guidance.json"
        path.write_text(json.dumps(packet()))
        result = invoke(client, ["guidance", "ABC", "--input", str(path)])
        response = await build_server(client).call_tool(
            "get_guidance", dict(symbol="ABC", inputs=packet())
        )
        assert isinstance(response, CallToolResult) and response.structured_content
        assert result["data"] == response.structured_content["data"]


def test_profile_selection_and_invalid_profile(tmp_path: Path) -> None:
    from tests.unit.test_research import research_client

    with (
        research_client(tmp_path) as c,
        patch("onefinance.cli.app._make_client", return_value=c),
        patch("onefinance.mcp_server.build_server") as build,
    ):
        for profile in ("full", "research"):
            args = [] if profile == "full" else ["--profile", profile]
            response = CliRunner().invoke(app, ["mcp", *args])
            assert response.exit_code == 0, response.output
            build.assert_called_with(c, profile=profile, groups=None)
        error = CliRunner().invoke(app, ["mcp", "--profile", "invalid"])
        assert error.exit_code and json.loads(error.output)["error"]["code"] == "INVALID_ARGUMENT"
        assert build.call_count == 2


@pytest.mark.asyncio
async def test_reuse_comparison_batch_on_page_and_replay(tmp_path: Path) -> None:
    from tests.unit.test_cli_cache_metadata import invoke
    from tests.unit.test_research import research_client

    with research_client(tmp_path) as c:
        server = build_server(c, profile="research")
        cmd = ["comps", "ABC", "--peers", "DEF", "--include-research", "--manifest"]
        cli = invoke(c, cmd)["data"]
        batch = cli["research"]
        assert batch["requests_used"] == cli["requests_used"] and len(batch["rows"]) == 2
        path = tmp_path / "comparison.json"
        path.write_text(json.dumps(cli))
        offline = invoke(c, ["comps-replay", str(path), "--include-research"])
        assert offline["data"]["research"] == batch and offline["metadata"]["offline"]
        params = dict(symbol="ABC", peers=["DEF"], include_research=True)
        full = await server.call_tool("get_comps", params)
        assert isinstance(full, CallToolResult) and full.structured_content
        assert full.structured_content["data"]["research"] == batch
        page = await server.call_tool("get_comps", {**params, "offset": 1, "limit": 1})
        assert isinstance(page, CallToolResult) and page.structured_content
        row = page.structured_content["data"]["rows"][0]
        assert row["symbol"] == "DEF"
        assert page.structured_content["data"]["research"]["rows"] == batch["rows"][1:]
        evidence = await server.call_tool(
            "get_comps", {**params, "evidence_id": row["evidence_id"]}
        )
        assert isinstance(evidence, CallToolResult) and evidence.structured_content
        assert evidence.structured_content["data"]["research"]["rows"] == batch["rows"][1:]
        replay = await server.call_tool(
            "replay_comps", dict(manifest=cli["manifest"], include_research=True)
        )
        assert isinstance(replay, CallToolResult) and replay.structured_content
        assert replay.structured_content["data"] == offline["data"]
