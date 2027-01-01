"""Compare cited model vintages without treating horizon rolls as revisions."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, FiniteFloat, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel, Symbol
from onefinance.core.ntm import mean
from onefinance.core.review import Evidence
from onefinance.core.revisions import EstimateSnapshot

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class ModelCell(Evidence):
    fiscal_date: date | None = None
    frequency: Literal["annual", "quarterly", "snapshot"]
    scenario: str = Field(default="base", min_length=1)
    kind: Literal["estimate", "actual", "valuation"]
    value: FiniteFloat

    def key(self) -> tuple[str, str, str, str]:
        return self.metric, self.scenario, self.frequency, str(self.fiscal_date)


class ModelVersion(FinanceModel):
    symbol: Symbol
    as_of: AwareDatetime
    cells: list[ModelCell] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_cells(self) -> ModelVersion:
        if len({c.key() for c in self.cells}) != len(self.cells):
            raise ValueError("Repeated model cell.")
        for c in self.cells:
            if c.as_of > self.as_of or (c.frequency == "snapshot") != (c.fiscal_date is None):
                raise ValueError("Invalid time or frequency.")
            if (
                c.kind == "actual"
                and c.fiscal_date
                and c.fiscal_date > c.as_of.astimezone(ZoneInfo("America/New_York")).date()
            ):
                raise ValueError("Actual predates the fiscal end.")
        return self


class ModelChange(FinanceModel):
    status: str
    before: ModelCell | None
    after: ModelCell | None
    difference: float | None
    change_pct: float | None
    exclusion: str | None


class ModelDiff(FinanceModel):
    symbol: str
    baseline_at: AwareDatetime
    current: ModelVersion
    changes: list[ModelChange]
    counts: dict[str, int]

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["caller"],
            cache_status="bypass",
            data_quality="partial" if any(c.exclusion for c in self.changes) else "complete",
        )


def _version(raw: dict[str, Any]) -> ModelVersion:
    if not isinstance(raw, dict):
        raise ValueError("Expected a model object.")
    # Reuse a saved CLI result, an estimate archive or a caller-authored version.
    data = raw.get("data", raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a model object.")
    if "current" in data:
        return ModelVersion.model_validate(data["current"])
    if "cells" in data:
        return ModelVersion.model_validate(data)
    snap = EstimateSnapshot.model_validate(data.get("snapshot", data))
    cells = []
    for r in snap.rows:
        if not r.fiscal_date or not r.frequency:
            raise ValueError("A relative label cannot identify a fiscal period.")
        for metric in sorted({"eps", "revenue", *r.consensus}):
            value = mean(r, metric)
            if value is None:
                continue
            currency = getattr(r, metric + "_currency", None)
            cells.append(
                ModelCell(
                    metric=metric,
                    frequency=r.frequency,
                    fiscal_date=r.fiscal_date,
                    unit=(currency + ("/share" if metric == "eps" else ""))
                    if currency
                    else "unknown",
                    basis=(r.eps_basis if metric == "eps" else None) or "unknown",
                    as_of=r.estimate_as_of or snap.fetched_at,
                    kind="estimate",
                    value=value,
                    citation=f"{snap.source} {snap.fetched_at.isoformat()} {r.period} {metric}",
                )
            )
    return ModelVersion(symbol=snap.symbol, as_of=snap.fetched_at, cells=cells)


def build_model_diff(
    client: OneFinanceClient,
    symbol: str,
    *,
    baseline: dict[str, Any],
    current: dict[str, Any],
    no_cache: bool,
) -> ModelDiff:
    symbol = normalize_symbol(symbol)
    try:
        old, new = _version(baseline), _version(current)
    except (ValueError, ValidationError) as exc:
        raise InvalidArgumentError(
            "Supply dated, unique cells with a unit, basis and citation."
        ) from exc
    if symbol != old.symbol or symbol != new.symbol or old.as_of >= new.as_of:
        raise InvalidArgumentError("Use the same issuer and an earlier baseline.")
    a, b = ({c.key(): c for c in v.cells} for v in (old, new))
    changes = []
    counts: Counter[str] = Counter()
    for key in sorted(a.keys() | b.keys()):
        before, after = a.get(key), b.get(key)
        delta = pct = reason = None
        if before is None:
            status = "added"
        elif after is None:
            status = "removed"
        else:
            if before.kind == "estimate" and after.kind == "actual":
                status = "reported"
            elif before.kind != after.kind:
                status = "kind_changed"
                reason = "incompatible_kinds"
            elif not before.comparable(after):
                status = (
                    "definition_changed"
                    if (before.unit, before.basis) != (after.unit, after.basis)
                    else "unverified"
                )
            elif before.value == after.value:
                counts["unchanged"] += 1
                continue
            else:
                status = {"actual": "restated", "valuation": "revalued", "estimate": "revised"}[
                    after.kind
                ]
            if not before.comparable(after):
                reason = "incompatible_definition_or_unit"
            elif after.as_of < before.as_of:
                reason = "older_evidence"
            if reason is None:
                delta = after.value - before.value
                if before.value:
                    pct = 100 * delta / abs(before.value)
        changes.append(
            ModelChange(
                status=status,
                before=before,
                after=after,
                difference=delta,
                change_pct=pct,
                exclusion=reason,
            )
        )
        counts[status] += 1
    return ModelDiff(
        symbol=symbol, baseline_at=old.as_of, current=new, changes=changes, counts=dict(counts)
    )
