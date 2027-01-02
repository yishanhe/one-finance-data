"""Private-company benchmarking against public peers (R101).

Caller-supplied private statements, operating KPIs and budgets are
mapped to the same-basis metrics public peers report (growth,
margins, cash conversion, leverage, coverage and — only when the
caller supplies a valuation — EV multiples). Accounting differences
are flagged from caller declarations and from field-level evidence
(stock compensation, capitalized costs, non-recurring items,
related-party amounts, fiscal-period misalignment); they are never
adjusted away silently. Budget variance is computed only for a
statement whose period exactly matches the budget period. Covenant
headroom follows the R138 semantics: strict operators are preserved,
a waiver covering the test date or an unverified acquisition step-up
excludes the test instead of selecting a threshold, and a test date
that does not match the supplied statement period is not computed
from that statement. Missing inputs are listed explicitly and never
zero-filled. Private data stays caller-side: it is not sent to any
provider and not written to the shared cache; only peer symbols are
fetched. No investment conclusion is made.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.comps import PeerMetric, PeerRow, PeerStats, compare_row, peer_stats
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import Currency, FinanceModel
from onefinance.core.research import Budget, calculate_research, collect_research, research_symbols

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.research import ResearchRow

Label = Annotated[str, Field(min_length=1)]
Amount = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial", "unavailable"]

# Metric universe shared by the private company and its public peers.
# name -> (basis for a 12-month annual private period, unit)
_METRICS: dict[str, tuple[str, str]] = {
    "revenue_growth": ("FY_YoY", "fraction"),
    "net_income_growth": ("FY_YoY", "fraction"),
    "gross_margin": ("FY", "fraction"),
    "operating_margin": ("FY", "fraction"),
    "ebitda_margin": ("FY", "fraction"),
    "net_margin": ("FY", "fraction"),
    "fcf_margin": ("FY", "fraction"),
    "cash_conversion": ("FY", "fraction"),
    "rule_of_40": ("FY", "percentage_points"),
    "gross_leverage_x": ("latest_balance/FY", "multiple"),
    "net_leverage_x": ("latest_balance/FY", "multiple"),
    "interest_coverage": ("FY", "multiple"),
    "ev_to_sales": ("current_ev/FY", "multiple"),
    "ev_to_ebitda": ("current_ev/FY", "multiple"),
}

_STATEMENT_FIELDS = (
    "revenue",
    "gross_profit",
    "operating_income",
    "ebitda",
    "adjusted_ebitda",
    "net_income",
    "stock_compensation",
    "capitalized_costs",
    "non_recurring_items",
    "related_party_revenue",
    "related_party_expenses",
    "operating_cash_flow",
    "capex",
    "free_cash_flow",
    "cash",
    "total_debt",
    "interest_expense",
    "scheduled_principal",
    "equity",
)

# Budget lines where actual above budget is favourable; expense lines
# are the reverse. Unknown lines keep favourable=null.
_FAVOURABLE_UP = {
    "revenue",
    "gross_profit",
    "operating_income",
    "ebitda",
    "adjusted_ebitda",
    "net_income",
    "operating_cash_flow",
    "free_cash_flow",
    "cash",
    "equity",
}
_FAVOURABLE_DOWN = {"capex", "interest_expense", "total_debt", "scheduled_principal"}


class PrivateStatement(FinanceModel):
    period_label: Label
    period_start: date
    period_end: date
    period_type: Literal["annual", "ltm", "quarter", "ytd", "stub"] = "annual"
    source: Label
    revenue: Amount | None = None
    gross_profit: Amount | None = None
    operating_income: Amount | None = None
    ebitda: Amount | None = None
    adjusted_ebitda: Amount | None = None
    net_income: Amount | None = None
    stock_compensation: Amount | None = None
    capitalized_costs: Amount | None = None
    non_recurring_items: Amount | None = None
    related_party_revenue: Amount | None = None
    related_party_expenses: Amount | None = None
    operating_cash_flow: Amount | None = None
    capex: Amount | None = None
    free_cash_flow: Amount | None = None
    cash: Amount | None = None
    total_debt: Amount | None = None
    interest_expense: Amount | None = None
    scheduled_principal: Amount | None = None
    equity: Amount | None = None

    @model_validator(mode="after")
    def _period(self) -> PrivateStatement:
        if self.period_end < self.period_start:
            raise ValueError("period_end must not precede period_start")
        return self

    @property
    def days(self) -> int:
        return (self.period_end - self.period_start).days + 1

    @property
    def is_annual(self) -> bool:
        return self.period_type in ("annual", "ltm") and 350 <= self.days <= 380


class PrivateKpi(FinanceModel):
    name: Label
    value: Amount
    unit: Label
    period_end: date
    definition: str | None = None
    source: Label
    # Optional name of a shared metric this KPI maps to (same unit).
    peer_metric: str | None = None


class BudgetLine(FinanceModel):
    field: Label
    amount: Amount


class PrivateBudget(FinanceModel):
    period_start: date
    period_end: date
    source: Label
    unit: str | None = None  # must match the company unit when stated
    lines: list[BudgetLine] = Field(min_length=1, max_length=40)


class CovenantStepUp(FinanceModel):
    threshold_x: float = Field(gt=0)
    effective_from: date | None = None
    condition: str | None = None
    # None = unverified: the stepped threshold must not be selected.
    triggered: bool | None = None


class PrivateCovenant(FinanceModel):
    name: Label
    metric: Literal[
        "total_leverage",
        "net_leverage",
        "interest_coverage",
        "fixed_charge_coverage",
        "caller_defined",
    ]
    operator: Literal["<=", "<", ">=", ">"]
    threshold_x: float = Field(gt=0)
    agreement: str | None = None
    facility: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    test_date: date
    # Caller-computed actual under the agreement definition; when set
    # it is used as-is and its definition must be stated.
    actual_x: Amount | None = None
    actual_definition: str | None = None
    waiver_until: date | None = None
    step_up: CovenantStepUp | None = None
    source: Label


class AccountingDifference(FinanceModel):
    code: Literal[
        "sbc_excluded_from_ebitda",
        "sbc_treatment_unknown",
        "capitalized_costs",
        "non_recurring_included",
        "related_party",
        "fiscal_period_misalignment",
        "cash_basis",
        "unaudited",
        "owner_compensation",
        "lease_treatment",
        "revenue_recognition",
        "adjusted_ebitda",
        "currency_difference",
        "other",
    ]
    description: Label
    affected_fields: list[str] = Field(default_factory=list)
    quantified_amount: Amount | None = None


class PrivateValuation(FinanceModel):
    enterprise_value: Amount | None = None
    equity_value: Amount | None = None
    as_of: date | None = None
    basis: str | None = None
    source: Label


class PrivateBenchmarkInputs(FinanceModel):
    name: Label
    illustrative: bool = False
    currency: Currency
    unit: Label  # e.g. "USD millions"; every amount uses this unit
    accounting_basis: Label  # e.g. "US GAAP, audited" / "management accounts"
    source: Label
    fiscal_year_end: str | None = Field(default=None, pattern=r"^\d{2}-\d{2}$")
    statements: list[PrivateStatement] = Field(min_length=1, max_length=12)
    kpis: list[PrivateKpi] = Field(default_factory=list, max_length=40)
    budget: PrivateBudget | None = None
    covenants: list[PrivateCovenant] = Field(default_factory=list, max_length=20)
    accounting_differences: list[AccountingDifference] = Field(default_factory=list, max_length=20)
    valuation: PrivateValuation | None = None
    peers: list[str] = Field(default_factory=list, max_length=12)


class AccountingFlag(FinanceModel):
    code: str
    origin: Literal["caller_declared", "field_level", "period_alignment"]
    description: str
    affected_fields: list[str]
    quantified_amount: float | None
    peers_affected: list[str]


class KpiRow(FinanceModel):
    name: str
    value: float
    unit: str
    period_end: date
    definition: str | None
    source: str
    peer_metric: str | None
    mapping_status: Literal["mapped", "unmapped", "excluded"]
    peer_median: float | None
    peer_count: int
    premium_pct: float | None
    exclusion: str | None


class BudgetVarianceRow(FinanceModel):
    field: str
    actual: float | None
    budget: float
    variance: float | None  # actual - budget, company unit
    variance_pct: float | None  # variance / |budget| * 100
    favourable: bool | None
    exclusion: str | None


class BudgetVariance(FinanceModel):
    status: Literal["computed", "period_mismatch", "unit_mismatch"]
    period_start: date
    period_end: date
    source: str
    matched_statement: str | None
    rows: list[BudgetVarianceRow]
    note: str


class CovenantRow(FinanceModel):
    name: str
    metric: str
    operator: str
    threshold_x: float
    applicable_threshold_x: float | None
    actual_x: float | None
    actual_basis: str | None
    test_date: date
    headroom_x: float | None
    headroom_pct_of_threshold: float | None
    compliant: bool | None
    status: Literal["compliant", "breach", "waived", "excluded", "unavailable"]
    exclusion: str | None
    agreement: str | None
    facility: str | None
    waiver_until: date | None
    step_up: CovenantStepUp | None
    source: str


class ImpliedValuationRow(FinanceModel):
    metric: str
    peer_median_multiple: float | None
    peer_count: int
    private_base: float | None
    private_base_field: str
    implied_enterprise_value: float | None  # company unit/currency
    exclusion: str | None


class PrivateCompany(FinanceModel):
    name: str
    illustrative: bool
    currency: str
    unit: str
    accounting_basis: str
    source: str
    fiscal_year_end: str | None
    origin: Literal["caller_supplied_private"] = "caller_supplied_private"


class PrivacyBlock(FinanceModel):
    private_data_origin: Literal["caller_supplied"] = "caller_supplied"
    sent_to_providers: bool = False
    cached_in_shared_layer: bool = False
    note: str


class PrivateBenchmark(FinanceModel):
    status: Status
    company: PrivateCompany
    statements: list[PrivateStatement]
    latest_period: str
    prior_period: str | None
    private_metrics: dict[str, PeerMetric]
    private_exclusions: dict[str, str]
    peers: list[PeerRow]
    statistics: dict[str, PeerStats]
    kpis: list[KpiRow]
    accounting_flags: list[AccountingFlag]
    budget_variance: BudgetVariance | None
    covenants: list[CovenantRow]
    valuation: PrivateValuation | None
    implied_valuation: list[ImpliedValuationRow]
    missing_inputs: list[str]
    assumptions: list[str]
    limitations: list[str]
    privacy: PrivacyBlock
    errors: dict[str, str]
    sources: list[str]
    requests_used: int
    request_budget: int
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            rows=len(self.peers),
            data_quality="complete" if self.status == "ok" else "partial",
        )


def _parse(inputs: dict[str, Any] | None) -> PrivateBenchmarkInputs:
    if inputs is None:
        raise InvalidArgumentError(
            "Supply private-company inputs: name, currency, unit, accounting_basis, "
            "source and at least one statement (period_start, period_end, source, "
            "amounts). Peers, KPIs, budget, covenants and valuation are optional "
            "and listed as missing when absent."
        )
    try:
        parsed = PrivateBenchmarkInputs.model_validate(inputs)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Invalid private-benchmark inputs: "
            + "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:6]
            )
        ) from exc
    seen: set[tuple[date, date, str]] = set()
    for stmt in parsed.statements:
        key = (stmt.period_start, stmt.period_end, stmt.period_type)
        if key in seen:
            raise InvalidArgumentError(
                f"Duplicate statement period {stmt.period_start}..{stmt.period_end} "
                f"({stmt.period_type})."
            )
        seen.add(key)
    return parsed


def _ebitda(stmt: PrivateStatement) -> tuple[float | None, str | None]:
    """Reported EBITDA preferred; caller-adjusted is labelled, never merged."""
    if stmt.ebitda is not None:
        return stmt.ebitda, "ebitda"
    if stmt.adjusted_ebitda is not None:
        return stmt.adjusted_ebitda, "adjusted_ebitda"
    return None, None


def _fcf(stmt: PrivateStatement) -> tuple[float | None, str | None]:
    if stmt.free_cash_flow is not None:
        return stmt.free_cash_flow, "free_cash_flow"
    if stmt.operating_cash_flow is not None and stmt.capex is not None:
        return stmt.operating_cash_flow - stmt.capex, "operating_cash_flow-capex"
    return None, None


def _private_metrics(
    inp: PrivateBenchmarkInputs, latest: PrivateStatement, prior: PrivateStatement | None
) -> tuple[dict[str, PeerMetric], dict[str, str], list[str]]:
    metrics: dict[str, PeerMetric] = {}
    exclusions: dict[str, str] = {}
    missing: list[str] = []
    annual = latest.is_annual
    period_basis = "FY" if annual else latest.period_type.upper()
    ebitda, ebitda_field = _ebitda(latest)
    adjusted = ebitda_field == "adjusted_ebitda"
    fcf, fcf_field = _fcf(latest)

    def put(
        name: str, value: float | None, basis: str, unit: str, field: str | None, reason: str | None
    ) -> None:
        if reason is not None or value is None:
            exclusions[name] = reason or "missing_input"
        else:
            metrics[name] = PeerMetric(value=value, basis=basis, unit=unit, source_field=field)

    def ratio(
        name: str,
        num: float | None,
        den: float | None,
        basis: str,
        field: str | None,
        *,
        growth: bool = False,
        unit: str = "fraction",
        num_field: str | None = None,
        den_field: str | None = None,
    ) -> None:
        reason = None
        if num is None:
            reason = "missing_input"
            if num_field:
                missing.append(f"statements[{latest.period_label}].{num_field}")
        elif den is None:
            reason = "missing_input"
            if den_field:
                missing.append(f"statements[{latest.period_label}].{den_field}")
        elif den <= 0:
            reason = "nonpositive_denominator"
        put(
            name,
            (num / den - int(growth))
            if reason is None and num is not None and den is not None
            else None,
            basis,
            unit,
            field,
            reason,
        )

    # Growth needs a consecutive prior annual period (comps rule).
    growth_reason: str | None = None
    if prior is None:
        growth_reason = "missing_prior_period"
        missing.append("prior_period_statement_for_growth")
    elif not (annual and prior.is_annual):
        growth_reason = "non_annual_period"
    elif not 350 <= (latest.period_end - prior.period_end).days <= 380 or (
        (latest.period_start - prior.period_end).days != 1
    ):
        growth_reason = "nonconsecutive_periods"
    for field in ("revenue", "net_income"):
        name = field + "_growth"
        if growth_reason:
            exclusions[name] = growth_reason
        else:
            assert prior is not None
            ratio(
                name,
                getattr(latest, field),
                getattr(prior, field),
                "FY_YoY",
                field,
                growth=True,
                num_field=field,
            )

    ebitda_basis = period_basis + ("_caller_adjusted" if adjusted else "")
    margin_rows: list[tuple[str, float | None, str | None, str]] = [
        ("gross_margin", latest.gross_profit, "gross_profit", period_basis),
        ("operating_margin", latest.operating_income, "operating_income", period_basis),
        ("ebitda_margin", ebitda, ebitda_field, ebitda_basis),
        ("net_margin", latest.net_income, "net_income", period_basis),
        ("fcf_margin", fcf, fcf_field, period_basis),
    ]
    for m_name, m_value, m_field, m_basis in margin_rows:
        ratio(
            m_name,
            m_value,
            latest.revenue,
            m_basis,
            m_field,
            num_field=m_field or "ebitda",
            den_field="revenue",
        )
    ratio(
        "cash_conversion",
        fcf,
        ebitda,
        ebitda_basis,
        fcf_field,
        num_field="free_cash_flow",
        den_field="ebitda",
    )

    growth = metrics.get("revenue_growth")
    margin = metrics.get("ebitda_margin")
    if growth is not None and margin is not None and not adjusted and annual:
        put(
            "rule_of_40",
            (growth.value + margin.value) * 100,
            "FY",
            "percentage_points",
            "revenue_growth+ebitda_margin",
            None,
        )
    else:
        exclusions["rule_of_40"] = (
            "adjusted_ebitda_basis"
            if adjusted and growth and margin
            else "missing_growth_or_ebitda_margin"
        )

    leverage_basis = "latest_balance/FY" if annual else f"latest_balance/{period_basis}"
    if adjusted:
        leverage_basis += "_caller_adjusted"
    net_debt = (
        latest.total_debt - latest.cash
        if latest.total_debt is not None and latest.cash is not None
        else None
    )
    ratio(
        "gross_leverage_x",
        latest.total_debt,
        ebitda,
        leverage_basis,
        "total_debt",
        unit="multiple",
        num_field="total_debt",
        den_field="ebitda",
    )
    ratio(
        "net_leverage_x",
        net_debt,
        ebitda,
        leverage_basis,
        "total_debt-cash",
        unit="multiple",
        den_field="ebitda",
    )
    if net_debt is None and latest.total_debt is not None and latest.cash is None:
        missing.append(f"statements[{latest.period_label}].cash")
    ratio(
        "interest_coverage",
        ebitda,
        latest.interest_expense,
        ebitda_basis,
        ebitda_field,
        unit="multiple",
        num_field="ebitda",
        den_field="interest_expense",
    )

    # EV multiples only from a caller valuation with an as-of date.
    valuation = inp.valuation
    ev = valuation.enterprise_value if valuation else None
    ev_reason: str | None = None
    if valuation is None or ev is None:
        ev_reason = "valuation_input_missing"
        missing.append("valuation.enterprise_value")
    elif valuation.as_of is None:
        ev_reason = "valuation_as_of_missing"
        missing.append("valuation.as_of")
    elif ev <= 0:
        ev_reason = "nonpositive_enterprise_value"
    for name, den, den_field in (
        ("ev_to_sales", latest.revenue, "revenue"),
        ("ev_to_ebitda", ebitda, "ebitda"),
    ):
        if ev_reason:
            exclusions[name] = ev_reason
        else:
            basis = "current_ev/FY" if annual else f"caller_valuation/{period_basis}"
            if name == "ev_to_ebitda" and adjusted:
                basis += "_caller_adjusted"
            ratio(
                name,
                ev,
                den,
                basis,
                "valuation.enterprise_value",
                unit="multiple",
                den_field=den_field,
            )
    return metrics, exclusions, missing


def _accounting_flags(
    inp: PrivateBenchmarkInputs,
    latest: PrivateStatement,
    peers: list[PeerRow],
) -> list[AccountingFlag]:
    flags: list[AccountingFlag] = [
        AccountingFlag(
            code=d.code,
            origin="caller_declared",
            description=d.description,
            affected_fields=d.affected_fields,
            quantified_amount=d.quantified_amount,
            peers_affected=[],
        )
        for d in inp.accounting_differences
    ]
    declared = {d.code for d in inp.accounting_differences}

    def field_flag(code: str, description: str, fields: list[str], amount: float | None) -> None:
        if code not in declared:
            flags.append(
                AccountingFlag(
                    code=code,
                    origin="field_level",
                    description=description,
                    affected_fields=fields,
                    quantified_amount=amount,
                    peers_affected=[],
                )
            )

    if latest.stock_compensation is not None and latest.stock_compensation != 0:
        field_flag(
            "sbc_treatment_unknown",
            "Stock compensation is supplied for the latest period; whether the "
            "private EBITDA/operating income already charges it (as peer reported "
            "figures do) is not stated, so margins are not adjusted here.",
            ["stock_compensation", "ebitda", "operating_income"],
            latest.stock_compensation,
        )
    if latest.capitalized_costs:
        field_flag(
            "capitalized_costs",
            "Capitalized costs are supplied; peer expensing/capitalization policy "
            "may differ, which affects margins and cash conversion.",
            ["capitalized_costs", "operating_income", "ebitda"],
            latest.capitalized_costs,
        )
    if latest.non_recurring_items:
        field_flag(
            "non_recurring_included",
            "Non-recurring items are supplied inside the latest period; peer "
            "reported figures may classify such items differently.",
            ["non_recurring_items", "net_income", "ebitda"],
            latest.non_recurring_items,
        )
    related = (latest.related_party_revenue or 0.0) + (latest.related_party_expenses or 0.0)
    if related:
        field_flag(
            "related_party",
            "Related-party revenue/expenses are supplied; pricing may not be "
            "arm's-length versus peer third-party revenue and costs.",
            ["related_party_revenue", "related_party_expenses", "revenue"],
            related,
        )
    if latest.adjusted_ebitda is not None and latest.ebitda is None:
        field_flag(
            "adjusted_ebitda",
            "Only caller-adjusted EBITDA is supplied; EBITDA-basis metrics carry "
            "a caller_adjusted basis and are excluded from peer statistics "
            "instead of being compared with peer reported EBITDA.",
            ["adjusted_ebitda"],
            latest.adjusted_ebitda,
        )
    if not latest.is_annual:
        flags.append(
            AccountingFlag(
                code="fiscal_period_misalignment",
                origin="period_alignment",
                description=(
                    f"Latest private period is {latest.period_type} over "
                    f"{latest.days} days, not a 12-month annual period; peer FY "
                    "metrics use a different basis and are excluded from the "
                    "affected statistics."
                ),
                affected_fields=["period_start", "period_end"],
                quantified_amount=None,
                peers_affected=[p.symbol for p in peers],
            )
        )
    else:
        misaligned = [
            p.symbol
            for p in peers
            if p.fiscal_date is not None and p.fiscal_date.month != latest.period_end.month
        ]
        if misaligned:
            flags.append(
                AccountingFlag(
                    code="fiscal_period_misalignment",
                    origin="period_alignment",
                    description=(
                        "Private fiscal year ends in month "
                        f"{latest.period_end.month:02d}; these peers' fiscal years "
                        "end in a different month, so FY windows are offset."
                    ),
                    affected_fields=["period_end"],
                    quantified_amount=None,
                    peers_affected=misaligned,
                )
            )
    other_currency = [p.symbol for p in peers if p.currency and p.currency != inp.currency]
    if other_currency:
        flags.append(
            AccountingFlag(
                code="currency_difference",
                origin="period_alignment",
                description=(
                    f"Private statements are in {inp.currency}; these peers report "
                    "in another currency. Ratios and multiples are compared as "
                    "unitless figures; implied EV stays in the private currency "
                    "and unit, with no FX conversion applied."
                ),
                affected_fields=["currency"],
                quantified_amount=None,
                peers_affected=other_currency,
            )
        )
    return flags


def _budget_variance(
    inp: PrivateBenchmarkInputs,
) -> tuple[BudgetVariance | None, list[str]]:
    budget = inp.budget
    if budget is None:
        return None, ["budget"]
    if budget.unit is not None and budget.unit != inp.unit:
        return BudgetVariance(
            status="unit_mismatch",
            period_start=budget.period_start,
            period_end=budget.period_end,
            source=budget.source,
            matched_statement=None,
            rows=[
                BudgetVarianceRow(
                    field=line.field,
                    actual=None,
                    budget=line.amount,
                    variance=None,
                    variance_pct=None,
                    favourable=None,
                    exclusion="unit_mismatch",
                )
                for line in budget.lines
            ],
            note=f"Budget unit {budget.unit!r} does not match company unit "
            f"{inp.unit!r}; no variance computed.",
        ), []
    matched = next(
        (
            s
            for s in inp.statements
            if s.period_start == budget.period_start and s.period_end == budget.period_end
        ),
        None,
    )
    if matched is None:
        return BudgetVariance(
            status="period_mismatch",
            period_start=budget.period_start,
            period_end=budget.period_end,
            source=budget.source,
            matched_statement=None,
            rows=[
                BudgetVarianceRow(
                    field=line.field,
                    actual=None,
                    budget=line.amount,
                    variance=None,
                    variance_pct=None,
                    favourable=None,
                    exclusion="period_mismatch",
                )
                for line in budget.lines
            ],
            note="No supplied statement covers exactly the budget period; "
            "variance is not computed across mismatched periods.",
        ), []
    rows: list[BudgetVarianceRow] = []
    missing: list[str] = []
    for line in budget.lines:
        actual = getattr(matched, line.field, None) if line.field in _STATEMENT_FIELDS else None
        if actual is None:
            rows.append(
                BudgetVarianceRow(
                    field=line.field,
                    actual=None,
                    budget=line.amount,
                    variance=None,
                    variance_pct=None,
                    favourable=None,
                    exclusion="unknown_field"
                    if line.field not in _STATEMENT_FIELDS
                    else "missing_actual",
                )
            )
            if line.field in _STATEMENT_FIELDS:
                missing.append(f"statements[{matched.period_label}].{line.field}")
            continue
        variance = actual - line.amount
        rows.append(
            BudgetVarianceRow(
                field=line.field,
                actual=actual,
                budget=line.amount,
                variance=variance,
                variance_pct=(variance / abs(line.amount) * 100) if line.amount != 0 else None,
                favourable=(
                    variance >= 0
                    if line.field in _FAVOURABLE_UP
                    else variance <= 0
                    if line.field in _FAVOURABLE_DOWN
                    else None
                ),
                exclusion=None if line.amount != 0 else "zero_budget_pct_undefined",
            )
        )
    return BudgetVariance(
        status="computed",
        period_start=budget.period_start,
        period_end=budget.period_end,
        source=budget.source,
        matched_statement=matched.period_label,
        rows=rows,
        note="Variance is actual minus budget for the exactly matched "
        "statement period, in the company unit.",
    ), missing


def _covenant_actual(
    covenant: PrivateCovenant, statements: list[PrivateStatement]
) -> tuple[float | None, str | None, str | None]:
    """(actual_x, basis, exclusion). Caller actual wins, with definition."""
    if covenant.actual_x is not None:
        if not covenant.actual_definition:
            return None, None, "caller_actual_definition_missing"
        return covenant.actual_x, f"caller_defined: {covenant.actual_definition}", None
    stmt = next((s for s in statements if s.period_end == covenant.test_date), None)
    if stmt is None:
        return None, None, "test_date_mismatch"
    ebitda, ebitda_field = _ebitda(stmt)
    if ebitda is None or ebitda <= 0:
        return None, None, "missing_or_nonpositive_ebitda"
    label = f"statements[{stmt.period_label}] {ebitda_field}"
    if covenant.metric == "total_leverage":
        if stmt.total_debt is None:
            return None, None, "missing_total_debt"
        return stmt.total_debt / ebitda, f"total_debt/{label}", None
    if covenant.metric == "net_leverage":
        if stmt.total_debt is None or stmt.cash is None:
            return None, None, "missing_total_debt_or_cash"
        return (stmt.total_debt - stmt.cash) / ebitda, f"(total_debt-cash)/{label}", None
    if covenant.metric == "interest_coverage":
        if not stmt.interest_expense:
            return None, None, "missing_interest_expense"
        return ebitda / stmt.interest_expense, f"{label}/interest_expense", None
    if covenant.metric == "fixed_charge_coverage":
        if stmt.capex is None or not stmt.interest_expense or stmt.scheduled_principal is None:
            return None, None, "missing_capex_interest_or_scheduled_principal"
        charges = stmt.interest_expense + stmt.scheduled_principal
        if charges <= 0:
            return None, None, "nonpositive_fixed_charges"
        return (
            (ebitda - stmt.capex) / charges,
            f"({label}-capex)/(interest_expense+scheduled_principal)",
            None,
        )
    return None, None, "caller_defined_metric_requires_actual_x"


def _covenants(inp: PrivateBenchmarkInputs) -> tuple[list[CovenantRow], list[str]]:
    rows: list[CovenantRow] = []
    missing: list[str] = []
    if not inp.covenants:
        missing.append("covenants")
    for covenant in inp.covenants:
        actual, basis, actual_exclusion = _covenant_actual(covenant, inp.statements)
        threshold: float | None = covenant.threshold_x
        status: Literal["compliant", "breach", "waived", "excluded", "unavailable"]
        exclusion: str | None = None
        # R138 selection semantics: waiver, unverified step-up and
        # out-of-range effective dates exclude the test; the strict
        # operator is never softened.
        if covenant.waiver_until is not None and covenant.test_date <= covenant.waiver_until:
            status, exclusion, threshold = "waived", "waiver_in_effect", None
        elif covenant.effective_from and covenant.test_date < covenant.effective_from:
            status, exclusion, threshold = "excluded", "not_yet_effective", None
        elif covenant.effective_to and covenant.test_date > covenant.effective_to:
            status, exclusion, threshold = "excluded", "no_longer_effective", None
        elif covenant.step_up is not None and covenant.step_up.triggered is None:
            status, exclusion, threshold = "excluded", "unverified_step_up", None
        elif covenant.step_up is not None and covenant.step_up.triggered:
            if (
                covenant.step_up.effective_from
                and covenant.test_date < covenant.step_up.effective_from
            ):
                status, exclusion, threshold = "excluded", "step_up_not_yet_effective", None
            else:
                threshold = covenant.step_up.threshold_x
                status = "unavailable"  # resolved below once actual is known
        else:
            status = "unavailable"
        headroom = headroom_pct = None
        compliant: bool | None = None
        if status == "unavailable":
            if actual is None or threshold is None:
                exclusion = actual_exclusion or "missing_actual"
                missing.append(f"covenants[{covenant.name}].actual")
            else:
                compliant = {
                    "<=": actual <= threshold,
                    "<": actual < threshold,
                    ">=": actual >= threshold,
                    ">": actual > threshold,
                }[covenant.operator]
                headroom = (
                    threshold - actual if covenant.operator in ("<=", "<") else actual - threshold
                )
                headroom_pct = headroom / threshold * 100
                status = "compliant" if compliant else "breach"
        rows.append(
            CovenantRow(
                name=covenant.name,
                metric=covenant.metric,
                operator=covenant.operator,
                threshold_x=covenant.threshold_x,
                applicable_threshold_x=threshold,
                actual_x=actual,
                actual_basis=basis,
                test_date=covenant.test_date,
                headroom_x=headroom,
                headroom_pct_of_threshold=headroom_pct,
                compliant=compliant,
                status=status,
                exclusion=exclusion,
                agreement=covenant.agreement,
                facility=covenant.facility,
                waiver_until=covenant.waiver_until,
                step_up=covenant.step_up,
                source=covenant.source,
            )
        )
    return rows, missing


def _kpi_rows(
    inp: PrivateBenchmarkInputs, statistics: dict[str, PeerStats]
) -> tuple[list[KpiRow], list[str]]:
    rows: list[KpiRow] = []
    missing: list[str] = []
    for kpi in inp.kpis:
        if not kpi.definition:
            missing.append(f"kpis[{kpi.name}].definition")
        stat = statistics.get(kpi.peer_metric) if kpi.peer_metric else None
        if kpi.peer_metric is None:
            rows.append(
                KpiRow(
                    name=kpi.name,
                    value=kpi.value,
                    unit=kpi.unit,
                    period_end=kpi.period_end,
                    definition=kpi.definition,
                    source=kpi.source,
                    peer_metric=None,
                    mapping_status="unmapped",
                    peer_median=None,
                    peer_count=0,
                    premium_pct=None,
                    exclusion="no_peer_metric_mapping",
                )
            )
        elif kpi.peer_metric not in _METRICS:
            rows.append(
                KpiRow(
                    name=kpi.name,
                    value=kpi.value,
                    unit=kpi.unit,
                    period_end=kpi.period_end,
                    definition=kpi.definition,
                    source=kpi.source,
                    peer_metric=kpi.peer_metric,
                    mapping_status="excluded",
                    peer_median=None,
                    peer_count=0,
                    premium_pct=None,
                    exclusion="unknown_peer_metric",
                )
            )
        elif stat is None or stat.unit != kpi.unit:
            rows.append(
                KpiRow(
                    name=kpi.name,
                    value=kpi.value,
                    unit=kpi.unit,
                    period_end=kpi.period_end,
                    definition=kpi.definition,
                    source=kpi.source,
                    peer_metric=kpi.peer_metric,
                    mapping_status="excluded",
                    peer_median=stat.median if stat else None,
                    peer_count=stat.count if stat else 0,
                    premium_pct=None,
                    exclusion="unit_mismatch",
                )
            )
        elif stat.median is None or stat.count == 0:
            rows.append(
                KpiRow(
                    name=kpi.name,
                    value=kpi.value,
                    unit=kpi.unit,
                    period_end=kpi.period_end,
                    definition=kpi.definition,
                    source=kpi.source,
                    peer_metric=kpi.peer_metric,
                    mapping_status="excluded",
                    peer_median=None,
                    peer_count=0,
                    premium_pct=None,
                    exclusion="no_comparable_peers",
                )
            )
        else:
            rows.append(
                KpiRow(
                    name=kpi.name,
                    value=kpi.value,
                    unit=kpi.unit,
                    period_end=kpi.period_end,
                    definition=kpi.definition,
                    source=kpi.source,
                    peer_metric=kpi.peer_metric,
                    mapping_status="mapped",
                    peer_median=stat.median,
                    peer_count=stat.count,
                    premium_pct=(kpi.value / stat.median - 1) * 100 if stat.median > 0 else None,
                    exclusion=None if stat.median > 0 else "nonpositive_median",
                )
            )
    if not inp.kpis:
        missing.append("kpis")
    return rows, missing


def _implied_valuation(
    latest: PrivateStatement, statistics: dict[str, PeerStats]
) -> list[ImpliedValuationRow]:
    ebitda, ebitda_field = _ebitda(latest)
    rows: list[ImpliedValuationRow] = []
    for metric, base, field in (
        ("ev_to_sales", latest.revenue, "revenue"),
        ("ev_to_ebitda", ebitda, ebitda_field or "ebitda"),
    ):
        stat = statistics.get(metric)
        median = stat.median if stat else None
        count = stat.count if stat else 0
        exclusion = None
        if base is None:
            exclusion = "missing_private_base"
        elif base <= 0:
            exclusion = "nonpositive_private_base"
        elif median is None or count == 0:
            exclusion = "no_comparable_peers"
        rows.append(
            ImpliedValuationRow(
                metric=metric,
                peer_median_multiple=median,
                peer_count=count,
                private_base=base,
                private_base_field=field,
                implied_enterprise_value=(
                    base * median
                    if exclusion is None and base is not None and median is not None
                    else None
                ),
                exclusion=exclusion,
            )
        )
    return rows


def enrich_peer_row(row: ResearchRow) -> PeerRow:
    """compare_row plus leverage/coverage/cash-conversion on the same bases."""
    peer = compare_row(row)
    metrics = dict(peer.metrics)
    exclusions = dict(peer.exclusions)
    warnings = list(peer.warnings)
    fy = row.income[0] if row.income else None
    cash = row.cashflow
    aligned = bool(
        cash
        and fy
        and cash.fiscal_date == fy.fiscal_date
        and (not cash.fiscal_start or not fy.fiscal_start or cash.fiscal_start == fy.fiscal_start)
    )
    # Providers often omit reported EBITDA (yfinance/EDGAR annual rows);
    # derive it as operating income + D&A from the aligned cash-flow
    # statement and label the derivation instead of dropping the peer.
    ebitda = fy.ebitda if fy else None
    ebitda_field = "ebitda" if ebitda is not None else None
    if ebitda is None and fy is not None and fy.operating_income is not None and aligned and cash:
        da = cash.depreciation_and_amortization
        if (
            da is None
            and cash.depreciation is not None
            and cash.intangible_amortization is not None
        ):
            da = cash.depreciation + cash.intangible_amortization
        if da is not None:
            ebitda = fy.operating_income + da
            ebitda_field = "operating_income+depreciation_and_amortization"
            warnings.append("ebitda_derived_operating_income_plus_da")
            if fy.revenue:
                metrics["ebitda_margin"] = PeerMetric(
                    value=ebitda / fy.revenue,
                    basis="FY",
                    unit="fraction",
                    source_field=ebitda_field,
                )
                exclusions.pop("ebitda_margin", None)

    def put(
        name: str,
        value: float | None,
        basis: str,
        unit: str,
        reason: str | None,
        source_field: str | None = None,
    ) -> None:
        if reason is not None or value is None:
            exclusions[name] = reason or "missing_input"
        else:
            metrics[name] = PeerMetric(
                value=value, basis=basis, unit=unit, source_field=source_field
            )
            exclusions.pop(name, None)

    fcf = cash.free_cash_flow if cash else None
    put(
        "cash_conversion",
        fcf / ebitda if fcf is not None and ebitda else None,
        "FY",
        "fraction",
        None
        if aligned and fcf is not None and ebitda and ebitda > 0
        else "period_mismatch"
        if not aligned
        else "missing_or_nonpositive_input",
    )
    debt, available = row.ev.debt, row.ev.available_cash
    put(
        "gross_leverage_x",
        debt / ebitda if debt is not None and ebitda else None,
        "latest_balance/FY",
        "multiple",
        None if debt is not None and ebitda and ebitda > 0 else "missing_or_nonpositive_input",
    )
    put(
        "net_leverage_x",
        (debt - available) / ebitda
        if debt is not None and available is not None and ebitda
        else None,
        "latest_balance/FY",
        "multiple",
        None
        if debt is not None and available is not None and ebitda and ebitda > 0
        else "missing_or_nonpositive_input",
    )
    interest = fy.interest_expense if fy else None
    put(
        "interest_coverage",
        ebitda / interest if ebitda is not None and interest else None,
        "FY",
        "multiple",
        None
        if ebitda is not None and interest and interest > 0
        else "missing_or_nonpositive_input",
    )
    growth, margin = metrics.get("revenue_growth"), metrics.get("ebitda_margin")
    put(
        "rule_of_40",
        (growth.value + margin.value) * 100 if growth and margin else None,
        "FY",
        "percentage_points",
        None if growth and margin else "missing_growth_or_ebitda_margin",
    )
    if ebitda_field and ebitda_field != "ebitda":
        for name in ("cash_conversion", "gross_leverage_x", "net_leverage_x", "interest_coverage"):
            if name in metrics:
                metrics[name] = metrics[name].model_copy(update=dict(source_field=ebitda_field))
    return peer.model_copy(update=dict(metrics=metrics, exclusions=exclusions, warnings=warnings))


def calculate_private_benchmark(
    inp: PrivateBenchmarkInputs,
    peer_rows: list[PeerRow],
    *,
    errors: dict[str, str] | None = None,
    requests_used: int = 0,
    request_budget: int = 0,
    fetched_at: datetime | None = None,
) -> PrivateBenchmark:
    """Pure mapping of caller private inputs onto supplied peer rows."""
    statements = sorted(inp.statements, key=lambda s: s.period_end)
    latest = statements[-1]
    prior = statements[-2] if len(statements) > 1 else None
    metrics, exclusions, missing = _private_metrics(inp, latest, prior)
    # Every universe metric is present as a value or an exclusion, so
    # peer statistics (median/quartiles/n) show even when the private
    # figure itself is missing.
    for name in _METRICS:
        if name not in metrics and name not in exclusions:
            exclusions[name] = "missing_input"
    target = PeerRow(
        symbol="PRIVATE",
        fiscal_date=latest.period_end,
        prior_fiscal_date=prior.period_end if prior else None,
        cashflow_date=latest.period_end,
        balance_date=latest.period_end,
        ratio_date=None,
        equity_at=None,
        currency=inp.currency,
        equity_value=inp.valuation.equity_value if inp.valuation else None,
        enterprise_value=inp.valuation.enterprise_value if inp.valuation else None,
        sources={"statements": inp.source},
        fetched_at={},
        metrics=metrics,
        exclusions=exclusions,
        warnings=[],
        errors={},
    )
    statistics = peer_stats(target, peer_rows)
    flags = _accounting_flags(inp, latest, peer_rows)
    budget, budget_missing = _budget_variance(inp)
    covenants, covenant_missing = _covenants(inp)
    kpis, kpi_missing = _kpi_rows(inp, statistics)
    missing = list(
        dict.fromkeys(
            missing
            + budget_missing
            + covenant_missing
            + kpi_missing
            + ([] if peer_rows else ["peers"])
        )
    )
    peer_sources = sorted({s for row in peer_rows for s in row.sources.values()})
    partial = bool(
        missing
        or flags
        or exclusions
        or any(row.errors for row in peer_rows)
        or any(stat.count == 0 for stat in statistics.values())
        or (budget is not None and budget.status != "computed")
        or any(c.status in ("excluded", "unavailable", "waived") for c in covenants)
    )
    return PrivateBenchmark(
        status="partial" if partial else "ok",
        company=PrivateCompany(
            name=inp.name,
            illustrative=inp.illustrative,
            currency=inp.currency,
            unit=inp.unit,
            accounting_basis=inp.accounting_basis,
            source=inp.source,
            fiscal_year_end=inp.fiscal_year_end,
        ),
        statements=statements,
        latest_period=latest.period_label,
        prior_period=prior.period_label if prior else None,
        private_metrics=metrics,
        private_exclusions=exclusions,
        peers=peer_rows,
        statistics=statistics,
        kpis=kpis,
        accounting_flags=flags,
        budget_variance=budget,
        covenants=covenants,
        valuation=inp.valuation,
        implied_valuation=_implied_valuation(latest, statistics),
        missing_inputs=missing,
        assumptions=[
            "Private amounts are caller-supplied in the stated unit and "
            "currency; ratios are unitless and no FX conversion is applied.",
            "Peer statistics include only peers on the same basis and unit "
            "as the private metric; count, included and excluded peers are "
            "stated per metric.",
            "Implied enterprise value is the peer median multiple times the "
            "private base; it is a benchmarking reference, not a valuation "
            "opinion.",
        ],
        limitations=[
            "Accounting differences are flagged, not adjusted: private "
            "margins may not be on the peer reported basis (see "
            "accounting_flags).",
            "EV multiples require a caller valuation with an as-of date; "
            "without one they are missing, never estimated from peers.",
            "Covenant actuals computed from statements use the stated "
            "formula, not the credit agreement's defined terms, unless the "
            "caller supplies actual_x with its definition.",
        ],
        privacy=PrivacyBlock(
            note="Private statements, KPIs, budget and covenants are "
            "caller-supplied, are not sent to any provider, and are "
            "not written to the shared cache; only peer symbols are "
            "fetched.",
        ),
        errors=errors or {},
        sources=["caller", *peer_sources],
        requests_used=requests_used,
        request_budget=request_budget,
        fetched_at=fetched_at,
    )


def build_private_benchmark(
    client: OneFinanceClient,
    peers: list[str] | None = None,
    *,
    inputs: dict[str, Any] | None = None,
    benchmark: str = "SPY",
    max_workers: int = 4,
    request_budget: int = 64,
    no_cache: bool = False,
) -> PrivateBenchmark:
    """Fetch public peers (symbols only) and map caller private inputs."""
    inp = _parse(inputs)
    names = peers if peers is not None else inp.peers
    symbols = research_symbols(names, max_workers) if names else []
    if len(symbols) > 12:
        raise InvalidArgumentError("Supply at most 12 public peers.")
    if not symbols:
        return calculate_private_benchmark(inp, [])
    budget = Budget(request_budget)
    observations = collect_research(
        client, symbols, normalize_symbol(benchmark), max_workers, budget, no_cache
    )
    pack = calculate_research(observations)
    rows = [enrich_peer_row(row) for row in pack.rows]
    errors = {row.symbol: ";".join(sorted(row.errors.values())) for row in pack.rows if row.errors}
    if pack.benchmark_error:
        errors["benchmark"] = pack.benchmark_error
    return calculate_private_benchmark(
        inp,
        rows,
        errors=errors,
        requests_used=pack.requests_used,
        request_budget=pack.request_budget,
        fetched_at=pack.fetched_at,
    )
