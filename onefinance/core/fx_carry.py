"""FX carry: spot, forward points, rate differentials, hedged/unhedged (R094).

Spot comes from two labelled, never-merged sources. The official
reference is the Federal Reserve H.10 daily noon buying rate via FRED
(``DEX*`` series, Board of Governors of the Federal Reserve System;
verified live 2027-01-02 for JPY/EUR/GBP/CHF/CAD/AUD/NZD/MXN/CNY/INR/
KRW/TWD/NOK/DKK/SEK/ZAR): a fixing, not a tradable close. The keyless
FRED CSV carries no publication timestamp, so ``publication_date``
stays null and the fixing (observation) date is reported as coverage.
The market close is a Yahoo Finance currency quote (``JPY=X``,
``EURUSD=X``, ...) with its timestamp; Yahoo bid/ask fields can be
stale relative to the last price, so only the last price is used and
that is disclosed. Cross pairs without USD are derived from the two
USD legs of the same fixing source, with both leg dates shown.

Forward points are caller-supplied (in pips, scaling stated) or a
caller forward rate; without either, the forward is the covered-
interest-parity (CIP) implied forward from the rate differential,
labelled ``cip_implied`` — never presented as a market forward. When
both a market forward and rates exist, the CIP deviation (cross-
currency basis proxy) is reported. Short rates are FRED series chosen
by tenor bucket (overnight/policy for <=31 days, 3-month beyond) with
code, label, frequency and observation date preserved; a candidate
whose latest observation is over 180 days old is rejected as
discontinued (the euro-area and UK 3-month OECD interbank series end
2026-01 on FRED, verified live 2027-01-02) and the next candidate is
used with the tenor mismatch disclosed. Caller rates override with
their source preserved.

Carry is for a long-base / short-quote position (borrow quote, invest
base), stated in the report. Unhedged carry is the rate differential
plus a separate spot-move scenario table; hedged carry locks the
forward premium/discount, so its excess over funding is zero under
CIP and any nonzero value is the CIP deviation. Option volatility is
caller-supplied only (no FX option feed is connected); without it,
carry-to-vol uses realized volatility from the official fixing
history, labelled realized, or stays null. Quote convention is
explicit (spot = quote currency per one base currency) and a caller
spot near the reciprocal of the reference is rejected as an inverted
convention (USDJPY vs JPYUSD). Unknowns stay null, never zero. No
investment conclusion is made.
"""

from __future__ import annotations

import math
import re
import statistics
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Amount = Annotated[float, Field(allow_inf_nan=False)]

# FRED H.10 DEX series: code and whether the value is foreign currency
# per USD ("per_usd") or USD per foreign currency ("usd_per").
_DEX: dict[str, tuple[str, str]] = {
    "JPY": ("DEXJPUS", "per_usd"),
    "EUR": ("DEXUSEU", "usd_per"),
    "GBP": ("DEXUSUK", "usd_per"),
    "CHF": ("DEXSZUS", "per_usd"),
    "CAD": ("DEXCAUS", "per_usd"),
    "AUD": ("DEXUSAL", "usd_per"),
    "NZD": ("DEXUSNZ", "usd_per"),
    "MXN": ("DEXMXUS", "per_usd"),
    "CNY": ("DEXCHUS", "per_usd"),
    "INR": ("DEXINUS", "per_usd"),
    "KRW": ("DEXKOUS", "per_usd"),
    "TWD": ("DEXTAUS", "per_usd"),
    "NOK": ("DEXNOUS", "per_usd"),
    "DKK": ("DEXDNUS", "per_usd"),
    "SEK": ("DEXSDUS", "per_usd"),
    "ZAR": ("DEXSFUS", "per_usd"),
}

# Yahoo currency symbols quoted as USD pairs (value = quote per base
# for the canonical pair shown). Only direct USD pairs are fetched.
_YAHOO: dict[tuple[str, str], str] = {
    ("USD", "JPY"): "JPY=X",
    ("EUR", "USD"): "EURUSD=X",
    ("GBP", "USD"): "GBPUSD=X",
    ("USD", "CHF"): "CHF=X",
    ("USD", "CAD"): "CAD=X",
    ("AUD", "USD"): "AUDUSD=X",
    ("NZD", "USD"): "NZDUSD=X",
    ("USD", "MXN"): "MXN=X",
    ("USD", "CNY"): "CNY=X",
    ("USD", "INR"): "INR=X",
    ("USD", "KRW"): "KRW=X",
    ("USD", "TWD"): "TWD=X",
    ("USD", "NOK"): "NOK=X",
    ("USD", "DKK"): "DKK=X",
    ("USD", "SEK"): "SEK=X",
    ("USD", "ZAR"): "ZAR=X",
}

