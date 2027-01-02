"""Unit economics: CAC payback and LTV sensitivities (R052).

Disclosed inputs are read from the existing surfaces and labeled as
such: gross margin computed from the latest annual income statement
(with statement citations when the provider carries them), sales and
marketing spend as reported, a provider gross-margin ratio kept
separate as a cross-check, and filed retention/ARR operating-metric
evidence (R051) shown as displayed. Customer counts, churn, cohorts
and concentration are not in the structured statements, so they are
caller-supplied with source, definition and unit preserved verbatim;
filed retention passages are evidence, never silently turned into a
churn rate, because issuers define retention differently.

Payback and lifetime value are computed on a monthly grid with the
conventions stated in the output: revenue at the start of each
month, geometric churn unless a cohort retention curve is supplied,
and an explicit annual discount rate (default 0, disclosed). A
blended calculation from caller churn/ARPU/CAC is labeled blended,
never cohort; a cohort curve that ends truncates LTV and is partial
unless the caller supplies a tail churn. Concentration is flagged as
a risk to the diversified-base assumption and never adjusts LTV.
Unknown inputs stay missing: nothing is filled with zero.
"""

from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, IncomeStatement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
type Status = Literal["ok", "partial", "unavailable"]


class CallerAmount(FinanceModel):
    value: Finite
    unit: Label | None = None
    period_end: date | None = None
    source: Label
    definition: Label


class MarginInput(FinanceModel):
    value: Finite
    unit: Literal["fraction", "percent"] = "fraction"
    source: Label
    definition: Label


class RateInput(FinanceModel):
    """Churn or retention; basis and period are part of the definition."""

    rate: Finite
    unit: Literal["fraction", "percent"] = "fraction"
    period: Literal["monthly", "annual"]
    basis: Literal["logo_churn", "revenue_churn", "gross_retention", "net_retention"]
    source: Label
    definition: Label


class ArpuInput(FinanceModel):
    value: Positive
    period: Literal["monthly", "annual"]
    unit: Label
    source: Label
    definition: Label


class CacInput(FinanceModel):
    value: Positive
    unit: Label
    source: Label
    definition: Label


class Cohort(FinanceModel):
    name: Label
    start_label: Label | None = None
    initial_customers: Positive | None = None
    curve_period: Literal["monthly", "annual"] = "monthly"
    retention_curve: list[Annotated[float, Field(ge=0, allow_inf_nan=False)]] = Field(
        default_factory=list
    )
    survivors: list[Annotated[float, Field(ge=0, allow_inf_nan=False)]] = Field(
        default_factory=list
    )
    arpu: ArpuInput | None = None
    gross_margin: MarginInput | None = None
    cac: CacInput | None = None
    tail_churn: RateInput | None = None
    source: Label
    definition: Label

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.retention_curve and self.survivors:
            raise ValueError("supply retention_curve or survivors, not both")
        if self.survivors and self.initial_customers is None:
            raise ValueError("survivors require initial_customers")
        return self


class Concentration(FinanceModel):
    label: Label
    share: Finite
    unit: Literal["fraction", "percent"] = "fraction"
    period_end: date | None = None
    source: Label
    definition: Label


class SensitivityInputs(FinanceModel):
    churn_rates_annual: list[Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)]] = Field(
        default_factory=list
    )
    gross_margins: list[Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]] = Field(
        default_factory=list
    )
    cac_values: list[Positive] = Field(default_factory=list)
    arpu_monthly_values: list[Positive] = Field(default_factory=list)


class UnitEconomicsInputs(FinanceModel):
    cohorts: list[Cohort] = Field(default_factory=list)
    churn: RateInput | None = None
    retention: RateInput | None = None
    arpu: ArpuInput | None = None
    cac: CacInput | None = None
    acquisition_spend: CallerAmount | None = None
    new_customers: CallerAmount | None = None
    customer_count: CallerAmount | None = None
    gross_margin: MarginInput | None = None
    concentration: list[Concentration] = Field(default_factory=list)
    discount_rate_annual: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    horizon_months: Annotated[int, Field(ge=1, le=600)] = 120
    sensitivity: SensitivityInputs = Field(default_factory=SensitivityInputs)
    include_provider: bool = True
    use_disclosed_sm_as_acquisition_spend: bool = False


