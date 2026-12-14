"""CLI output formatting — JSON/table/CSV rendering and envelope construction."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime
from typing import Any

from onefinance.audit._capture import current_metadata
from onefinance.core.errors import FinanceError


def make_envelope(command: str, data: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    """Build a standard success response envelope."""
    return {
        "schema_version": "1.0",
        "status": "success",
        "command": command,
        "data": data,
        "metadata": {**current_metadata(), **metadata},
    }


def make_error_envelope(command: str, error: FinanceError) -> dict[str, Any]:
    """Build a standard error response envelope."""
    return {
        "schema_version": "1.0",
        "status": "error",
        "command": command,
        "error": error.to_dict(),
        **({"metadata": meta} if (meta := current_metadata()) else {}),
    }


def make_batch_error(
    command: str, errors: dict[str, dict[str, Any]], summary: dict[str, Any]
) -> dict[str, Any]:
    """Keep every symbol's recovery information when a basket fails."""
    retry = [error for error in errors.values() if error["retry_safe"]]
    delays = [
        error["retry_after_seconds"] for error in retry if error["retry_after_seconds"] is not None
    ]
    return {
        "command": command,
        "schema_version": "1.0",
        "status": "error",
        "error": {
            "code": "ALL_PROVIDERS_FAILED",
            "message": "All symbols failed",
            "suggested_action": "Check each symbol's error before retrying.",
            "retry_safe": bool(retry),
            "retry_after_seconds": min(delays, default=None),
            "by_symbol": errors,
        },
        "metadata": summary,
    }


def make_dry_run_envelope(command: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Build a dry-run response envelope."""
    return {
        "status": "dry_run",
        "command": command,
        "plan": plan,
    }


def print_json(envelope: dict[str, Any]) -> None:
    """Pretty-print an envelope as JSON to stdout."""
    print(json.dumps(envelope, indent=2, default=_json_default))


def print_table(data: list[dict[str, Any]], command: str) -> None:
    """Print data as a Rich table; falls back to JSON if Rich is unavailable."""
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        print_json({"data": data})
        return

    if not data:
        Console().print("[yellow]No data[/yellow]")
        return

    console = Console()
    table = Table(show_header=True, header_style="bold cyan")
    columns = list(data[0].keys())
    for col in columns:
        table.add_column(col)
    for row in data:
        table.add_row(*[str(row.get(col, "")) for col in columns])
    console.print(table)


def print_csv(data: list[dict[str, Any]]) -> None:
    """Print data as CSV to stdout."""
    if not data:
        return
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(data[0].keys()), lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)
    print(output.getvalue(), end="")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")
