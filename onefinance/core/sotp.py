"""Sum-of-the-parts valuation from filed segment results.

Segment revenue and operating income come from the latest annual
business-segment presentation in the 10-K (the R050 segment evidence),
never from geography and never spliced across periods. Each segment is
valued only from a caller assumption: a peer multiple on segment sales,
operating income or a caller-supplied EBITDA base, or a fixed value,
with ownership percent, peers, source and definition preserved. A
segment without an assumption is null with its reason, and the total
is then partial rather than completed by invention.

Corporate expenses and intercompany eliminations are reconciled once:
the filed adjustments between segment sums and consolidated totals are
listed by kind, unallocated corporate expense is capitalized or taken
at a caller fixed value exactly once, and eliminations are disclosed
without a second deduction because segment bases are as reported. Net
debt is deducted once, on the same basis as the enterprise-value
bridge: debt assembled from non-overlapping tagged lines, plus
preferred equity and minority interest, less cash and equivalents
(short-term investments are disclosed, not deducted). A caller net
debt override replaces the assembled figure with its definition kept.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import BalanceSheet, CompanyInfo, FinanceModel, Quote
from onefinance.core.segments import SegmentPeriod
from onefinance.core.valuation import load_balance

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Method = Literal["ev_to_sales", "ev_to_operating_income", "ev_to_ebitda", "fixed_value"]
type Status = Literal["ok", "partial", "unavailable"]


class SegmentAssumption(FinanceModel):
    """One caller segment assumption; source and definition verbatim."""

    member: Label
    method: Method
    multiple: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    value: Finite | None = None
    base_value: Finite | None = None
    ownership_pct: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)] | None = None
    peers: list[str] = Field(default_factory=list)
    source: Label
    definition: Label

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.method == "fixed_value":
            if self.value is None or self.multiple is not None:
                raise ValueError("fixed_value requires value and no multiple")
        elif self.multiple is None or self.value is not None:
            raise ValueError("multiple methods require multiple and no value")
        if self.method == "ev_to_ebitda" and self.base_value is None:
            raise ValueError(
                "ev_to_ebitda requires a caller base_value; segment "
                "EBITDA is not in the filed segment presentation"
            )
        return self


class CorporateTreatment(FinanceModel):
    method: Literal["capitalize", "fixed_value"]
    multiple: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    value: Finite | None = None
    source: Label
    definition: Label

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.method == "capitalize" and (self.multiple is None or self.value is not None):
            raise ValueError("capitalize requires multiple and no value")
        if self.method == "fixed_value" and (self.value is None or self.multiple is not None):
            raise ValueError("fixed_value requires value and no multiple")
        return self


class CallerAmount(FinanceModel):
    value: Finite
    source: Label
    definition: Label


class SotpInputs(FinanceModel):
    segments: list[SegmentAssumption] = Field(default_factory=list)
    corporate: CorporateTreatment | None = None
    net_debt: CallerAmount | None = None
    other_assets: CallerAmount | None = None
    period_end: date | None = None


class SegmentValue(FinanceModel):
    member: str
    revenue: float | None
    operating_income: float | None
    method: str | None
    multiple: float | None
    base_value: float | None
    base_source: str | None
    ownership_pct: float | None
    ownership_source: str | None
    peers: list[str]
    value: float | None
    status: Status
    reason: str | None
    source: str | None
    definition: str | None


class Adjustment(FinanceModel):
    metric: str
    kind: Literal["corporate", "elimination", "other_reconciling"]
    member: str | None
    consolidation: str | None
    label: str | None
    value: float


class Reconciliation(FinanceModel):
    metric: str
    member_sum: float | None
    adjustments: list[Adjustment]
    consolidated: float | None
    residual: float | None
    reconciled: bool | None
    issues: list[str]


class NetDebt(FinanceModel):
    value: float | None
    status: Status
    basis: str
    debt: float | None
    debt_formula: str | None
    cash_and_equivalents: float | None
    short_term_investments: float | None
    preferred_equity: float | None
    minority_interest: float | None
    missing: list[str]
    balance_date: date | None
    balance_source: str | None
    source: str | None
    definition: str | None


class SensitivityRow(FinanceModel):
    multiple_scale: float
    equity_value: float | None
    implied_upside_pct: float | None


class SumOfParts(FinanceModel):
    symbol: str
    currency: str | None
    period_start: date
    period_end: date
    accession: str
    segments: list[SegmentValue]
    reconciliation: list[Reconciliation]
    corporate_expense: float | None
    corporate_value: float | None
    corporate_status: Status
    corporate_reason: str | None
    corporate_source: str | None
    corporate_definition: str | None
    segment_value_total: float | None
    other_assets: float | None
    net_debt: NetDebt
    equity_value: float | None
    known_components_total: float | None
    status: Status
    missing: list[str]
    price: float | None
    market_cap: float | None
    shares: float | None
    shares_source: str | None
    implied_value_per_share: float | None
    implied_upside_pct: float | None
    sensitivity: list[SensitivityRow]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted(
                {s.source for s in self.segments if s.source}
                | ({"edgar"} if self.accession else set())
            ),
            status=self.status,
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _adjustment_kind(
    member: str | None, consolidation: str | None
) -> Literal["corporate", "elimination", "other_reconciling"]:
    text = f"{member or ''} {consolidation or ''}"
    if "CorporateNonSegment" in text:
        return "corporate"
    if "Elimination" in text:
        return "elimination"
    return "other_reconciling"


def _select_periods(
    segments: list[SegmentPeriod], period_end: date | None
) -> tuple[SegmentPeriod, SegmentPeriod | None]:
    """Latest annual business revenue presentation and its operating income."""
    annual = [
        s
        for s in segments
        if s.axis == "business"
        and s.duplicate_of_table is None
        and 300 <= (s.end - s.start).days <= 400
        and (period_end is None or s.end == period_end)
    ]
    revenue = [s for s in annual if s.metric == "revenue"]
    if not revenue:
        raise InsufficientDataError(
            "No annual business-segment revenue presentation in the latest 10-K"
            + (f" ending {period_end}" if period_end else "")
        )
    chosen = max(revenue, key=lambda s: (s.end, s.start))
    operating = [
        s
        for s in annual
        if s.metric == "operating_income"
        and s.start == chosen.start
        and s.end == chosen.end
        and s.currency == chosen.currency
    ]
    return chosen, (operating[0] if operating else None)


# Debt assemblies from non-overlapping tagged lines, mirroring the R107
# historical EV basis; a formula applies only when every line is reported.
_DEBT_FORMULAS: list[tuple[str, tuple[tuple[str, int], ...]]] = [
    ("total_debt", (("total_debt", 1),)),
    ("current_debt + noncurrent_debt", (("current_debt", 1), ("noncurrent_debt", 1))),
    (
        "short_term_borrowings + long_term_debt",
        (("short_term_borrowings", 1), ("long_term_debt", 1)),
    ),
    (
        "commercial_paper + other_short_term_borrowings + long_term_debt",
        (
            ("commercial_paper", 1),
            ("other_short_term_borrowings", 1),
            ("long_term_debt", 1),
        ),
    ),
    ("commercial_paper + long_term_debt", (("commercial_paper", 1), ("long_term_debt", 1))),
    (
        "other_short_term_borrowings + long_term_debt",
        (("other_short_term_borrowings", 1), ("long_term_debt", 1)),
    ),
    (
        "commercial_paper + current_maturities + noncurrent_debt",
        (
            ("commercial_paper", 1),
            ("current_maturities", 1),
            ("noncurrent_debt", 1),
        ),
    ),
    (
        "short_term_borrowings + current_maturities + noncurrent_debt",
        (
            ("short_term_borrowings", 1),
            ("current_maturities", 1),
            ("noncurrent_debt", 1),
        ),
    ),
    (
        "current_debt + long_term_debt - current_maturities",
        (("current_debt", 1), ("long_term_debt", 1), ("current_maturities", -1)),
    ),
]


def _net_debt(balance: BalanceSheet | None, override: CallerAmount | None) -> NetDebt:
    debt: float | None = None
    formula: str | None = None
    cash = preferred = minority = investments = None
    missing: list[str] = []
    if balance is not None:
        cash = balance.cash_and_equivalents
        investments = balance.short_term_investments
        for name, terms in _DEBT_FORMULAS:
            parts = [(key, sign, getattr(balance, key)) for key, sign in terms]
            if any(v is None or v < 0 for _, _, v in parts):
                continue
            total = sum(sign * v for _, sign, v in parts if v is not None)
            if total < 0:
                continue
            debt, formula = total, name
            break
        preferred = balance.preferred_equity
        if preferred is None and balance.shares_preferred_outstanding == 0:
            preferred = 0.0
        minority = balance.minority_interest
        if minority is None and None not in (
            balance.total_assets,
            balance.total_liabilities,
            balance.total_equity,
        ):
            residual = (
                (balance.total_assets or 0)
                - (balance.total_liabilities or 0)
                - (balance.total_equity or 0)
            )
            tolerance = max(2_000_000.0, 0.0005 * (balance.total_assets or 0))
            if abs(residual) <= tolerance:
                minority = 0.0
    for name, value in (
        ("debt", debt),
        ("cash_and_equivalents", cash),
        ("preferred_equity", preferred),
        ("minority_interest", minority),
    ):
        if value is None:
            missing.append(name)
    assembled = (
        debt + preferred + minority - cash
        if debt is not None and cash is not None and preferred is not None and minority is not None
        else None
    )
    if override is not None:
        return NetDebt(
            value=override.value,
            status="ok",
            basis="caller_override",
            debt=debt,
            debt_formula=formula,
            cash_and_equivalents=cash,
            short_term_investments=investments,
            preferred_equity=preferred,
            minority_interest=minority,
            missing=missing,
            balance_date=balance.fiscal_date if balance else None,
            balance_source=balance.source if balance else None,
            source=override.source,
            definition=override.definition,
        )
    return NetDebt(
        value=assembled,
        status="ok" if assembled is not None else "unavailable",
        basis="debt + preferred_equity + minority_interest - cash_and_equivalents; "
        "short-term investments disclosed, not deducted",
        debt=debt,
        debt_formula=formula,
        cash_and_equivalents=cash,
        short_term_investments=investments,
        preferred_equity=preferred,
        minority_interest=minority,
        missing=missing,
        balance_date=balance.fiscal_date if balance else None,
        balance_source=balance.source if balance else None,
        source=balance.source if balance else None,
        definition=None,
    )


def build_sotp(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> SumOfParts:
    symbol = normalize_symbol(symbol)
    try:
        caller = (
            TypeAdapter(SotpInputs).validate_python(inputs) if inputs is not None else SotpInputs()
        )
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    errors: dict[str, str] = {}
    fetched: list[datetime] = []
    profile: CompanyInfo | None = None
    quote: Quote | None = None
    try:
        profile = client.get_info(symbol, no_cache=no_cache)
        fetched.append(profile.fetched_at)
    except FinanceError as exc:
        errors["profile"] = exc.effective_code
    try:
        quote = client.get_quote(symbol, no_cache=no_cache, enrich=False)
        fetched.append(quote.fetched_at)
    except FinanceError as exc:
        errors["quote"] = exc.effective_code

    filing = client.get_filing_tables(symbol, form="10-K", scope="segments", no_cache=no_cache)
    revenue_period, operating_period = _select_periods(filing.segments, caller.period_end)
    currency = revenue_period.currency
    if profile is not None and profile.currency and profile.currency != currency:
        raise InsufficientDataError(
            f"Segment currency {currency} does not match listing currency {profile.currency}"
        )
    revenue_by_member = {m.member: m.value for m in revenue_period.members if m.member}
    operating_by_member = (
        {m.member: m.value for m in operating_period.members if m.member}
        if operating_period
        else {}
    )
    members = list(revenue_by_member)
    for member in operating_by_member:
        if member not in revenue_by_member:
            members.append(member)

    assumptions: dict[str, SegmentAssumption] = {}
    for assumption in caller.segments:
        matches = [
            m
            for m in members
            if m == assumption.member or m.split(":")[-1] == assumption.member.split(":")[-1]
        ]
        if len(matches) != 1:
            raise InvalidArgumentError(
                f"Segment {assumption.member!r} matches {len(matches)} filed members; "
                f"available: {sorted(members)}"
            )
        if matches[0] in assumptions:
            raise InvalidArgumentError(f"Duplicate assumption for segment {matches[0]}")
        assumptions[matches[0]] = assumption

    segment_rows: list[SegmentValue] = []
    for member in members:
        revenue = revenue_by_member.get(member)
        operating = operating_by_member.get(member)
        seg_assumption = assumptions.get(member)
        if seg_assumption is None:
            segment_rows.append(
                SegmentValue(
                    member=member,
                    revenue=revenue,
                    operating_income=operating,
                    method=None,
                    multiple=None,
                    base_value=None,
                    base_source=None,
                    ownership_pct=None,
                    ownership_source=None,
                    peers=[],
                    value=None,
                    status="unavailable",
                    reason="no caller valuation assumption for this segment",
                    source=None,
                    definition=None,
                )
            )
            continue
        ownership = (
            seg_assumption.ownership_pct if seg_assumption.ownership_pct is not None else 100.0
        )
        ownership_source = "caller" if seg_assumption.ownership_pct is not None else "assumed_full"
        base: float | None = None
        base_source: str | None = None
        value: float | None = None
        reason: str | None = None
        if seg_assumption.method == "fixed_value":
            value = (seg_assumption.value or 0.0) * ownership / 100
            base, base_source = seg_assumption.value, "caller"
        else:
            if seg_assumption.base_value is not None:
                base, base_source = seg_assumption.base_value, "caller"
            elif seg_assumption.method == "ev_to_sales":
                base, base_source = revenue, "filed_segment_revenue"
            elif seg_assumption.method == "ev_to_operating_income":
                base, base_source = operating, "filed_segment_operating_income"
            if base is None:
                reason = f"no base for {seg_assumption.method} in the filed presentation"
            elif base <= 0 and seg_assumption.base_value is None:
                reason = f"non-positive filed base for {seg_assumption.method}; supply a "
                "caller base_value or fixed_value instead of a multiple on a loss"
            else:
                value = base * (seg_assumption.multiple or 0.0) * ownership / 100
        segment_rows.append(
            SegmentValue(
                member=member,
                revenue=revenue,
                operating_income=operating,
                method=seg_assumption.method,
                multiple=seg_assumption.multiple,
                base_value=base,
                base_source=base_source,
                ownership_pct=ownership,
                ownership_source=ownership_source,
                peers=seg_assumption.peers,
                value=value,
                status="ok" if value is not None else "unavailable",
                reason=reason,
                source=seg_assumption.source,
                definition=seg_assumption.definition,
            )
        )

    reconciliation: list[Reconciliation] = []
    corporate_expense: float | None = None
    for period in (revenue_period, operating_period):
        if period is None:
            continue
        adjustments = [
            Adjustment(
                metric=period.metric,
                kind=_adjustment_kind(a.member, a.consolidation),
                member=a.member,
                consolidation=a.consolidation,
                label=a.label,
                value=a.value,
            )
            for a in period.adjustments
        ]
        reconciliation.append(
            Reconciliation(
                metric=period.metric,
                member_sum=period.member_sum,
                adjustments=adjustments,
                consolidated=period.consolidated.value if period.consolidated else None,
                residual=period.residual,
                reconciled=period.reconciled,
                issues=period.issues,
            )
        )
        if period.metric == "operating_income":
            corporate = [a.value for a in adjustments if a.kind == "corporate"]
            if corporate:
                corporate_expense = sum(corporate)
            elif period.reconciled:
                # Segment operating income already sums to consolidated:
                # corporate costs are allocated, there is no second charge.
                corporate_expense = 0.0
    corporate_value: float | None = None
    corporate_status: Status = "unavailable"
    corporate_reason: str | None = None
    if corporate_expense is None:
        corporate_reason = (
            "no operating-income segment presentation or corporate adjustment "
            "to reconcile; corporate expense is unknown, not zero"
        )
    elif corporate_expense == 0.0:
        corporate_value, corporate_status = 0.0, "ok"
        corporate_reason = (
            "segment operating income reconciles to consolidated with no "
            "unallocated corporate adjustment; nothing deducted twice"
        )
    elif caller.corporate is None:
        corporate_reason = (
            "unallocated corporate expense is reported but no caller treatment "
            "(capitalize or fixed_value) was supplied; not deducted"
        )
    elif caller.corporate.method == "capitalize":
        corporate_value = corporate_expense * (caller.corporate.multiple or 0.0)
        corporate_status = "ok"
    else:
        corporate_value, corporate_status = caller.corporate.value, "ok"

    balance: BalanceSheet | None = None
    try:
        balance = load_balance(client, symbol, no_cache)
        fetched.append(balance.fetched_at)
    except FinanceError as exc:
        errors["balance"] = exc.effective_code
    net_debt = _net_debt(balance, caller.net_debt)

    valued = [row.value for row in segment_rows if row.value is not None]
    segment_total = sum(valued) if valued else None
    missing: list[str] = []
    if len(valued) != len(segment_rows):
        missing.append("segment_assumptions")
    if corporate_value is None:
        missing.append("corporate_treatment")
    if net_debt.value is None:
        missing.append("net_debt")
    other_assets = caller.other_assets.value if caller.other_assets else None
    known = None
    if segment_total is not None:
        known = segment_total + (corporate_value or 0.0) + (other_assets or 0.0)
        if net_debt.value is not None:
            known -= net_debt.value
    complete = not missing and segment_total is not None
    equity_value = known if complete else None
    status: Status = (
        "ok" if complete else ("partial" if segment_total is not None else "unavailable")
    )

    price = quote.price if quote else None
    market_cap: float | None = None
    if quote is not None and quote.market_cap is not None:
        market_cap = quote.market_cap
    elif profile is not None:
        market_cap = profile.market_cap
    shares: float | None = None
    shares_source: str | None = None
    if balance is not None and balance.shares_outstanding_end:
        shares, shares_source = balance.shares_outstanding_end, balance.source
    elif profile is not None and profile.shares_outstanding:
        shares, shares_source = float(profile.shares_outstanding), profile.source
    elif market_cap and price:
        shares, shares_source = market_cap / price, "implied_from_market_cap"
    if market_cap is None and price and shares:
        market_cap = price * shares

    def equity_at(scale: float) -> float | None:
        if segment_total is None:
            return None
        scaled = sum(
            (row.value or 0.0) * (scale if row.method != "fixed_value" else 1.0)
            for row in segment_rows
            if row.value is not None
        )
        total = scaled + (corporate_value or 0.0) + (other_assets or 0.0)
        if net_debt.value is not None:
            total -= net_debt.value
        return total

    sensitivity = []
    for scale in (0.8, 0.9, 1.0, 1.1, 1.2):
        scaled_equity = equity_at(scale) if complete else None
        sensitivity.append(
            SensitivityRow(
                multiple_scale=scale,
                equity_value=scaled_equity,
                implied_upside_pct=(
                    (scaled_equity / market_cap - 1) * 100
                    if scaled_equity is not None and market_cap
                    else None
                ),
            )
        )
    return SumOfParts(
        symbol=symbol,
        currency=currency,
        period_start=revenue_period.start,
        period_end=revenue_period.end,
        accession=revenue_period.accession,
        segments=segment_rows,
        reconciliation=reconciliation,
        corporate_expense=corporate_expense,
        corporate_value=corporate_value,
        corporate_status=corporate_status,
        corporate_reason=corporate_reason,
        corporate_source=caller.corporate.source if caller.corporate else None,
        corporate_definition=caller.corporate.definition if caller.corporate else None,
        segment_value_total=segment_total,
        other_assets=other_assets,
        net_debt=net_debt,
        equity_value=equity_value,
        known_components_total=known,
        status=status,
        missing=missing,
        price=price,
        market_cap=market_cap,
        shares=shares,
        shares_source=shares_source,
        implied_value_per_share=(
            equity_value / shares if equity_value is not None and shares else None
        ),
        implied_upside_pct=(
            (equity_value / market_cap - 1) * 100
            if equity_value is not None and market_cap
            else None
        ),
        sensitivity=sensitivity,
        errors=errors,
        fetched_at=min(fetched, default=None),
    )