class DisclosedPeriod(FinanceModel):
    fiscal_date: date
    period: str
    revenue: float | None
    gross_profit: float | None
    gross_margin: float | None  # gross_profit / revenue, same row only.
    selling_and_marketing: float | None
    sga_expenses: float | None
    research_and_development: float | None
    currency: str
    source: str
    citations: dict[str, str]


class DisclosedEvidence(FinanceModel):
    kind: Literal["retention", "arr"]
    label: str
    displayed: str | None
    amount: float | None
    marker: str | None
    excerpt: str | None
    accession: str
    citation: str


class Disclosed(FinanceModel):
    periods: list[DisclosedPeriod]
    latest_gross_margin: float | None
    ratio_gross_margin: float | None  # Provider ratio; separate cross-check.
    ratio_source: str | None
    ratio_fiscal_date: date | None
    operating_metric_evidence: list[DisclosedEvidence]
    customer_count_status: str
    issues: list[str]


class Assumption(FinanceModel):
    name: str
    value: float | None
    unit: str | None
    origin: Literal["caller", "disclosed", "derived", "default", "missing"]
    source: str | None
    definition: str | None


class Economics(FinanceModel):
    basis: Literal["blended", "cohort"]
    label: str
    status: Status
    arpu_monthly: float | None
    gross_margin: float | None
    cac: float | None
    monthly_churn: float | None
    annual_churn: float | None
    expected_lifetime_months: float | None
    monthly_gross_profit_per_customer: float | None
    payback_months_simple: float | None
    payback_months_churn_adjusted: float | None
    ltv_horizon: float | None
    ltv_infinite: float | None
    ltv_cac_horizon: float | None
    ltv_cac_infinite: float | None
    horizon_months: int
    discount_rate_annual: float
    missing: list[str]
    notes: list[str]


class CohortResult(FinanceModel):
    name: str
    start_label: str | None
    initial_customers: float | None
    curve_period: str
    curve_points: int
    survival: list[float]
    economics: Economics
    source: str
    definition: str


class SensitivityCell(FinanceModel):
    row_value: float
    column_value: float
    ltv: float | None
    ltv_cac: float | None
    payback_months_simple: float | None


class SensitivityTable(FinanceModel):
    name: Literal["churn_x_margin", "cac_x_arpu"]
    row_label: str
    column_label: str
    basis: str
    cells: list[SensitivityCell]


class ConcentrationRisk(FinanceModel):
    label: str
    share: float  # Fraction of revenue, as supplied.
    period_end: date | None
    flag: Literal["material", "elevated", "dominant", "none"]
    note: str
    source: str
    definition: str


