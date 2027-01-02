"""Peer comparisons with explicit periods, units and missing observations."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.manifest import ComparisonInputs, RunManifest, capture, restore
from onefinance.core.models import FinanceModel
from onefinance.core.quality import ratio_metadata, statement_quality
from onefinance.core.research import (
    Budget,
    ResearchBatch,
    ResearchRow,
    calculate_research,
    collect_research,
    research_symbols,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class PeerMetric(FinanceModel):
    value: float
    basis: str
    unit: str
    source_field: str | None = None


class PeerRow(FinanceModel):
    symbol: str
    fiscal_date: date | None
    prior_fiscal_date: date | None
    cashflow_date: date | None
    balance_date: date | None
    ratio_date: date | None
    equity_at: datetime | None
    currency: str | None
    equity_value: float | None
    enterprise_value: float | None
    sources: dict[str, str]
    fetched_at: dict[str, datetime]
    metrics: dict[str, PeerMetric]
    exclusions: dict[str, str]
    warnings: list[str]
    errors: dict[str, str]


class PeerStats(FinanceModel):
    basis: str | None
    unit: str | None
    count: int
    included: list[str]
    excluded: dict[str, str]
    min: float | None
    p25: float | None
    median: float | None
    p75: float | None
    max: float | None
    target_premium_pct: float | None
    premium_exclusion: str | None


def peer_stats(target: PeerRow, peers: list[PeerRow]) -> dict[str, PeerStats]:
    """Match the target basis, or the most common peer basis if the target is absent."""
    result = {}
    for name in sorted(target.metrics.keys() | target.exclusions.keys()):
        current = target.metrics.get(name)
        sample = {
            p.symbol: p.metrics[name]
            for p in peers
            if p.symbol != target.symbol and name in p.metrics
        }
        counts = Counter((m.basis, m.unit) for m in sample.values())
        basis: str | None
        unit: str | None
        if current:
            basis, unit = current.basis, current.unit
        else:
            basis, unit = counts.most_common(1)[0][0] if counts else (None, None)
        included = {s: m.value for s, m in sample.items() if (m.basis, m.unit) == (basis, unit)}
        excluded = {
            p.symbol: p.exclusions.get(name, "incompatible_basis_or_unit")
            for p in peers
            if p.symbol != target.symbol and p.symbol not in included
        }
        values = sorted(included.values())
        low, q1, median, q3, high = (_percentile(values, p) for p in (0, 0.25, 0.5, 0.75, 1))
        premium = reason = None
        if not current:
            reason = "missing_target"
        elif median is None:
            reason = "no_comparable_peers"
        elif median <= 0:
            reason = "nonpositive_median"
        else:
            premium = (current.value / median - 1) * 100
        result[name] = PeerStats(
            basis=basis,
            unit=unit,
            count=len(values),
            included=list(included),
            excluded=excluded,
            min=low,
            p25=q1,
            median=median,
            p75=q3,
            max=high,
            target_premium_pct=premium,
            premium_exclusion=reason,
        )
    return result


def _percentile(values: list[float], p: float) -> float | None:
    """Inclusive linear interpolation over sorted values (PERCENTILE.INC)."""
    if not values:
        return None
    index = (len(values) - 1) * p
    i = int(index)
    if index == i:
        return values[i]
    return values[i] + (values[i + 1] - values[i]) * (index - i)


class PeerComparison(FinanceModel):
    manifest: RunManifest | None = None
    research: ResearchBatch | None = None
    target: str
    selection: str
    selection_source: str | None
    selection_fetched_at: datetime | None
    omitted_peers: list[str]
    benchmark: str
    return_start: date | None
    return_end: date | None
    rows: list[PeerRow]
    statistics: dict[str, PeerStats]
    requests_used: int
    request_budget: int
    sources: list[str]
    fetched_at: datetime | None
    benchmark_error: str | None

    def wire(self) -> dict[str, Any]:
        data = self.model_dump(mode="json", exclude={"research"})
        if self.research is not None:
            data["research"] = self.research.wire()
        return data

    def metadata(self) -> dict[str, Any]:
        partial = any(row.errors or row.exclusions for row in self.rows) or any(
            stat.excluded for stat in self.statistics.values()
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def compare_row(row: ResearchRow) -> PeerRow:
    ev, ratios, cash = row.ev, row.ratios, row.cashflow
    fy = row.income[0] if row.income else None
    prev = row.income[1] if len(row.income) > 1 else None
    metrics: dict[str, PeerMetric] = {}
    excluded: dict[str, str] = {}
    parts: dict[str, Any] = dict(
        income=fy, prior_income=prev, cashflow=cash, ratios=ratios, performance=row.performance
    )
    sources = {k: v.source for k, v in parts.items() if v}
    times = {k: v.fetched_at for k, v in parts.items() if v}
    for key, source, stamp in (
        ("equity", ev.equity_source, ev.equity_fetched_at),
        ("balance", ev.balance_source, ev.balance_fetched_at),
    ):
        if source and stamp:
            sources[key], times[key] = source, stamp

    def divide(
        name: str,
        num: float | None,
        den: float | None,
        basis: str,
        reason: str | None = None,
        *,
        growth: bool = False,
        unit: str = "fraction",
    ) -> None:
        if reason or num is None or den is None:
            excluded[name] = reason or "missing_input"
        elif den <= 0:
            excluded[name] = "nonpositive_denominator"
        else:
            metrics[name] = PeerMetric(value=num / den - int(growth), basis=basis, unit=unit)

    def incompatible(*keys: str, market: bool = False) -> str | None:
        rows = [parts[k] for k in keys]
        if not all(rows):
            return "missing_statement"
        if any(not r.currency_confirmed for r in rows) or (market and not ev.currency):
            return "unconfirmed_currency"
        if any(r.currency != rows[0].currency for r in rows) or (
            market and rows[0].currency != ev.currency
        ):
            return "currency_mismatch"
        if any(
            issue["code"] == "unit_mismatch" for issue in statement_quality(rows)["quality_issues"]
        ):
            return "unit_mismatch"
        return None

    growth_error = incompatible("income", "prior_income")
    if (
        fy
        and prev
        and (
            not 350 <= (fy.fiscal_date - prev.fiscal_date).days <= 380
            or (fy.fiscal_start and (fy.fiscal_start - prev.fiscal_date).days != 1)
        )
    ):
        growth_error = "nonconsecutive_fy"
    for field in ("revenue", "net_income"):
        divide(
            field + "_growth",
            getattr(fy, field, None),
            getattr(prev, field, None),
            "FY_YoY",
            growth_error,
            growth=True,
        )
    revenue = fy.revenue if fy else None
    fy_error = incompatible("income")
    for name, key in (
        ("gross", "gross_profit"),
        ("operating", "operating_income"),
        ("ebitda", "ebitda"),
        ("net", "net_income"),
    ):
        divide(name + "_margin", getattr(fy, key, None), revenue, "FY", fy_error)
    fcf = cash.free_cash_flow if cash else None
    cash_error = incompatible("cashflow", "income")
    if (
        cash
        and fy
        and (
            cash.fiscal_date != fy.fiscal_date
            or (cash.fiscal_start and fy.fiscal_start and cash.fiscal_start != fy.fiscal_start)
        )
    ):
        cash_error = "period_mismatch"
    divide("fcf_margin", fcf, revenue, "FY", cash_error)
    divide(
        "free_cash_flow_yield",
        fcf,
        ev.equity_value,
        "FY/current_equity",
        cash_error or incompatible("cashflow", market=True),
    )
    ev_error = incompatible("income", market=True)
    if ev.enterprise_value is None:
        ev_error = "incomplete_ev"
    elif ev.enterprise_value <= 0:
        ev_error = "nonpositive_ev"
    elif "bank_debt_definition" in ev.warnings:
        ev_error = "bank_debt_definition"
    for name, denominator in (("sales", revenue), ("ebitda", fy.ebitda if fy else None)):
        divide(
            "ev_to_" + name,
            ev.enterprise_value,
            denominator,
            "current_ev/FY",
            ev_error,
            unit="multiple",
        )

    labels = ratio_metadata([ratios])["metrics"] if ratios else {}
    for name in ("pe_ratio", "pb_ratio", "return_on_equity", "return_on_assets", "debt_to_equity"):
        value = getattr(ratios, name, None)
        label = labels.get(name)
        if value is None:
            excluded[name] = "missing_ratio"
        elif not label or label["basis"] == "unknown":
            excluded[name] = "unknown_basis"
        elif (name in {"pe_ratio", "pb_ratio"} and value <= 0) or (
            name == "debt_to_equity" and value < 0
        ):
            excluded[name] = "nonmeaningful_ratio"
        else:
            metrics[name] = PeerMetric(
                value=value,
                unit=label["unit"],
                basis=label["basis"],
                source_field=label["source_field"],
            )
    if row.excess_return_pp is not None:
        metrics["excess_return_pp"] = PeerMetric(
            value=row.excess_return_pp, unit="percentage_points", basis="21_sessions"
        )
    else:
        excluded["excess_return_pp"] = "missing_performance_or_benchmark"

    return PeerRow(
        symbol=row.symbol,
        fiscal_date=fy.fiscal_date if fy else None,
        prior_fiscal_date=prev.fiscal_date if prev else None,
        cashflow_date=cash.fiscal_date if cash else None,
        balance_date=ev.balance_date,
        ratio_date=ratios.fiscal_date if ratios else None,
        equity_at=ev.equity_timestamp or ev.equity_fetched_at,
        currency=ev.currency,
        equity_value=ev.equity_value,
        enterprise_value=ev.enterprise_value,
        sources=sources,
        fetched_at=times,
        metrics=metrics,
        exclusions=excluded,
        warnings=ev.warnings,
        errors=row.errors,
    )


def build_comps(
    client: OneFinanceClient,
    symbol: str,
    peers: list[str] | None,
    benchmark: str,
    max_workers: int,
    request_budget: int,
    no_cache: bool,
    manifest: bool = False,
    include_research: bool = False,
) -> PeerComparison:
    target = research_symbols([symbol], max_workers)[0]
    benchmark = normalize_symbol(benchmark)
    budget = Budget(request_budget)
    source = stamp = None
    omitted: list[str] = []
    if peers is None:
        budget.take()
        suggestions = client.get_peers(target, no_cache=no_cache)
        names = list(dict.fromkeys(p.symbol for p in suggestions if p.symbol != target))
        if not names:
            raise InsufficientDataError("No suggested peers. Supply explicit peers.")
        source, stamp = suggestions[0].source, suggestions[0].fetched_at
        names, omitted = names[:8], names[8:]
    else:
        names = [s for s in research_symbols(peers, max_workers) if s != target]
        if not names:
            raise InvalidArgumentError("Supply a peer distinct from the target.")
    observations = collect_research(
        client, [target, *names], benchmark, max_workers, budget, no_cache
    )
    inputs = ComparisonInputs(
        pack=observations,
        selection="suggested" if peers is None else "supplied",
        selection_source=source,
        selection_fetched_at=stamp,
        omitted_peers=omitted,
    )
    pack = calculate_research(observations)
    return _calculate(inputs, pack, capture(inputs, pack) if manifest else None, include_research)


def replay_comps(
    manifest: RunManifest | dict[str, Any], *, include_research: bool = False
) -> PeerComparison:
    """Validate and recompute a captured comparison without any providers."""
    return _calculate(*restore(manifest), include_research=include_research)


def _calculate(
    inputs: ComparisonInputs,
    pack: ResearchBatch,
    manifest: RunManifest | None,
    include_research: bool = False,
) -> PeerComparison:
    source, stamp = inputs.selection_source, inputs.selection_fetched_at
    perf = pack.benchmark_return
    rows = [compare_row(row) for row in pack.rows]
    return PeerComparison(
        target=rows[0].symbol,
        manifest=manifest,
        research=pack if include_research else None,
        selection=inputs.selection,
        selection_source=source,
        selection_fetched_at=stamp,
        omitted_peers=inputs.omitted_peers,
        benchmark=pack.benchmark,
        return_start=perf.start if perf else None,
        return_end=perf.end if perf else None,
        rows=rows,
        statistics=peer_stats(rows[0], rows[1:]),
        requests_used=pack.requests_used,
        request_budget=pack.request_budget,
        sources=sorted(set(pack.sources) | ({source} if source else set())),
        fetched_at=min((t for t in (stamp, pack.fetched_at) if t), default=None),
        benchmark_error=pack.benchmark_error,
    )
