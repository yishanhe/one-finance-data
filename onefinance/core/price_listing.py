"""Compare chart labels with caller-supplied listing evidence for each trading day."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from onefinance.cache.manager import expected_sessions
from onefinance.core.membership import Interval, Membership
from onefinance.core.models import PriceBar
from onefinance.core.series import PriceSeries
from onefinance.providers.yfinance_provider import _SCREEN_EXCHANGE_ALIASES


def _covers(venue: str, code: str) -> bool:
    """A chart tier can confirm a venue. A venue alone cannot confirm a tier."""
    return code == venue or code in _SCREEN_EXCHANGE_ALIASES.get(venue, [])


def _labels(
    day: date,
    rows: list[PriceBar],
    listing: Interval | None,
    history: Membership,
    predecessors: dict[tuple[str, date], Interval],
) -> dict[str, Any]:
    issues = []
    exchange = listing.exchange if listing else None
    exchange_source = history.source if exchange else None
    if not listing:
        issues.append("uncovered_session")
    else:
        # Only a documented rename of this issuer can supply a successor venue.
        prior = predecessors.get((listing.symbol, listing.effective_from))
        terms = prior.settlement if prior else None
        if (
            terms
            and terms.successor_exchange
            and terms.known_from <= day
            and terms.settled_on <= day
        ):
            venue = terms.successor_exchange
            if not exchange or _covers(exchange, venue):
                exchange = venue
                exchange_source = terms.source
            elif not _covers(venue, exchange):
                issues.append("conflicting_exchange_evidence")
        if not exchange:
            issues.append("missing_listing_exchange")
        if not rows:
            issues.append("missing_price")
        if any(not b.provider_symbol or not b.exchange for b in rows):
            issues.append("missing_provider_labels")
        if any(b.provider_symbol and b.provider_symbol != listing.symbol for b in rows):
            issues.append("symbol_conflict")
        if exchange:
            for observed in sorted({b.exchange for b in rows if b.exchange}):
                if not _covers(exchange, observed):
                    issues.append(
                        "unverified_tier" if _covers(observed, exchange) else "exchange_conflict"
                    )
    conflict = any(
        i in issues
        for i in ("symbol_conflict", "exchange_conflict", "conflicting_exchange_evidence")
    )
    return dict(
        listing_status="conflict" if conflict else "unverified" if issues else "match",
        issuer_id=listing.issuer_id if listing else None,
        listed_symbol=listing.symbol if listing else None,
        listed_exchange=exchange,
        exchange_source=exchange_source,
        effective_from=listing.effective_from.isoformat() if listing else None,
        known_from=listing.known_from.isoformat() if listing else None,
        issues=issues,
    )


def check_listings(series: PriceSeries, membership: Membership) -> PriceSeries:
    """Anchor by issuer, then use the effective listing disclosed by each session."""
    issuer = next(
        (
            r.issuer_id
            for r in membership.intervals
            if r.symbol == series.symbol
            and r.known_from <= series.end
            and r.effective_from <= series.end
        ),
        None,
    )
    intervals = [r for r in membership.intervals if r.issuer_id == issuer]
    predecessors = {
        (r.settlement.successor, r.effective_to): r
        for r in intervals
        if r.exit_reason == "ticker_change"
        and r.effective_to
        and r.settlement
        and r.settlement.successor
    }
    grouped: dict[date, list[PriceBar]] = defaultdict(list)
    for bar in series.bars:
        grouped[bar.date].append(bar)
    meta = series.metadata.copy()
    if meta.get("interval"):
        days = {date.fromisoformat(s[:10]) for s in meta["missing_starts_utc"]}
    else:
        days = set(expected_sessions(series.symbol, series.start, series.end) or [])
    by_session = {}
    for day in sorted(days | grouped.keys()):
        row = None
        if membership.coverage_start <= day <= membership.coverage_end:
            row = next(
                (
                    r
                    for r in intervals
                    if r.effective_from <= day
                    and r.known_from <= day
                    and (r.effective_to is None or day < r.effective_to)
                ),
                None,
            )
        by_session[day.isoformat()] = _labels(day, grouped[day], row, membership, predecessors)
    conflicts = [d for d, item in by_session.items() if item["listing_status"] == "conflict"]
    unverified = [d for d, item in by_session.items() if item["listing_status"] == "unverified"]
    meta["listing_history"] = dict(
        source=membership.source,
        coverage=membership.coverage,
        coverage_start=membership.coverage_start.isoformat(),
        coverage_end=membership.coverage_end.isoformat(),
        conflicting_sessions=conflicts,
        unverified_sessions=unverified,
        by_session=by_session,
    )
    if conflicts or unverified:
        meta["data_quality"] = "partial"
        issues = list(meta.get("comparison_issues", []))
        if conflicts:
            issues.append("historical_listing_conflict")
        if unverified:
            issues.append("unverified_historical_listing")
        meta["comparison_issues"] = issues
    return series.model_copy(update={"metadata": meta})
