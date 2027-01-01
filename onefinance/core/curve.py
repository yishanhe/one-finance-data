"""Dated nominal Treasury yields, slopes and changes without tenor backfills."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, TreasuryRate

TENORS = tuple(k for k in TreasuryRate.model_fields if k.startswith(("month_", "year_")))
_SPREADS = {"10y_minus_2y": "year_2", "10y_minus_3m": "month_3"}
type Values = dict[str, float | None]


class CurveChange(FinanceModel):
    target_date: date
    baseline_date: date
    elapsed_days: int
    yield_change_bp: Values
    spread_change_bp: Values


REAL_TENORS = ("year_5", "year_7", "year_10", "year_20", "year_30")


class InflationDay(FinanceModel):
    date: date
    nominal_pct: Values
    real_pct: Values
    breakeven_pct: Values
    missing_nominal: list[str]
    missing_real: list[str]


class InflationHistory(FinanceModel):
    # Published constant maturities are points on fitted par curves.
    basis: str = "treasury_interpolated_par_curves"
    local_interpolation: bool = False
    nominal_source: str
    nominal_fetched_at: datetime
    real_source: str | None
    real_fetched_at: datetime | None
    error: str | None
    rows: list[InflationDay]


class TreasuryCurve(FinanceModel):
    start: date
    end: date
    as_of: date
    lag_days: int
    observations: int
    yields_pct: Values
    missing_maturities: list[str]
    spreads_bp: Values
    shape: str
    changes: dict[str, CurveChange | None]
    source: str
    fetched_at: datetime

    inflation: InflationHistory | None = None

    def wire(self) -> dict[str, Any]:
        return self.model_dump(
            mode="json", exclude={"inflation"} if self.inflation is None else set()
        )

    def metadata(self) -> dict[str, Any]:
        sources = {self.source}
        gaps = False
        if self.inflation:
            if self.inflation.real_source:
                sources.add(self.inflation.real_source)
            gaps = bool(self.inflation.error) or any(
                day.missing_nominal or day.missing_real for day in self.inflation.rows
            )
        return dict(
            sources=sorted(sources),
            rows=self.observations,
            partial=gaps
            or bool(self.missing_maturities)
            or any(
                change is None or None in change.yield_change_bp.values()
                for change in self.changes.values()
            ),
        )


def curve_window(start: date | str | None, end: date | str | None) -> tuple[date, date]:
    today = get_clock().now().astimezone(ZoneInfo("America/New_York")).date()
    try:
        last = today if end is None else date.fromisoformat(str(end))
        first = last - timedelta(days=45) if start is None else date.fromisoformat(str(start))
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentError("Use YYYY-MM-DD Treasury dates.") from exc
    if not first <= last <= today or (last - first).days > 366:
        raise InvalidArgumentError(
            "Use an ordered Treasury curve range up to 366 days apart through today."
        )
    return first, last


def _diff(a: float | None, b: float | None, scale: int = 100) -> float | None:
    return round((a - b) * scale, 8) if a is not None and b is not None else None


def _levels(row: TreasuryRate) -> tuple[Values, Values]:
    yields: Values = {}
    for key in TENORS:
        value = getattr(row, key)
        yields[key] = value if value is not None and isfinite(value) else None
    return yields, {
        name: _diff(yields["year_10"], yields[short]) for name, short in _SPREADS.items()
    }


def _shape(spreads: Values) -> str:
    values = [x for x in spreads.values() if x is not None]
    if len(values) != len(spreads):
        return "unknown"
    if min(values) > 0:
        return "upward"
    if max(values) < 0:
        return "inverted"
    return "flat" if not any(values) else "mixed"


def summarize_curve(rows: list[TreasuryRate], start: date, end: date) -> TreasuryCurve:
    series = sorted((row for row in rows if start <= row.date <= end), key=lambda r: r.date)
    if not series:
        raise InsufficientDataError("No Treasury observations in the requested window.")
    if len({r.date for r in series}) != len(series) or len({r.source for r in series}) != 1:
        raise InsufficientDataError("Treasury observations need unique dates and a single source.")
    latest = series[-1]
    yields, spreads = _levels(latest)
    if all(v is None for v in yields.values()):
        raise InsufficientDataError("No usable yields on the latest Treasury date.")
    targets = {
        "previous": latest.date - timedelta(days=1),
        "7d": latest.date - timedelta(days=7),
        "30d": latest.date - timedelta(days=30),
        "range": start,
    }
    changes: dict[str, CurveChange | None] = {}
    for name, target in targets.items():
        # The range starts at the first observation inside the requested window.
        # Calendar lookbacks never use a later observation to fill an earlier date.
        prior = (
            series[0]
            if name == "range"
            else next((r for r in reversed(series) if r.date <= target), None)
        )
        if prior is None or prior.date == latest.date:
            changes[name] = None
            continue
        old_yields, old_spreads = _levels(prior)
        changes[name] = CurveChange(
            target_date=target,
            baseline_date=prior.date,
            elapsed_days=(latest.date - prior.date).days,
            yield_change_bp={k: _diff(v, old_yields[k]) for k, v in yields.items()},
            spread_change_bp={k: _diff(v, old_spreads[k], 1) for k, v in spreads.items()},
        )
    return TreasuryCurve(
        start=start,
        end=end,
        as_of=latest.date,
        lag_days=(end - latest.date).days,
        observations=len(series),
        yields_pct=yields,
        spreads_bp=spreads,
        missing_maturities=[k for k, v in yields.items() if v is None],
        shape=_shape(spreads),
        changes=changes,
        source=latest.source,
        fetched_at=min(r.fetched_at for r in series),
    )


def with_inflation(
    curve: TreasuryCurve, nominal: list[TreasuryRate], real: list[TreasuryRate], error: str | None
) -> TreasuryCurve:
    """Use the union of dates so that one curve cannot hide gaps in the other."""
    nominal_by_date = {r.date: r for r in nominal if curve.start <= r.date <= curve.end}
    observed = [r for r in real if curve.start <= r.date <= curve.end]
    tips = {r.date: r for r in observed}
    if len(tips) != len(observed) or len({r.source for r in observed}) > 1:
        raise InsufficientDataError("Real yields need unique dates and a single source.")

    def levels(row: TreasuryRate | None) -> Values:
        if row is None:
            return dict.fromkeys(REAL_TENORS)
        values, _ = _levels(row)
        return {k: values[k] for k in REAL_TENORS}

    days = []
    for day in sorted(nominal_by_date.keys() | tips.keys(), reverse=True):
        n = levels(nominal_by_date.get(day))
        r = levels(tips.get(day))
        days.append(
            InflationDay(
                date=day,
                nominal_pct=n,
                real_pct=r,
                breakeven_pct={k: _diff(n[k], r[k], 1) for k in REAL_TENORS},
                missing_nominal=[k for k, v in n.items() if v is None],
                missing_real=[k for k, v in r.items() if v is None],
            )
        )
    fetched = min((r.fetched_at for r in observed), default=None)
    history = InflationHistory(
        nominal_source=curve.source,
        nominal_fetched_at=curve.fetched_at,
        real_source=observed[0].source if observed else None,
        real_fetched_at=fetched,
        error=error or (None if observed else "NO_REAL_OBSERVATIONS"),
        rows=days,
    )
    return curve.model_copy(
        update=dict(
            inflation=history,
            fetched_at=min(curve.fetched_at, fetched) if fetched else curve.fetched_at,
        )
    )