# Short-rate candidates per currency: (FRED code, label, tenor days,
# frequency). Ordered within each tenor bucket; stale (>180d) series
# are rejected and the next candidate is tried.
_RATES: dict[str, dict[str, list[tuple[str, str, int, str]]]] = {
    "USD": {
        "overnight": [
            ("SOFR", "Secured Overnight Financing Rate", 1, "daily"),
            ("DFF", "Federal Funds Effective Rate", 1, "daily"),
        ],
        "three_month": [
            ("DGS3MO", "3-Month Treasury Constant Maturity Rate", 90, "daily"),
            ("IR3TIB01USM156N", "3-month interbank rate (OECD)", 90, "monthly"),
        ],
    },
    "EUR": {
        "overnight": [("ECBDFR", "ECB Deposit Facility Rate", 1, "daily")],
        "three_month": [
            ("IR3TIB01EZM156N", "3-month interbank rate, euro area (OECD)", 90, "monthly"),
            ("ECBDFR", "ECB Deposit Facility Rate (policy proxy)", 1, "daily"),
        ],
    },
    "JPY": {
        "overnight": [
            ("IRSTCI01JPM156N", "Overnight call money rate (OECD)", 1, "monthly"),
            ("IR3TIB01JPM156N", "3-month interbank rate (OECD)", 90, "monthly"),
        ],
        "three_month": [("IR3TIB01JPM156N", "3-month interbank rate (OECD)", 90, "monthly")],
    },
    "GBP": {
        "overnight": [("IUDSOIA", "Sterling Overnight Index Average (SONIA)", 1, "daily")],
        "three_month": [
            ("IR3TIB01GBM156N", "3-month interbank rate (OECD)", 90, "monthly"),
            ("IUDSOIA", "SONIA (overnight proxy)", 1, "daily"),
        ],
    },
    "CAD": {
        "overnight": [("IRSTCI01CAM156N", "Overnight interbank rate (OECD)", 1, "monthly")],
        "three_month": [("IR3TIB01CAM156N", "3-month interbank rate (OECD)", 90, "monthly")],
    },
    "AUD": {
        "overnight": [("IRSTCI01AUM156N", "Overnight interbank rate (OECD)", 1, "monthly")],
        "three_month": [("IR3TIB01AUM156N", "3-month interbank rate (OECD)", 90, "monthly")],
    },
    "NZD": {
        "overnight": [("IR3TIB01NZM156N", "3-month interbank rate (OECD)", 90, "monthly")],
        "three_month": [("IR3TIB01NZM156N", "3-month interbank rate (OECD)", 90, "monthly")],
    },
    "CHF": {
        "overnight": [("IR3TIB01CHM156N", "3-month interbank rate (OECD)", 90, "monthly")],
        "three_month": [("IR3TIB01CHM156N", "3-month interbank rate (OECD)", 90, "monthly")],
    },
}

SUPPORTED_CURRENCIES = ("USD", *sorted(_DEX))


