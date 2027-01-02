"""MCP grouping and command mapping completeness (audit #8)."""

from __future__ import annotations

import asyncio
import inspect

import pytest

from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app
from onefinance.core.catalog import CATEGORIES, COMMAND_CATALOG, TOOL_ALIASES, TOOL_CATEGORIES
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.mcp_server import build_server


def _tools(**kwargs: object) -> set[str]:
    return {t.name for t in asyncio.run(build_server(**kwargs).list_tools())}  # type: ignore[arg-type]


def test_every_command_mapped_with_category() -> None:
    manifest = build_capabilities(app)
    commands = manifest["commands"]
    assert manifest["categories"] == list(CATEGORIES)
    assert len(commands) == 139
    tools = _tools()
    for command in commands:
        assert command["category"] in CATEGORIES, command["name"]
        assert "python_method" in command and "mcp_tool" in command, command["name"]
        if command["python_method"] is None:
            assert command["python_method_reason"], command["name"]
        else:
            assert hasattr(OneFinanceClient, command["python_method"]), command["name"]
        if command["mcp_tool"] is None:
            assert command["mcp_tool_reason"], command["name"]
        else:
            assert command["mcp_tool"] in tools, command["name"]
    assert {c["name"] for c in commands} == set(COMMAND_CATALOG)
    compact = build_capabilities(app, compact=True)["commands"]
    assert all(c["category"] in CATEGORIES for c in compact)


def test_all_get_methods_have_mcp_tools_and_aliases() -> None:
    tools = _tools()
    assert len(tools) == 136  # 128 before audit #8, plus 8 below (2 are aliases)
    get_methods = {
        name
        for name, fn in inspect.getmembers(OneFinanceClient, inspect.isfunction)
        if name.startswith("get_")
    }
    assert get_methods <= tools
    for alias, canonical in TOOL_ALIASES.items():
        assert alias in tools and canonical in tools
    assert set(TOOL_CATEGORIES) == tools


def test_group_loading_registers_only_that_category() -> None:
    technicals = _tools(groups=["technicals"])
    assert technicals == {n for n, c in TOOL_CATEGORIES.items() if c == "technicals"}
    assert 0 < len(technicals) < 136
    both = _tools(groups=["technicals", "options"])
    assert technicals < both
    assert _tools(groups=["admin"]) == {"check_providers"}
    # Default stays the full catalog; research profile still applies.
    assert len(_tools()) == 136
    assert _tools(profile="research", groups=["technicals"]) <= technicals
    with pytest.raises(InvalidArgumentError):
        build_server(groups=["nope"])
    with pytest.raises(InvalidArgumentError):
        build_server(groups=[])
