"""Bond relative value from caller terms or a constructed Treasury par bond (R090).

Identifier resolution is format-only: a CUSIP/ISIN is normalised and its
check digit verified, but no reference data (issuer, coupon, maturity)
is looked up or invented, because no licensed bond reference feed is
connected. Bond terms are caller-supplied with their source preserved,
or — in ``treasury_par_reference`` mode — explicitly constructed as a
semiannual par bond whose coupon is the interpolated Treasury par
yield at the requested tenor. Cash flows, clean/dirty prices (both
yield-to-price and price-to-yield), accrued interest under the stated
day count, Macaulay/modified/effective duration, convexity, DV01,
key-rate DV01, benchmark (G-)spread against the interpolated Treasury
par curve, parallel and key-rate rate shocks by full repricing, and
yield-to-call/worst for a complete call schedule are computed locally.
OAS is not computed: without a volatility model it would be invented,
so callable results disclose that instead. Caller terms are not sent
to providers or written to the shared cache; only the Treasury curve
is fetched. No investment conclusion is made.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from math import isfinite
from typing import TYPE_CHECKING, Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationError, model_validator

from onefinance._clock import get_clock
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import Currency, FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Amount = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial"]
type DayCount = Literal["30/360", "ACT/ACT", "ACT/360", "ACT/365"]

KEY_TENORS = [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 20.0, 30.0]
_TREASURY_TENORS = {
    "month_1": 1 / 12,
    "month_1_5": 1.5 / 12,
    "month_2": 2 / 12,
    "month_3": 0.25,
    "month_4": 4 / 12,
    "month_6": 0.5,
    "year_1": 1.0,
    "year_2": 2.0,
    "year_3": 3.0,
    "year_5": 5.0,
    "year_7": 7.0,
    "year_10": 10.0,
    "year_20": 20.0,
    "year_30": 30.0,
}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class IdentifierInput(FinanceModel):
    type: Literal["cusip", "isin", "ticker", "internal"]
    value: Label


class CallOption(FinanceModel):
    date: date
    price: Amount = Field(default=100.0, gt=0)


class BondTerms(FinanceModel):
    """Caller-supplied bond terms; source is preserved, never verified."""

    identifier: IdentifierInput | None = None
    issuer: str | None = None
    sector: str | None = None
    rating: str | None = None
    currency: Currency = "USD"
    coupon_rate_pct: Amount = Field(ge=0, le=100)
    frequency: int = Field(default=2)
    maturity_date: date
    settlement_date: date | None = None
    issue_date: date | None = None
    face: Amount = Field(default=100.0, gt=0)
    redemption: Amount = Field(default=100.0, gt=0)
    day_count: DayCount = "ACT/ACT"
    clean_price: Amount | None = Field(default=None, gt=0)
    yield_pct: Amount | None = Field(default=None, gt=-50, lt=1000)
    spread_bp: Amount | None = None
    call_schedule: list[CallOption] = []
    source: str | None = None
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> BondTerms:
        if self.frequency not in (0, 1, 2, 4, 12):
            raise ValueError("frequency must be 0 (zero coupon), 1, 2, 4 or 12")
        if self.coupon_rate_pct == 0 and self.frequency == 0:
            pass
        elif self.frequency == 0:
            raise ValueError("frequency 0 is only for zero-coupon bonds")
        if self.issue_date and self.issue_date >= self.maturity_date:
            raise ValueError("issue_date must precede maturity_date")
        dates = [c.date for c in self.call_schedule]
        if dates != sorted(set(dates)):
            raise ValueError("call_schedule dates must be unique and increasing")
        return self


class CurvePoint(FinanceModel):
    tenor_years: Amount = Field(gt=0, le=100)
    yield_pct: Amount


class BenchmarkInput(FinanceModel):
    """Caller benchmark curve; overrides the fetched Treasury curve."""

    points: list[CurvePoint] = Field(min_length=1)
    source: str | None = None
    as_of: date | None = None


class KeyRateShock(FinanceModel):
    tenor_years: Amount = Field(gt=0, le=100)
    shock_bp: Amount


class BondInputs(FinanceModel):
    mode: Literal["caller_terms", "treasury_par_reference"] = "caller_terms"
    bond: BondTerms | None = None
    tenor_years: Amount | None = Field(default=None, gt=0, le=30)
    settlement_date: date | None = None
    benchmark: BenchmarkInput | None = None
    include_benchmark: bool = True
    shocks_bp: list[Amount] = [-100.0, -50.0, -25.0, 25.0, 50.0, 100.0]
    key_tenors_years: list[Amount] = list(KEY_TENORS)
    key_rate_shocks: list[KeyRateShock] = [
        KeyRateShock(tenor_years=t, shock_bp=50.0) for t in (2.0, 5.0, 10.0, 30.0)
    ]

    @model_validator(mode="after")
    def _check(self) -> BondInputs:
        if self.mode == "caller_terms" and self.bond is None:
            raise ValueError("caller_terms mode requires bond terms")
        if self.mode == "treasury_par_reference":
            if self.tenor_years is None:
                raise ValueError("treasury_par_reference mode requires tenor_years")
            if abs(self.tenor_years * 12 - round(self.tenor_years * 12)) > 1e-9:
                raise ValueError("tenor_years must be a whole number of months")
        if len(self.shocks_bp) > 24 or len(self.key_rate_shocks) > 24:
            raise ValueError("at most 24 shocks of each kind")
        tenors = self.key_tenors_years
        if not tenors or tenors != sorted(set(tenors)) or tenors[0] <= 0:
            raise ValueError("key_tenors_years must be positive, unique and increasing")
        return self


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


class IdentifierResolution(FinanceModel):
    type: str
    value: str
    format_valid: bool
    check_digit_valid: bool | None
    country: str | None = None
    cusip_issuer_number: str | None = None
    cusip_issue_number: str | None = None
    resolution: str = "format_only"
    reference_data_available: bool = False
    note: str = (
        "Format and check digit only; no reference feed is connected, so "
        "issuer and terms are caller-supplied, never inferred."
    )


class CashFlow(FinanceModel):
    date: date
    years_from_settlement: float
    coupon: float
    principal: float
    total: float
    present_value: float


class BenchmarkCurve(FinanceModel):
    source: str
    as_of: date | None
    points: list[CurvePoint]
    interpolated_yield_pct: float | None
    interpolation: str
    extrapolated: bool
    spread_bp: float | None
    spread_basis: str = (
        "G-spread: bond yield minus linearly interpolated benchmark par "
        "yield at years to maturity; par yields are not spot rates, so "
        "this is not a Z-spread or OAS."
    )


class ShockResult(FinanceModel):
    shock_bp: float
    clean_price: float
    price_change_per_100: float
    price_change_pct: float
    duration_convexity_approx_pct: float
    method: str = "full_reprice"


class KeyRateExposure(FinanceModel):
    tenor_years: float
    dv01_per_100: float
    share_of_dv01_pct: float | None


class KeyRateShockResult(FinanceModel):
    tenor_years: float
    shock_bp: float
    clean_price: float
    price_change_per_100: float
    price_change_pct: float
    method: str = "full_reprice_triangular_key_rate_weights"


class CallAnalysis(FinanceModel):
    date: date
    call_price: float
    yield_to_call_pct: float


class BondRelativeValue(FinanceModel):
    status: Status
    mode: str
    constructed: bool
    identifier: IdentifierResolution | None
    issuer: str | None
    sector: str | None
    rating: str | None
    currency: str
    source: str | None
    illustrative: bool
    settlement_date: date
    maturity_date: date
    years_to_maturity: float
    coupon_rate_pct: float
    frequency: int
    day_count: str
    face: float
    redemption: float
    previous_coupon_date: date | None
    next_coupon_date: date | None
    accrued_interest: float
    clean_price: float
    dirty_price: float
    price_basis: str
    yield_to_maturity_pct: float
    supplied_yield_pct: float | None
    current_yield_pct: float | None
    macaulay_duration_years: float
    modified_duration: float
    effective_duration: float
    convexity: float
    effective_convexity: float
    dv01_per_100: float
    cash_flows: list[CashFlow]
    benchmark: BenchmarkCurve | None
    shocks: list[ShockResult]
    key_rate_dv01: list[KeyRateExposure]
    key_rate_shocks: list[KeyRateShockResult]
    calls: list[CallAnalysis]
    yield_to_worst_pct: float | None
    oas_bp: float | None = None
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = [s for s in (self.source, self.benchmark.source if self.benchmark else None) if s]
        return dict(
            sources=sorted(set(sources)),
            rows=len(self.cash_flows),
            partial=self.status != "ok",
        )


# ---------------------------------------------------------------------------
# Identifier format resolution
# ---------------------------------------------------------------------------

_CUSIP_VALUES = {c: i for i, c in enumerate("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ*@#")}


def _cusip_check_digit(body: str) -> int:
    total = 0
    for i, ch in enumerate(body):
        value = _CUSIP_VALUES[ch]
        if i % 2 == 1:
            value *= 2
        total += value // 10 + value % 10
    return (10 - total % 10) % 10


def _isin_check_digit(body: str) -> int:
    digits = "".join(str(int(ch, 36)) for ch in body)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        value = int(ch)
        if i % 2 == 0:
            value *= 2
        total += value // 10 + value % 10
    return (10 - total % 10) % 10


def resolve_identifier(identifier: IdentifierInput) -> IdentifierResolution:
    value = re.sub(r"[\s-]", "", identifier.value).upper()
    kind = identifier.type
    if kind == "cusip":
        valid = bool(re.fullmatch(r"[0-9A-Z*@#]{9}", value)) and value[-1].isdigit()
        check = _cusip_check_digit(value[:8]) == int(value[8]) if valid else None
        return IdentifierResolution(
            type=kind,
            value=value,
            format_valid=valid,
            check_digit_valid=check,
            cusip_issuer_number=value[:6] if valid else None,
            cusip_issue_number=value[6:8] if valid else None,
        )
    if kind == "isin":
        valid = bool(re.fullmatch(r"[A-Z]{2}[0-9A-Z]{9}[0-9]", value))
        check = _isin_check_digit(value[:11]) == int(value[11]) if valid else None
        embedded = value[2:11] if valid else ""
        cusip_ok = bool(re.fullmatch(r"[0-9A-Z*@#]{9}", embedded)) and embedded[-1].isdigit()
        return IdentifierResolution(
            type=kind,
            value=value,
            format_valid=valid,
            check_digit_valid=check,
            country=value[:2] if valid else None,
            cusip_issuer_number=embedded[:6] if cusip_ok else None,
            cusip_issue_number=embedded[6:8] if cusip_ok else None,
        )
    valid = bool(re.fullmatch(r"[A-Z0-9.\-=]{1,20}", value))
    return IdentifierResolution(type=kind, value=value, format_valid=valid, check_digit_valid=None)


# ---------------------------------------------------------------------------
# Schedule, day counts and pricing
# ---------------------------------------------------------------------------


def _add_months(day: date, months: int, anchor_day: int) -> date:
    total = day.year * 12 + (day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(anchor_day, calendar.monthrange(year, month)[1]))


def _thirty_360(start: date, end: date) -> float:
    d1 = min(start.day, 30)
    d2 = min(end.day, 30) if d1 == 30 else end.day
    return ((end.year - start.year) * 360 + (end.month - start.month) * 30 + (d2 - d1)) / 360


def year_fraction(start: date, end: date, day_count: str) -> float:
    if day_count == "30/360":
        return _thirty_360(start, end)
    if day_count == "ACT/360":
        return (end - start).days / 360
    if day_count == "ACT/365":
        return (end - start).days / 365
    # ACT/ACT (ISDA): split at year boundaries.
    total = 0.0
    cursor = start
    while cursor < end:
        boundary = date(cursor.year + 1, 1, 1)
        segment_end = min(boundary, end)
        total += (segment_end - cursor).days / (366 if calendar.isleap(cursor.year) else 365)
        cursor = segment_end
    return total


class _Schedule:
    """Coupon schedule and discount exponents from settlement."""

    def __init__(self, terms: BondTerms, settlement: date) -> None:
        if settlement >= terms.maturity_date:
            raise InvalidArgumentError("settlement_date must precede maturity_date.")
        if terms.issue_date and settlement < terms.issue_date:
            raise InvalidArgumentError("settlement_date precedes issue_date.")
        self.terms = terms
        self.settlement = settlement
        self.frequency = terms.frequency or 2
        self.coupon = terms.face * terms.coupon_rate_pct / 100 / self.frequency
        if terms.frequency == 0:
            # Semiannual compounding on the would-be coupon schedule, so a
            # maturity-aligned zero discounts by whole periods; no accrued.
            step = 6
            dates = [terms.maturity_date]
            while dates[-1] > settlement:
                dates.append(_add_months(dates[-1], -step, terms.maturity_date.day))
            self.previous = dates[-1]
            future = list(reversed(dates[:-1]))
            self.next = future[0]
            self.dates = future
            self.accrued = 0.0
            self.w = (self.next - settlement).days / (self.next - self.previous).days
            self.amounts = [
                (0.0, terms.redemption if d == terms.maturity_date else 0.0) for d in future
            ]
            return
        step = 12 // terms.frequency
        dates = [terms.maturity_date]
        while dates[-1] > settlement:
            dates.append(_add_months(dates[-1], -step, terms.maturity_date.day))
        self.previous = dates[-1]
        future = list(reversed(dates[:-1]))
        self.next = future[0]
        self.dates = future
        accrual_start = self.previous
        if terms.issue_date and terms.issue_date > self.previous:
            accrual_start = terms.issue_date
        self.accrued = self._accrued(accrual_start)
        self.w = self._remaining_fraction()
        self.amounts = [
            (self.coupon, terms.redemption if d == terms.maturity_date else 0.0) for d in future
        ]

    def _accrued(self, start: date) -> float:
        terms = self.terms
        if self.coupon == 0 or start == self.settlement:
            return 0.0
        if terms.day_count == "ACT/ACT":
            assert self.previous is not None and self.next is not None
            period = (self.next - self.previous).days
            return self.coupon * (self.settlement - start).days / period
        return (
            terms.face
            * terms.coupon_rate_pct
            / 100
            * year_fraction(start, self.settlement, terms.day_count)
        )

    def _remaining_fraction(self) -> float:
        terms = self.terms
        assert self.previous is not None and self.next is not None
        if terms.day_count == "ACT/ACT":
            return (self.next - self.settlement).days / (self.next - self.previous).days
        return max(
            0.0,
            min(1.0, self.frequency * year_fraction(self.settlement, self.next, terms.day_count)),
        )

    def exponents(self) -> list[float]:
        return [self.w + i for i in range(len(self.dates))]

    def years(self) -> list[float]:
        return [n / self.frequency for n in self.exponents()]

    def dirty_price(self, yield_fraction: float, shifts: list[float] | None = None) -> float:
        base = 1 + yield_fraction / self.frequency
        if base <= 0:
            raise InvalidArgumentError("Yield is at or below -100% per period.")
        total = 0.0
        for i, (n, (coupon, principal)) in enumerate(
            zip(self.exponents(), self.amounts, strict=True)
        ):
            shift = shifts[i] if shifts else 0.0
            total += (coupon + principal) / (1 + (yield_fraction + shift) / self.frequency) ** n
        return total

    def solve_yield(self, dirty: float, cash: list[tuple[float, float]] | None = None) -> float:
        """Bisection on yield (fraction); cash is (exponent, amount) pairs."""

        def price(y: float) -> float:
            if cash is None:
                return self.dirty_price(y)
            return float(sum(amount / (1 + y / self.frequency) ** n for n, amount in cash))

        low, high = -0.99 * self.frequency, 10.0
        if price(low) < dirty or price(high) > dirty:
            raise InvalidArgumentError("Price implies a yield outside the solvable range.")
        for _ in range(200):
            mid = (low + high) / 2
            if price(mid) > dirty:
                low = mid
            else:
                high = mid
        return (low + high) / 2


def key_rate_weights(years: float, tenors: list[float]) -> list[float]:
    """Triangular weights: a cash flow loads its neighbouring key tenors."""
    weights: list[float] = [0.0] * len(tenors)
    if years <= tenors[0]:
        weights[0] = 1.0
    elif years >= tenors[-1]:
        weights[-1] = 1.0
    else:
        for i in range(len(tenors) - 1):
            if tenors[i] <= years <= tenors[i + 1]:
                span = tenors[i + 1] - tenors[i]
                weights[i] = (tenors[i + 1] - years) / span
                weights[i + 1] = (years - tenors[i]) / span
                break
    return weights


def interpolate_curve(points: list[CurvePoint], tenor: float) -> tuple[float, bool]:
    ordered = sorted(points, key=lambda p: p.tenor_years)
    if tenor <= ordered[0].tenor_years:
        return ordered[0].yield_pct, tenor < ordered[0].tenor_years
    if tenor >= ordered[-1].tenor_years:
        return ordered[-1].yield_pct, tenor > ordered[-1].tenor_years
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.tenor_years <= tenor <= right.tenor_years:
            weight = (tenor - left.tenor_years) / (right.tenor_years - left.tenor_years)
            return left.yield_pct + weight * (right.yield_pct - left.yield_pct), False
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def _benchmark_points(
    client: OneFinanceClient | None, inputs: BondInputs, no_cache: bool
) -> tuple[list[CurvePoint], str, date | None, str | None]:
    """Return (points, source, as_of, error)."""
    if inputs.benchmark is not None:
        return (
            inputs.benchmark.points,
            inputs.benchmark.source or "caller_supplied",
            inputs.benchmark.as_of,
            None,
        )
    if client is None:
        return [], "unavailable", None, "NO_BENCHMARK_SOURCE"
    try:
        curve = client.get_treasury_curve(no_cache=no_cache)
    except FinanceError as exc:
        return [], "unavailable", None, exc.effective_code
    points = [
        CurvePoint(tenor_years=tenor, yield_pct=value)
        for key, tenor in _TREASURY_TENORS.items()
        if (value := curve.yields_pct.get(key)) is not None and isfinite(value)
    ]
    if not points:
        return [], curve.source, curve.as_of, "NO_TREASURY_YIELDS"
    return points, curve.source, curve.as_of, None


def _today() -> date:
    return get_clock().now().astimezone(ZoneInfo("America/New_York")).date()


def build_bond_relative_value(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None = None,
    *,
    no_cache: bool = False,
) -> BondRelativeValue:
    try:
        parsed = BondInputs.model_validate(inputs or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise InvalidArgumentError(f"Invalid bond inputs: {first['msg']}") from exc

    missing: list[str] = []
    disclosures: list[str] = []
    points: list[CurvePoint] = []
    bench_source = "unavailable"
    bench_as_of: date | None = None
    bench_error: str | None = None
    if parsed.include_benchmark or parsed.mode == "treasury_par_reference":
        points, bench_source, bench_as_of, bench_error = _benchmark_points(client, parsed, no_cache)

    constructed = parsed.mode == "treasury_par_reference"
    settlement = parsed.settlement_date or _today()
    if constructed:
        assert parsed.tenor_years is not None
        if not points:
            raise InvalidArgumentError(
                "treasury_par_reference needs a Treasury curve or caller benchmark points."
            )
        coupon, extrapolated = interpolate_curve(points, parsed.tenor_years)
        maturity = _add_months(settlement, round(parsed.tenor_years * 12), settlement.day)
        terms = BondTerms(
            coupon_rate_pct=coupon,
            frequency=2,
            maturity_date=maturity,
            settlement_date=settlement,
            day_count="ACT/ACT",
            yield_pct=coupon,
            source=f"constructed_par_reference:{bench_source}",
        )
        disclosures.append(
            "Constructed reference bond: semiannual par bond with coupon set to the "
            f"interpolated Treasury par yield at {parsed.tenor_years:g} years"
            + (" (extrapolated flat beyond the curve)" if extrapolated else "")
            + "; it is not a traded security."
        )
    else:
        assert parsed.bond is not None
        terms = parsed.bond
        settlement = terms.settlement_date or parsed.settlement_date or _today()

    schedule = _Schedule(terms, settlement)
    years_to_maturity = year_fraction(settlement, terms.maturity_date, "ACT/ACT")

    benchmark_yield: float | None = None
    extrapolated = False
    if points:
        benchmark_yield, extrapolated = interpolate_curve(points, years_to_maturity)

    # Price/yield determination: clean price wins, then yield, then spread.
    if terms.clean_price is not None:
        dirty = terms.clean_price + schedule.accrued
        ytm = schedule.solve_yield(dirty)
        price_basis = "caller_clean_price"
        if terms.yield_pct is not None and abs(ytm * 100 - terms.yield_pct) > 0.01:
            disclosures.append(
                "Caller clean price and yield disagree by more than 1bp; "
                "the clean price governs and the supplied yield is reported as-is."
            )
    elif terms.yield_pct is not None:
        ytm = terms.yield_pct / 100
        dirty = schedule.dirty_price(ytm)
        price_basis = "caller_yield" if not constructed else "constructed_par_yield"
    elif terms.spread_bp is not None and benchmark_yield is not None:
        ytm = (benchmark_yield + terms.spread_bp / 100) / 100
        dirty = schedule.dirty_price(ytm)
        price_basis = "benchmark_plus_caller_spread"
    else:
        raise InvalidArgumentError(
            "Supply clean_price, yield_pct, or spread_bp with a benchmark curve."
        )
    clean = dirty - schedule.accrued

    # Analytics at the solved yield.
    freq = schedule.frequency
    exponents = schedule.exponents()
    years = schedule.years()
    pvs = [
        (coupon + principal) / (1 + ytm / freq) ** n
        for n, (coupon, principal) in zip(exponents, schedule.amounts, strict=True)
    ]
    macaulay = sum(t * pv for t, pv in zip(years, pvs, strict=True)) / dirty
    modified = macaulay / (1 + ytm / freq)
    convexity = sum(pv * n * (n + 1) for n, pv in zip(exponents, pvs, strict=True)) / (
        dirty * freq**2 * (1 + ytm / freq) ** 2
    )
    bump = 0.0025
    dirty_up = schedule.dirty_price(ytm + bump)
    dirty_down = schedule.dirty_price(ytm - bump)
    effective_duration = (dirty_down - dirty_up) / (2 * dirty * bump)
    effective_convexity = (dirty_up + dirty_down - 2 * dirty) / (dirty * bump**2)
    dv01 = modified * dirty * 0.0001 * 100 / terms.face

    cash_flows = [
        CashFlow(
            date=day,
            years_from_settlement=round(t, 6),
            coupon=round(coupon, 6),
            principal=round(principal, 6),
            total=round(coupon + principal, 6),
            present_value=round(pv, 6),
        )
        for day, t, (coupon, principal), pv in zip(
            schedule.dates, years, schedule.amounts, pvs, strict=True
        )
        if coupon + principal > 0
    ]

    benchmark = None
    if parsed.include_benchmark or constructed:
        if points and benchmark_yield is not None:
            benchmark = BenchmarkCurve(
                source=bench_source,
                as_of=bench_as_of,
                points=sorted(points, key=lambda p: p.tenor_years),
                interpolated_yield_pct=round(benchmark_yield, 6),
                interpolation="linear_in_yield_vs_tenor_years",
                extrapolated=extrapolated,
                spread_bp=round((ytm * 100 - benchmark_yield) * 100, 4),
            )
            if bench_as_of is None:
                missing.append("benchmark_as_of")
        else:
            missing.append(f"benchmark_curve:{bench_error or 'unavailable'}")

    shocks = []
    for shock_bp in parsed.shocks_bp:
        dy = shock_bp / 10000
        shocked_clean = schedule.dirty_price(ytm + dy) - schedule.accrued
        shocks.append(
            ShockResult(
                shock_bp=shock_bp,
                clean_price=round(shocked_clean, 6),
                price_change_per_100=round((shocked_clean - clean) * 100 / terms.face, 6),
                price_change_pct=round((shocked_clean - clean) / clean * 100, 6),
                duration_convexity_approx_pct=round(
                    (-modified * dy + 0.5 * convexity * dy**2) * dirty / clean * 100, 6
                ),
            )
        )

    tenors = parsed.key_tenors_years
    key_dv01 = []
    for k, tenor in enumerate(tenors):
        shifts = [0.0001 * key_rate_weights(t, tenors)[k] for t in years]
        value = (dirty - schedule.dirty_price(ytm, shifts)) * 100 / terms.face
        key_dv01.append(
            KeyRateExposure(
                tenor_years=tenor,
                dv01_per_100=round(value, 8),
                share_of_dv01_pct=round(value / dv01 * 100, 4) if dv01 else None,
            )
        )

    key_shocks = []
    for shock in parsed.key_rate_shocks:
        if shock.tenor_years not in tenors:
            missing.append(f"key_rate_shock_tenor_not_in_grid:{shock.tenor_years:g}")
            continue
        k = tenors.index(shock.tenor_years)
        shifts = [shock.shock_bp / 10000 * key_rate_weights(t, tenors)[k] for t in years]
        shocked_clean = schedule.dirty_price(ytm, shifts) - schedule.accrued
        key_shocks.append(
            KeyRateShockResult(
                tenor_years=shock.tenor_years,
                shock_bp=shock.shock_bp,
                clean_price=round(shocked_clean, 6),
                price_change_per_100=round((shocked_clean - clean) * 100 / terms.face, 6),
                price_change_pct=round((shocked_clean - clean) / clean * 100, 6),
            )
        )

    calls: list[CallAnalysis] = []
    for call in terms.call_schedule:
        if not settlement < call.date < terms.maturity_date:
            missing.append(f"call_outside_settlement_maturity:{call.date.isoformat()}")
            continue
        cash = [
            (n, coupon)
            for n, day, (coupon, _p) in zip(
                exponents, schedule.dates, schedule.amounts, strict=True
            )
            if day <= call.date and coupon
        ]
        call_exponent = schedule.w + freq * year_fraction(
            schedule.next or settlement, call.date, "ACT/ACT"
        )
        if schedule.dates and call.date == schedule.next:
            call_exponent = schedule.w
        cash.append((call_exponent, call.price))
        ytc = schedule.solve_yield(dirty, cash)
        calls.append(
            CallAnalysis(
                date=call.date, call_price=call.price, yield_to_call_pct=round(ytc * 100, 6)
            )
        )
    yield_to_worst = None
    if terms.call_schedule:
        if calls:
            yield_to_worst = min([ytm * 100] + [c.yield_to_call_pct for c in calls])
        disclosures.append(
            "Yield-to-call/worst assume exercise on the stated dates at the stated "
            "prices; OAS is not computed because no volatility model is supplied."
        )

    identifier = resolve_identifier(terms.identifier) if terms.identifier else None
    if identifier and not (identifier.format_valid and identifier.check_digit_valid is not False):
        missing.append("identifier_check_digit")
    if not constructed and terms.source is None:
        missing.append("terms_source")
    disclosures.append(
        f"Accrued interest uses {terms.day_count}; settlement on a coupon date "
        "accrues zero (no ex-dividend adjustment). Prices are per "
        f"{terms.face:g} face; DV01 is per 100 face at the solved yield."
    )
    if terms.illustrative:
        disclosures.append("illustrative=true: caller terms are not actual security terms.")

    return BondRelativeValue(
        status="ok" if not missing else "partial",
        mode=parsed.mode,
        constructed=constructed,
        identifier=identifier,
        issuer=terms.issuer,
        sector=terms.sector,
        rating=terms.rating,
        currency=terms.currency,
        source=terms.source,
        illustrative=terms.illustrative,
        settlement_date=settlement,
        maturity_date=terms.maturity_date,
        years_to_maturity=round(years_to_maturity, 6),
        coupon_rate_pct=terms.coupon_rate_pct,
        frequency=terms.frequency,
        day_count=terms.day_count,
        face=terms.face,
        redemption=terms.redemption,
        previous_coupon_date=schedule.previous,
        next_coupon_date=schedule.next,
        accrued_interest=round(schedule.accrued, 6),
        clean_price=round(clean, 6),
        dirty_price=round(dirty, 6),
        price_basis=price_basis,
        yield_to_maturity_pct=round(ytm * 100, 6),
        supplied_yield_pct=terms.yield_pct,
        current_yield_pct=(
            round(terms.face * terms.coupon_rate_pct / clean, 6) if terms.coupon_rate_pct else None
        ),
        macaulay_duration_years=round(macaulay, 6),
        modified_duration=round(modified, 6),
        effective_duration=round(effective_duration, 6),
        convexity=round(convexity, 6),
        effective_convexity=round(effective_convexity, 6),
        dv01_per_100=round(dv01, 8),
        cash_flows=cash_flows,
        benchmark=benchmark,
        shocks=shocks,
        key_rate_dv01=key_dv01,
        key_rate_shocks=key_shocks,
        calls=calls,
        yield_to_worst_pct=round(yield_to_worst, 6) if yield_to_worst is not None else None,
        missing=missing,
        disclosures=disclosures,
    )
