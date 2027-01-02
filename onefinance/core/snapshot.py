"""Ticker snapshot — one call that gathers the main facts about a symbol.

Each part comes from an existing client endpoint (so the cache and fallback
rules apply) and keeps its own ``source`` and ``fetched_at``. A part that
fails is ``None`` and its error is in ``errors[part]``; the other parts still
return.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.evidence import SnapshotEvidence, build_evidence
from onefinance.core.models import (
    AnalystData,
    CompanyInfo,
    EarningsCalendarEntry,
    FinancialRatios,
    Quote,
    ShortInterest,
)
from onefinance.core.snapshot_research import (
    ResearchSection,
    build_sections,
    research_jobs,
    select_sections,
)
from onefinance.core.thesis import ThesisReview, assess, read_thesis
from onefinance.indicators.core import TechnicalIndicators

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class OptionsSummary(BaseModel):
    """Dealer gamma exposure and max pain, without the per-strike rows."""

    spot_price: float
    total_gamma_exposure: float
    gamma_flip: float | None
    gamma_source: Literal["provider", "black_scholes", "mixed"]
    expirations_used: int
    max_pain_expiration: date | None = None
    max_pain_strike: float | None = None  # None when the chain has no open interest
    source: str
    fetched_at: datetime


class PartError(BaseModel):
    code: str
    message: str


class TickerSnapshot(BaseModel):
    symbol: str
    quote: Quote | None = None
    company: CompanyInfo | None = None
    indicators: TechnicalIndicators | None = None
    ratios: FinancialRatios | None = None
    analyst: AnalystData | None = None
    short_interest: ShortInterest | None = None
    next_earnings: EarningsCalendarEntry | None = None
    options: OptionsSummary | None = None
    errors: dict[str, PartError] = {}
    evidence: SnapshotEvidence | None = None
    thesis: ThesisReview | None = None
    research: dict[str, ResearchSection] | None = None

    def wire(self) -> dict[str, Any]:
        if self.evidence is not None:
            keys = {"symbol", "evidence", "errors"}
            if self.thesis:
                keys.add("thesis")
            return self.model_dump(mode="json", include=keys)
        if not self.research:
            return self.model_dump(mode="json", exclude={"evidence", "research", "thesis"})
        omit = {"citations", "vintages", "ltm_coverage"}
        return self.model_dump(
            mode="json",
            exclude={
                "evidence": True,
                "thesis": True,
                "research": {
                    "financials": {"income": {"__all__": omit}, "cashflow": {"__all__": omit}},
                    "valuation": {"ev": {"citations"}},
                },
            },
        )

    def metadata(self) -> dict[str, Any]:
        if self.research:
            sources = {s for part in self.research.values() for s in part.sources}
            sources.update(
                p.source
                for p in (
                    self.quote,
                    self.company,
                    self.ratios,
                    self.analyst,
                    self.options,
                    self.short_interest,
                    self.next_earnings,
                )
                if p
            )
            partial = (
                self.errors
                or any(p.errors or getattr(p, "exclusions", None) for p in self.research.values())
                or "ownership" in self.research
            )
            return dict(
                sources=sorted(sources),
                data_quality="partial" if partial else "complete",
                failed_parts=sorted(self.errors),
            )
        meta = self.evidence.metadata() if self.evidence else {}
        if self.thesis:
            if any(check.reason for check in self.thesis.checks):
                meta["data_quality"] = "partial"
            meta["sources"] = sorted(
                set(meta["sources"]) | {o.source for o in self.thesis.original.observations}
            )
        return meta


def build_snapshot(
    client: OneFinanceClient,
    symbol: str,
    *,
    include_options: bool = True,
    sections: str | None = None,
    as_of: str | None = None,
    claims: list[dict[str, Any]] | None = None,
    thesis: dict[str, Any] | None = None,
    prospectus: bool = False,
    no_cache: bool = False,
) -> TickerSnapshot:
    """Fetch every part concurrently; record a part's ``FinanceError`` in ``errors``."""
    from onefinance.core.client import _snapshot_quote

    names = select_sections(sections)
    if as_of is not None:
        if names:
            raise InvalidArgumentError("Live research sections cannot be combined with as_of.")
        plan = read_thesis(thesis, symbol) if thesis is not None else None
        evidence = build_evidence(client, symbol, as_of, claims, no_cache, prospectus)
        return TickerSnapshot(
            symbol=symbol,
            evidence=evidence,
            thesis=assess(client, plan, evidence, no_cache) if plan else None,
        )
    if thesis is not None:
        raise InvalidArgumentError("Thesis monitoring requires an as_of date.")
    if prospectus:
        raise InvalidArgumentError("Prospectus evidence requires an as_of date.")
    if claims is not None:
        raise InvalidArgumentError("Claims require an as_of date.")
    refresh: dict[str, Any] = {"no_cache": True} if no_cache else {}
    parts: dict[str, Callable[[], Any]] = {
        "quote": lambda: client.get_quote(symbol, **refresh),
        "company": lambda: client.get_info(symbol, **refresh).model_copy(
            update={"description": None}
        ),
        "indicators": lambda: client.get_indicators(symbol, **refresh),
        "ratios": lambda: _first(client.get_ratios(symbol, **refresh)),
        "analyst": lambda: client.get_analyst_data(symbol, **refresh),
        "short_interest": lambda: client.get_short_interest(symbol, **refresh),
        "next_earnings": lambda: client.get_next_earnings(symbol, **refresh),
    }
    if include_options:
        parts["options"] = lambda: _options_summary(client, symbol, **refresh)

    extra = research_jobs(client, symbol, names, no_cache)
    values: dict[str, Any] = {}
    inputs: dict[str, Any] = {}
    errors: dict[str, PartError] = {}

    with ThreadPoolExecutor(max_workers=len(parts)) as executor:
        # Each part runs in a copy of this context, so request-scoped observers
        # (cache-activity capture for envelope metadata) still see its calls.
        # Submit the quote first. Indicators and GEX can fetch bars and expirations
        # concurrently and wait only when they actually need the reference price.
        ticker = normalize_symbol(symbol)
        jobs = parts | extra
        futures: dict[str, Future[Any]] = {
            "quote": executor.submit(contextvars.copy_context().run, jobs.pop("quote"))
        }
        for name, fn in jobs.items():
            ctx = contextvars.copy_context()
            if name in {"indicators", "options"}:
                ctx.run(_snapshot_quote.set, (client, ticker, futures["quote"]))
            futures[name] = executor.submit(ctx.run, fn)
        for name, future in futures.items():
            try:
                target = values if name in parts else inputs
                target[name] = future.result()
            except FinanceError as exc:
                errors[name] = PartError(
                    code=exc.effective_code if names else exc.code, message=exc.message
                )
    snapshot = TickerSnapshot(symbol=symbol.strip().upper(), errors=errors, **values)
    if names:
        snapshot.research = build_sections(client, snapshot, names, inputs, no_cache)
    return snapshot


def _first(rows: list[Any]) -> Any | None:
    return rows[0] if rows else None


def _options_summary(client: OneFinanceClient, symbol: str, **refresh: Any) -> OptionsSummary:
    gex = client.get_gex(symbol, **refresh)
    expirations = client.get_options_expirations(symbol, **refresh)
    nearest = min(expirations) if expirations else None
    max_pain = None
    if nearest is not None:
        try:
            max_pain = client.get_max_pain(symbol, nearest, **refresh)
        except InsufficientDataError:
            pass  # e.g. no open interest yet; max_pain_strike stays None
    return OptionsSummary(
        spot_price=gex.spot_price,
        total_gamma_exposure=gex.total_gamma_exposure,
        gamma_flip=gex.gamma_flip,
        gamma_source=gex.gamma_source,
        expirations_used=gex.expirations_used,
        max_pain_expiration=nearest,
        max_pain_strike=max_pain.max_pain_strike if max_pain else None,
        source=gex.source,
        fetched_at=gex.fetched_at,
    )