class FxCarryInputs(FinanceModel):
    pair: str = Field(min_length=6, max_length=7)
    tenor_days: int = Field(default=90, ge=1, le=1825)
    valuation_date: date | None = None
    spot_basis: Literal["official_reference", "market_close", "caller"] = "official_reference"
    caller_spot: Amount | None = Field(default=None, gt=0)
    caller_spot_source: str | None = None
    forward_points_pips: Amount | None = None
    forward_rate: Amount | None = Field(default=None, gt=0)
    forward_source: str | None = None
    base_rate_pct: Amount | None = Field(default=None, gt=-20, lt=100)
    base_rate_source: str | None = None
    quote_rate_pct: Amount | None = Field(default=None, gt=-20, lt=100)
    quote_rate_source: str | None = None
    option_vol_pct: Amount | None = Field(default=None, gt=0, lt=500)
    option_vol_source: str | None = None
    spot_scenarios_pct: list[Amount] = [-5.0, -2.0, 0.0, 2.0, 5.0]
    include_market_close: bool = True
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> FxCarryInputs:
        cleaned = re.sub(r"[/\-_ ]", "", self.pair.strip().upper())
        if not re.fullmatch(r"[A-Z]{6}", cleaned):
            raise ValueError("pair must be six letters, e.g. USDJPY or EUR/USD")
        base, quote = cleaned[:3], cleaned[3:]
        if base == quote:
            raise ValueError("pair base and quote currencies must differ")
        for ccy in (base, quote):
            if ccy not in SUPPORTED_CURRENCIES:
                raise ValueError(
                    f"unsupported currency {ccy}; supported: {', '.join(SUPPORTED_CURRENCIES)}"
                )
        if self.forward_points_pips is not None and self.forward_rate is not None:
            raise ValueError("supply forward_points_pips or forward_rate, not both")
        if self.spot_basis == "caller" and self.caller_spot is None:
            raise ValueError("spot_basis caller requires caller_spot")
        if len(self.spot_scenarios_pct) > 25:
            raise ValueError("at most 25 spot scenarios")
        return self

    @property
    def base(self) -> str:
        return re.sub(r"[/\-_ ]", "", self.pair.strip().upper())[:3]

    @property
    def quote(self) -> str:
        return re.sub(r"[/\-_ ]", "", self.pair.strip().upper())[3:]


class SpotQuote(FinanceModel):
    basis: Literal["official_reference", "market_close", "caller", "derived_cross"]
    rate: float | None  # quote currency per one base currency
    fixing_source: str | None
    fixing_date: date | None
    publication_date: date | None  # null when the source gives none
    timestamp: datetime | None
    series_code: str | None
    coverage: str
    stale_days: int | None


class RateQuote(FinanceModel):
    currency: str
    rate_pct: float | None
    series_code: str | None
    label: str | None
    tenor_days: int | None
    frequency: str | None
    observation_date: date | None
    source: str | None
    tenor_mismatch: bool
    stale_days: int | None


class ScenarioRow(FinanceModel):
    spot_move_pct: float  # change in spot (quote per base) over the tenor
    unhedged_total_return_pct: float | None  # horizon, excess over quote funding


class FxCarryReport(FinanceModel):
    status: Literal["ok", "partial"]
    pair: str
    base_currency: str
    quote_currency: str
    convention: str
    pip_size: float
    position_basis: str
    tenor_days: int
    valuation_date: date
    spot_used: SpotQuote
    official_reference_spot: SpotQuote
    market_close_spot: SpotQuote | None
    spot_basis_divergence_pct: float | None
    base_rate: RateQuote
    quote_rate: RateQuote
    rate_differential_pct: float | None  # base minus quote, annualized pp
    forward_rate: float | None
    forward_points_pips: float | None
    forward_basis: Literal["caller_points", "caller_rate", "cip_implied"] | None
    forward_source: str | None
    cip_forward_rate: float | None
    cip_deviation_bp: float | None
    forward_premium_pct_annualized: float | None
    unhedged_carry_pct_annualized: float | None
    unhedged_carry_horizon_pct: float | None
    breakeven_spot_move_pct: float | None
    hedged_carry_pct_annualized: float | None
    hedged_carry_horizon_pct: float | None
    scenarios: list[ScenarioRow]
    option_vol_pct: float | None
    option_vol_source: str | None
    realized_vol_pct: float | None
    realized_vol_observations: int
    carry_to_vol: float | None
    carry_to_vol_basis: str | None
    illustrative: bool
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = {
            s
            for s in (
                self.spot_used.fixing_source,
                self.base_rate.source,
                self.quote_rate.source,
                self.forward_source,
            )
            if s
        }
        return dict(sources=sorted(sources), rows=1, partial=self.status != "ok")


def _pip_size(quote: str) -> float:
    return 0.01 if quote == "JPY" else 0.0001


def _latest_observed(client: Any, code: str, limit: int, no_cache: bool) -> list[Any]:
    series = client.get_macro_series(code, limit=limit, no_cache=no_cache)
    return [o for o in series.observations if o.value is not None]


def _usd_leg(
    client: Any, ccy: str, no_cache: bool, limit: int = 5
) -> tuple[float, date, str, list[Any]] | None:
    """Foreign currency per USD from the H.10 fixing, plus history rows."""
    if ccy == "USD":
        return 1.0, date.today(), "USD", []
    code, direction = _DEX[ccy]
    try:
        rows = _latest_observed(client, code, limit, no_cache)
    except FinanceError:
        return None
    if not rows:
        return None
    latest = rows[0]
    per_usd = latest.value if direction == "per_usd" else 1.0 / latest.value
    return per_usd, latest.period, code, rows


