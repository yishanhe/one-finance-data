"""Swap par/forward curves, spreads, carry, roll and DV01 (R092).

No free live USD swap curve is connected. Verified live 2027-01-02:
FRED's ICE swap-rate series (DSWP2/5/10/30) end 2016-10-28 — the ICE
source was withdrawn for licensing — while overnight SOFR and Treasury
par yields remain current. So the par curve is caller-supplied with its
source, date and licensing preserved (supplemental caller points are
labelled by origin), or explicitly the discontinued FRED/ICE history
with its 2016 date stated, never presented as current. Discount
factors are bootstrapped from the par rates under a single-curve
assumption (the floating leg prices at par), log-linear in discount
factor between pillars; nothing is extrapolated beyond the last
pillar. Swap spreads use the Treasury par curve only when its date
matches the swap curve date. Carry needs a floating-rate assumption
(caller rate, or overnight SOFR from FRED when dates align) and
roll-down assumes the par curve is unchanged as the swap ages; both
assumptions are stated, and missing inputs stay null with a reason.
Conventions are explicit inputs; accruals are tenor-grid fractions
(1/frequency) with no holiday calendar or payment lag, disclosed as a
simplification. Caller points are not sent to providers or written to
the shared cache. No investment conclusion is made.
"""

from __future__ import annotations

from datetime import date, timedelta
from math import exp, isfinite, log
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Amount = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial"]

# FRED ICE swap rates, verified live 2027-01-02 to end 2016-10-28.
_DSWP = {2.0: "DSWP2", 5.0: "DSWP5", 10.0: "DSWP10", 30.0: "DSWP30"}
_DSWP_LAST = date(2016, 10, 28)
_TREASURY_TENORS = {
    "month_1": 1 / 12,
    "month_2": 2 / 12,
    "month_3": 0.25,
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
_DATE_TOLERANCE_DAYS = 10


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class SwapPoint(FinanceModel):
    tenor_years: Amount = Field(gt=0, le=50)
    par_rate_pct: Amount = Field(gt=-10, lt=100)
    origin: str | None = None  # e.g. caller_supplement; default set by builder


class TreasuryPoint(FinanceModel):
    tenor_years: Amount = Field(gt=0, le=50)
    yield_pct: Amount


class ForwardRequest(FinanceModel):
    start_years: Amount = Field(ge=0, le=50)
    tenor_years: Amount = Field(gt=0, le=50)


class Conventions(FinanceModel):
    fixed_frequency: int = 2
    fixed_day_count: Literal["30/360", "ACT/360", "ACT/ACT", "ACT/365"] = "30/360"
    floating_index: Literal["SOFR", "term_SOFR", "caller_index"] = "SOFR"
    floating_frequency: int = 4
    floating_day_count: Literal["ACT/360", "ACT/ACT", "30/360"] = "ACT/360"
    payment_lag_days: int = Field(default=0, ge=0, le=30)

    @model_validator(mode="after")
    def _check(self) -> Conventions:
        if self.fixed_frequency not in (1, 2, 4, 12):
            raise ValueError("fixed_frequency must be 1, 2, 4 or 12")
        if self.floating_frequency not in (1, 2, 4, 12):
            raise ValueError("floating_frequency must be 1, 2, 4 or 12")
        return self


class SwapCurveInputs(FinanceModel):
    curve_source: Literal["caller", "fred_ice_dswp"] = "caller"
    points: list[SwapPoint] = []
    supplement_points: list[SwapPoint] = []
    source: str | None = None
    as_of: date | None = None
    licensing: str | None = None
    illustrative: bool = False
    conventions: Conventions = Conventions()
    forwards: list[ForwardRequest] = [
        ForwardRequest(start_years=1.0, tenor_years=1.0),
        ForwardRequest(start_years=1.0, tenor_years=5.0),
        ForwardRequest(start_years=5.0, tenor_years=5.0),
    ]
    include_treasury_spread: bool = True
    treasury_points: list[TreasuryPoint] = []
    treasury_source: str | None = None
    treasury_as_of: date | None = None
    floating_rate_pct: Amount | None = Field(default=None, gt=-10, lt=100)
    floating_source: str | None = None
    fetch_sofr_floating: bool = True
    carry_horizon_years: Amount = Field(default=0.25, gt=0, le=5)
    notional: Amount = Field(default=100.0, gt=0)

    @model_validator(mode="after")
    def _check(self) -> SwapCurveInputs:
        if self.curve_source == "caller" and not self.points:
            raise ValueError(
                "caller curve_source requires points; no free live swap "
                "curve is connected (FRED ICE DSWP ended 2016-10-28)"
            )
        if len(self.forwards) > 24:
            raise ValueError("at most 24 forward requests")
        tenors = [p.tenor_years for p in self.points + self.supplement_points]
        if len(tenors) != len(set(tenors)):
            raise ValueError("swap tenors must be unique across points and supplements")
        freq = self.conventions.fixed_frequency
        for tenor in tenors:
            if abs(tenor * freq - round(tenor * freq)) > 1e-9:
                raise ValueError(
                    f"tenor {tenor:g} is not a whole number of fixed-leg "
                    f"periods at frequency {freq}"
                )
        return self


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


class CurveSourceInfo(FinanceModel):
    source: str
    as_of: date | None
    licensing: str | None
    discontinued: bool
    series_codes: list[str]
    note: str


class PillarRow(FinanceModel):
    tenor_years: float
    par_rate_pct: float
    origin: str
    point_date: date | None
    discount_factor: float
    zero_rate_pct_continuous: float
    forward_zero_pct_from_previous: float | None
    annuity_years: float
    dv01_per_100_notional: float
    dv01_at_notional: float
    treasury_yield_pct: float | None
    swap_spread_bp: float | None
    carry_bp_over_horizon: float | None
    roll_down_bp_of_notional: float | None
    carry_plus_roll_bp: float | None
    aged_par_rate_pct: float | None


class ForwardRow(FinanceModel):
    start_years: float
    tenor_years: float
    end_years: float
    forward_par_rate_pct: float | None
    annuity_years: float | None
    dv01_per_100_notional: float | None
    reason: str | None


class FloatingAssumption(FinanceModel):
    rate_pct: float | None
    source: str | None
    as_of: date | None
    basis: str


class SwapCurveReport(FinanceModel):
    status: Status
    curve: CurveSourceInfo
    conventions: Conventions
    conventions_note: str
    bootstrap_method: str
    interpolation: str
    pillars: list[PillarRow]
    forwards: list[ForwardRow]
    treasury_source: str | None
    treasury_as_of: date | None
    floating: FloatingAssumption
    carry_horizon_years: float
    notional: float
    illustrative: bool
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted({s for s in (self.curve.source, self.treasury_source) if s}),
            rows=len(self.pillars),
            partial=self.status != "ok",
        )


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