class UnitEconomics(FinanceModel):
    symbol: str
    status: Status
    conventions: list[str]
    disclosed: Disclosed
    assumptions: list[Assumption]
    blended: Economics | None
    cohorts: list[CohortResult]
    sensitivity: list[SensitivityTable]
    concentration: list[ConcentrationRisk]
    missing_inputs: list[str]
    coverage: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        sources = sorted(
            {a.source for a in self.assumptions if a.source}
            | {p.source for p in self.disclosed.periods}
        )
        return dict(
            sources=sources,
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _fraction(value: float, unit: str) -> float:
    return float(value / 100 if unit == "percent" else value)


def _margin(margin: MarginInput | None) -> float | None:
    if margin is None:
        return None
    value = _fraction(margin.value, margin.unit)
    if not 0 <= value <= 1:
        raise InvalidArgumentError("gross margin must be a fraction between 0 and 1")
    return value


def _monthly_churn(rate: RateInput) -> float:
    """Monthly churn fraction; negative for net retention above 100%."""
    value = _fraction(rate.rate, rate.unit)
    if rate.basis in ("logo_churn", "revenue_churn"):
        if not 0 <= value < 1:
            raise InvalidArgumentError("churn rate must be a fraction in [0, 1)")
        churn_period = value
    else:
        if value < 0 or value > 3:
            raise InvalidArgumentError("retention rate must be a fraction in [0, 3]")
        churn_period = 1 - value
    if rate.period == "monthly":
        return churn_period
    if churn_period >= 1:
        raise InvalidArgumentError("annual churn must be below 100%")
    return float(1 - (1 - churn_period) ** (1 / 12))


def _ltv(
    arpu_monthly: float,
    margin: float,
    monthly_churn: float,
    discount_annual: float,
    horizon_months: int,
) -> tuple[float, float | None]:
    monthly_discount = (1 + discount_annual) ** (1 / 12) - 1
    ratio = (1 - monthly_churn) / (1 + monthly_discount)
    gross = arpu_monthly * margin
    horizon = sum(gross * ratio**t for t in range(horizon_months))
    infinite = gross / (1 - ratio) if ratio < 1 else None
    return horizon, infinite


def _payback_adjusted(
    arpu_monthly: float,
    margin: float,
    monthly_churn: float,
    discount_annual: float,
    cac: float,
    horizon_months: int,
) -> float | None:
    monthly_discount: float = (1 + discount_annual) ** (1 / 12) - 1
    ratio: float = (1 - monthly_churn) / (1 + monthly_discount)
    gross = arpu_monthly * margin
    cumulative = 0.0
    for t in range(horizon_months):
        flow = gross * ratio**t
        if flow > 0 and cumulative + flow >= cac:
            return t + (cac - cumulative) / flow
        cumulative += flow
    return None


def _economics(
    *,
    basis: Literal["blended", "cohort"],
    label: str,
    arpu_monthly: float | None,
    margin: float | None,
    cac: float | None,
    monthly_churn: float | None,
    discount_annual: float,
    horizon_months: int,
    survival: list[float] | None = None,
    curve_period: str = "monthly",
    tail_monthly_churn: float | None = None,
) -> Economics:
    missing = [
        name
        for name, value in (
            ("arpu", arpu_monthly),
            ("gross_margin", margin),
            ("cac", cac),
            ("churn_or_retention_curve", monthly_churn if survival is None else 0.0),
        )
        if value is None
    ]
    notes: list[str] = []
    ltv_horizon: float | None = None
    ltv_infinite: float | None = None
    payback_simple: float | None = None
    payback_adjusted: float | None = None
    monthly_gross = (
        arpu_monthly * margin if arpu_monthly is not None and margin is not None else None
    )
    if monthly_gross is not None and cac is not None and monthly_gross > 0:
        payback_simple = cac / monthly_gross
    if arpu_monthly is not None and margin is not None and survival is not None:
        step_months = 12 if curve_period == "annual" else 1
        monthly_discount = (1 + discount_annual) ** (1 / 12) - 1
        total = 0.0
        cumulative = 0.0
        for index, alive in enumerate(survival):
            flow = (
                arpu_monthly
                * step_months
                * margin
                * alive
                / (1 + monthly_discount) ** (index * step_months)
            )
            total += flow
            if cac is not None and payback_adjusted is None and flow > 0:
                if cumulative + flow >= cac:
                    payback_adjusted = (index + (cac - cumulative) / flow) * step_months
                cumulative += flow
        covered_months = len(survival) * step_months
        if tail_monthly_churn is not None and survival:
            tail_arpu = arpu_monthly * survival[-1]
            tail_horizon = max(horizon_months - covered_months, 0)
            tail, tail_infinite = _ltv(
                tail_arpu, margin, tail_monthly_churn, discount_annual, tail_horizon
            )
            discount_factor = (1 + monthly_discount) ** covered_months
            total += tail / discount_factor
            if tail_infinite is not None:
                ltv_infinite = total - tail / discount_factor + tail_infinite / discount_factor
            notes.append("tail beyond the cohort curve uses the caller tail churn")
        else:
            notes.append(
                f"LTV truncates at the {len(survival)}-point cohort curve "
                f"({covered_months} months); the tail is not extrapolated"
            )
        ltv_horizon = total
        if cac is not None and payback_adjusted is None:
            notes.append("CAC is not recovered inside the observed cohort curve")
    elif arpu_monthly is not None and margin is not None and monthly_churn is not None:
        ltv_horizon, ltv_infinite = _ltv(
            arpu_monthly, margin, monthly_churn, discount_annual, horizon_months
        )
        if cac is not None:
            payback_adjusted = _payback_adjusted(
                arpu_monthly, margin, monthly_churn, discount_annual, cac, horizon_months
            )
            if payback_adjusted is None:
                notes.append(
                    "CAC is not recovered within the horizon on a churn- and "
                    "discount-adjusted basis"
                )
        if ltv_infinite is None:
            notes.append(
                "infinite-horizon LTV diverges (net retention at or above the "
                "discount rate); only the horizon LTV is reported"
            )
        elif ltv_horizon is not None and ltv_infinite > 0:
            share = ltv_horizon / ltv_infinite
            if share < 0.9:
                notes.append(f"horizon LTV captures {share:.1%} of infinite-horizon LTV")
    truncated = survival is not None and tail_monthly_churn is None
    status: Status = (
        "ok" if not missing and ltv_horizon is not None and not truncated else "partial"
    )
    if ltv_horizon is None and payback_simple is None:
        status = "unavailable" if missing else "partial"
    return Economics(
        basis=basis,
        label=label,
        status=status,
        arpu_monthly=arpu_monthly,
        gross_margin=margin,
        cac=cac,
        monthly_churn=monthly_churn,
        annual_churn=(1 - (1 - monthly_churn) ** 12 if monthly_churn is not None else None),
        expected_lifetime_months=(
            1 / monthly_churn if monthly_churn is not None and monthly_churn > 0 else None
        ),
        monthly_gross_profit_per_customer=monthly_gross,
        payback_months_simple=payback_simple,
        payback_months_churn_adjusted=payback_adjusted,
        ltv_horizon=ltv_horizon,
        ltv_infinite=ltv_infinite,
        ltv_cac_horizon=(ltv_horizon / cac if ltv_horizon is not None and cac else None),
        ltv_cac_infinite=(ltv_infinite / cac if ltv_infinite is not None and cac else None),
        horizon_months=horizon_months,
        discount_rate_annual=discount_annual,
        missing=missing,
        notes=notes,
    )


def _citation_text(row: IncomeStatement, field: str) -> str | None:
    citation = row.citations.get(field)
    if citation is None:
        return None
    parts = [
        citation.accession,
        citation.tag,
        f"filed {citation.filed}" if citation.filed else None,
        citation.form,
    ]
    text = " ".join(p for p in parts if p)
    return text or None


def _disclosed(
    client: OneFinanceClient,
    symbol: str,
    no_cache: bool,
    fetched: list[datetime],
    errors: dict[str, str],
) -> Disclosed:
    periods: list[DisclosedPeriod] = []
    issues: list[str] = []
    try:
        rows = [
            r
            for r in client.get_financials(symbol, "income", "annual", no_cache=no_cache)
            if isinstance(r, IncomeStatement)
        ]
        rows.sort(key=lambda r: r.fiscal_date, reverse=True)
        fetched.extend(r.fetched_at for r in rows)
        for row in rows[:4]:
            margin = (
                row.gross_profit / row.revenue
                if row.gross_profit is not None and row.revenue
                else None
            )
            periods.append(
                DisclosedPeriod(
                    fiscal_date=row.fiscal_date,
                    period=row.period,
                    revenue=row.revenue,
                    gross_profit=row.gross_profit,
                    gross_margin=margin,
                    selling_and_marketing=row.selling_and_marketing,
                    sga_expenses=row.sga_expenses,
                    research_and_development=row.research_and_development,
                    currency=row.currency,
                    source=row.source,
                    citations={
                        field: text
                        for field in ("revenue", "gross_profit", "selling_and_marketing")
                        if (text := _citation_text(row, field)) is not None
                    },
                )
            )
        if periods and periods[0].selling_and_marketing is None:
            issues.append(
                "latest annual statement does not split out selling and "
                "marketing; SG&A is shown separately and is not acquisition spend"
            )
    except FinanceError as exc:
        errors["financials"] = exc.effective_code
    ratio_margin: float | None = None
    ratio_source: str | None = None
    ratio_date: date | None = None
    try:
        ratios = client.get_ratios(symbol, "annual", no_cache=no_cache)
        fetched.extend(r.fetched_at for r in ratios)
        dated = [r for r in ratios if r.gross_margin is not None]
        if dated:
            latest = max(dated, key=lambda r: r.fiscal_date or date.min)
            ratio_margin = latest.gross_margin
            ratio_source = latest.source
            ratio_date = latest.fiscal_date
    except FinanceError as exc:
        errors["ratios"] = exc.effective_code
    evidence: list[DisclosedEvidence] = []
    kinds: tuple[Literal["retention", "arr"], ...] = ("retention", "arr")
    for kind in kinds:
        try:
            filing = client.get_filing_tables(
                symbol,
                form="10-Q",
                scope="metrics",
                query=kind,
                limit=50,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            errors[f"operating_metrics_{kind}"] = exc.effective_code
            continue
        fetched.extend(f.fetched_at for f in filing.filings)
        for metric in filing.metrics:
            for metric_row in metric.rows:
                for value in metric_row.values[:2]:
                    evidence.append(
                        DisclosedEvidence(
                            kind=kind,
                            label=metric_row.label,
                            displayed=value.displayed,
                            amount=value.amount,
                            marker=value.marker,
                            excerpt=None,
                            accession=metric.accession,
                            citation=(
                                f"{metric.accession} table {metric_row.table} row {metric_row.row}"
                            ),
                        )
                    )
            for passage in metric.passages:
                evidence.append(
                    DisclosedEvidence(
                        kind=kind,
                        label=f"{kind} {passage.kind}",
                        displayed=None,
                        amount=None,
                        marker=None,
                        excerpt=passage.text.strip()[:1500],
                        accession=metric.accession,
                        citation=metric.accession,
                    )
                )
    if not any(e.kind == "retention" for e in evidence):
        issues.append(
            "no filed retention operating metric found in the latest 10-Q; "
            "churn/retention must be caller-supplied"
        )
    return Disclosed(
        periods=periods,
        latest_gross_margin=periods[0].gross_margin if periods else None,
        ratio_gross_margin=ratio_margin,
        ratio_source=ratio_source,
        ratio_fiscal_date=ratio_date,
        operating_metric_evidence=evidence[:20],
        customer_count_status=(
            "not in structured statements or operating metrics; "
            "caller-supplied only, never inferred from revenue"
        ),
        issues=issues,
    )


def build_unit_economics(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> UnitEconomics:
    symbol = normalize_symbol(symbol)
    try:
        parsed = UnitEconomicsInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if parsed.churn is not None and parsed.retention is not None:
        raise InvalidArgumentError("Supply churn or retention, not both.")
    rate = parsed.churn or parsed.retention
    discount = parsed.discount_rate_annual if parsed.discount_rate_annual is not None else 0.0
    if not isfinite(discount):
        raise InvalidArgumentError("discount_rate_annual must be finite")

    fetched: list[datetime] = []
    errors: dict[str, str] = {}
    if parsed.include_provider:
        disclosed = _disclosed(client, symbol, no_cache, fetched, errors)
    else:
        disclosed = Disclosed(
            periods=[],
            latest_gross_margin=None,
            ratio_gross_margin=None,
            ratio_source=None,
            ratio_fiscal_date=None,
            operating_metric_evidence=[],
            customer_count_status="provider evidence disabled by caller",
            issues=["include_provider is false; disclosed inputs were not fetched"],
        )

    assumptions: list[Assumption] = []
    limitations: list[str] = list(disclosed.issues)

    # Gross margin: caller, else disclosed statement margin.
    margin = _margin(parsed.gross_margin)
    if margin is not None and parsed.gross_margin is not None:
        assumptions.append(
            Assumption(
                name="gross_margin",
                value=margin,
                unit="fraction",
                origin="caller",
                source=parsed.gross_margin.source,
                definition=parsed.gross_margin.definition,
            )
        )
    elif disclosed.latest_gross_margin is not None:
        margin = disclosed.latest_gross_margin
        latest = disclosed.periods[0]
        assumptions.append(
            Assumption(
                name="gross_margin",
                value=margin,
                unit="fraction",
                origin="disclosed",
                source=latest.source,
                definition=f"gross_profit / revenue, annual period ending {latest.fiscal_date}",
            )
        )
    else:
        assumptions.append(
            Assumption(
                name="gross_margin",
                value=None,
                unit="fraction",
                origin="missing",
                source=None,
                definition=None,
            )
        )

    # ARPU: caller, else disclosed revenue over a caller customer count.
    arpu_monthly: float | None = None
    if parsed.arpu is not None:
        arpu_monthly = (
            parsed.arpu.value / 12 if parsed.arpu.period == "annual" else parsed.arpu.value
        )
        assumptions.append(
            Assumption(
                name="arpu_monthly",
                value=arpu_monthly,
                unit=parsed.arpu.unit,
                origin="caller",
                source=parsed.arpu.source,
                definition=parsed.arpu.definition,
            )
        )
    elif (
        parsed.customer_count is not None
        and parsed.customer_count.value > 0
        and disclosed.periods
        and disclosed.periods[0].revenue
    ):
        arpu_monthly = disclosed.periods[0].revenue / parsed.customer_count.value / 12
        assumptions.append(
            Assumption(
                name="arpu_monthly",
                value=arpu_monthly,
                unit=disclosed.periods[0].currency,
                origin="derived",
                source=parsed.customer_count.source,
                definition="latest annual revenue / caller customer count / 12; "
                "an ending count is not an average count, so this is a "
                "blended approximation, not cohort ARPU",
            )
        )
        limitations.append(
            "ARPU is derived from annual revenue over a caller customer "
            "count; it is blended and period-mismatched unless the count "
            "is an average for the same year"
        )
    else:
        assumptions.append(
            Assumption(
                name="arpu_monthly",
                value=None,
                unit=None,
                origin="missing",
                source=None,
                definition=None,
            )
        )

    # CAC: caller, else caller spend/new customers, else disclosed S&M
    # only on the caller's explicit instruction.
    cac: float | None = None
    if parsed.cac is not None:
        cac = parsed.cac.value
        assumptions.append(
            Assumption(
                name="cac",
                value=cac,
                unit=parsed.cac.unit,
                origin="caller",
                source=parsed.cac.source,
                definition=parsed.cac.definition,
            )
        )
    elif (
        parsed.acquisition_spend is not None
        and parsed.new_customers is not None
        and parsed.new_customers.value > 0
    ):
        cac = parsed.acquisition_spend.value / parsed.new_customers.value
        assumptions.append(
            Assumption(
                name="cac",
                value=cac,
                unit=parsed.acquisition_spend.unit,
                origin="derived",
                source=parsed.acquisition_spend.source,
                definition="caller acquisition spend / caller new customers; "
                "blended CAC, not cohort CAC",
            )
        )
    elif (
        parsed.use_disclosed_sm_as_acquisition_spend
        and parsed.new_customers is not None
        and parsed.new_customers.value > 0
        and disclosed.periods
        and disclosed.periods[0].selling_and_marketing
    ):
        cac = disclosed.periods[0].selling_and_marketing / parsed.new_customers.value
        assumptions.append(
            Assumption(
                name="cac",
                value=cac,
                unit=disclosed.periods[0].currency,
                origin="derived",
                source=disclosed.periods[0].source,
                definition="disclosed selling and marketing / caller new "
                "customers, on caller instruction; S&M includes retention "
                "and brand spend, so this overstates pure acquisition CAC",
            )
        )
        limitations.append(
            "CAC uses all disclosed S&M as acquisition spend on caller "
            "instruction; it is an upper-bound blended CAC"
        )
    else:
        assumptions.append(
            Assumption(
                name="cac",
                value=None,
                unit=None,
                origin="missing",
                source=None,
                definition=None,
            )
        )
        if disclosed.periods and disclosed.periods[0].selling_and_marketing:
            limitations.append(
                "disclosed S&M is not used as acquisition spend unless "
                "use_disclosed_sm_as_acquisition_spend is set with a "
                "caller new-customer count"
            )

    monthly_churn: float | None = None
    if rate is not None:
        monthly_churn = _monthly_churn(rate)
        assumptions.append(
            Assumption(
                name="monthly_churn",
                value=monthly_churn,
                unit="fraction",
                origin="caller",
                source=rate.source,
                definition=f"{rate.basis} {rate.rate} {rate.unit} per "
                f"{rate.period}; {rate.definition}",
            )
        )
        if rate.basis == "net_retention":
            limitations.append(
                "net retention includes expansion; LTV on a net basis is "
                "revenue LTV per starting customer, not logo survival"
            )
    else:
        assumptions.append(
            Assumption(
                name="monthly_churn",
                value=None,
                unit="fraction",
                origin="missing",
                source=None,
                definition=None,
            )
        )
    assumptions.append(
        Assumption(
            name="discount_rate_annual",
            value=discount,
            unit="fraction",
            origin="caller" if parsed.discount_rate_annual is not None else "default",
            source=None,
            definition="annual discount rate applied monthly"
            + ("" if parsed.discount_rate_annual is not None else "; default 0, undiscounted"),
        )
    )

    blended: Economics | None = None
    if any(v is not None for v in (arpu_monthly, margin, cac, monthly_churn)):
        blended = _economics(
            basis="blended",
            label="blended caller/disclosed inputs (not a cohort)",
            arpu_monthly=arpu_monthly,
            margin=margin,
            cac=cac,
            monthly_churn=monthly_churn,
            discount_annual=discount,
            horizon_months=parsed.horizon_months,
        )

    cohorts: list[CohortResult] = []
    for cohort in parsed.cohorts:
        if cohort.retention_curve:
            survival = list(cohort.retention_curve)
        elif cohort.survivors and cohort.initial_customers:
            survival = [s / cohort.initial_customers for s in cohort.survivors]
        else:
            survival = []
        cohort_arpu = (
            cohort.arpu.value / 12
            if cohort.arpu is not None and cohort.arpu.period == "annual"
            else cohort.arpu.value
            if cohort.arpu is not None
            else arpu_monthly
        )
        cohort_margin = _margin(cohort.gross_margin)
        if cohort_margin is None:
            cohort_margin = margin
        cohort_cac = cohort.cac.value if cohort.cac is not None else cac
        tail = _monthly_churn(cohort.tail_churn) if cohort.tail_churn else None
        economics = _economics(
            basis="cohort",
            label=cohort.name,
            arpu_monthly=cohort_arpu,
            margin=cohort_margin,
            cac=cohort_cac,
            monthly_churn=None,
            discount_annual=discount,
            horizon_months=parsed.horizon_months,
            survival=survival or None,
            curve_period=cohort.curve_period,
            tail_monthly_churn=tail,
        )
        if not survival:
            economics = economics.model_copy(
                update={
                    "status": "partial",
                    "missing": [*economics.missing, "retention_curve"],
                    "notes": [
                        *economics.notes,
                        "no retention curve supplied; cohort LTV is not "
                        "computed from blended churn",
                    ],
                }
            )
        cohorts.append(
            CohortResult(
                name=cohort.name,
                start_label=cohort.start_label,
                initial_customers=cohort.initial_customers,
                curve_period=cohort.curve_period,
                curve_points=len(survival),
                survival=survival,
                economics=economics,
                source=cohort.source,
                definition=cohort.definition,
            )
        )

    sensitivity: list[SensitivityTable] = []
    grid = parsed.sensitivity
    if arpu_monthly is not None and margin is not None and monthly_churn is not None:
        annual_churn = 1 - (1 - monthly_churn) ** 12
        churn_axis = grid.churn_rates_annual or sorted(
            {min(max(annual_churn * factor, 0.0), 0.99) for factor in (0.5, 0.75, 1.0, 1.5, 2.0)}
        )
        margin_axis = grid.gross_margins or sorted(
            {min(max(margin + delta, 0.0), 1.0) for delta in (-0.1, -0.05, 0.0, 0.05, 0.1)}
        )
        cells = []
        for churn_annual in churn_axis:
            churn_m = 1 - (1 - churn_annual) ** (1 / 12)
            for margin_value in margin_axis:
                ltv, _ = _ltv(arpu_monthly, margin_value, churn_m, discount, parsed.horizon_months)
                cells.append(
                    SensitivityCell(
                        row_value=churn_annual,
                        column_value=margin_value,
                        ltv=ltv,
                        ltv_cac=ltv / cac if cac else None,
                        payback_months_simple=(
                            cac / (arpu_monthly * margin_value)
                            if cac and margin_value > 0
                            else None
                        ),
                    )
                )
        sensitivity.append(
            SensitivityTable(
                name="churn_x_margin",
                row_label="annual churn (fraction)",
                column_label="gross margin (fraction)",
                basis="blended ARPU/CAC held at base; caller grid"
                if grid.churn_rates_annual or grid.gross_margins
                else "blended ARPU/CAC held at base; generated grid around base churn/margin",
                cells=cells,
            )
        )
    if arpu_monthly is not None and margin is not None and monthly_churn is not None and cac:
        cac_axis = grid.cac_values or [cac * f for f in (0.75, 1.0, 1.25)]
        arpu_axis = grid.arpu_monthly_values or [arpu_monthly * f for f in (0.75, 1.0, 1.25)]
        cells = []
        for cac_value in cac_axis:
            for arpu_value in arpu_axis:
                ltv, _ = _ltv(arpu_value, margin, monthly_churn, discount, parsed.horizon_months)
                cells.append(
                    SensitivityCell(
                        row_value=cac_value,
                        column_value=arpu_value,
                        ltv=ltv,
                        ltv_cac=ltv / cac_value,
                        payback_months_simple=(
                            cac_value / (arpu_value * margin) if margin > 0 else None
                        ),
                    )
                )
        sensitivity.append(
            SensitivityTable(
                name="cac_x_arpu",
                row_label="CAC",
                column_label="ARPU per month",
                basis="blended churn/margin held at base; caller grid"
                if grid.cac_values or grid.arpu_monthly_values
                else "blended churn/margin held at base; generated grid at 0.75x/1x/1.25x",
                cells=cells,
            )
        )

    concentration: list[ConcentrationRisk] = []
    for row in parsed.concentration:
        share = _fraction(row.share, row.unit)
        if not 0 <= share <= 1:
            raise InvalidArgumentError("concentration share must be a fraction in [0, 1]")
        flag: Literal["material", "elevated", "dominant", "none"] = (
            "dominant"
            if share >= 0.5
            else "elevated"
            if share >= 0.25
            else "material"
            if share >= 0.1
            else "none"
        )
        concentration.append(
            ConcentrationRisk(
                label=row.label,
                share=share,
                period_end=row.period_end,
                flag=flag,
                note="concentration is flagged only (material >=10%, elevated "
                ">=25%, dominant >=50% of revenue, a stated convention); "
                "LTV is not adjusted and assumes a diversified base",
                source=row.source,
                definition=row.definition,
            )
        )
    if any(c.flag != "none" for c in concentration):
        limitations.append(
            "customer concentration is material; blended LTV/payback "
            "assume a diversified base and are not adjusted for it"
        )

    missing_inputs = sorted(
        {
            *(blended.missing if blended else []),
            *(m for cohort in cohorts for m in cohort.economics.missing),
            *(a.name for a in assumptions if a.origin == "missing"),
        }
    )
    if blended is None and not cohorts and not disclosed.periods:
        raise InsufficientDataError(
            f"No disclosed or caller unit-economics inputs for {symbol}"
            + (f" (errors: {errors})" if errors else "")
        )
    status: Status = (
        "ok"
        if blended is not None
        and blended.status == "ok"
        and all(c.economics.status == "ok" for c in cohorts)
        and not missing_inputs
        else "partial"
    )
    if not cohorts:
        limitations.append(
            "no cohort retention curve supplied; results are blended, not cohort unit economics"
        )
    coverage = [
        f"{len(disclosed.periods)} annual income-statement periods disclosed; "
        f"{len(disclosed.operating_metric_evidence)} retention/ARR evidence items",
        "payback and LTV use monthly gross profit per customer "
        "(ARPU x gross margin) with geometric churn or the cohort curve",
        "sensitivity grids hold the other blended inputs at base",
    ]
    return UnitEconomics(
        symbol=symbol,
        status=status,
        conventions=[
            "monthly grid; revenue at the start of each month",
            f"horizon {parsed.horizon_months} months; infinite-horizon LTV "
            "reported only when it converges",
            f"discount rate {discount:.4%} per year, applied monthly",
            "annual churn/retention converts geometrically to monthly; annual ARPU divides by 12",
            "unknown inputs are missing, never zero; blended results are never labeled cohort",
        ],
        disclosed=disclosed,
        assumptions=assumptions,
        blended=blended,
        cohorts=cohorts,
        sensitivity=sensitivity,
        concentration=concentration,
        missing_inputs=missing_inputs,
        coverage=coverage,
        limitations=limitations,
        errors=errors,
        fetched_at=min(fetched) if fetched else None,
    )
