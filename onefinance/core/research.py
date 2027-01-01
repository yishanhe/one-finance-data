"""Budgeted, ordered multi-symbol research using existing cached endpoints."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from threading import Lock
from typing import TYPE_CHECKING, Any

from onefinance.cache.manager import completed_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    CashFlow,
    CompanyInfo,
    FinanceModel,
    FinancialRatios,
    IncomeStatement,
    Quote,
)
from onefinance.core.valuation import EnterpriseValue, bridge, load_balance, load_ratios

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Performance(FinanceModel):
    symbol: str
    start: date
    end: date
    return_pct: float
    source: str
    fetched_at: datetime


class ResearchRow(FinanceModel):
    symbol: str
    quote: Quote | None
    profile: CompanyInfo | None
    ratios: FinancialRatios | None
    income: list[IncomeStatement]
    cashflow: CashFlow | None
    ev: EnterpriseValue
    performance: Performance | None
    excess_return_pp: float | None
    covered: list[str]
    errors: dict[str, str]


class ResearchBatch(FinanceModel):
    benchmark: str
    benchmark_return: Performance | None
    benchmark_error: str | None
    request_budget: int
    requests_used: int
    rows: list[ResearchRow]
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            data_quality="partial"
            if self.benchmark_error or any(row.errors for row in self.rows)
            else "complete",
        )

    def wire(self) -> dict[str, Any]:
        # Keep the payload small. The financials endpoint serves full citations.
        omit = {"citations", "ltm_coverage", "vintages"}
        return self.model_dump(
            mode="json",
            exclude_none=True,
            exclude={
                "rows": {
                    "__all__": {"income": {"__all__": omit}, "cashflow": omit, "ev": {"citations"}}
                }
            },
        )


class Budget:
    """One unit per client endpoint dispatch, including cache hits and explicit retries."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise InvalidArgumentError("request_budget must be positive.")
        self.limit = limit
        self.used = 0
        self._lock = Lock()

    def take(self) -> None:
        with self._lock:
            if self.used >= self.limit:
                raise FinanceError("BUDGET_EXHAUSTED", "Research request budget exhausted.")
            self.used += 1


def research_symbols(symbols: list[str], max_workers: int) -> list[str]:
    if not 1 <= max_workers <= 16:
        raise InvalidArgumentError("max_workers must be between 1 and 16.")
    unique = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
    if not unique:
        raise InvalidArgumentError("Supply at least one symbol.")
    return unique


def load_annual(
    client: OneFinanceClient,
    symbol: str,
    statement: str,
    no_cache: bool,
    charge: Callable[[], None] | None = None,
) -> list[IncomeStatement | CashFlow]:
    """Use the same regular annual flows for snapshot and peer metrics."""
    candidates = client.providers.candidates("financials")
    # Prefer a reported EBITDA alongside the other annual flows.
    for provider in ("fmp", "yfinance", None):
        if provider and provider not in candidates:
            continue
        if charge:
            charge()
        try:
            rows = client.get_financials(
                symbol, statement, "annual", provider=provider, no_cache=no_cache
            )
        except FinanceError:
            if provider is None:
                raise
            continue
        regular = [
            r
            for r in rows
            if isinstance(r, (IncomeStatement, CashFlow)) and r.period_kind == "annual"
        ]
        if regular:
            return regular
    raise InsufficientDataError("No regular annual observations.")


def run_research(
    client: OneFinanceClient,
    symbols: list[str],
    benchmark: str,
    max_workers: int,
    budget: Budget,
    no_cache: bool,
) -> ResearchBatch:
    names = research_symbols(symbols, max_workers)
    bench = normalize_symbol(benchmark)
    sessions = completed_sessions(22)
    data: dict[str, dict[str, Any]] = {s: {} for s in names}
    errors: dict[str, dict[str, str]] = {s: {} for s in names}

    def store(s: str, key: str, value: Any) -> None:
        if isinstance(value, FinanceError):
            errors[s][key] = value.effective_code
        else:
            data[s][key] = value

    # Chunking also bounds providers which implement batching via a per-symbol pool.
    for key, fetch in (("quote", client.get_quotes), ("profile", client.get_infos)):
        for offset in range(0, len(names), max_workers):
            chunk = names[offset : offset + max_workers]
            try:
                budget.take()
                items = fetch(chunk, no_cache=no_cache)
            except FinanceError as exc:
                for s in chunk:
                    store(s, key, exc)
            else:
                for s, item in zip(chunk, items, strict=True):
                    store(s, key, item)

    def performance(s: str) -> Performance:
        budget.take()
        bars = client.get_price_history(s, sessions[0], sessions[-1], no_cache=no_cache)
        if [b.date for b in bars] != sessions or any(b.adj_close <= 0 for b in bars):
            raise InsufficientDataError("Need 22 consecutive adjusted closes.")
        return Performance(
            symbol=s,
            start=sessions[0],
            end=sessions[-1],
            return_pct=(bars[-1].adj_close / bars[0].adj_close - 1) * 100,
            source="+".join(sorted({b.source for b in bars})),
            fetched_at=min(b.fetched_at for b in bars),
        )

    benchmark_error = None
    try:
        benchmark_return = performance(bench)
    except FinanceError as exc:
        benchmark_return = None
        benchmark_error = exc.effective_code
        if bench in data:
            store(bench, "performance", exc)
    else:
        if bench in data:
            store(bench, "performance", benchmark_return)

    jobs: dict[str, Callable[[str], Any]] = {
        "ratios": lambda s: load_ratios(client, s, no_cache, budget.take),
        "balance": lambda s: load_balance(client, s, no_cache, budget.take),
        "income": lambda s: load_annual(client, s, "income", no_cache, budget.take)[:2],
        "cashflow": lambda s: load_annual(client, s, "cashflow", no_cache, budget.take)[0],
        "performance": performance,
    }
    # Run one stage at a time so a short budget covers the same parts across peers.
    for key, job in jobs.items():

        def attempt(s: str, fn: Callable[[str], Any] = job) -> Any:
            try:
                return fn(s)
            except FinanceError as exc:
                return exc

        pending = [s for s in names if key not in data[s] and key not in errors[s]]
        for s, value in client.batch(attempt, pending, max_workers=max_workers).items():
            store(s, key, value)

    rows = []
    inputs: list[Any] = [benchmark_return] if benchmark_return else []
    for s in names:
        parts = data[s]
        quote, profile, ratios = parts.get("quote"), parts.get("profile"), parts.get("ratios")
        perf = parts.get("performance")
        if profile:
            profile = profile.model_copy(update={"description": None})
        ev = bridge(
            s,
            quote,
            profile,
            parts.get("balance"),
            ratios,
            {k: v for k, v in errors[s].items() if k in {"quote", "profile", "balance", "ratios"}},
        )
        rows.append(
            ResearchRow(
                symbol=s,
                quote=quote,
                profile=profile,
                ratios=ratios,
                ev=ev,
                income=parts.get("income", []),
                cashflow=parts.get("cashflow"),
                performance=perf,
                excess_return_pp=perf.return_pct - benchmark_return.return_pct
                if perf and benchmark_return
                else None,
                covered=sorted(parts),
                errors=errors[s],
            )
        )
        for part in parts.values():
            inputs.extend(part if isinstance(part, list) else [part])
    return ResearchBatch(
        benchmark=bench,
        benchmark_return=benchmark_return,
        benchmark_error=benchmark_error,
        request_budget=budget.limit,
        requests_used=budget.used,
        rows=rows,
        sources=sorted({r.source for r in inputs}),
        fetched_at=min((r.fetched_at for r in inputs), default=None),
    )