class _Curve:
    """Discount factors bootstrapped from par swap rates, single curve."""

    def __init__(self, points: list[SwapPoint], frequency: int) -> None:
        self.frequency = frequency
        self.accrual = 1.0 / frequency
        self.pillars: list[tuple[float, float]] = [(0.0, 1.0)]  # (tenor, DF)
        self.annuities: dict[float, float] = {}
        for point in sorted(points, key=lambda p: p.tenor_years):
            df = self._solve_df(point.tenor_years, point.par_rate_pct / 100)
            self.pillars.append((point.tenor_years, df))
            annuity = self.annuity(0.0, point.tenor_years)
            assert annuity is not None
            self.annuities[point.tenor_years] = annuity

    def _df_with_candidate(self, t: float, cand_tenor: float, cand_df: float) -> float:
        pillars = [*self.pillars, (cand_tenor, cand_df)]
        return _log_linear_df(pillars, t)

    def _solve_df(self, tenor: float, par_rate: float) -> float:
        # par * sum(accrual * DF(t_i)) = 1 - DF(tenor), payment dates on
        # the fixed-leg grid; intermediate DFs log-linear between the
        # previous pillar and the candidate.
        dates = [i * self.accrual for i in range(1, round(tenor * self.frequency) + 1)]

        def residual(df: float) -> float:
            annuity = sum(self.accrual * self._df_with_candidate(t, tenor, df) for t in dates)
            return par_rate * annuity - (1.0 - df)

        low, high = 1e-9, 2.0
        if residual(low) > 0 or residual(high) < 0:
            raise InvalidArgumentError(
                f"Par rate at {tenor:g}y implies a discount factor outside "
                "the solvable range; check the curve points."
            )
        for _ in range(200):
            mid = (low + high) / 2
            if residual(mid) > 0:
                high = mid
            else:
                low = mid
        return (low + high) / 2

    def df(self, t: float) -> float | None:
        if t < 0 or t > self.pillars[-1][0] + 1e-12:
            return None  # never extrapolated
        return _log_linear_df(self.pillars, t)

    def annuity(self, start: float, end: float) -> float | None:
        """Sum of accrual * DF over fixed payment dates in (start, end]."""
        first = int(start * self.frequency + 1e-9) + 1
        last = int(round(end * self.frequency))
        if last < first or end > self.pillars[-1][0] + 1e-12:
            return None
        total = 0.0
        for i in range(first, last + 1):
            df = self.df(i * self.accrual)
            if df is None:
                return None
            total += self.accrual * df
        return total

    def forward_par_rate(self, start: float, tenor: float) -> tuple[float, float] | None:
        end = start + tenor
        df_start, df_end = self.df(start), self.df(end)
        annuity = self.annuity(start, end)
        if df_start is None or df_end is None or not annuity:
            return None
        return (df_start - df_end) / annuity, annuity


