"""Inputs packets: discoverable schemas and loud typos (audit #4)."""

from __future__ import annotations

import asyncio
import inspect

import pytest

from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.guidance import SavedReleaseGuidanceInput
from onefinance.core.input_schemas import (
    COMMAND_INPUT_METHODS,
    INPUT_MODELS,
    input_json_schema,
    input_model,
    parse_inputs,
)
from onefinance.core.risk import RiskInput


def test_registry_covers_every_inputs_method() -> None:
    with_inputs = {
        name
        for name, fn in inspect.getmembers(OneFinanceClient, inspect.isfunction)
        if name.startswith("get_") and "inputs" in inspect.signature(fn).parameters
    }
    assert with_inputs == set(INPUT_MODELS)
    assert len(INPUT_MODELS) == 36
    assert set(COMMAND_INPUT_METHODS.values()) == set(INPUT_MODELS)


def test_every_inputs_model_forbids_unknown_keys() -> None:
    for method in INPUT_MODELS:
        model = input_model(method)
        assert model.model_config.get("extra") == "forbid", method
    # The one documented exception: a saved release-guidance envelope may
    # carry schema_version/metadata alongside command/data.
    assert SavedReleaseGuidanceInput.model_config.get("extra") == "allow"


def test_typo_names_the_unknown_key() -> None:
    with pytest.raises(InvalidArgumentError) as caught:
        parse_inputs(RiskInput, {"currency": "USD", "positons": []})
    assert caught.value.code == "INVALID_ARGUMENT"
    assert "positons" in caught.value.message
    assert caught.value.message.startswith("Unknown inputs key(s): positons")


def test_capabilities_schema_for_all_inputs_commands() -> None:
    commands = {c["name"]: c for c in build_capabilities(app)["commands"]}
    for command, method in COMMAND_INPUT_METHODS.items():
        entry = commands[command]
        assert entry["input_schema"] == input_json_schema(method), command
        assert entry["python_method"] == method
        assert entry["mcp_tool"] == method
    # The three packets that had no schema before audit #4.
    for command in ("risk", "earnings-review", "guidance"):
        assert commands[command]["input_schema"], command
    # Consensus inputs are a list of rows; the schema says so.
    assert commands["consensus-sources"]["input_schema"]["type"] == "array"
    # Compact discovery stays small: no schemas.
    compact = build_capabilities(app, compact=True)["commands"]
    assert all("input_schema" not in c for c in compact)


def test_mcp_inputs_are_typed_and_forbid_unknown_keys() -> None:
    from onefinance.mcp_server import build_server

    tools = {t.name: t for t in asyncio.run(build_server().list_tools())}
    for method in INPUT_MODELS:
        schema = tools[method].input_schema
        inputs_schema = schema["properties"]["inputs"]
        text = str(inputs_schema)
        assert "additionalProperties': True" not in text, method
    risk = tools["get_risk_scenarios"].input_schema
    assert risk["$defs"]["RiskInput"]["additionalProperties"] is False
    assert "currency" in risk["$defs"]["RiskInput"]["properties"]
