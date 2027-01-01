"""Immutable, versioned inputs for offline peer comparisons."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.research import ResearchBatch

VERSION = "comps/1"


class ComparisonInputs(FinanceModel):
    pack: ResearchBatch
    selection: Literal["suggested", "supplied"]
    selection_source: str | None
    selection_fetched_at: datetime | None
    omitted_peers: list[str]


class SourceAge(FinanceModel):
    source: str
    oldest_fetch: datetime
    age_seconds: float


class RunManifest(FinanceModel):
    calculation_version: str
    captured_at: datetime
    source_ages: tuple[SourceAge, ...]
    warnings: tuple[str, ...]
    inputs_json: str
    sha256: str = Field(min_length=64, max_length=64)


def _digest(body: str, stamp: datetime) -> str:
    return hashlib.sha256(f"{VERSION}\n{stamp.isoformat()}\n{body}".encode()).hexdigest()


def capture(inputs: ComparisonInputs, stamp: datetime | None = None) -> RunManifest:
    now = stamp or datetime.now(UTC)
    times: dict[str, datetime] = {}
    warnings = []

    def record(source: str | None, at: datetime | None) -> None:
        if source and at:
            times[source] = min(times.get(source, at), at)

    record(inputs.selection_source, inputs.selection_fetched_at)
    if inputs.omitted_peers:
        warnings.append("suggestions_truncated")
    pack = inputs.pack
    if pack.benchmark_error:
        warnings.append(f"benchmark/{pack.benchmark_error}")
    if pack.benchmark_return:
        record(pack.benchmark_return.source, pack.benchmark_return.fetched_at)
    for row in pack.rows:
        for item in (
            row.quote,
            row.profile,
            row.ratios,
            row.cashflow,
            row.performance,
            *row.income,
        ):
            if item:
                record(item.source, item.fetched_at)
        record(row.ev.balance_source, row.ev.balance_fetched_at)
        warnings.extend(f"{row.symbol}/{part}/{code}" for part, code in row.errors.items())
        warnings.extend(f"{row.symbol}/{code}" for code in (*row.ev.warnings, *row.ev.exclusions))
        warnings.extend(f"{row.symbol}/missing/{key}" for key in row.ev.missing)
    ages = tuple(
        SourceAge(source=s, oldest_fetch=t, age_seconds=max(0, (now - t).total_seconds()))
        for s, t in sorted(times.items())
    )
    body = inputs.model_dump_json()
    return RunManifest(
        calculation_version=VERSION,
        captured_at=now,
        source_ages=ages,
        warnings=tuple(warnings),
        inputs_json=body,
        sha256=_digest(body, now),
    )


def restore(data: RunManifest | dict[str, Any]) -> tuple[ComparisonInputs, RunManifest]:
    try:
        manifest = RunManifest.model_validate(data)
        if manifest.calculation_version != VERSION:
            raise InvalidArgumentError("Unsupported comparison calculation version.")
        if _digest(manifest.inputs_json, manifest.captured_at) != manifest.sha256:
            raise InvalidArgumentError("Comparison manifest checksum mismatch.")
        inputs = ComparisonInputs.model_validate_json(manifest.inputs_json)
        names = [row.symbol for row in inputs.pack.rows]
        if len(names) < 2 or len(set(names)) != len(names) or manifest.captured_at.tzinfo is None:
            raise ValueError
        if capture(inputs, manifest.captured_at) != manifest:
            raise InvalidArgumentError("Comparison manifest metadata mismatch.")
        return inputs, manifest
    except (ValueError, TypeError, OverflowError) as exc:
        raise InvalidArgumentError("Invalid comparison manifest.") from exc
