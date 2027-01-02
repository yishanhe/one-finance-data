"""Fixed-income portfolio aggregation over caller holdings (R091).

Each holding carries caller bond terms (priced by the R090 bond
engine) plus par amount, market value or portfolio weight. The
report aggregates the cash-flow ladder by year and quarter, credit
mix by rating bucket, sector and maturity bucket, key-rate DV01
exposure, market-value-weighted duration/convexity/yield/spread,
differences against a caller benchmark portfolio or an explicitly
labelled Treasury par-bond proxy, and stress P&L by full repricing
under parallel, key-rate and spread-widening scenarios. Coverage is
stated by portfolio weight: holdings that cannot be priced are
listed with their reason and excluded from priced aggregates, whose
weights sum to the coverage percentage rather than being renormalised
to 100. Unknown ratings, sectors and weights are bucketed as unknown
or listed, never zero-filled. Caller holdings are not sent to
providers or written to the shared cache; only the Treasury curve is
fetched. No investment conclusion is made.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.bond import (
    KEY_TENORS,
    BenchmarkInput,
    BondInputs,
    BondRelativeValue,
    BondTerms,
    CurvePoint,
    _benchmark_points,
    _Schedule,
    _today,
    build_bond_relative_value,
    key_rate_weights,
    year_fraction,
)
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Amount = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial"]


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class HoldingInput(FinanceModel):
    label: str | None = None
    bond: BondTerms | None = None
    par_amount: Amount | None = Field(default=None, gt=0)
    market_value: Amount | None = Field(default=None, gt=0)
    weight_pct: Amount | None = Field(default=None, gt=0, le=100)
    rating: str | None = None
    sector: str | None = None


class BenchmarkPortfolioInput(FinanceModel):
    """Caller benchmark aggregates; every field optional, diffs need both sides."""

    label: str | None = None
    modified_duration: Amount | None = None
    convexity: Amount | None = None
    yield_pct: Amount | None = None
    spread_bp: Amount | None = None
    sector_mix_pct: dict[str, Amount] = {}
    rating_mix_pct: dict[str, Amount] = {}
    key_rate_dv01_per_100: dict[str, Amount] = {}


class ScenarioInput(FinanceModel):
    name: Label
    type: Literal["parallel", "key_rate", "spread"]
    shock_bp: Amount
    tenor_years: Amount | None = Field(default=None, gt=0, le=100)

    @model_validator(mode="after")
    def _check(self) -> ScenarioInput:
        if self.type == "key_rate" and self.tenor_years is None:
            raise ValueError("key_rate scenarios require tenor_years")
        return self


def _default_scenarios() -> list[ScenarioInput]:
    scenarios = [
        ScenarioInput(name=f"parallel_{bp:+.0f}bp", type="parallel", shock_bp=float(bp))
        for bp in (-100, -50, 50, 100)
    ]
    scenarios += [
        ScenarioInput(name=f"spread_widening_{bp:+.0f}bp", type="spread", shock_bp=float(bp))
        for bp in (50, 100)
    ]
    scenarios += [
        ScenarioInput(
            name=f"key_rate_{tenor:g}y_+50bp", type="key_rate", shock_bp=50.0, tenor_years=tenor
        )
        for tenor in (2.0, 5.0, 10.0, 30.0)
    ]
    return scenarios


class PortfolioInputs(FinanceModel):
    holdings: list[HoldingInput] = Field(min_length=1, max_length=500)
    settlement_date: date | None = None
    benchmark: BenchmarkInput | None = None
    include_benchmark: bool = True
    benchmark_portfolio: BenchmarkPortfolioInput | None = None
    scenarios: list[ScenarioInput] = Field(default_factory=_default_scenarios)
    key_tenors_years: list[Amount] = list(KEY_TENORS)
    source: str | None = None
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> PortfolioInputs:
        if len(self.scenarios) > 32:
            raise ValueError("at most 32 scenarios")
        tenors = self.key_tenors_years
        if not tenors or tenors != sorted(set(tenors)) or tenors[0] <= 0:
            raise ValueError("key_tenors_years must be positive, unique and increasing")
        return self


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


class HoldingRow(FinanceModel):
    label: str
    identifier: str | None
    rating: str | None
    rating_bucket: str
    sector: str | None
    maturity_date: date | None
    years_to_maturity: float | None
    par_amount: float | None
    market_value_dirty: float | None
    weight_pct: float | None
    clean_price: float | None
    yield_to_maturity_pct: float | None
    modified_duration: float | None
    convexity: float | None
    spread_bp: float | None
    dv01_amount: float | None
    priced: bool
    unpriced_reason: str | None


class LadderBucket(FinanceModel):
    period: str
    coupon: float
    principal: float
    total: float
    pct_of_ladder_total: float | None


class MixBucket(FinanceModel):
    bucket: str
    weight_pct: float
    holdings: int


class KeyRateExposureRow(FinanceModel):
    tenor_years: float
    dv01_amount: float | None
    dv01_per_100_portfolio: float | None
    share_of_dv01_pct: float | None


class BenchmarkDifferences(FinanceModel):
    basis: str
    label: str | None
    modified_duration_diff: float | None
    convexity_diff: float | None
    yield_diff_bp: float | None
    spread_diff_bp: float | None
    sector_mix_diff_pct: dict[str, float] | None
    rating_mix_diff_pct: dict[str, float] | None
    key_rate_dv01_diff_per_100: dict[str, float] | None
    note: str


class StressResult(FinanceModel):
    name: str
    type: str
    shock_bp: float
    tenor_years: float | None
    pnl_amount: float | None
    pnl_pct_of_priced_market_value: float | None
    priced_holdings: int
    method: str = "full_reprice"


class FixedIncomePortfolio(FinanceModel):
    status: Status
    settlement_date: date
    currency: str | None
    source: str | None
    illustrative: bool
    holdings_count: int
    priced_holdings: int
    weight_basis: str
    total_known_market_value: float | None
    priced_market_value: float | None
    coverage_by_weight_pct: float | None
    holdings: list[HoldingRow]
    unpriced_holdings: list[str]
    weighted_modified_duration: float | None
    weighted_convexity: float | None
    weighted_yield_pct: float | None
    weighted_spread_bp: float | None
    weighted_average_maturity_years: float | None
    portfolio_dv01_amount: float | None
    portfolio_dv01_per_100: float | None
    cash_flow_ladder_annual: list[LadderBucket]
    cash_flow_ladder_quarterly: list[LadderBucket]
    ladder_coverage_pct: float | None
    rating_mix: list[MixBucket]
    sector_mix: list[MixBucket]
    maturity_mix: list[MixBucket]
    key_rate_exposure: list[KeyRateExposureRow]
    benchmark_curve_source: str | None
    benchmark_curve_as_of: date | None
    benchmark_differences: BenchmarkDifferences | None
    stress: list[StressResult]
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = [s for s in (self.source, self.benchmark_curve_source) if s]
        return dict(
            sources=sorted(set(sources)),
            rows=self.holdings_count,
            partial=self.status != "ok",
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_RATING_ORDER = ["AAA", "AA", "A", "BBB", "BB", "B", "CCC", "CC_C_D", "unrated"]


def rating_bucket(rating: str | None) -> str:
    if not rating:
        return "unrated"
    raw = rating.strip().replace(" ", "")
    for prefix, bucket in (
        ("Aaa", "AAA"),
        ("Aa", "AA"),
        ("Baa", "BBB"),
        ("Ba", "BB"),
        ("Caa", "CCC"),
        ("Ca", "CC_C_D"),
    ):
        if raw.startswith(prefix):
            return bucket
    text = raw.upper()
    for prefix in ("AAA", "AA", "BBB", "BB", "CCC", "CC", "A", "B", "C", "D"):
        if text.startswith(prefix):
            return "CC_C_D" if prefix in ("CC", "C", "D") else prefix
    return "unrated"


def _maturity_bucket(years: float | None) -> str:
    if years is None:
        return "unknown"
    for limit, label in ((1, "0-1y"), (3, "1-3y"), (5, "3-5y"), (7, "5-7y"), (10, "7-10y")):
        if years <= limit:
            return label
    return "10y+"


class _Priced:
    """One holding after pricing, with portfolio scaling resolved."""

    def __init__(self, holding: HoldingInput, index: int) -> None:
        self.holding = holding
        self.label = holding.label or f"holding_{index + 1}"
        self.result: BondRelativeValue | None = None
        self.terms: BondTerms | None = None
        self.reason: str | None = None
        self.market_value: float | None = holding.market_value
        self.par: float | None = holding.par_amount
        self.weight: float | None = None  # fraction of the known denominator


def _mix(rows: list[tuple[str, float]]) -> list[MixBucket]:
    weights: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for bucket, weight in rows:
        weights[bucket] += weight
        counts[bucket] += 1
    return [
        MixBucket(bucket=b, weight_pct=round(w * 100, 4), holdings=counts[b])
        for b, w in sorted(weights.items(), key=lambda kv: -kv[1])
    ]


def _mix_diff(portfolio: list[MixBucket], benchmark: dict[str, float]) -> dict[str, float]:
    mine = {row.bucket: row.weight_pct for row in portfolio}
    keys = sorted(set(mine) | set(benchmark))
    return {k: round(mine.get(k, 0.0) - benchmark.get(k, 0.0), 4) for k in keys}


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def build_fixed_income_portfolio(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None = None,
    *,
    no_cache: bool = False,
) -> FixedIncomePortfolio:
    try:
        parsed = PortfolioInputs.model_validate(inputs or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise InvalidArgumentError(f"Invalid portfolio inputs: {first['msg']}") from exc

    missing: list[str] = []
    disclosures: list[str] = []
    settlement = parsed.settlement_date or _today()

    points: list[CurvePoint] = []
    bench_source = "unavailable"
    bench_as_of: date | None = None
    bench_error: str | None = None
    if parsed.include_benchmark:
        probe = BondInputs.model_validate(
            {
                "mode": "treasury_par_reference",
                "tenor_years": 10,
                "benchmark": parsed.benchmark.model_dump(mode="json") if parsed.benchmark else None,
            }
        )
        points, bench_source, bench_as_of, bench_error = _benchmark_points(client, probe, no_cache)
        if not points:
            missing.append(f"benchmark_curve:{bench_error or 'unavailable'}")

    currencies = {h.bond.currency for h in parsed.holdings if h.bond}
    if len(currencies) > 1:
        raise InvalidArgumentError(
            f"Holdings span currencies {sorted(currencies)}; split the portfolio by currency."
        )
    currency = next(iter(currencies), None)

    priced: list[_Priced] = []
    for index, holding in enumerate(parsed.holdings):
        entry = _Priced(holding, index)
        priced.append(entry)
        if holding.bond is None:
            entry.reason = "missing_bond_terms"
            continue
        terms = holding.bond.model_copy(
            update={"settlement_date": holding.bond.settlement_date or settlement}
        )
        entry.terms = terms
        bond_inputs: dict[str, Any] = {
            "bond": terms.model_dump(mode="json"),
            "key_tenors_years": parsed.key_tenors_years,
            "shocks_bp": [],
            "key_rate_shocks": [],
        }
        if points:
            bond_inputs["benchmark"] = {
                "points": [p.model_dump(mode="json") for p in points],
                "source": bench_source,
                "as_of": bench_as_of.isoformat() if bench_as_of else None,
            }
        else:
            bond_inputs["include_benchmark"] = False
        try:
            entry.result = build_bond_relative_value(None, bond_inputs)
        except InvalidArgumentError as exc:
            entry.reason = f"unpriceable:{exc.message}"
            continue
        result = entry.result
        if entry.market_value is None and entry.par is not None:
            entry.market_value = entry.par * result.dirty_price / terms.face
        if entry.par is None and entry.market_value is not None:
            entry.par = entry.market_value / result.dirty_price * terms.face

    # Weight basis: market value when any holding has one, else caller weights.
    known_mv = sum(e.market_value for e in priced if e.market_value is not None)
    total_weight_pct = sum(e.holding.weight_pct for e in priced if e.holding.weight_pct is not None)
    if known_mv > 0:
        weight_basis = "market_value_dirty"
        for entry in priced:
            if entry.market_value is not None:
                entry.weight = entry.market_value / known_mv
    elif total_weight_pct > 0:
        weight_basis = "caller_weight_pct"
        for entry in priced:
            if entry.holding.weight_pct is not None:
                entry.weight = entry.holding.weight_pct / total_weight_pct
    else:
        weight_basis = "unknown"
        missing.append("portfolio_weights")

    unweighted = [e.label for e in priced if e.weight is None]
    if unweighted:
        missing.append(f"unweighted_holdings:{','.join(unweighted)}")
    live = [e for e in priced if e.result is not None and e.weight is not None]
    priced_weight = sum(e.weight or 0.0 for e in live)
    coverage = round(priced_weight * 100, 4) if weight_basis != "unknown" else None
    unpriced = [e.label for e in priced if e.result is None]
    if unpriced:
        disclosures.append(
            "Unpriced holdings are excluded from priced aggregates; priced weights "
            "sum to coverage_by_weight_pct, not 100."
        )

    def weighted(values: list[tuple[float, float]]) -> float | None:
        total = sum(w for w, _v in values)
        if not values or total <= 0:
            return None
        return sum(w * v for w, v in values) / total

    w_duration = weighted([(e.weight or 0, e.result.modified_duration) for e in live if e.result])
    w_convexity = weighted([(e.weight or 0, e.result.convexity) for e in live if e.result])
    w_yield = weighted([(e.weight or 0, e.result.yield_to_maturity_pct) for e in live if e.result])
    spread_rows = [
        (e.weight or 0, e.result.benchmark.spread_bp)
        for e in live
        if e.result and e.result.benchmark and e.result.benchmark.spread_bp is not None
    ]
    w_spread = weighted([(w, v) for w, v in spread_rows if v is not None])
    if live and len(spread_rows) < len(live):
        missing.append("spread_for_some_holdings")
    w_maturity = weighted([(e.weight or 0, e.result.years_to_maturity) for e in live if e.result])

    # DV01: currency amount needs par; per-100 needs only weights.
    dv01_amount = (
        sum(e.result.dv01_per_100 * e.par / 100 for e in live if e.result and e.par)
        if live and all(e.par for e in live)
        else None
    )
    dv01_per_100 = weighted([(e.weight or 0, e.result.dv01_per_100) for e in live if e.result])
    if dv01_per_100 is not None and priced_weight > 0:
        # Per 100 of known portfolio value: unpriced weight contributes unknown.
        dv01_per_100 = dv01_per_100 * priced_weight

    # Cash-flow ladder from holdings with a par scale.
    annual: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    quarterly: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    ladder_weight = 0.0
    for entry in live:
        if not entry.result or not entry.terms or entry.par is None:
            continue
        ladder_weight += entry.weight or 0.0
        scale = entry.par / entry.terms.face
        for flow in entry.result.cash_flows:
            for table, key in (
                (annual, str(flow.date.year)),
                (quarterly, f"{flow.date.year}Q{(flow.date.month - 1) // 3 + 1}"),
            ):
                table[key][0] += flow.coupon * scale
                table[key][1] += flow.principal * scale

    def ladder(table: dict[str, list[float]]) -> list[LadderBucket]:
        total = sum(c + p for c, p in table.values())
        return [
            LadderBucket(
                period=key,
                coupon=round(c, 2),
                principal=round(p, 2),
                total=round(c + p, 2),
                pct_of_ladder_total=round((c + p) / total * 100, 4) if total else None,
            )
            for key, (c, p) in sorted(table.items())
        ]

    ladder_coverage = round(ladder_weight * 100, 4) if weight_basis != "unknown" else None
    if live and ladder_weight < priced_weight - 1e-9:
        missing.append("ladder_par_for_some_holdings")

    weighted_rows = [e for e in priced if e.weight is not None]
    rating_mix = _mix(
        [
            (
                rating_bucket(e.holding.rating or (e.terms.rating if e.terms else None)),
                e.weight or 0.0,
            )
            for e in weighted_rows
        ]
    )
    rating_mix.sort(key=lambda r: _RATING_ORDER.index(r.bucket))
    sector_mix = _mix(
        [
            (
                e.holding.sector or (e.terms.sector if e.terms else None) or "unknown",
                e.weight or 0.0,
            )
            for e in weighted_rows
        ]
    )
    maturity_mix = _mix(
        [
            (
                _maturity_bucket(
                    e.result.years_to_maturity
                    if e.result
                    else (
                        year_fraction(settlement, e.terms.maturity_date, "ACT/ACT")
                        if e.terms and e.terms.maturity_date > settlement
                        else None
                    )
                ),
                e.weight or 0.0,
            )
            for e in weighted_rows
        ]
    )

    key_exposure: list[KeyRateExposureRow] = []
    total_key_dv01 = 0.0
    key_rows: list[tuple[float, float | None, float]] = []
    for tenor in parsed.key_tenors_years:
        amount: float | None = 0.0
        per_100 = 0.0
        for entry in live:
            if not entry.result:
                continue
            match = next((k for k in entry.result.key_rate_dv01 if k.tenor_years == tenor), None)
            if match is None:
                continue
            per_100 += (entry.weight or 0.0) * match.dv01_per_100
            if entry.par is None:
                amount = None
            elif amount is not None:
                amount += match.dv01_per_100 * entry.par / 100
        total_key_dv01 += per_100
        key_rows.append((tenor, amount, per_100))
    for tenor, amount, per_100 in key_rows:
        key_exposure.append(
            KeyRateExposureRow(
                tenor_years=tenor,
                dv01_amount=round(amount, 2) if amount is not None and live else None,
                dv01_per_100_portfolio=round(per_100, 8) if live else None,
                share_of_dv01_pct=(
                    round(per_100 / total_key_dv01 * 100, 4) if total_key_dv01 else None
                ),
            )
        )

    # Benchmark differences: caller portfolio, else Treasury par proxy.
    differences: BenchmarkDifferences | None = None
    bench_portfolio = parsed.benchmark_portfolio
    if bench_portfolio is not None:
        differences = BenchmarkDifferences(
            basis="caller_benchmark_portfolio",
            label=bench_portfolio.label,
            modified_duration_diff=(
                round(w_duration - bench_portfolio.modified_duration, 6)
                if w_duration is not None and bench_portfolio.modified_duration is not None
                else None
            ),
            convexity_diff=(
                round(w_convexity - bench_portfolio.convexity, 6)
                if w_convexity is not None and bench_portfolio.convexity is not None
                else None
            ),
            yield_diff_bp=(
                round((w_yield - bench_portfolio.yield_pct) * 100, 4)
                if w_yield is not None and bench_portfolio.yield_pct is not None
                else None
            ),
            spread_diff_bp=(
                round(w_spread - bench_portfolio.spread_bp, 4)
                if w_spread is not None and bench_portfolio.spread_bp is not None
                else None
            ),
            sector_mix_diff_pct=(
                _mix_diff(sector_mix, bench_portfolio.sector_mix_pct)
                if bench_portfolio.sector_mix_pct
                else None
            ),
            rating_mix_diff_pct=(
                _mix_diff(rating_mix, bench_portfolio.rating_mix_pct)
                if bench_portfolio.rating_mix_pct
                else None
            ),
            key_rate_dv01_diff_per_100=(
                {
                    str(row.tenor_years): round(
                        (row.dv01_per_100_portfolio or 0.0)
                        - bench_portfolio.key_rate_dv01_per_100.get(str(row.tenor_years), 0.0),
                        8,
                    )
                    for row in key_exposure
                }
                if bench_portfolio.key_rate_dv01_per_100
                else None
            ),
            note="Differences are portfolio minus caller benchmark; "
            "null where either side is missing.",
        )
    elif points and w_maturity is not None:
        tenor = max(1 / 12, round(w_maturity * 12) / 12)
        proxy = build_bond_relative_value(
            None,
            {
                "mode": "treasury_par_reference",
                "tenor_years": tenor,
                "settlement_date": settlement.isoformat(),
                "benchmark": {
                    "points": [p.model_dump(mode="json") for p in points],
                    "source": bench_source,
                    "as_of": bench_as_of.isoformat() if bench_as_of else None,
                },
                "shocks_bp": [],
                "key_rate_shocks": [],
            },
        )
        differences = BenchmarkDifferences(
            basis="treasury_par_proxy",
            label=f"constructed {tenor:g}y Treasury par bond",
            modified_duration_diff=(
                round(w_duration - proxy.modified_duration, 6) if w_duration is not None else None
            ),
            convexity_diff=(
                round(w_convexity - proxy.convexity, 6) if w_convexity is not None else None
            ),
            yield_diff_bp=(
                round((w_yield - proxy.yield_to_maturity_pct) * 100, 4)
                if w_yield is not None
                else None
            ),
            spread_diff_bp=round(w_spread, 4) if w_spread is not None else None,
            sector_mix_diff_pct=None,
            rating_mix_diff_pct=None,
            key_rate_dv01_diff_per_100=None,
            note=(
                "Proxy is a constructed par bond at the portfolio weighted-average "
                "maturity; sector/rating/key-rate differences need a caller "
                "benchmark portfolio and are null, not zero."
            ),
        )
        missing.append("benchmark_sector_rating_mix")
    else:
        missing.append("benchmark_differences")

    # Stress by full repricing of priced holdings.
    schedules: list[tuple[_Priced, _Schedule, float]] = []
    for entry in live:
        if entry.terms and entry.result:
            schedules.append(
                (
                    entry,
                    _Schedule(entry.terms, entry.result.settlement_date),
                    entry.result.yield_to_maturity_pct / 100,
                )
            )
    priced_mv = sum(e.market_value for e in live if e.market_value is not None)
    stress: list[StressResult] = []
    for scenario in parsed.scenarios:
        pnl = 0.0
        pnl_known = bool(schedules) and all(e.par for e, _s, _y in schedules)
        pct_weighted = 0.0
        for entry, schedule, ytm in schedules:
            assert entry.result is not None and entry.terms is not None
            if scenario.type == "key_rate":
                assert scenario.tenor_years is not None
                if scenario.tenor_years not in parsed.key_tenors_years:
                    pnl_known = False
                    continue
                k = parsed.key_tenors_years.index(scenario.tenor_years)
                shifts = [
                    scenario.shock_bp / 10000 * key_rate_weights(t, parsed.key_tenors_years)[k]
                    for t in schedule.years()
                ]
                shocked_dirty = schedule.dirty_price(ytm, shifts)
            else:
                shocked_dirty = schedule.dirty_price(ytm + scenario.shock_bp / 10000)
            change_per_face = shocked_dirty - entry.result.dirty_price
            if entry.par:
                pnl += change_per_face * entry.par / entry.terms.face
            pct_weighted += (entry.weight or 0.0) * (
                change_per_face / entry.result.dirty_price * 100
            )
        stress.append(
            StressResult(
                name=scenario.name,
                type=scenario.type,
                shock_bp=scenario.shock_bp,
                tenor_years=scenario.tenor_years,
                pnl_amount=round(pnl, 2) if pnl_known else None,
                pnl_pct_of_priced_market_value=(
                    round(pct_weighted / priced_weight, 6) if priced_weight else None
                ),
                priced_holdings=len(schedules),
            )
        )
    if any(h.bond and h.bond.call_schedule for h in parsed.holdings):
        disclosures.append(
            "Stress reprices cash flows to maturity at shifted yields; call "
            "optionality and OAS are not modelled."
        )
    disclosures.append(
        "Market values are dirty (clean plus accrued). Weighted averages are "
        "market-value weighted over priced holdings (caller weights when no "
        "market value is known) and cover coverage_by_weight_pct of the known "
        "portfolio."
    )
    if parsed.illustrative:
        disclosures.append("illustrative=true: caller holdings are not actual positions.")
    if parsed.source is None:
        missing.append("holdings_source")

    rows: list[HoldingRow] = []
    for entry in priced:
        row_result: BondRelativeValue | None = entry.result
        row_terms: BondTerms | None = entry.terms
        rating = entry.holding.rating or (row_terms.rating if row_terms else None)
        rows.append(
            HoldingRow(
                label=entry.label,
                identifier=(
                    row_result.identifier.value if row_result and row_result.identifier else None
                ),
                rating=rating,
                rating_bucket=rating_bucket(rating),
                sector=entry.holding.sector or (row_terms.sector if row_terms else None),
                maturity_date=row_terms.maturity_date if row_terms else None,
                years_to_maturity=row_result.years_to_maturity if row_result else None,
                par_amount=round(entry.par, 2) if entry.par is not None else None,
                market_value_dirty=(
                    round(entry.market_value, 2) if entry.market_value is not None else None
                ),
                weight_pct=round(entry.weight * 100, 4) if entry.weight is not None else None,
                clean_price=row_result.clean_price if row_result else None,
                yield_to_maturity_pct=row_result.yield_to_maturity_pct if row_result else None,
                modified_duration=row_result.modified_duration if row_result else None,
                convexity=row_result.convexity if row_result else None,
                spread_bp=(
                    row_result.benchmark.spread_bp if row_result and row_result.benchmark else None
                ),
                dv01_amount=(
                    round(row_result.dv01_per_100 * entry.par / 100, 2)
                    if row_result and entry.par
                    else None
                ),
                priced=row_result is not None,
                unpriced_reason=entry.reason,
            )
        )

    return FixedIncomePortfolio(
        status="ok" if not missing and not unpriced else "partial",
        settlement_date=settlement,
        currency=currency,
        source=parsed.source,
        illustrative=parsed.illustrative,
        holdings_count=len(priced),
        priced_holdings=len([e for e in priced if e.result is not None]),
        weight_basis=weight_basis,
        total_known_market_value=round(known_mv, 2) if known_mv else None,
        priced_market_value=round(priced_mv, 2) if priced_mv else None,
        coverage_by_weight_pct=coverage,
        holdings=rows,
        unpriced_holdings=unpriced,
        weighted_modified_duration=round(w_duration, 6) if w_duration is not None else None,
        weighted_convexity=round(w_convexity, 6) if w_convexity is not None else None,
        weighted_yield_pct=round(w_yield, 6) if w_yield is not None else None,
        weighted_spread_bp=round(w_spread, 4) if w_spread is not None else None,
        weighted_average_maturity_years=(round(w_maturity, 6) if w_maturity is not None else None),
        portfolio_dv01_amount=round(dv01_amount, 2) if dv01_amount is not None else None,
        portfolio_dv01_per_100=round(dv01_per_100, 8) if dv01_per_100 is not None else None,
        cash_flow_ladder_annual=ladder(annual),
        cash_flow_ladder_quarterly=ladder(quarterly),
        ladder_coverage_pct=ladder_coverage,
        rating_mix=rating_mix,
        sector_mix=sector_mix,
        maturity_mix=maturity_mix,
        key_rate_exposure=key_exposure,
        benchmark_curve_source=bench_source if points else None,
        benchmark_curve_as_of=bench_as_of if points else None,
        benchmark_differences=differences,
        stress=stress,
        missing=missing,
        disclosures=disclosures,
    )
