"""Check independently routed statement rows without merging their evidence."""

from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.units import Statement, comparable_values

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class PeriodCheck(FinanceModel):
    fiscal_date: date
    observations: dict[str, Statement]
    matched: list[str]
    outlays: dict[str, dict[str, float]]
    differences: dict[str, float]
    exclusions: dict[str, str]
    period_exclusion: str | None


class StatementCheck(FinanceModel):
    symbol: str
    statement: str
    period: str
    primary: str
    secondary: str
    tolerance_pct: float
    periods: list[PeriodCheck]
    errors: dict[str, str]
    fetched_at: datetime
    sources: list[str]

    def metadata(self) -> dict[str, Any]:
        partial = any(p.period_exclusion or p.exclusions or p.differences for p in self.periods)
        return dict(
            sources=self.sources,
            data_quality="partial" if partial else "complete",
            compared=sum(len(p.matched) + len(p.differences) for p in self.periods),
            disagreements=sum(len(p.differences) for p in self.periods),
        )


def check_period(
    end: date, observations: dict[str, Statement], tolerance_pct: float
) -> PeriodCheck:
    rows = list(observations.values())
    differences: dict[str, float] = {}
    matched: list[str] = []
    exclusions: dict[str, str] = {}
    outlays: dict[str, dict[str, float]] = {}
    reason = None
    kinds = {r.period_kind for r in rows}
    starts = {r.fiscal_start for r in rows if r.fiscal_start}
    if len(rows) != 2:
        reason = "unmatched_fiscal_date"
    elif len(kinds) != 1 or kinds & {"unknown", "stub"}:
        reason = "incompatible_period_kind"
    elif len(starts) > 1 or ("ytd" in kinds and any(not r.fiscal_start for r in rows)):
        reason = "incompatible_period_start"
    else:
        left, right = rows
        fields = left.citations.keys() | right.citations.keys()
        if not fields:
            reason = "no_citations"
        for key in sorted(fields):
            a, b = left.citations.get(key), right.citations.get(key)
            if not a or not b:
                exclusions[key] = "missing_observation"
                continue
            fact_starts = {d for d in (a.start, b.start, *starts) if d}
            if a.end != end or b.end != end or len(fact_starts) > 1:
                exclusions[key] = "incompatible_fact_dates"
                continue
            try:
                x, y = comparable_values(rows, key)
            except InsufficientDataError as exc:
                exclusions[key] = exc.message
                continue
            if key == "net_ppe":
                # Some vendor Net PPE totals include the operating lease ROU asset.
                lease_a = getattr(left, "operating_lease_rou_asset", None)
                lease_b = getattr(right, "operating_lease_rou_asset", None)
                if (lease_a and x + lease_a == y) or (lease_b and y + lease_b == x):
                    exclusions[key] = "possible_operating_lease_inclusion"
                    continue
            if key == "dividends_paid":
                scopes = set()
                for ref in (a, b):
                    fact = ref.components.get("current", ref)
                    field = fact.source_field or ""
                    scopes.add("CommonStock" in field or field == "Common Stock Dividend Paid")
                if len(scopes) > 1:
                    exclusions[key] = "different_dividend_scope"
                    continue
            if key == "change_in_working_capital" and "changeInOperatingAssets" in (
                a.source_field,
                b.source_field,
            ):
                exclusions[key] = "operating_assets_only"
                continue
            if key in {"dividends_paid", "common_stock_repurchased"}:
                # Normalize cash movements to positive outlays without hiding reversals.
                if left.source in {"fmp", "yfinance"}:
                    x = -x
                if right.source in {"fmp", "yfinance"}:
                    y = -y
                outlays[key] = {left.source: x, right.source: y}
            if abs(x - y) > max(abs(x), abs(y)) * tolerance_pct / 100:
                differences[key] = x - y
            else:
                matched.append(key)
    return PeriodCheck(
        fiscal_date=end,
        observations=observations,
        matched=matched,
        outlays=outlays,
        differences=differences,
        exclusions=exclusions,
        period_exclusion=reason,
    )


def statement_check(
    client: OneFinanceClient,
    symbol: str,
    statement: str,
    period: str,
    primary: str,
    secondary: str | None,
    limit: int,
    tolerance_pct: float,
    no_cache: bool,
) -> StatementCheck:
    symbol = normalize_symbol(symbol)
    if statement not in {"income", "balance", "cashflow"} or period not in {"annual", "quarterly"}:
        raise InvalidArgumentError("Choose income, balance or cashflow and annual or quarterly.")
    if not 1 <= limit <= 20 or not isfinite(tolerance_pct) or not 0 <= tolerance_pct <= 100:
        raise InvalidArgumentError("Use limit 1–20 and tolerance_pct 0–100.")
    if secondary is None:
        candidates = client.providers.candidates("financials")
        secondary = next(
            (
                p
                for p in ("fmp", "yfinance", "edgar", "finnhub", "alpha_vantage")
                if p in candidates and p != primary
            ),
            None,
        )
    if not primary or not secondary or primary.strip().lower() == secondary.strip().lower():
        raise InvalidArgumentError("Choose two distinct statement providers.")
    errors: dict[str, str] = {}
    by_date: dict[date, dict[str, Statement]] = {}
    for source in (primary, secondary):
        discrete = source == "edgar" and period == "quarterly" and statement != "balance"
        try:
            rows = client.get_financials(
                symbol,
                statement,
                "discrete" if discrete else period,
                provider=source,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            errors[source] = exc.effective_code
            continue
        if not rows:
            errors[source] = "DATA_NOT_FOUND"
            continue
        if any(r.source != source or r.symbol != symbol for r in rows):
            errors[source] = "SOURCE_OR_SYMBOL_MISMATCH"
            continue
        if len({r.fiscal_date for r in rows}) != len(rows):
            errors[source] = "AMBIGUOUS_FISCAL_DATE"
            continue
        for row in sorted(rows, key=lambda r: r.fiscal_date, reverse=True)[:limit]:
            by_date.setdefault(row.fiscal_date, {})[source] = row
    if not by_date:
        raise InsufficientDataError(
            "No independent statements available: "
            + ", ".join(f"{k}={v}" for k, v in errors.items())
        )
    periods = [
        check_period(end, by_date[end], tolerance_pct) for end in sorted(by_date, reverse=True)
    ]
    return StatementCheck(
        symbol=symbol,
        statement=statement,
        period=period,
        primary=primary,
        secondary=secondary,
        tolerance_pct=tolerance_pct,
        periods=periods,
        errors=errors,
        fetched_at=min(row.fetched_at for p in periods for row in p.observations.values()),
        sources=sorted({s for p in periods for s in p.observations}),
    )
