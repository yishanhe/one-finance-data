"""Upcoming report, historical prints, discrete financials and option event risk."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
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
    option_quote_quality,
)
from onefinance.core.trends import amount, divide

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


class EventRisk(FinanceModel):
    expiry: date
    spot: float
    price_time: datetime
    strike: float
    call_mid: float
    put_mid: float
    implied_move_pct: float
    price_source: str
    chain_source: str
    chain_fetched_at: datetime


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
    coverage: dict[str, int]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.errors
            or any(self.coverage[k] < 8 for k in ("revenue", "eps", "operating_margin"))
            or self.coverage["surprises"] < 8
            or not self.session
            or not self.upcoming
            or self.upcoming.date_is_estimate is None
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def event_risk(quote: Quote, chain: OptionChain) -> EventRisk | None:
    calls = {x.strike: x for x in chain.calls if x.multiplier in (None, 100) and x.strike > 0}
    puts = {x.strike: x for x in chain.puts if x.multiplier in (None, 100) and x.strike > 0}
    common = calls.keys() & puts.keys()
    if not common or quote.price <= 0 or quote.symbol != chain.symbol:
        return None
    strike = min(common, key=lambda x: (abs(quote.price - x), x))
    mids = []
    for leg in (calls[strike], puts[strike]):
        _, mid = option_quote_quality(leg.bid, leg.ask)
        if not mid or not leg.bid or leg.bid <= 0:
            return None
        mids.append(mid)
    return EventRisk(
        expiry=chain.expiration_date,
        spot=quote.price,
        price_time=quote.timestamp,
        strike=strike,
        call_mid=mids[0],
        put_mid=mids[1],
        implied_move_pct=100 * sum(mids) / quote.price,
        price_source=quote.source,
        chain_source=chain.source,
        chain_fetched_at=chain.fetched_at,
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
    today = get_clock().now().astimezone(ZoneInfo("America/New_York")).date()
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
    if upcoming:
        try:
            expiries = client.get_options_expirations(symbol, no_cache=no_cache)
            expiry = min(
                (
                    d
                    for d in expiries
                    if d > upcoming.report_date or (d == upcoming.report_date and session == "bmo")
                ),
                default=None,
            )
            if expiry:
                quote = client.get_quote(symbol, no_cache=no_cache)
                chain = client.get_option_chain(symbol, expiry, no_cache=no_cache)
                inputs.extend([quote, chain])
                if chain.expiration_date == expiry and quote.symbol == symbol:
                    risk = event_risk(quote, chain)
            if risk is None:
                errors["event_risk"] = "NO_VALID_ATM_PAIR" if expiry else "NO_COVERING_EXPIRY"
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
