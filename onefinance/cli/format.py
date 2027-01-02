"""CLI output formatting — JSON/table/CSV rendering and envelope construction."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime
from typing import Any

from onefinance.audit._capture import current_metadata
from onefinance.core.errors import FinanceError
from onefinance.core.quality import Statement
from onefinance.core.status import EnvelopeStatus


def statement_records(rows: list[Statement], citations: bool) -> list[dict[str, Any]]:
    """Keep per-field citations in the cache and opt into their larger wire format."""
    result = []
    for row in rows:
        exclude = set()
        if not row.vintages:
            exclude.add("vintages")
            if not citations:
                exclude.add("citations")
        if row.prospectus_coverage is None:
            exclude.add("prospectus_coverage")
        if not row.ltm_coverage:
            exclude.add("ltm_coverage")
        if row.as_of is None:
            exclude.add("as_of")
        result.append(row.model_dump(mode="json", exclude=exclude))
    return result


def records(data: Any) -> list[dict[str, Any]]:
    """Serialized model rows in *data* that can carry ``source``/``fetched_at``.

    A composite row without its own ``source`` (e.g. a ticker snapshot) yields
    its nested model parts instead.
    """
    rows = data if isinstance(data, list) else [data]
    found: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _is_record(row):
            found.append(row)
        else:
            found.extend(v for v in row.values() if isinstance(v, dict) and _is_record(v))
    return found


def _is_record(row: dict[str, Any]) -> bool:
    return "source" in row or "fetched_at" in row


def provenance(data: Any) -> dict[str, Any]:
    """Freshness of serialized model rows: the oldest ``fetched_at`` and its age.

    Empty when no row carries ``fetched_at`` (derived or admin output).
    """
    fetched = [
        datetime.fromisoformat(row["fetched_at"])
        for row in records(data)
        if isinstance(row.get("fetched_at"), str)
    ]
    if not fetched:
        return {}
    oldest = min(fetched)
    return {
        "fetched_at": oldest.isoformat(),
        "age_seconds": round((datetime.now(UTC) - oldest).total_seconds(), 1),
    }


def make_envelope(command: str, data: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    """Build a standard success response envelope.

    ``metadata`` gains ``fetched_at``/``age_seconds`` (see :func:`provenance`)
    unless the caller already set them.
    """
    return {
        "schema_version": "1.0",
        "status": EnvelopeStatus.SUCCESS.value,
        "command": command,
        "data": data,
        "metadata": {**provenance(data), **current_metadata(), **metadata},
    }


def make_error_envelope(command: str, error: FinanceError) -> dict[str, Any]:
    """Build a standard error response envelope."""
    return {
        "schema_version": "1.0",
        "status": EnvelopeStatus.ERROR.value,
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
    effective = {error.get("effective_code") for error in errors.values()}
    return {
        "command": command,
        "schema_version": "1.0",
        "status": EnvelopeStatus.ERROR.value,
        "error": {
            "code": "ALL_PROVIDERS_FAILED",
            "effective_code": effective.pop() if len(effective) == 1 else "MIXED_FAILURES",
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
        "status": EnvelopeStatus.DRY_RUN.value,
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
    if len(data) == 1:
        # One record: a field/value table stays readable at any terminal width.
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("field")
        table.add_column("value")
        for key, value in data[0].items():
            table.add_row(key, str(value))
        console.print(table)
        return

    table = Table(show_header=True, header_style="bold cyan")
    columns = list(data[0].keys())
    for col in columns:
        table.add_column(col, overflow="fold" if command == "patterns list" else "ellipsis")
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
