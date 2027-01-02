"""Upcoming report, historical prints, discrete financials and option event risk."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import _calendar_covers, _is_trading_day
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    EarningsCalendarEntry,
    EarningsRecord,
    FinanceModel,
    ForwardEstimates,
    IncomeStatement,
    OptionChain,
    Quote,
)
from onefinance.core.trends import amount, divide
from onefinance.core.units import foreign_filing
from onefinance.options.atm import AtmPair, atm_pair

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class QuarterPrint(FinanceModel):
    fiscal_date: date
    revenue: float | None
    diluted_eps: float | None
    operating_margin: float | None
    currency: str
    filing_date: date | None
    source: str


class EventRisk(AtmPair):
    reaction_date: date
    timing_assumed: bool
    call_mid: float
    put_mid: float
    straddle_mid: float
    straddle_bid: float
    straddle_ask: float
    bid_move_pct: float
    implied_move_pct: float
    ask_move_pct: float
    includes_non_event_time: bool = True


class EarningsPreview(FinanceModel):
    symbol: str
    upcoming: EarningsCalendarEntry | None
    session: str | None
    session_source: str | None
    consensus: list[ForwardEstimates]
    history: list[EarningsRecord]
    quarters: list[QuarterPrint]
    peers: dict[str, EarningsRecord]
    event_risk: EventRisk | None
    skipped_expiries: dict[str, str]
    coverage: dict[str, int]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.errors
            or any(self.coverage[k] < 8 for k in ("revenue", "eps", "operating_margin"))
            or self.coverage["surprises"] < 8
            or (self.event_risk and self.event_risk.warnings)
            or not self.session
            or not self.upcoming
            or self.upcoming.date_is_estimate is None
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def _reaction_date(day: date, session: str | None) -> date | None:
    if not _calendar_covers(day, day):
        return None
    if session in ("bmo", "dmh") and _is_trading_day(day):
        return day
    probe = day + timedelta(days=1)
    while probe <= day + timedelta(days=14):
        if _is_trading_day(probe):
            return probe
        probe += timedelta(days=1)
    return None


def event_risk(
    quote: Quote, chain: OptionChain, reaction: date, *, timing_assumed: bool = False
) -> EventRisk | None:
    if chain.expiration_date <= reaction:
        return None
    pair = atm_pair(quote, chain, get_clock().now())
    if pair is None:
        return None
    bid = pair.call.bid + pair.put.bid
    ask = pair.call.ask + pair.put.ask
    mid = pair.call.mid + pair.put.mid
    return EventRisk(
        **pair.model_dump(),
        reaction_date=reaction,
        timing_assumed=timing_assumed,
        call_mid=pair.call.mid,
        put_mid=pair.put.mid,
        straddle_mid=mid,
        straddle_bid=bid,
        straddle_ask=ask,
        bid_move_pct=100 * bid / pair.spot,
        implied_move_pct=100 * mid / pair.spot,
        ask_move_pct=100 * ask / pair.spot,
    )


def prints(rows: list[EarningsRecord], symbol: str, today: date) -> list[EarningsRecord]:
    result = []
    seen = set()
    for r in sorted(rows, key=lambda x: x.report_date or x.fiscal_date or date.min, reverse=True):
        end = r.report_date or r.fiscal_date
        if (
            r.symbol != symbol
            or not end
            or end > today
            or end in seen
            or (r.eps_actual is None and r.revenue_actual is None)
        ):
            continue
        if r.eps_surprise is None and r.eps_actual is not None and r.eps_estimate is not None:
            r = r.model_copy(update=dict(eps_surprise=r.eps_actual - r.eps_estimate))
        result.append(r)
        seen.add(end)
    return result


def build_preview(
    client: OneFinanceClient, symbol: str, *, peers: list[str] | None, no_cache: bool
) -> EarningsPreview:
    symbol = normalize_symbol(symbol)
    names = list(dict.fromkeys(normalize_symbol(p) for p in peers or []))
    if len(names) > 8:
        raise InvalidArgumentError("Choose at most eight peers.")
    now = get_clock().now().astimezone(ZoneInfo("America/New_York"))
    today = now.date()
    errors: dict[str, str] = {}
    inputs: list[Any] = []
    upcoming = None
    try:
        candidate = client.get_next_earnings(symbol, no_cache=no_cache)
        if candidate.symbol == symbol and candidate.report_date >= today:
            upcoming = candidate
            inputs.append(upcoming)
        else:
            errors["upcoming"] = "NO_UPCOMING_REPORT"
    except FinanceError as exc:
        errors["upcoming"] = exc.effective_code
    session = upcoming.time_of_day if upcoming else None
    session_source = upcoming.source if upcoming and session else None
    if upcoming and not session:
        day = upcoming.report_date
        try:
            matches = [
                r
                for r in client.get_earnings_calendar(day, day, symbol=symbol, no_cache=no_cache)
                if r.symbol == symbol and r.report_date == day and r.time_of_day
            ]
            if len(matches) == 1:
                session = matches[0].time_of_day
                session_source = matches[0].source
                inputs.append(matches[0])
        except FinanceError as exc:
            errors["session"] = exc.effective_code

    def recent(ticker: str) -> list[EarningsRecord]:
        try:
            rows = prints(client.get_earnings(ticker, no_cache=no_cache), ticker, today)[:8]
            if not rows:
                errors[ticker] = "NO_PRINTS"
            return rows
        except FinanceError as exc:
            errors[ticker] = exc.effective_code
            return []

    history = recent(symbol)
    inputs.extend(history)
    consensus = []
    try:
        rows = client.get_forward_estimates(symbol, no_cache=no_cache)
        last = max((r.fiscal_date for r in history if r.fiscal_date), default=None)
        consensus = [
            r
            for r in rows
            if r.symbol == symbol
            and r.frequency == "quarterly"
            and (
                r.horizon == "0q"
                or (r.fiscal_date and last and 75 <= (r.fiscal_date - last).days <= 105)
            )
        ]
        if len(consensus) != 1:
            errors["consensus"] = "NO_UNIQUE_QUARTER"
            consensus = []
        inputs.extend(consensus)
    except FinanceError as exc:
        errors["consensus"] = exc.effective_code
    quarters = []
    try:
        for fy in client.get_financials(
            symbol, "income", "discrete", provider="edgar", no_cache=no_cache
        ):
            if (
                not isinstance(fy, IncomeStatement)
                or fy.period_kind != "quarterly"
                or fy.symbol != symbol
                or fy.fiscal_date > today
            ):
                continue
            # Ordinary-share EPS is not comparable with listed-unit consensus.
            if foreign_filing(fy):
                errors["quarters"] = "LISTING_CONVERSION_REQUIRED"
                break
            revenue = amount(fy, "revenue")
            quarters.append(
                QuarterPrint(
                    fiscal_date=fy.fiscal_date,
                    revenue=revenue,
                    diluted_eps=amount(fy, "eps_diluted"),
                    operating_margin=divide(amount(fy, "operating_income"), revenue),
                    currency=fy.currency,
                    filing_date=fy.filing_date,
                    source=fy.source,
                )
            )
            inputs.append(fy)
            if len(quarters) == 8:
                break
    except FinanceError as exc:
        errors["quarters"] = exc.effective_code
    if not inputs:
        raise InsufficientDataError("No issuer earnings data.")
    if peers is None:
        try:
            suggested = [
                p for p in client.get_peers(symbol, no_cache=no_cache) if p.symbol != symbol
            ][:3]
            inputs.extend(suggested)
            names = [p.symbol for p in suggested]
        except FinanceError as exc:
            errors["peers"] = exc.effective_code
    peer_rows = {}
    for name in names:
        if name != symbol and (prior := recent(name)):
            peer_rows[name] = prior[0]
            inputs.append(prior[0])

    risk = None
    skipped: dict[str, str] = {}
    if upcoming:
        reaction = _reaction_date(upcoming.report_date, session)
        if not reaction:
            errors["event_risk"] = "OUTSIDE_SESSION_CALENDAR"
        elif upcoming.report_date == today and (session != "amc" or now.time() >= time(16)):
            errors["event_risk"] = "REPORT_MAY_HAVE_OCCURRED"
        else:
            try:
                expiries = sorted(set(client.get_options_expirations(symbol, no_cache=no_cache)))
                candidates = []
                for expiry in expiries:
                    if expiry <= reaction:
                        skipped[str(expiry)] = "NOT_AFTER_REACTION"
                    else:
                        candidates.append(expiry)
                if candidates:
                    quote = client.get_quote(symbol, no_cache=no_cache)
                    inputs.append(quote)
                    for expiry in candidates[:3]:
                        try:
                            chain = client.get_option_chain(symbol, expiry, no_cache=no_cache)
                        except FinanceError as exc:
                            skipped[str(expiry)] = exc.effective_code
                            continue
                        inputs.append(chain)
                        if (
                            chain.expiration_date != expiry
                            or quote.symbol != symbol
                            or chain.symbol != symbol
                        ):
                            skipped[str(expiry)] = "MISMATCHED_CHAIN"
                            continue
                        risk = event_risk(
                            quote,
                            chain,
                            reaction,
                            timing_assumed=session not in ("bmo", "dmh", "amc"),
                        )
                        if risk:
                            break
                        skipped[str(expiry)] = "NO_VALID_ATM_PAIR"
                if risk is None:
                    errors["event_risk"] = (
                        "NO_VALID_ATM_PAIR" if candidates else "NO_COVERING_EXPIRY"
                    )
            except FinanceError as exc:
                errors["event_risk"] = exc.effective_code
    return EarningsPreview(
        symbol=symbol,
        upcoming=upcoming,
        session=session,
        session_source=session_source,
        consensus=consensus,
        history=history,
        quarters=quarters,
        peers=peer_rows,
        event_risk=risk,
        skipped_expiries=skipped,
        errors=errors,
        coverage=dict(
            prints=len(history),
            surprises=sum(r.eps_surprise is not None for r in history),
            quarters=len(quarters),
            revenue=sum(q.revenue is not None for q in quarters),
            eps=sum(q.diluted_eps is not None for q in quarters),
            operating_margin=sum(q.operating_margin is not None for q in quarters),
            peer_prints=len(peer_rows),
        ),
        sources=sorted({x.source for x in inputs}),
        fetched_at=min(x.fetched_at for x in inputs),
    )
