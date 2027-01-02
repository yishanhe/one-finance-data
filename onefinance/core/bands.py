"""Monthly valuation samples with a separate latest observation."""

from __future__ import annotations

from datetime import date, datetime, time
from statistics import median
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError

from onefinance.cache.manager import completed_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.indicators.historical import cutoff_close, historical_rows

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")


class Vintage(FinanceModel):
    symbol: str
    as_of: AwareDatetime
    ntm_eps: float = Field(allow_inf_nan=False)
    currency: Literal["USD"]
    source: str = Field(min_length=1)
    basis: str = Field(min_length=1)


class Observation(FinanceModel):
    date: date
    value: float | None
    exclusion: str | None
    inputs: dict[str, Any]
    errors: dict[str, str]


class ValuationBands(FinanceModel):
    symbol: str
    metric: str
    unit: str
    current: float | None
    minimum: float | None
    median: float | None
    maximum: float | None
    percentile: float | None
    count: int
    observations: list[Observation]
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            data_quality="complete" if self.count == len(self.observations) else "partial",
        )


def _vintages(symbol: str, raw: list[dict[str, Any]] | None) -> dict[date, Vintage]:
    try:
        items = TypeAdapter(list[Vintage]).validate_python(raw)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Supply dated USD NTM EPS vintages with a source and basis."
        ) from exc
    if (
        not items
        or any(v.symbol != symbol for v in items)
        or len({(v.source, v.basis) for v in items}) != 1
    ):
        raise InvalidArgumentError("Use one symbol, source and EPS basis across vintages.")
    selected: dict[date, Vintage] = {}
    seen = set()
    for v in items:
        local = v.as_of.astimezone(_ET)
        if local in seen:
            raise InvalidArgumentError("Duplicate estimate vintage.")
        seen.add(local)
        d = local.date()
        if local.time() <= time(16) and (d not in selected or v.as_of > selected[d].as_of):
            selected[d] = v
    return selected


def build_bands(
    client: OneFinanceClient,
    symbol: str,
    *,
    metric: str,
    months: int,
    vintages: list[dict[str, Any]] | None,
    no_cache: bool,
) -> ValuationBands:
    symbol = normalize_symbol(symbol)
    if (
        metric
        not in {
            "pe_ratio",
            "price_to_sales",
            "pb_ratio",
            "fcf_yield",
            "forward_pe",
            "ev_to_sales",
            "ev_to_ebitda",
        }
        or not 1 <= months <= 120
    ):
        raise InvalidArgumentError("Choose a supported metric and 1–120 monthly samples.")
    forward = metric == "forward_pe"
    if not forward and vintages is not None:
        raise InvalidArgumentError("Estimate vintages apply to forward_pe only.")
    estimates = _vintages(symbol, vintages) if forward else {}
    sessions = completed_sessions(24 * months + 1)
    dates = list({(d.year, d.month): d for d in sessions}.values())[-months:]
    bars = client.get_price_history(symbol, dates[0], dates[-1], no_cache=no_cache)
    sources = {b.source for b in bars}
    stamps = [b.fetched_at for b in bars]
    observations = []
    if forward:
        actions = client.get_corporate_actions(symbol, provider="yfinance", no_cache=no_cache)
        sources.update(["caller", "yfinance"])
        stamps.extend(a.fetched_at for a in actions)
        prices = {b.date: b for b in bars}
        for day in dates:
            v = estimates.get(day)
            inputs: dict[str, Any] = {}
            close, reason = cutoff_close(symbol, day, prices.get(day), actions, day, inputs)
            value = None
            if v:
                inputs["vintage"] = v.model_dump(mode="json")
            if not v:
                reason = "missing_same_session_vintage"
            elif v.ntm_eps <= 0:
                reason = "nonpositive_estimate"
            elif close is not None:
                value = close / v.ntm_eps
            observations.append(
                Observation(
                    date=day, value=value, exclusion=reason or None, inputs=inputs, errors={}
                )
            )
    else:
        sources.update(["edgar", "yfinance"])
        snapshots = historical_rows(client, symbol, dates, bars, {metric}, no_cache)
        for day, s in snapshots.items():
            if s["fetched_at"]:
                stamps.append(datetime.fromisoformat(s["fetched_at"]))
            observations.append(
                Observation(
                    date=day,
                    value=s["values"][metric],
                    exclusion=s["exclusions"].get(metric),
                    inputs=s["inputs"],
                    errors=s["errors"],
                )
            )
    values = [o.value for o in observations if o.value is not None]
    current = observations[-1].value
    return ValuationBands(
        symbol=symbol,
        metric=metric,
        unit="fraction" if metric == "fcf_yield" else "multiple",
        current=current,
        minimum=min(values, default=None),
        maximum=max(values, default=None),
        median=median(values) if values else None,
        percentile=100 * sum(v <= current for v in values) / len(values)
        if current is not None
        else None,
        count=len(values),
        observations=observations,
        sources=sorted(sources),
        fetched_at=min(stamps) if stamps else None,
    )