def _official_spot(
    client: Any, base: str, quote: str, valuation: date, no_cache: bool
) -> tuple[SpotQuote, list[float]]:
    """Official reference spot and fixing history (for realized vol)."""
    history: list[float] = []
    if client is None:
        return (
            SpotQuote(
                basis="official_reference",
                rate=None,
                fixing_source=None,
                fixing_date=None,
                publication_date=None,
                timestamp=None,
                series_code=None,
                coverage="no client supplied; official fixing not fetched",
                stale_days=None,
            ),
            history,
        )
    # History from the non-USD leg when the pair involves USD.
    hist_ccy = quote if base == "USD" else base if quote == "USD" else None
    base_leg = _usd_leg(client, base, no_cache, limit=95 if hist_ccy == base else 5)
    quote_leg = _usd_leg(client, quote, no_cache, limit=95 if hist_ccy == quote else 5)
    if base_leg is None or quote_leg is None:
        failed = base if base_leg is None else quote
        return (
            SpotQuote(
                basis="official_reference",
                rate=None,
                fixing_source="Federal Reserve H.10 via FRED",
                fixing_date=None,
                publication_date=None,
                timestamp=None,
                series_code=_DEX.get(failed, (None,))[0],
                coverage=f"H.10 fixing for {failed} unavailable from FRED",
                stale_days=None,
            ),
            history,
        )
    base_per_usd, base_date, base_code, base_rows = base_leg
    quote_per_usd, quote_date, quote_code, quote_rows = quote_leg
    rate = quote_per_usd / base_per_usd
    cross = base != "USD" and quote != "USD"
    fixing_date = (
        min(base_date, quote_date) if cross else (quote_date if base == "USD" else base_date)
    )
    rows = quote_rows if hist_ccy == quote else base_rows
    if rows:
        direction = _DEX[hist_ccy][1] if hist_ccy else "per_usd"
        values = [r.value for r in reversed(rows)]
        # Convert history to quote-per-base for return computation;
        # sign flips do not change volatility, only the level does.
        if base == "USD":
            history = [v if direction == "per_usd" else 1.0 / v for v in values]
        elif quote == "USD":
            history = [1.0 / v if direction == "per_usd" else v for v in values]
    codes = f"{base_code}/{quote_code}" if cross else (quote_code if base == "USD" else base_code)
    return (
        SpotQuote(
            basis="derived_cross" if cross else "official_reference",
            rate=rate,
            fixing_source=(
                "Board of Governors of the Federal Reserve System, H.10 daily "
                "noon buying rates via FRED"
            ),
            fixing_date=fixing_date,
            publication_date=None,
            timestamp=None,
            series_code=codes,
            coverage=(
                f"H.10 fixing {fixing_date.isoformat()}"
                + (
                    f" (legs {base} {base_date.isoformat()}, {quote} {quote_date.isoformat()}; "
                    "cross derived, not a published fixing)"
                    if cross
                    else "; noon buying rate, not a tradable close"
                )
                + "; FRED keyless CSV gives no publication timestamp"
            ),
            stale_days=(valuation - fixing_date).days,
        ),
        history,
    )


def _market_spot(
    client: Any, base: str, quote: str, valuation: date, no_cache: bool
) -> SpotQuote | None:
    if client is None:
        return None
    symbol = _YAHOO.get((base, quote))
    inverted = False
    if symbol is None:
        symbol = _YAHOO.get((quote, base))
        inverted = symbol is not None
    if symbol is None:
        return SpotQuote(
            basis="market_close",
            rate=None,
            fixing_source="Yahoo Finance",
            fixing_date=None,
            publication_date=None,
            timestamp=None,
            series_code=None,
            coverage="no Yahoo USD-pair symbol for this cross; market close not fetched",
            stale_days=None,
        )
    try:
        quote_row = client.get_quote(symbol, provider="yfinance", no_cache=no_cache)
    except FinanceError:
        return SpotQuote(
            basis="market_close",
            rate=None,
            fixing_source="Yahoo Finance",
            fixing_date=None,
            publication_date=None,
            timestamp=None,
            series_code=symbol,
            coverage=f"Yahoo quote {symbol} unavailable",
            stale_days=None,
        )
    price = quote_row.price
    rate = (1.0 / price) if (price and inverted) else price
    stamp = quote_row.timestamp
    return SpotQuote(
        basis="market_close",
        rate=rate,
        fixing_source="Yahoo Finance market quote (last price)",
        fixing_date=stamp.date() if stamp else None,
        publication_date=None,
        timestamp=stamp,
        series_code=symbol,
        coverage=(
            f"Yahoo {symbol} last price"
            + (" inverted to pair convention" if inverted else "")
            + "; market close/last, not an official fixing; Yahoo bid/ask "
            "fields can be stale and are not used"
        ),
        stale_days=(valuation - stamp.date()).days if stamp else None,
    )


