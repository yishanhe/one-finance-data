"""Short positioning: settlement-dated short interest trend (R057).

Short interest is a twice-monthly census, not a live feed. FINRA member
firms report positions as of two settlement dates a month (the 15th and
month-end, each moved to the prior settlement day when needed) and
FINRA provides the compiled data for publication on the 7th business
day after the settlement date (FINRA Rule 4560). Every row therefore
carries its settlement date, a publication date (caller-supplied when
known, otherwise the scheduled 7th-XNYS-session estimate, labeled as
such) and the availability lag between them. An ``as_of`` query only
returns rows whose publication date is on or before ``as_of``, so a
backtest never sees a figure before the market could.

Sources, in routing order: Nasdaq's public short-interest table
(Nasdaq-listed symbols only, about 25 settlement dates) and Yahoo's
current plus prior-month snapshot (every symbol, two points). FINRA's
own equity short-interest files sit behind its credentialed Query API,
so no FINRA file is fetched here; caller-supplied history rows fill
that gap and stay labeled caller. Float comes from caller float rows
(point-in-time: the latest float dated on or before the settlement) or
is implied from Yahoo's short-percent-of-float for its snapshot date
and labeled implied; applying one float to other settlements is
disclosed per row. Price is the close on the settlement date (or the
prior session, with the price date shown). Borrow fees have no keyless
source: the field stays null with a pending-source disclosure, and
caller-supplied fees are kept in a separate list, never merged into
the trend rows.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from pydantic import Field, ValidationError, model_validator

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel, ShortInterest

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial", "unavailable"]

# FINRA Rule 4560: compiled short interest is provided for publication
# on the 7th business day after the reporting settlement date.
_PUBLICATION_SESSIONS = 7


class CallerRow(FinanceModel):
    settlement_date: date
    publication_date: date | None = None
    shares_short: Finite | None = None
    short_float_pct: Finite | None = None
    days_to_cover: Finite | None = None
    avg_daily_volume: Finite | None = None
    float_shares: Finite | None = None
    float_as_of: date | None = None
    source: Label
    definition: Label

    @model_validator(mode="after")
    def _check(self) -> CallerRow:
        if self.publication_date is not None and self.publication_date < self.settlement_date:
            raise ValueError("publication_date must not precede settlement_date")
        if self.shares_short is None and self.short_float_pct is None:
            raise ValueError("a caller row needs shares_short or short_float_pct")
        for name in ("shares_short", "avg_daily_volume", "float_shares"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must not be negative")
        return self


class CallerFloat(FinanceModel):
    as_of: date
    float_shares: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    source: Label
    definition: Label


class CallerBorrowFee(FinanceModel):
    as_of: date
    fee_pct: Finite  # Annualized borrow fee, percent.
    source: Label
    definition: Label


class ShortPositioningInputs(FinanceModel):
    rows: list[CallerRow] = Field(default_factory=list)
    float_rows: list[CallerFloat] = Field(default_factory=list)
    borrow_fees: list[CallerBorrowFee] = Field(default_factory=list)
    include_provider: bool = True
    include_price: bool = True


class TrendRow(FinanceModel):
    settlement_date: date
    publication_date: date
    publication_basis: Literal["caller", "scheduled_estimate"]
    availability_lag_days: int  # publication_date - settlement_date.
    shares_short: float | None
    shares_short_change: float | None  # Versus the prior returned row.
    shares_short_change_pct: float | None
    short_float_pct: float | None
    short_float_pct_change_pp: float | None
    days_to_cover: float | None
    days_to_cover_change: float | None
    avg_daily_volume: float | None
    float_shares: float | None
    float_as_of: date | None
    float_source: str | None  # caller, implied_from_short_float_pct, ...
    price_close: float | None  # Close on the settlement date.
    price_date: date | None  # Session the close actually came from.
    price_change_pct: float | None  # Versus the prior row's close.
    borrow_fee_pct: float | None  # Always null: no provider source yet.
    origin: Literal["provider", "caller"]
    source: str


class Coverage(FinanceModel):
    provider_source: str | None
    provider_rows: int
    caller_rows: int
    rows_returned: int
    rows_excluded_unpublished: int  # Publication after as_of.
    earliest_settlement: date | None
    latest_settlement: date | None
    latest_publication: date | None
    float_basis: str | None
    price_rows: int
    borrow_fee_status: Literal["pending_source", "caller_supplied"]
    notes: list[str]


class ShortPositioning(FinanceModel):
    symbol: str
    status: Status
    as_of: date
    rows: list[TrendRow]  # Settlement-date ascending.
    borrow_fees: list[CallerBorrowFee]  # Caller only, kept separate.
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        sources = sorted({r.source for r in self.rows})
        return dict(
            sources=sources,
            rows=len(self.rows),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def scheduled_publication(settlement: date) -> date:
    """7th XNYS session after *settlement* (FINRA Rule 4560 schedule)."""
    import exchange_calendars as xc  # type: ignore[import-untyped]

    cal = xc.get_calendar("XNYS")
    sessions = cal.sessions_in_range(
        settlement + timedelta(days=1), settlement + timedelta(days=30)
    )
    if len(sessions) < _PUBLICATION_SESSIONS:
        # Outside calendar coverage: count weekdays instead.
        day, counted = settlement, 0
        while counted < _PUBLICATION_SESSIONS:
            day += timedelta(days=1)
            counted += day.weekday() < 5
        return day
    return cast(date, sessions[_PUBLICATION_SESSIONS - 1].date())


def _pct_change(new: float | None, old: float | None) -> float | None:
    if new is None or old is None or old == 0:
        return None
    return (new - old) / abs(old) * 100


def _diff(new: float | None, old: float | None) -> float | None:
    return None if new is None or old is None else new - old


def build_trend(
    provider_rows: list[ShortInterest],
    parsed: ShortPositioningInputs,
    *,
    as_of: date,
    limit: int,
    prices: dict[date, tuple[float, date]] | None = None,
    implied_float: tuple[float, date, str] | None = None,
) -> tuple[list[TrendRow], int]:
    """Merge provider and caller rows into the settlement-dated trend.

    Caller rows win a settlement-date tie (they may carry an observed
    publication date); provider rows fill the rest. Rows published
    after *as_of* are excluded and counted. Returns (rows, excluded).
    """
    merged: dict[date, dict[str, Any]] = {}
    for row in provider_rows:
        if row.settlement_date is None:
            continue
        merged[row.settlement_date] = dict(
            shares_short=float(row.short_interest) if row.short_interest is not None else None,
            short_float_pct=row.short_float_pct,
            days_to_cover=row.days_to_cover,
            avg_daily_volume=(
                float(row.avg_daily_volume) if row.avg_daily_volume is not None else None
            ),
            publication_date=None,
            float_shares=None,
            float_as_of=None,
            float_source=None,
            origin="provider",
            source=row.source,
        )
    for caller in parsed.rows:
        merged[caller.settlement_date] = dict(
            shares_short=caller.shares_short,
            short_float_pct=caller.short_float_pct,
            days_to_cover=caller.days_to_cover,
            avg_daily_volume=caller.avg_daily_volume,
            publication_date=caller.publication_date,
            float_shares=caller.float_shares,
            float_as_of=caller.float_as_of,
            float_source="caller" if caller.float_shares is not None else None,
            origin="caller",
            source=caller.source,
        )

    floats = sorted(parsed.float_rows, key=lambda f: f.as_of)
    rows: list[TrendRow] = []
    excluded = 0
    for settlement in sorted(merged):
        raw = merged[settlement]
        publication = raw["publication_date"] or scheduled_publication(settlement)
        if publication > as_of:
            excluded += 1
            continue
        float_shares, float_as_of, float_source = (
            raw["float_shares"],
            raw["float_as_of"],
            raw["float_source"],
        )
        if float_shares is None:
            dated = [f for f in floats if f.as_of <= settlement]
            if dated:
                chosen = dated[-1]
                float_shares, float_as_of, float_source = (
                    chosen.float_shares,
                    chosen.as_of,
                    f"caller:{chosen.source}",
                )
            elif implied_float is not None:
                float_shares, float_as_of, float_source = implied_float
        short_pct = raw["short_float_pct"]
        if short_pct is None and raw["shares_short"] is not None and float_shares:
            short_pct = raw["shares_short"] / float_shares * 100
        price_close, price_date = (prices or {}).get(settlement, (None, None))
        rows.append(
            TrendRow(
                settlement_date=settlement,
                publication_date=publication,
                publication_basis="caller" if raw["publication_date"] else "scheduled_estimate",
                availability_lag_days=(publication - settlement).days,
                shares_short=raw["shares_short"],
                shares_short_change=None,
                shares_short_change_pct=None,
                short_float_pct=short_pct,
                short_float_pct_change_pp=None,
                days_to_cover=raw["days_to_cover"],
                days_to_cover_change=None,
                avg_daily_volume=raw["avg_daily_volume"],
                float_shares=float_shares,
                float_as_of=float_as_of,
                float_source=float_source,
                price_close=price_close,
                price_date=price_date,
                price_change_pct=None,
                borrow_fee_pct=None,
                origin=raw["origin"],
                source=raw["source"],
            )
        )
    trend = rows[-limit:]
    updated: list[TrendRow] = trend[:1]
    for prior, current in zip(trend, trend[1:], strict=False):
        updated.append(
            current.model_copy(
                update=dict(
                    shares_short_change=_diff(current.shares_short, prior.shares_short),
                    shares_short_change_pct=_pct_change(current.shares_short, prior.shares_short),
                    short_float_pct_change_pp=_diff(current.short_float_pct, prior.short_float_pct),
                    days_to_cover_change=_diff(current.days_to_cover, prior.days_to_cover),
                    price_change_pct=_pct_change(current.price_close, prior.price_close),
                )
            )
        )
    return updated, excluded


def build_short_positioning(
    client: OneFinanceClient,
    symbol: str,
    *,
    as_of: date | None = None,
    limit: int = 25,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> ShortPositioning:
    symbol = normalize_symbol(symbol)
    if isinstance(limit, bool) or not 1 <= limit <= 100:
        raise InvalidArgumentError("Use a limit of 1 to 100 settlement dates.")
    try:
        parsed = ShortPositioningInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    as_of = as_of or datetime.now(UTC).date()
    errors: dict[str, str] = {}
    notes: list[str] = []
    provider_rows: list[ShortInterest] = []
    fetched_at: datetime | None = None
    implied_float: tuple[float, date, str] | None = None

    if parsed.include_provider:
        try:
            provider_rows = client._cached_fetch(
                cache_key=make_key("short_interest_history", symbol=symbol),
                endpoint="short_interest_history",
                no_cache=no_cache,
                provider_name=None,
                symbol=symbol,
                fetch_fn=lambda p: p.get_short_interest_history(symbol),
            )
            provider_rows = [r for r in provider_rows if r.settlement_date is not None]
            if provider_rows:
                fetched_at = max(r.fetched_at for r in provider_rows)
        except FinanceError as exc:
            errors["short_interest_history"] = exc.effective_code
        # Yahoo's snapshot carries short % of float; invert it for an
        # implied float dated at that settlement, and let its two
        # points backfill settlements the history route missed.
        try:
            snapshot = client.get_short_interest(symbol, no_cache=no_cache)
            if (
                snapshot.short_interest
                and snapshot.short_float_pct
                and snapshot.settlement_date is not None
            ):
                implied_float = (
                    snapshot.short_interest / (snapshot.short_float_pct / 100),
                    snapshot.settlement_date,
                    "implied_from_short_float_pct:yfinance",
                )
            known = {r.settlement_date for r in provider_rows}
            if snapshot.settlement_date is not None and snapshot.settlement_date not in known:
                provider_rows.append(snapshot)
        except FinanceError as exc:
            errors["short_interest"] = exc.effective_code
    else:
        notes.append("include_provider is false; only caller rows were used")

    prices: dict[date, tuple[float, date]] = {}
    settlements = sorted(
        {r.settlement_date for r in provider_rows if r.settlement_date}
        | {r.settlement_date for r in parsed.rows}
    )
    if parsed.include_price and settlements:
        try:
            bars = client.get_price_history(
                symbol,
                settlements[0] - timedelta(days=10),
                min(settlements[-1], as_of),
                no_cache=no_cache,
            )
            closes = sorted((b.date, b.close) for b in bars if b.close is not None)
            for settlement in settlements:
                prior = [(d, c) for d, c in closes if d <= settlement]
                if prior and (settlement - prior[-1][0]).days <= 7:
                    prices[settlement] = (prior[-1][1], prior[-1][0])
        except FinanceError as exc:
            errors["price_history"] = exc.effective_code

    rows, excluded = build_trend(
        provider_rows,
        parsed,
        as_of=as_of,
        limit=limit,
        prices=prices,
        implied_float=implied_float,
    )
    provider_source = provider_rows[0].source if provider_rows else None
    if provider_source == "nasdaq":
        notes.append(
            "Nasdaq table covers Nasdaq-listed symbols, about 25 settlement "
            "dates; FINRA's own files need its credentialed Query API and "
            "are not fetched"
        )
    elif provider_source == "yfinance":
        notes.append(
            "Yahoo snapshot only: current and prior-month settlements; "
            "supply caller rows for a longer trend"
        )
    float_basis = None
    if rows and any(r.float_shares is not None for r in rows):
        float_basis = next(r.float_source for r in reversed(rows) if r.float_source)
        if float_basis and float_basis.startswith("implied"):
            notes.append(
                "float is implied from Yahoo short % of float at its "
                "settlement date and applied to other settlements; "
                "supply float_rows for point-in-time float"
            )
    limitations = [
        "publication dates without a caller value are the FINRA Rule 4560 "
        "scheduled estimate (7th XNYS session after settlement), not an "
        "observed release timestamp",
        "borrow fees have no keyless provider source; borrow_fee_pct "
        "stays null and caller fees are listed separately",
    ]
    if not rows:
        status: Status = "unavailable"
    elif errors or excluded or len(rows) < 2:
        status = "partial"
    else:
        status = "ok"
    return ShortPositioning(
        symbol=symbol,
        status=status,
        as_of=as_of,
        rows=rows,
        borrow_fees=sorted(parsed.borrow_fees, key=lambda f: f.as_of),
        coverage=Coverage(
            provider_source=provider_source,
            provider_rows=len(provider_rows),
            caller_rows=len(parsed.rows),
            rows_returned=len(rows),
            rows_excluded_unpublished=excluded,
            earliest_settlement=rows[0].settlement_date if rows else None,
            latest_settlement=rows[-1].settlement_date if rows else None,
            latest_publication=rows[-1].publication_date if rows else None,
            float_basis=float_basis,
            price_rows=sum(1 for r in rows if r.price_close is not None),
            borrow_fee_status="caller_supplied" if parsed.borrow_fees else "pending_source",
            notes=notes,
        ),
        limitations=limitations,
        errors=errors,
        fetched_at=fetched_at,
    )
