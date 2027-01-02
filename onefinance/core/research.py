"""Budgeted, ordered multi-symbol research using existing cached endpoints."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from threading import Lock
from typing import TYPE_CHECKING, Any

from pydantic import Field, SerializerFunctionWrapHandler, field_serializer

from onefinance.cache.manager import completed_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    CompanyInfo,
    FinanceModel,
    FinancialRatios,
    IncomeStatement,
    PriceBar,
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


class _Observations(FinanceModel):
    symbol: str
    quote: Quote | None
    profile: CompanyInfo | None
    ratios: FinancialRatios | None
    income: list[IncomeStatement]
    cashflow: CashFlow | None
    errors: dict[str, str]


class ResearchInputsRow(_Observations):
    balance: BalanceSheet | None


class ResearchInputs(FinanceModel):
    """One set of observations per symbol, including a shared benchmark."""

    benchmark: str
    benchmark_error: str | None
    request_budget: int
    requests_used: int
    sessions: list[date] = Field(min_length=22, max_length=22)
    prices: dict[str, list[PriceBar]]
    rows: list[ResearchInputsRow]

    @field_serializer("prices", mode="wrap")
    def _prices(
        self, prices: dict[str, list[PriceBar]], handler: SerializerFunctionWrapHandler
    ) -> Any:
        # Normal price responses omit off-session splits. Preserve their actual dates here.
        data = handler(prices)
        for symbol, bars in prices.items():
            for bar, saved in zip(bars, data[symbol], strict=True):
                if bar.splits_before:
                    saved["splits_before"] = bar.splits_before
                if bar.splits_after:
                    saved["splits_after"] = bar.splits_after
        return data


class ResearchRow(_Observations):
    ev: EnterpriseValue
    performance: Performance | None
    excess_return_pp: float | None
    covered: list[str]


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
    return calculate_research(
        collect_research(client, symbols, benchmark, max_workers, budget, no_cache)
    )


def collect_research(
    client: OneFinanceClient,
    symbols: list[str],
    benchmark: str,
    max_workers: int,
    budget: Budget,
    no_cache: bool,
) -> ResearchInputs:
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

    def performance(s: str) -> list[PriceBar]:
        budget.take()
        bars = client.get_price_history(s, sessions[0], sessions[-1], no_cache=no_cache)
        if not _valid_prices(s, bars, sessions):
            raise InsufficientDataError("Need 22 consecutive adjusted closes.")
        return bars

    prices = {}
    benchmark_error = None
    try:
        prices[bench] = performance(bench)
    except FinanceError as exc:
        benchmark_error = exc.effective_code
        if bench in data:
            store(bench, "performance", exc)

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

        pending = [
            s for s in names if key not in errors[s] and not (key == "performance" and s == bench)
        ]
        for s, value in client.batch(attempt, pending, max_workers=max_workers).items():
            if key == "performance" and not isinstance(value, FinanceError):
                prices[s] = value
            else:
                store(s, key, value)

    rows = []
    for s, parts in data.items():
        profile = parts.get("profile")
        rows.append(
            ResearchInputsRow(
                symbol=s,
                quote=parts.get("quote"),
                profile=profile.model_copy(update={"description": None}) if profile else None,
                ratios=parts.get("ratios"),
                balance=parts.get("balance"),
                income=parts.get("income", []),
                cashflow=parts.get("cashflow"),
                errors=errors[s],
            )
        )
    return ResearchInputs(
        benchmark=bench,
        benchmark_error=benchmark_error,
        sessions=sessions,
        prices=prices,
        request_budget=budget.limit,
        requests_used=budget.used,
        rows=rows,
    )


def _valid_prices(symbol: str, bars: list[PriceBar], sessions: list[date]) -> bool:
    return [b.date for b in bars] == sessions and all(
        b.symbol == symbol and b.adj_close > 0 for b in bars
    )


def calculate_research(inputs: ResearchInputs) -> ResearchBatch:
    """Use the same prices and balance bridge on both live and offline paths."""
    performance = {}
    if sorted(set(inputs.sessions)) != inputs.sessions:
        raise InvalidArgumentError("Expected 22 ordered trading dates.")
    for symbol, bars in inputs.prices.items():
        if not _valid_prices(symbol, bars, inputs.sessions):
            raise InvalidArgumentError("Prices must match the captured symbol and sessions.")
        performance[symbol] = Performance(
            symbol=symbol,
            start=bars[0].date,
            end=bars[-1].date,
            return_pct=(bars[-1].adj_close / bars[0].adj_close - 1) * 100,
            source="+".join(sorted({b.source for b in bars})),
            fetched_at=min(b.fetched_at for b in bars),
        )
    benchmark_return = performance.get(inputs.benchmark)
    rows = []
    observations: list[Any] = [benchmark_return] if benchmark_return else []
    for row in inputs.rows:
        perf = performance.get(row.symbol)
        ev = bridge(
            row.symbol,
            row.quote,
            row.profile,
            row.balance,
            row.ratios,
            {k: v for k, v in row.errors.items() if k in {"quote", "profile", "balance", "ratios"}},
        )
        components = {
            "quote": row.quote,
            "profile": row.profile,
            "ratios": row.ratios,
            "balance": row.balance,
            "cashflow": row.cashflow,
            "performance": perf,
        }
        covered = [k for k, value in components.items() if value is not None]
        if row.income:
            covered.append("income")
        rows.append(
            ResearchRow(
                symbol=row.symbol,
                quote=row.quote,
                profile=row.profile,
                ratios=row.ratios,
                ev=ev,
                income=row.income,
                cashflow=row.cashflow,
                performance=perf,
                excess_return_pp=perf.return_pct - benchmark_return.return_pct
                if perf and benchmark_return
                else None,
                covered=sorted(covered),
                errors=row.errors,
            )
        )
        observations.extend(part for part in components.values() if part is not None)
        observations.extend(row.income)
    return ResearchBatch(
        benchmark=inputs.benchmark,
        benchmark_return=benchmark_return,
        benchmark_error=inputs.benchmark_error,
        request_budget=inputs.request_budget,
        requests_used=inputs.requests_used,
        rows=rows,
        sources=sorted({r.source for r in observations}),
        fetched_at=min((r.fetched_at for r in observations), default=None),
    )
