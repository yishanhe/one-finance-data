"""Four unreported quarters per additive consensus metric."""

from __future__ import annotations

import re
from datetime import date, datetime
from math import isfinite
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, ForwardEstimates

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ADDITIVE = ("eps", "revenue", "ebitda", "ebit", "net_income", "dps")


class FourQuarterMetric(FinanceModel):
    value: float | None
    quarters: list[float | None]
    count: int
    missing: list[str]
    currency: str | None
    basis: str | None
    exclusion: str | None


class NextTwelveMonths(FinanceModel):
    symbol: str
    last_reported: date | None
    alignment: str
    supplied: bool
    quarters: list[ForwardEstimates | None]
    fy1: ForwardEstimates | None
    fy2: ForwardEstimates | None
    metrics: dict[str, FourQuarterMetric]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = self.errors or any(m.value is None for m in self.metrics.values())
        return dict(
            sources=self.sources,
            data_quality="partial" if partial else "complete",
            **({"cache_status": "bypass"} if self.supplied else {}),
        )


def mean(r: ForwardEstimates, key: str) -> float | None:
    if key == "eps" and r.eps_estimate is not None:
        return r.eps_estimate
    if key == "revenue" and r.revenue_estimate is not None:
        return r.revenue_estimate
    m = r.consensus.get(key)
    return m.mean if m else None


def _metric(rows: list[ForwardEstimates | None], key: str) -> FourQuarterMetric:
    values = [mean(r, key) if r else None for r in rows]
    used = [r for r, v in zip(rows, values, strict=True) if r and v is not None]
    units = {getattr(r, key + "_currency", None) for r in used}
    bases = {r.eps_basis for r in used} if key == "eps" else set()
    missing = [f"Q+{i}" for i, v in enumerate(values, 1) if v is None]
    reason = None
    if missing:
        reason = "incomplete_quarters"
    elif len(units) > 1 or len(bases) > 1:
        reason = "incompatible_currency_or_basis"
    elif any(key in r.consensus and r.consensus[key].issue for r in used):
        reason = "inconsistent_consensus"
    total = sum(v for v in values if v is not None)
    if not isfinite(total):
        reason = "nonfinite_estimate"
    return FourQuarterMetric(
        value=None if reason else total,
        quarters=values,
        count=len(used),
        missing=missing,
        currency=next(iter(units)) if len(units) == 1 else None,
        basis=next(iter(bases)) if len(bases) == 1 else None,
        exclusion=reason,
    )


def _slot(row: ForwardEstimates, anchor: date | None) -> str | None:
    annual = row.frequency == "annual"
    if not annual and row.frequency != "quarterly":
        return None
    if row.fiscal_date:
        if anchor is None:
            return None
        days = (row.fiscal_date - anchor).days
        if days <= 0:
            return None
        # Accommodate 52/53-week years without compressing gaps.
        offset = round(days / 91.3125)
        if abs(days - offset * 91.3125) > 16 or offset < 1:
            return None
        if annual:
            return f"FY{(offset - 1) // 4 + 1}" if offset <= 8 else None
        return f"Q+{offset}" if offset <= 4 else None
    if not row.horizon or not re.fullmatch(
        r"(?:0|\+[1-3])" + ("y" if annual else "q"), row.horizon
    ):
        return None
    i = int(row.horizon[:-1]) + 1
    return (f"FY{i}" if i <= 2 else None) if annual else f"Q+{i}"


def build_ntm(
    client: OneFinanceClient,
    symbol: str,
    *,
    provider: str | None,
    last_reported: str | None,
    estimates: list[dict[str, Any]] | None,
    no_cache: bool,
) -> NextTwelveMonths:
    symbol = normalize_symbol(symbol)
    try:
        anchor = date.fromisoformat(last_reported) if last_reported else None
    except ValueError as exc:
        raise InvalidArgumentError("Use a YYYY-MM-DD fiscal end for last_reported.") from exc
    if estimates is not None:
        if provider:
            raise InvalidArgumentError("Choose either an estimate input or a provider.")
        try:
            rows = TypeAdapter(list[ForwardEstimates]).validate_python(estimates)
        except ValidationError as exc:
            raise InvalidArgumentError("Supply an array of estimates rows.") from exc
    else:
        rows = client.get_forward_estimates(symbol, provider=provider, no_cache=no_cache)
    if not rows:
        raise InsufficientDataError("No estimates available.")
    if (
        any(r.symbol != symbol or r.fetched_at.tzinfo is None for r in rows)
        or len({r.source for r in rows}) != 1
    ):
        raise InvalidArgumentError("Use one symbol and source with timestamped estimates.")
    if len({r.fetched_at for r in rows}) > 1 or len({r.estimate_as_of for r in rows}) > 1:
        raise InvalidArgumentError("Use one estimate snapshot.")
    stamp = rows[0].fetched_at
    today = stamp.astimezone(ZoneInfo("America/New_York")).date()
    if anchor and anchor > today:
        raise InvalidArgumentError("Last reported quarter cannot follow the snapshot.")
    sources = {rows[0].source}
    errors = {}
    dated = any(r.fiscal_date for r in rows)
    if dated and any(r.fiscal_date is None for r in rows):
        raise InvalidArgumentError("Do not mix dated and relative periods.")
    if dated and not anchor:
        if estimates is not None:
            raise InvalidArgumentError("Supply last_reported for dated input rows.")
        try:
            actuals = client.get_earnings(symbol, provider="yfinance", no_cache=no_cache)
            sources.update(r.source for r in actuals)
            anchor = max(
                (
                    r.fiscal_date
                    for r in actuals
                    if r.symbol == symbol
                    and r.fiscal_date
                    and r.fiscal_date <= today
                    and r.eps_actual is not None
                    and r.report_date
                    and r.report_date <= today
                ),
                default=None,
            )
        except FinanceError as exc:
            errors["actuals"] = exc.effective_code
        if anchor is None:
            errors["alignment"] = "missing_last_reported_quarter"
    if anchor and (today - anchor).days > 185:
        errors["alignment"] = "stale_last_reported_quarter"
    slots: dict[str, ForwardEstimates | None] = {}
    for r in rows:
        if "alignment" in errors:
            break
        slot = _slot(r, anchor)
        if not slot:
            continue
        if slot in slots:
            if slots[slot] != r:
                slots[slot] = None
                errors[slot] = "ambiguous_period"
        else:
            slots[slot] = r
    quarters = [slots.get(f"Q+{i}") for i in range(1, 5)]
    metrics = {
        k: _metric(quarters, k)
        for k in _ADDITIVE
        if k in ("eps", "revenue") or any(k in r.consensus for r in rows)
    }
    return NextTwelveMonths(
        symbol=symbol,
        last_reported=anchor,
        supplied=estimates is not None,
        alignment="reported_fiscal_end" if dated else "provider_relative",
        quarters=quarters,
        fy1=slots.get("FY1"),
        fy2=slots.get("FY2"),
        metrics=metrics,
        errors=errors,
        sources=sorted(sources),
        fetched_at=stamp,
    )