def _log_linear_df(pillars: list[tuple[float, float]], t: float) -> float:
    if t <= pillars[0][0]:
        return pillars[0][1]
    for (t0, df0), (t1, df1) in zip(pillars, pillars[1:], strict=False):
        if t0 <= t <= t1:
            if t1 == t0:
                return df1
            weight = (t - t0) / (t1 - t0)
            return exp(log(df0) + weight * (log(df1) - log(df0)))
    return pillars[-1][1]


def _interp_par(points: list[SwapPoint], tenor: float) -> float | None:
    """Linear par-rate interpolation; None outside the sourced range."""
    ordered = sorted(points, key=lambda p: p.tenor_years)
    if tenor < ordered[0].tenor_years or tenor > ordered[-1].tenor_years:
        return None
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.tenor_years <= tenor <= right.tenor_years:
            weight = (tenor - left.tenor_years) / (right.tenor_years - left.tenor_years)
            return left.par_rate_pct + weight * (right.par_rate_pct - left.par_rate_pct)
    return ordered[-1].par_rate_pct


def _interp_treasury(points: list[TreasuryPoint], tenor: float) -> float | None:
    ordered = sorted(points, key=lambda p: p.tenor_years)
    if not ordered or tenor < ordered[0].tenor_years or tenor > ordered[-1].tenor_years:
        return None
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.tenor_years <= tenor <= right.tenor_years:
            weight = (tenor - left.tenor_years) / (right.tenor_years - left.tenor_years)
            return left.yield_pct + weight * (right.yield_pct - left.yield_pct)
    return ordered[-1].yield_pct


# ---------------------------------------------------------------------------
# Sourced inputs
# ---------------------------------------------------------------------------


def _fred_dswp_points(
    client: OneFinanceClient | None, as_of: date | None, no_cache: bool
) -> tuple[list[SwapPoint], dict[float, date], date | None, str | None]:
    """Latest ICE DSWP value per tenor on/before as_of (default: last)."""
    if client is None:
        return [], {}, None, "NO_FRED_CLIENT"
    end = min(as_of, _DSWP_LAST) if as_of else _DSWP_LAST
    start = end - timedelta(days=45)
    points: list[SwapPoint] = []
    dates: dict[float, date] = {}
    error: str | None = None
    for tenor, code in _DSWP.items():
        try:
            series = client.get_macro_series(
                code, start=start, end=end, limit=60, no_cache=no_cache
            )
        except FinanceError as exc:
            error = exc.effective_code
            continue
        observed = [o for o in series.observations if o.value is not None and o.period <= end]
        if not observed:
            error = error or f"NO_OBSERVATION:{code}"
            continue
        latest = max(observed, key=lambda o: o.period)
        assert latest.value is not None
        points.append(
            SwapPoint(tenor_years=tenor, par_rate_pct=latest.value, origin=f"fred:{code}")
        )
        dates[tenor] = latest.period
    curve_date = min(dates.values()) if dates else None
    return points, dates, curve_date, error


