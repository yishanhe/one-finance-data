"""Shared Typer options for data and operational commands."""

from typing import Any

import typer

from onefinance.core.errors import InvalidArgumentError

FORMATS = ("json", "table", "csv")


def _validate_format(value: str) -> str:
    value = value.lower()
    if value not in FORMATS:
        raise InvalidArgumentError("Choose --format json, table or csv (or set OFCLIENT_OUTPUT).")
    return value


def output_option(*aliases: str) -> Any:
    # Validate during parsing, before a provider call, file write or watchlist update.
    return typer.Option(
        "json",
        "--format",
        *aliases,
        envvar="OFCLIENT_OUTPUT",
        callback=_validate_format,
        help="Output format: json, table, or csv. Default json (env: OFCLIENT_OUTPUT).",
    )


def no_cache_option() -> Any:
    return typer.Option(
        False,
        "--no-cache",
        envvar="OFCLIENT_NO_CACHE",
        help="Bypass cache read and fetch live. The result is still written to cache.",
    )


def fields_option() -> Any:
    return typer.Option(
        None,
        help="Comma-separated paths under data. Use * for all keys or a number to pick "
        "array items (e.g. events.-1). Applied after --summary.",
    )


def summary_option() -> Any:
    return typer.Option(
        False, "--summary", help="Keep key states and metrics. Omit detailed evidence and history."
    )
