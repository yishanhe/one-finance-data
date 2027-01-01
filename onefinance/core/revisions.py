"""Compare immutable observations by source, fiscal end and frequency."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, TypeAdapter, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, ForwardEstimates, Symbol
from onefinance.core.ntm import mean

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")
_WINDOWS = (7, 30, 90)


class EstimateSnapshot(FinanceModel):
    symbol: Symbol
    source: str
    fetched_at: AwareDatetime
    release_at: AwareDatetime | None = None
    rows: list[ForwardEstimates]

    @model_validator(mode="after")
    def check_snapshot(self) -> EstimateSnapshot:
        if not self.rows or any(
            r.symbol != self.symbol or r.source != self.source or r.fetched_at != self.fetched_at
            for r in self.rows
        ):
            raise ValueError("Inconsistent snapshot")
        if self.release_at and self.fetched_at >= self.release_at:
            raise ValueError("Not before release")
        keys = [(r.frequency, r.fiscal_date) for r in self.rows if r.frequency and r.fiscal_date]
        if len(keys) != len(set(keys)):
            raise ValueError("Ambiguous fiscal period")
        return self

    @property
    def day(self) -> date:
        return self.fetched_at.astimezone(_ET).date()


class Change(FinanceModel):
    baseline: str
    previous: float | None
    difference: float | None
    change_pct: float | None
    previous_horizon: str | None
    exclusion: str | None


class Revision(FinanceModel):
    fiscal_date: date | None
    frequency: str | None
    horizon: str | None
    metric: str
    current: float
    changes: dict[str, Change]


class Revisions(FinanceModel):
    snapshot: EstimateSnapshot
    baseline_times: dict[str, datetime]
    revisions: list[Revision]
    sources: list[str]
    supplied: bool

    def metadata(self) -> dict[str, Any]:
        partial = not self.revisions or any(
            c.exclusion for r in self.revisions for c in r.changes.values()
        )
        return dict(
            sources=self.sources,
            data_quality="partial" if partial else "complete",
            **({"cache_status": "bypass"} if self.supplied else {}),
        )


def _change(
    row: ForwardEstimates, key: str, current: float, prior: EstimateSnapshot | None, window: str
) -> Change:
    reason = None
    old = None
    previous = None
    source = "archive"
    if not row.fiscal_date or not row.frequency:
        reason = "unknown_fiscal_period"
    elif prior:
        old = next(
            (
                r
                for r in prior.rows
                if r.frequency == row.frequency and r.fiscal_date == row.fiscal_date
            ),
            None,
        )
        if not old:
            rolled = row.horizon and any(
                r.horizon == row.horizon
                and r.frequency == row.frequency
                and r.fiscal_date
                and r.fiscal_date != row.fiscal_date
                for r in prior.rows
            )
            reason = "horizon_rolled" if rolled else "missing_period"
        elif getattr(old, key + "_currency", None) != getattr(row, key + "_currency", None) or (
            key == "eps" and old.eps_basis != row.eps_basis
        ):
            reason = "incompatible_units_or_basis"
        else:
            previous = mean(old, key)
            if previous is None:
                reason = "missing_metric"
    elif key == "eps" and window in row.prior_eps_means:
        previous = row.prior_eps_means[window]
        source = "provider_lookback"
    else:
        reason = "missing_snapshot"
    delta = current - previous if previous is not None else None
    return Change(
        baseline=source,
        previous=previous,
        difference=delta,
        change_pct=100 * delta / abs(previous) if previous and delta is not None else None,
        previous_horizon=old.horizon if old else None,
        exclusion=reason,
    )


def build_revisions(
    client: OneFinanceClient,
    symbol: str,
    *,
    provider: str | None,
    estimates: list[dict[str, Any]] | None,
    history: list[dict[str, Any]] | None,
    release_at: str | None,
    no_cache: bool,
) -> Revisions:
    symbol = normalize_symbol(symbol)
    if provider and estimates is not None:
        raise InvalidArgumentError("Choose estimates or a provider.")
    try:
        rows = (
            TypeAdapter(list[ForwardEstimates]).validate_python(estimates)
            if estimates is not None
            else client.get_forward_estimates(symbol, provider=provider, no_cache=no_cache)
        )
        if not rows:
            raise InsufficientDataError("No estimates.")
        now = EstimateSnapshot(
            symbol=symbol,
            source=rows[0].source,
            fetched_at=rows[0].fetched_at,
            rows=rows,
            release_at=datetime.fromisoformat(release_at) if release_at else None,
        )
        past = TypeAdapter(list[EstimateSnapshot]).validate_python(history or [])
    except FinanceError:
        raise
    except (ValidationError, ValueError) as exc:
        raise InvalidArgumentError(
            "Use consistent snapshots and an offset-aware release time after retrieval."
        ) from exc
    daily: dict[date, EstimateSnapshot] = {}
    pre = []
    for snap in past:
        if snap.symbol != symbol or snap.source != now.source or snap.fetched_at >= now.fetched_at:
            continue
        if snap.release_at:
            if snap.release_at <= now.fetched_at:
                pre.append(snap)
        elif snap.day in daily and daily[snap.day] != snap:
            raise InvalidArgumentError("Conflicting daily snapshots.")
        else:
            daily[snap.day] = snap
    baselines = {f"{days}d": daily.get(now.day - timedelta(days=days)) for days in _WINDOWS}
    if pre:
        baselines["pre_release"] = max(pre, key=lambda s: s.fetched_at)
    revisions = []
    for row in rows:
        for metric in sorted({"eps", "revenue", *row.consensus}):
            current = mean(row, metric)
            if current is None:
                continue
            changes = {
                label: _change(row, metric, current, snapshot, label)
                for label, snapshot in baselines.items()
            }
            revisions.append(
                Revision(
                    fiscal_date=row.fiscal_date,
                    frequency=row.frequency,
                    horizon=row.horizon,
                    metric=metric,
                    current=current,
                    changes=changes,
                )
            )
    return Revisions(
        snapshot=now,
        baseline_times={k: s.fetched_at for k, s in baselines.items() if s},
        revisions=revisions,
        sources=[now.source],
        supplied=estimates is not None,
    )


def read_archive(folder: Path, symbol: str) -> list[dict[str, Any]]:
    if folder.exists() and not folder.is_dir():
        raise InvalidArgumentError("Use an archive directory.")
    try:
        return [
            EstimateSnapshot.model_validate_json(p.read_bytes()).model_dump(mode="json")
            for p in folder.glob(normalize_symbol(symbol) + "_*.json")
        ]
    except (OSError, ValidationError) as exc:
        raise InvalidArgumentError("Cannot read estimate archive.") from exc


def save_snapshot(folder: Path, snapshot: EstimateSnapshot) -> Path:
    """Publish a complete JSON record atomically, never replacing an existing file."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", snapshot.source):
        raise InvalidArgumentError("Invalid archive source.")
    tag = snapshot.day.isoformat()
    if snapshot.release_at:
        tag = "pre_" + snapshot.release_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = folder / f"{snapshot.symbol}_{snapshot.source}_{tag}.json"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=folder) as temp:
            temp.write(snapshot.model_dump_json().encode())
            temp.flush()
            os.link(temp.name, path)
    except FileExistsError as exc:
        raise InvalidArgumentError("Estimate snapshot already exists. Kept the original.") from exc
    except OSError as exc:
        raise InvalidArgumentError("Cannot write estimate archive.") from exc
    return path