def _rate(
    client: Any,
    ccy: str,
    tenor_days: int,
    valuation: date,
    caller_pct: float | None,
    caller_source: str | None,
    no_cache: bool,
    missing: list[str],
) -> RateQuote:
    if caller_pct is not None:
        return RateQuote(
            currency=ccy,
            rate_pct=caller_pct,
            series_code=None,
            label="caller-supplied short rate",
            tenor_days=tenor_days,
            frequency=None,
            observation_date=None,
            source=caller_source or "caller_supplied",
            tenor_mismatch=False,
            stale_days=None,
        )
    bucket = "overnight" if tenor_days <= 31 else "three_month"
    candidates = _RATES.get(ccy, {}).get(bucket, [])
    if client is None or not candidates:
        missing.append(f"{ccy.lower()}_rate")
        return RateQuote(
            currency=ccy,
            rate_pct=None,
            series_code=None,
            label=None,
            tenor_days=None,
            frequency=None,
            observation_date=None,
            source=None,
            tenor_mismatch=False,
            stale_days=None,
        )
    rejected: list[str] = []
    for code, label, rate_tenor, frequency in candidates:
        try:
            rows = _latest_observed(client, code, 5, no_cache)
        except FinanceError:
            rejected.append(f"{code}:fetch_failed")
            continue
        if not rows:
            rejected.append(f"{code}:no_observations")
            continue
        latest = rows[0]
        age = (valuation - latest.period).days
        if age > 180:
            rejected.append(f"{code}:stale_{age}d_rejected_as_discontinued")
            continue
        mismatch = abs(rate_tenor - tenor_days) > max(31, tenor_days // 2)
        return RateQuote(
            currency=ccy,
            rate_pct=latest.value,
            series_code=code,
            label=label + (f" (rejected: {', '.join(rejected)})" if rejected else ""),
            tenor_days=rate_tenor,
            frequency=frequency,
            observation_date=latest.period,
            source=f"fred:{code}",
            tenor_mismatch=mismatch,
            stale_days=age,
        )
    missing.append(f"{ccy.lower()}_rate")
    return RateQuote(
        currency=ccy,
        rate_pct=None,
        series_code=None,
        label=f"no current FRED short rate for {ccy} ({'; '.join(rejected)})",
        tenor_days=None,
        frequency=None,
        observation_date=None,
        source=None,
        tenor_mismatch=False,
        stale_days=None,
    )


def build_fx_carry(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None,
    *,
    no_cache: bool = False,
) -> FxCarryReport:
    try:
        parsed = FxCarryInputs.model_validate(inputs or {})
    except ValidationError as exc:
        raise InvalidArgumentError(f"Invalid fx-carry inputs: {exc.errors()[0]['msg']}") from exc
    base, quote = parsed.base, parsed.quote
    valuation = parsed.valuation_date or date.today()
    pip = _pip_size(quote)
    missing: list[str] = []
    disclosures: list[str] = [
        f"Convention: {base}{quote} spot is {quote} per one {base}; pip size {pip:g} "
        f"({quote} terms); forward points are in pips, forward = spot + points x pip.",
        "Position basis: long base currency funded in quote currency. Unhedged "
        "carry is the rate differential before any spot move; the scenario "
        "table adds spot moves separately. Hedged carry sells the base "
        "forward, locking the forward premium/discount.",
        "Official reference (H.10 noon buying fixing) and market close "
        "(Yahoo last price) are reported separately and never averaged; "
        "carry uses the selected spot_basis only.",
        "Rates are simple-interest annualized percentages; CIP uses "
        "ACT/360: F = S x (1 + r_quote x T) / (1 + r_base x T).",
    ]

    official, history = _official_spot(client, base, quote, valuation, no_cache)
    market = (
        _market_spot(client, base, quote, valuation, no_cache)
        if parsed.include_market_close
        else None
    )
    if official.rate is None:
        missing.append("official_reference_spot")

    # Convention guard: a caller spot near the reciprocal of the
    # reference is an inverted pair (JPYUSD supplied for USDJPY).
    if parsed.caller_spot is not None and official.rate:
        ratio = parsed.caller_spot / official.rate
        if abs(parsed.caller_spot * official.rate - 1.0) < 0.05 and abs(ratio - 1.0) > 0.2:
            raise InvalidArgumentError(
                f"caller_spot {parsed.caller_spot:g} looks like {quote}{base} "
                f"(reciprocal of the {base}{quote} reference {official.rate:g}); "
                "check the quote convention"
            )
        if abs(ratio - 1.0) > 0.25:
            disclosures.append(
                f"caller_spot deviates {100 * (ratio - 1):.1f}% from the official "
                "reference; verify convention and date before relying on it."
            )

    if parsed.spot_basis == "caller":
        spot_used = SpotQuote(
            basis="caller",
            rate=parsed.caller_spot,
            fixing_source=parsed.caller_spot_source or "caller_supplied",
            fixing_date=None,
            publication_date=None,
            timestamp=None,
            series_code=None,
            coverage="caller-supplied spot; source preserved, not verified",
            stale_days=None,
        )
    elif parsed.spot_basis == "market_close":
        spot_used = market or SpotQuote(
            basis="market_close",
            rate=None,
            fixing_source=None,
            fixing_date=None,
            publication_date=None,
            timestamp=None,
            series_code=None,
            coverage="market close not fetched (include_market_close is false)",
            stale_days=None,
        )
    else:
        spot_used = official
    spot = spot_used.rate
    if spot is None:
        missing.append("spot")

    divergence = None
    if official.rate and market is not None and market.rate:
        divergence = 100.0 * (market.rate / official.rate - 1.0)
        if abs(divergence) > 2.0:
            disclosures.append(
                f"Market close diverges {divergence:.2f}% from the official fixing; "
                "the fixing may be several days old (holidays) — check dates."
            )

    base_rate = _rate(
        client,
        base,
        parsed.tenor_days,
        valuation,
        parsed.base_rate_pct,
        parsed.base_rate_source,
        no_cache,
        missing,
    )
    quote_rate = _rate(
        client,
        quote,
        parsed.tenor_days,
        valuation,
        parsed.quote_rate_pct,
        parsed.quote_rate_source,
        no_cache,
        missing,
    )
    for rate in (base_rate, quote_rate):
        if rate.tenor_mismatch:
            disclosures.append(
                f"{rate.currency} rate tenor ({rate.tenor_days}d, {rate.series_code}) "
                f"does not match the {parsed.tenor_days}d carry tenor; the "
                "differential is an approximation."
            )
        if rate.stale_days is not None and rate.stale_days > 45:
            disclosures.append(
                f"{rate.currency} rate observation is {rate.stale_days} days old "
                f"({rate.observation_date}); monthly OECD series lag publication."
            )

    years = parsed.tenor_days / 360.0
    rb = base_rate.rate_pct / 100.0 if base_rate.rate_pct is not None else None
    rq = quote_rate.rate_pct / 100.0 if quote_rate.rate_pct is not None else None
    differential = (
        base_rate.rate_pct - quote_rate.rate_pct
        if base_rate.rate_pct is not None and quote_rate.rate_pct is not None
        else None
    )

    cip_forward = None
    if spot is not None and rb is not None and rq is not None:
        cip_forward = spot * (1 + rq * years) / (1 + rb * years)

    forward = None
    forward_basis: Literal["caller_points", "caller_rate", "cip_implied"] | None = None
    forward_source = parsed.forward_source
    if parsed.forward_rate is not None:
        forward, forward_basis = parsed.forward_rate, "caller_rate"
        forward_source = forward_source or "caller_supplied"
    elif parsed.forward_points_pips is not None and spot is not None:
        forward = spot + parsed.forward_points_pips * pip
        forward_basis = "caller_points"
        forward_source = forward_source or "caller_supplied"
    elif cip_forward is not None:
        forward, forward_basis = cip_forward, "cip_implied"
        forward_source = (
            "covered interest parity from the rate differential (implied, not a market forward)"
        )
        disclosures.append(
            "No market forward supplied: the forward is CIP-implied from the "
            "rate differential, so hedged excess carry is zero by construction "
            "and is not evidence about market forward points."
        )
    if forward is None:
        missing.append("forward")
    forward_points = (forward - spot) / pip if forward is not None and spot is not None else None
    cip_deviation_bp = (
        10000.0 * (forward / cip_forward - 1.0)
        if forward is not None and cip_forward and forward_basis != "cip_implied"
        else None
    )
    forward_premium = (
        100.0 * (forward / spot - 1.0) / years if forward is not None and spot else None
    )

    unhedged_ann = differential
    unhedged_horizon = None
    breakeven = None
    if rb is not None and rq is not None:
        # Excess return over quote funding if spot is unchanged.
        unhedged_horizon = 100.0 * ((1 + rb * years) / (1 + rq * years) - 1.0)
        breakeven = 100.0 * ((1 + rq * years) / (1 + rb * years) - 1.0)
    hedged_horizon = None
    hedged_ann = None
    if forward is not None and spot and rb is not None and rq is not None:
        hedged_horizon = 100.0 * ((forward / spot) * (1 + rb * years) / (1 + rq * years) - 1.0)
        hedged_ann = hedged_horizon / years

    scenarios = []
    for move in parsed.spot_scenarios_pct:
        total = None
        if rb is not None and rq is not None:
            total = 100.0 * ((1 + move / 100.0) * (1 + rb * years) / (1 + rq * years) - 1.0)
        scenarios.append(ScenarioRow(spot_move_pct=move, unhedged_total_return_pct=total))

    realized_vol = None
    returns = [
        math.log(history[i] / history[i - 1])
        for i in range(1, len(history))
        if history[i] > 0 and history[i - 1] > 0
    ]
    if len(returns) >= 20:
        realized_vol = 100.0 * statistics.stdev(returns) * math.sqrt(252)
    option_vol = parsed.option_vol_pct
    if option_vol is None:
        disclosures.append(
            "No FX option volatility feed is connected; option_vol_pct is "
            "caller-supplied only and stays null without it."
        )
    carry_to_vol = None
    carry_to_vol_basis = None
    vol_for_ratio = option_vol if option_vol is not None else realized_vol
    if unhedged_ann is not None and vol_for_ratio:
        carry_to_vol = unhedged_ann / vol_for_ratio
        carry_to_vol_basis = (
            "option_vol_caller" if option_vol is not None else "realized_vol_official_fixing"
        )

    if parsed.illustrative:
        disclosures.append("illustrative: caller inputs are not market data.")
    status: Literal["ok", "partial"] = "partial" if missing else "ok"
    return FxCarryReport(
        status=status,
        pair=f"{base}{quote}",
        base_currency=base,
        quote_currency=quote,
        convention=f"spot = {quote} per one {base}",
        pip_size=pip,
        position_basis=f"long {base}, funded in {quote}",
        tenor_days=parsed.tenor_days,
        valuation_date=valuation,
        spot_used=spot_used,
        official_reference_spot=official,
        market_close_spot=market,
        spot_basis_divergence_pct=divergence,
        base_rate=base_rate,
        quote_rate=quote_rate,
        rate_differential_pct=differential,
        forward_rate=forward,
        forward_points_pips=forward_points,
        forward_basis=forward_basis,
        forward_source=forward_source,
        cip_forward_rate=cip_forward,
        cip_deviation_bp=cip_deviation_bp,
        forward_premium_pct_annualized=forward_premium,
        unhedged_carry_pct_annualized=unhedged_ann,
        unhedged_carry_horizon_pct=unhedged_horizon,
        breakeven_spot_move_pct=breakeven,
        hedged_carry_pct_annualized=hedged_ann,
        hedged_carry_horizon_pct=hedged_horizon,
        scenarios=scenarios,
        option_vol_pct=option_vol,
        option_vol_source=parsed.option_vol_source if option_vol is not None else None,
        realized_vol_pct=realized_vol,
        realized_vol_observations=len(returns),
        carry_to_vol=carry_to_vol,
        carry_to_vol_basis=carry_to_vol_basis,
        illustrative=parsed.illustrative,
        missing=sorted(set(missing)),
        disclosures=disclosures,
    )
