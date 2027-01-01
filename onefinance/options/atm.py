"""Select comparable, quoted call and put contracts for one expiration."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

from onefinance.cache.manager import last_expected_session
from onefinance.core.models import (
    FinanceModel,
    OptionChain,
    OptionContract,
    Quote,
    option_quote_quality,
)

ET = ZoneInfo("America/New_York")
MAX_SPREAD_PCT = 20.0
MAX_DISTANCE_PCT = 2.0


class LegMarket(FinanceModel):
    quote_quality: str = "two_sided"
    contract_symbol: str
    bid: float
    ask: float
    mid: float
    spread_pct: float
    volume: int | None
    open_interest: int | None
    quote_time: datetime | None
    iv: float | None


class AtmPair(FinanceModel):
    expiry: date
    spot: float
    price_time: datetime
    strike: float
    call: LegMarket
    put: LegMarket
    price_source: str
    chain_source: str
    chain_fetched_at: datetime
    valued_at: datetime
    time_to_expiry_days: float
    distance_pct: float
    quote_skew_seconds: float | None
    warnings: list[str]


def expiry_days(expiry: date, now: datetime) -> float:
    return (datetime.combine(expiry, time(16), ET).timestamp() - now.timestamp()) / 86400


def _market(leg: OptionContract, first: date, now: datetime) -> LegMarket | None:
    bid, ask = leg.bid, leg.ask
    if (
        leg.multiplier != 100
        or not leg.contract_symbol
        or bid is None
        or ask is None
        or not isfinite(bid)
        or not isfinite(ask)
        or bid <= 0
        or max(leg.volume or 0, leg.open_interest or 0) <= 0
    ):
        return None
    _, mid = option_quote_quality(bid, ask)
    if not mid or not isfinite(mid) or 100 * (ask - bid) > MAX_SPREAD_PCT * mid + 1e-10:
        return None
    stamp = leg.quote_time
    if stamp and (not stamp.tzinfo or stamp > now or stamp.astimezone(ET).date() < first):
        return None
    iv = leg.implied_volatility
    return LegMarket(
        contract_symbol=leg.contract_symbol,
        bid=bid,
        ask=ask,
        mid=mid,
        spread_pct=100 * (ask - bid) / mid,
        volume=leg.volume,
        open_interest=leg.open_interest,
        quote_time=stamp,
        iv=iv if iv and iv > 0 and isfinite(iv) else None,
    )


def atm_pair(
    quote: Quote, chain: OptionChain, now: datetime, *, require_iv: bool = False
) -> AtmPair | None:
    """Nearest liquid standard pair, breaking equal-distance ties at the lower strike."""
    spot = quote.price
    days = expiry_days(chain.expiration_date, now)
    first = last_expected_session(now.astimezone(ET).date())
    if (
        days <= 0
        or quote.symbol != chain.symbol
        or not isfinite(spot)
        or spot <= 0
        or any(
            not t.tzinfo or t > now or t.astimezone(ET).date() < first
            for t in (quote.timestamp, chain.fetched_at)
        )
    ):
        return None

    def group(contracts: list[OptionContract]) -> dict[float, list[OptionContract]]:
        rows: dict[float, list[OptionContract]] = defaultdict(list)
        for c in contracts:
            if c.multiplier == 100 and abs(c.strike - spot) * 100 <= MAX_DISTANCE_PCT * spot:
                rows[c.strike].append(c)
        return rows

    calls, puts = group(chain.calls), group(chain.puts)
    for strike in sorted(calls.keys() & puts.keys(), key=lambda x: (abs(spot - x), x)):
        if len(calls[strike]) != 1 or len(puts[strike]) != 1:
            continue
        call = _market(calls[strike][0], first, now)
        put = _market(puts[strike][0], first, now)
        if not call or not put or call.contract_symbol == put.contract_symbol:
            continue
        if require_iv and (call.iv is None or put.iv is None):
            continue
        skew = None
        warnings = []
        if call.quote_time and put.quote_time:
            skew = abs((call.quote_time - put.quote_time).total_seconds())
            if skew:
                warnings.append("asynchronous_quotes")
        else:
            warnings.append("unknown_quote_time")
        return AtmPair(
            expiry=chain.expiration_date,
            spot=spot,
            price_time=quote.timestamp,
            strike=strike,
            call=call,
            put=put,
            price_source=quote.source,
            chain_source=chain.source,
            chain_fetched_at=chain.fetched_at,
            valued_at=now,
            time_to_expiry_days=days,
            distance_pct=100 * abs(strike - spot) / spot,
            quote_skew_seconds=skew,
            warnings=warnings,
        )
    return None
