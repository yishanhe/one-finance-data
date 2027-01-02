"""Immutable, versioned inputs for offline peer comparisons."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import Field, FiniteFloat

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.research import ResearchBatch, ResearchInputs, calculate_research

VERSION = "comps/2"


class ComparisonInputs(FinanceModel):
    pack: ResearchInputs
    selection: Literal["suggested", "supplied"]
    selection_source: str | None
    selection_fetched_at: datetime | None
    omitted_peers: list[str]


class SourceAge(FinanceModel):
    source: str
    oldest_fetch: datetime
    age_seconds: float


class Calculation(FinanceModel):
    """Input IDs are JSON pointers into inputs_json or other calculation IDs."""

    id: str
    value: FiniteFloat
    unit: str
    start: date | None = None
    end: date | None = None
    balance_date: date | None = None
    equity_at: datetime | None = None
    formula: str
    input_ids: tuple[str, ...]


def _calculations(pack: ResearchBatch) -> tuple[Calculation, ...]:
    results = []
    returns = {row.symbol: row.performance for row in pack.rows}
    returns[pack.benchmark] = pack.benchmark_return
    for symbol, perf in returns.items():
        if not perf:
            continue
        path = f"/pack/prices/{symbol}"
        results.append(
            Calculation(
                id=f"{symbol}.return_pct",
                value=perf.return_pct,
                unit="percent",
                start=perf.start,
                end=perf.end,
                formula="(last_adj_close / first_adj_close - 1) * 100",
                input_ids=(f"{path}/21/adj_close", f"{path}/0/adj_close"),
            )
        )
    for index, row in enumerate(pack.rows):
        if row.performance and row.excess_return_pp is not None:
            results.append(
                Calculation(
                    id=f"{row.symbol}.excess_return_pp",
                    value=row.excess_return_pp,
                    unit="percentage_points",
                    start=row.performance.start,
                    end=row.performance.end,
                    formula="return_pct - benchmark_return_pct",
                    input_ids=(f"{row.symbol}.return_pct", f"{pack.benchmark}.return_pct"),
                )
            )
        ev = row.ev
        if ev.enterprise_value is None or not ev.currency or not ev.debt_formula:
            continue
        path = f"/pack/rows/{index}"
        equity = "quote" if row.quote and row.quote.market_cap is not None else "profile"
        debt = ev.debt_formula.split(" + ")
        fields = [*debt, "preferred_equity", "minority_interest", "cash_and_equivalents"]
        results.append(
            Calculation(
                id=f"{row.symbol}.enterprise_value",
                value=ev.enterprise_value,
                unit=ev.currency,
                balance_date=ev.balance_date,
                equity_at=ev.equity_timestamp or ev.equity_fetched_at,
                formula=(
                    f"market_cap + {ev.debt_formula} + preferred_equity"
                    " + minority_interest - cash_and_equivalents"
                ),
                input_ids=(f"{path}/{equity}/market_cap", *(f"{path}/balance/{k}" for k in fields)),
            )
        )
    return tuple(results)


class RunManifest(FinanceModel):
    calculation_version: str
    captured_at: datetime
    source_ages: tuple[SourceAge, ...]
    warnings: tuple[str, ...]
    calculations: tuple[Calculation, ...]
    inputs_json: str
    sha256: str = Field(min_length=64, max_length=64)


def _digest(body: str, stamp: datetime) -> str:
    return hashlib.sha256(f"{VERSION}\n{stamp.isoformat()}\n{body}".encode()).hexdigest()


def capture(
    inputs: ComparisonInputs, pack: ResearchBatch, stamp: datetime | None = None
) -> RunManifest:
    now = stamp or datetime.now(UTC)
    times: dict[str, datetime] = {}
    warnings = []

    def record(source: str | None, at: datetime | None) -> None:
        if source and at:
            times[source] = min(times.get(source, at), at)

    record(inputs.selection_source, inputs.selection_fetched_at)
    if inputs.omitted_peers:
        warnings.append("suggestions_truncated")
    if pack.benchmark_error:
        warnings.append(f"benchmark/{pack.benchmark_error}")
    for bars in inputs.pack.prices.values():
        for bar in bars:
            record(bar.source, bar.fetched_at)
    for row in pack.rows:
        for item in (
            row.quote,
            row.profile,
            row.ratios,
            row.cashflow,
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
        calculations=_calculations(pack),
        inputs_json=body,
        sha256=_digest(body, now),
    )


def restore(
    data: RunManifest | dict[str, Any],
) -> tuple[ComparisonInputs, ResearchBatch, RunManifest]:
    try:
        if not isinstance(data, (dict, RunManifest)):
            raise InvalidArgumentError("Expected a manifest from comps --manifest.")
        version = (
            data.get("calculation_version") if isinstance(data, dict) else data.calculation_version
        )
        if version != VERSION:
            raise InvalidArgumentError(
                "Unsupported comparison calculation version. Capture comps again."
            )
        manifest = RunManifest.model_validate(data)
        if _digest(manifest.inputs_json, manifest.captured_at) != manifest.sha256:
            raise InvalidArgumentError("Comparison manifest checksum mismatch.")
        inputs = ComparisonInputs.model_validate_json(manifest.inputs_json)
        names = [row.symbol for row in inputs.pack.rows]
        if len(names) < 2 or len(set(names)) != len(names) or manifest.captured_at.tzinfo is None:
            raise ValueError
        pack = calculate_research(inputs.pack)
        if capture(inputs, pack, manifest.captured_at) != manifest:
            raise InvalidArgumentError("Comparison manifest metadata mismatch.")
        return inputs, pack, manifest
    except (ValueError, TypeError, OverflowError) as exc:
        raise InvalidArgumentError("Invalid comparison manifest.") from exc