def _treasury_points(
    client: OneFinanceClient | None, inputs: SwapCurveInputs, no_cache: bool
) -> tuple[list[TreasuryPoint], str | None, date | None, str | None]:
    if inputs.treasury_points:
        return (
            inputs.treasury_points,
            inputs.treasury_source or "caller_supplied",
            inputs.treasury_as_of,
            None,
        )
    if client is None:
        return [], None, None, "NO_TREASURY_CLIENT"
    try:
        curve = client.get_treasury_curve(no_cache=no_cache)
    except FinanceError as exc:
        return [], None, None, exc.effective_code
    points = [
        TreasuryPoint(tenor_years=tenor, yield_pct=value)
        for key, tenor in _TREASURY_TENORS.items()
        if (value := curve.yields_pct.get(key)) is not None and isfinite(value)
    ]
    return points, curve.source, curve.as_of, None if points else "NO_TREASURY_YIELDS"


def _floating(
    client: OneFinanceClient | None,
    inputs: SwapCurveInputs,
    curve_date: date | None,
    no_cache: bool,
) -> tuple[FloatingAssumption, str | None]:
    if inputs.floating_rate_pct is not None:
        return (
            FloatingAssumption(
                rate_pct=inputs.floating_rate_pct,
                source=inputs.floating_source or "caller_supplied",
                as_of=inputs.as_of,
                basis="caller floating-rate assumption for carry; not a fixing",
            ),
            None,
        )
    if not inputs.fetch_sofr_floating or client is None:
        return (
            FloatingAssumption(
                rate_pct=None,
                source=None,
                as_of=None,
                basis="no floating-rate assumption supplied",
            ),
            "floating_rate",
        )
    try:
        series = client.get_macro_series("SOFR", limit=15, no_cache=no_cache)
    except FinanceError as exc:
        return (
            FloatingAssumption(rate_pct=None, source=None, as_of=None, basis="SOFR fetch failed"),
            f"floating_rate:{exc.effective_code}",
        )
    observed = [o for o in series.observations if o.value is not None]
    if not observed:
        return (
            FloatingAssumption(
                rate_pct=None, source="fred:SOFR", as_of=None, basis="no SOFR observation"
            ),
            "floating_rate:NO_SOFR_OBSERVATION",
        )
    latest = max(observed, key=lambda o: o.period)
    assert latest.value is not None
    if curve_date is not None and abs((latest.period - curve_date).days) > (_DATE_TOLERANCE_DAYS):
        return (
            FloatingAssumption(
                rate_pct=None,
                source="fred:SOFR",
                as_of=latest.period,
                basis=(
                    f"overnight SOFR {latest.value:g}% on {latest.period} does not "
                    f"date-match the swap curve ({curve_date}); carry not computed "
                    "across mismatched dates"
                ),
            ),
            "floating_rate:date_mismatch_with_curve",
        )
    return (
        FloatingAssumption(
            rate_pct=latest.value,
            source="fred:SOFR",
            as_of=latest.period,
            basis=(
                "latest overnight SOFR held flat over the carry horizon; "
                "a compounded-in-arrears term fixing will differ"
            ),
        ),
        None,
    )


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def build_swap_curve(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None = None,
    *,
    no_cache: bool = False,
) -> SwapCurveReport:
    try:
        parsed = SwapCurveInputs.model_validate(inputs or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise InvalidArgumentError(f"Invalid swap-curve inputs: {first['msg']}") from exc

    missing: list[str] = []
    disclosures: list[str] = []
    point_dates: dict[float, date] = {}
    if parsed.curve_source == "fred_ice_dswp":
        points, point_dates, curve_date, error = _fred_dswp_points(client, parsed.as_of, no_cache)
        if not points:
            raise InvalidArgumentError(
                "FRED ICE swap series (DSWP2/5/10/30) could not be fetched"
                + (f" ({error})" if error else "")
                + "; supply caller points instead."
            )
        if error:
            missing.append(f"fred_dswp_partial:{error}")
        curve_info = CurveSourceInfo(
            source="fred:ICE swap rates (DSWP2/5/10/30)",
            as_of=curve_date,
            licensing=(
                "ICE Data Indices via FRED; copyrighted source, series "
                "discontinued after 2016-10-28 (verified live 2027-01-02)"
            ),
            discontinued=True,
            series_codes=sorted(_DSWP.values()),
            note=(
                "Historical curve only: the ICE swap source was withdrawn "
                "from FRED for licensing, so this is not a current curve."
            ),
        )
        disclosures.append(
            "FRED ICE DSWP swap rates ended 2016-10-28; spreads and carry "
            "against current Treasury/SOFR dates are not computed."
        )
    else:
        points = [
            SwapPoint(
                tenor_years=p.tenor_years,
                par_rate_pct=p.par_rate_pct,
                origin=p.origin or "caller_supplied",
            )
            for p in parsed.points
        ]
        curve_date = parsed.as_of
        curve_info = CurveSourceInfo(
            source=parsed.source or "caller_supplied",
            as_of=curve_date,
            licensing=parsed.licensing,
            discontinued=False,
            series_codes=[],
            note="Caller-supplied par swap curve; source preserved, not verified.",
        )
        if parsed.source is None:
            missing.append("curve_source")
        if curve_date is None:
            missing.append("curve_as_of")
        if parsed.licensing is None:
            missing.append("curve_licensing")
    for supplement in parsed.supplement_points:
        points.append(
            SwapPoint(
                tenor_years=supplement.tenor_years,
                par_rate_pct=supplement.par_rate_pct,
                origin=supplement.origin or "caller_supplement",
            )
        )
    points.sort(key=lambda p: p.tenor_years)
    if len(points) < 2:
        raise InvalidArgumentError("A swap curve needs at least two tenor points.")

    freq = parsed.conventions.fixed_frequency
    curve = _Curve(points, freq)
    horizon = parsed.carry_horizon_years

    treasury: list[TreasuryPoint] = []
    treasury_source: str | None = None
    treasury_as_of: date | None = None
    spread_ok = False
    if parsed.include_treasury_spread:
        treasury, treasury_source, treasury_as_of, terr = _treasury_points(client, parsed, no_cache)
        if not treasury:
            missing.append(f"treasury_curve:{terr or 'unavailable'}")
        elif (
            curve_date is not None
            and treasury_as_of is not None
            and abs((treasury_as_of - curve_date).days) > _DATE_TOLERANCE_DAYS
        ):
            missing.append("treasury_spread:date_mismatch_with_curve")
            disclosures.append(
                f"Treasury curve date {treasury_as_of} does not match the swap "
                f"curve date {curve_date}; swap spreads are null rather than "
                "computed across mismatched dates."
            )
        else:
            spread_ok = True
            if treasury_as_of is None:
                missing.append("treasury_as_of")

    floating, floating_missing = _floating(client, parsed, curve_date, no_cache)
    if floating_missing:
        missing.append(floating_missing)

    pillars: list[PillarRow] = []
    previous: tuple[float, float] | None = None
    for point in points:
        tenor = point.tenor_years
        df = curve.df(tenor)
        assert df is not None
        annuity = curve.annuities[tenor]
        dv01_100 = annuity * 100 * 0.0001
        forward_zero = None
        if previous is not None:
            prev_tenor, prev_df = previous
            forward_zero = -log(df / prev_df) / (tenor - prev_tenor) * 100
        treasury_yield = _interp_treasury(treasury, tenor) if spread_ok else None
        if spread_ok and treasury_yield is None:
            missing.append(f"treasury_yield_outside_range:{tenor:g}y")
        spread_bp = (
            (point.par_rate_pct - treasury_yield) * 100 if treasury_yield is not None else None
        )
        carry_bp = (
            (point.par_rate_pct - floating.rate_pct) * 100 * horizon
            if floating.rate_pct is not None
            else None
        )
        aged_rate = _interp_par(points, tenor - horizon) if tenor > horizon else None
        roll_bp: float | None = None
        if aged_rate is not None:
            aged_annuity = curve.annuity(horizon, tenor)
            if aged_annuity is not None:
                # Receive-fixed value if the par curve is unchanged:
                # aged annuity (from horizon) x (original - aged par).
                roll_bp = aged_annuity * (point.par_rate_pct - aged_rate) * 100
        if aged_rate is None:
            missing.append(f"roll_down_aged_tenor_outside_curve:{tenor:g}y")
        pillars.append(
            PillarRow(
                tenor_years=tenor,
                par_rate_pct=point.par_rate_pct,
                origin=point.origin or "caller_supplied",
                point_date=point_dates.get(tenor),
                discount_factor=round(df, 10),
                zero_rate_pct_continuous=round(-log(df) / tenor * 100, 6),
                forward_zero_pct_from_previous=(
                    round(forward_zero, 6) if forward_zero is not None else None
                ),
                annuity_years=round(annuity, 8),
                dv01_per_100_notional=round(dv01_100, 8),
                dv01_at_notional=round(dv01_100 * parsed.notional / 100, 8),
                treasury_yield_pct=(
                    round(treasury_yield, 6) if treasury_yield is not None else None
                ),
                swap_spread_bp=round(spread_bp, 4) if spread_bp is not None else None,
                carry_bp_over_horizon=round(carry_bp, 4) if carry_bp is not None else None,
                roll_down_bp_of_notional=(round(roll_bp, 4) if roll_bp is not None else None),
                carry_plus_roll_bp=(
                    round(carry_bp + roll_bp, 4)
                    if carry_bp is not None and roll_bp is not None
                    else None
                ),
                aged_par_rate_pct=round(aged_rate, 6) if aged_rate is not None else None,
            )
        )
        previous = (tenor, df)

    forwards: list[ForwardRow] = []
    for request in parsed.forwards:
        result = curve.forward_par_rate(request.start_years, request.tenor_years)
        if result is None:
            missing.append(
                f"forward_outside_curve:{request.start_years:g}y{request.tenor_years:g}y"
            )
            forwards.append(
                ForwardRow(
                    start_years=request.start_years,
                    tenor_years=request.tenor_years,
                    end_years=request.start_years + request.tenor_years,
                    forward_par_rate_pct=None,
                    annuity_years=None,
                    dv01_per_100_notional=None,
                    reason="end beyond last sourced pillar; not extrapolated",
                )
            )
        else:
            rate, annuity = result
            forwards.append(
                ForwardRow(
                    start_years=request.start_years,
                    tenor_years=request.tenor_years,
                    end_years=request.start_years + request.tenor_years,
                    forward_par_rate_pct=round(rate * 100, 6),
                    annuity_years=round(annuity, 8),
                    dv01_per_100_notional=round(annuity * 100 * 0.0001, 8),
                    reason=None,
                )
            )

    conv = parsed.conventions
    disclosures.extend(
        [
            "Single-curve bootstrap: the floating leg is assumed to price at "
            "par on the same discount curve (no OIS/term basis, no CSA or "
            "collateral adjustment).",
            f"Carry is receive-fixed (par rate minus floating assumption) x "
            f"{horizon:g}y horizon, undiscounted, in bp of notional; "
            "roll-down assumes the par curve is unchanged as the swap ages "
            "and values the aged swap at the interpolated aged par rate. "
            "Pay-fixed signs reverse.",
            "Tenors outside the sourced pillars are never extrapolated: "
            "forwards, spreads and roll-down there are null with a reason.",
        ]
    )
    if parsed.illustrative:
        disclosures.append("illustrative=true: caller curve is not a market curve.")

    return SwapCurveReport(
        status="ok" if not missing else "partial",
        curve=curve_info,
        conventions=conv,
        conventions_note=(
            f"Fixed leg {conv.fixed_frequency}x/year {conv.fixed_day_count}; "
            f"floating {conv.floating_index} {conv.floating_frequency}x/year "
            f"{conv.floating_day_count}; payment lag {conv.payment_lag_days}d "
            "stated but not modelled. Accruals are tenor-grid fractions "
            "(1/fixed_frequency) from the curve date: no holiday calendar, "
            "business-day adjustment or stub handling."
        ),
        bootstrap_method=(
            "par_rate x annuity = 1 - DF(tenor), solved pillar by pillar by bisection on DF(tenor)"
        ),
        interpolation="log_linear_in_discount_factor_between_pillars",
        pillars=pillars,
        forwards=forwards,
        treasury_source=treasury_source,
        treasury_as_of=treasury_as_of,
        floating=floating,
        carry_horizon_years=horizon,
        notional=parsed.notional,
        illustrative=parsed.illustrative,
        missing=missing,
        disclosures=disclosures,
    )
