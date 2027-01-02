"""Cited operating profit and cash flow bridges over EDGAR fiscal periods."""

from __future__ import annotations

from datetime import date, timedelta
from math import fsum
from typing import TYPE_CHECKING, Literal

from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    FinanceModel,
    IncomeStatement,
    StatementCitation,
)
from onefinance.core.units import Statement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.filing_cash_adjustments import FilingCashAdjustmentResolver
    from onefinance.core.trends import TrendPeriod

# Coefficients apply to the original reported signs, including reversals.
_NONCASH = {
    "depreciation_and_amortization": 1,
    "depreciation_amortization_accretion": 1,
    "stock_based_compensation": 1,
    "deferred_tax_adjustment": 1,
    "deferred_tax_expense": 1,
    "other_noncash_income": -1,
    "investment_gain_loss": -1,
}
_WORKING = {
    "increase_in_accounts_and_other_receivables": -1,
    "increase_in_receivables": -1,
    "increase_in_other_receivables": -1,
    "increase_in_inventory": -1,
    "increase_in_retail_inventory": -1,
    "increase_in_other_operating_assets": -1,
    "increase_in_other_current_assets": -1,
    "increase_in_other_noncurrent_assets": -1,
    "increase_in_payables": 1,
    "increase_in_contract_liability": 1,
    "increase_in_accrued_liabilities": 1,
    "increase_in_accrued_taxes": 1,
    "increase_in_accrued_income_taxes": 1,
    "increase_in_other_operating_liabilities": 1,
    "increase_in_other_current_liabilities": 1,
    "increase_in_other_noncurrent_liabilities": 1,
}
# Keep source evidence for both concepts, but count a broader total only once.
_OVERLAPS = {
    "deferred_tax_adjustment": ("deferred_tax_expense",),
    "depreciation_amortization_accretion": ("depreciation_and_amortization",),
    "increase_in_accounts_and_other_receivables": (
        "increase_in_receivables",
        "increase_in_other_receivables",
    ),
    "increase_in_inventory": ("increase_in_retail_inventory",),
    "increase_in_accrued_taxes": ("increase_in_accrued_income_taxes",),
    "increase_in_other_operating_assets": (
        "increase_in_other_current_assets",
        "increase_in_other_noncurrent_assets",
    ),
    "increase_in_other_operating_liabilities": (
        "increase_in_other_current_liabilities",
        "increase_in_other_noncurrent_liabilities",
    ),
}
_BALANCES = ("accounts_receivable", "inventory", "accounts_payable", "total_assets")
_DAY = timedelta(days=1)


class Observation(FinanceModel):
    value: float
    citation: StatementCitation


class Bridge(FinanceModel):
    start: float | None
    effects: dict[str, float]
    end: float | None
    residual: float | None
    status: Literal["unavailable", "unexplained", "balanced"]


class QualityPeriod(FinanceModel):
    fiscal_start: date
    fiscal_date: date
    period_kind: str
    currency: str
    days: int
    earnings_field: str
    inputs: dict[str, Observation]
    metrics: dict[str, float | None]
    operating_to_net: Bridge
    net_to_cash: Bridge
    exclusions: dict[str, str]


class QuarterRun(FinanceModel):
    observations: dict[str, float | None]
    nonzero_quarters: int
    nonzero_streak: int
    positive_streak: int
    status: Literal[
        "unknown", "nonpositive", "positive_unconfirmed", "single_positive", "consecutive_positive"
    ]


class EarningsQuality(FinanceModel):
    periods: list[QualityPeriod]
    quarters: dict[str, QuarterRun]
    gaps: list[dict[str, date]]
    coverage: list[str]

    def partial(self) -> bool:
        return bool(self.gaps or self.coverage or any(p.exclusions for p in self.periods))


def _bridge(start: float | None, effects: dict[str, float], end: float | None) -> Bridge:
    residual = None
    if start is not None and end is not None:
        residual = fsum([end, -start, *(-v for v in effects.values())])
    return Bridge(
        start=start,
        effects=effects,
        end=end,
        residual=residual,
        status="unavailable" if residual is None else "unexplained" if residual else "balanced",
    )


def _period(
    income: IncomeStatement,
    prior: IncomeStatement | None,
    flow: CashFlow | None,
    sheets: dict[date, BalanceSheet],
    *,
    resolver: FilingCashAdjustmentResolver | None = None,
) -> QualityPeriod:
    from onefinance.core.trends import amount, divide

    start, end = income.fiscal_start, income.fiscal_date
    assert start
    days = (end - start).days + 1
    inputs: dict[str, Observation] = {}
    exclusions: dict[str, str] = {}
    metrics: dict[str, float | None] = {}

    def read(row: Statement | None, key: str, prefix: str = "") -> float | None:
        if not row or row.symbol != income.symbol or row.currency != income.currency:
            return None
        value = amount(row, key)
        if value is not None:
            inputs[prefix + key] = Observation(value=value, citation=row.citations[key])
        return value

    if (
        not flow
        or flow.fiscal_start != start
        or flow.period_kind != income.period_kind
        or flow.fiscal_date != end
    ):
        exclusions["cashflow"] = "missing_matching_period"
        flow = None
    opening, closing = sheets.get(start - _DAY), sheets.get(end)
    revenue, cost = read(income, "revenue"), read(income, "cost_of_revenue")
    op, pretax = read(income, "operating_income"), read(income, "pretax_income")
    earnings_field = "consolidated_net_income"
    earnings = read(income, earnings_field)
    if earnings is None:
        earnings_field = "net_income"
        earnings = read(income, earnings_field)
    cfo, capex = read(flow, "operating_cash_flow"), read(flow, "capital_expenditure")
    nonop, tax = read(income, "nonoperating_income"), read(income, "income_tax_expense")
    profit_effects = {}
    if nonop is not None:
        profit_effects["nonoperating_income"] = nonop
    interest = read(income, "net_nonoperating_interest")
    if interest is not None and pretax is not None and op is not None and pretax - op != nonop:
        # The nonoperating subtotal can already include interest.
        if pretax - op == sum(profit_effects.values()) + interest:
            profit_effects["net_nonoperating_interest"] = interest
        else:
            exclusions["net_nonoperating_interest"] = "unverified_overlap"
    if pretax is not None and op is not None:
        metrics["pretax_less_operating"] = pretax - op
        if pretax - op != sum(profit_effects.values()):
            exclusions["pretax_less_operating"] = "unexplained_nonoperating_difference"
    if tax is not None:
        profit_effects["income_tax_expense"] = -tax
    profit_bridge = _bridge(op, profit_effects, earnings)

    groups: dict[str, dict[str, float]] = {}
    for group, coefficients in (("noncash", _NONCASH), ("working_capital", _WORKING)):
        signed = {
            key: value * sign
            for key, sign in coefficients.items()
            if (value := read(flow, key)) is not None
        }
        for total, parts in _OVERLAPS.items():
            if total in signed:
                for part in parts:
                    if signed.pop(part, None) is not None:
                        exclusions[part] = "overlap_with_" + total
        groups[group] = signed
    effects = {**groups["noncash"], **groups["working_capital"]}
    cash_bridge = _bridge(earnings, effects, cfo)
    if (
        cash_bridge.status == "unexplained"
        and flow is not None
        and earnings is not None
        and cfo is not None
        and resolver is not None
    ):
        resolution = resolver.resolve(flow, earnings=earnings, cfo=cfo, existing_effects=effects)
        if resolution.unavailability is not None:
            exclusions["filing_cash_adjustments"] = resolution.unavailability
        for adj in resolution.adjustments:
            if adj.key in groups["noncash"] or adj.key in groups["working_capital"]:
                continue
            inputs[adj.key] = Observation(value=adj.effect, citation=adj.citation)
            groups[adj.group][adj.key] = adj.effect
            for part in adj.replaces:
                if groups[adj.group].pop(part, None) is not None:
                    exclusions[part] = "overlap_with_" + adj.key
        if resolution.adjustments:
            effects = {**groups["noncash"], **groups["working_capital"]}
            cash_bridge = _bridge(earnings, effects, cfo)
    for group in ("noncash", "working_capital"):
        metrics[group + "_observed_cash_effect"] = (
            fsum(groups[group].values()) if groups[group] else None
        )
    for key, bridge in (("operating_to_net", profit_bridge), ("net_to_cash", cash_bridge)):
        if bridge.status != "balanced":
            exclusions[key] = (
                "unexplained_residual" if bridge.residual is not None else "missing_endpoint"
            )

    accruals = earnings - cfo if earnings is not None and cfo is not None else None
    metrics["accruals"] = accruals
    metrics["cash_to_earnings"] = divide(cfo, earnings)
    metrics["operating_cash_margin"] = divide(cfo, revenue)
    metrics["free_cash_flow"] = (
        cfo - capex if cfo is not None and capex is not None and capex >= 0 else None
    )
    metrics["free_cash_flow_margin"] = divide(metrics["free_cash_flow"], revenue)
    metrics["research_and_development_to_revenue"] = divide(
        read(income, "research_and_development"), revenue
    )
    sga = read(income, "sga_expenses")
    if sga is None:
        selling = read(income, "selling_and_marketing")
        admin = read(income, "general_and_administrative")
        if selling is not None and admin is not None:
            sga = selling + admin
    metrics["sga_expenses_to_revenue"] = divide(sga, revenue)

    averages = {}
    balances = {}
    for key in _BALANCES:
        a, b = read(opening, key, "opening_"), read(closing, key)
        averages[key] = (a + b) / 2 if a is not None and b is not None and min(a, b) >= 0 else None
        balances[key] = b
    metrics["accruals_to_average_assets"] = divide(accruals, averages["total_assets"])
    for name, key, denominator in (
        ("dso", "accounts_receivable", revenue),
        ("dio", "inventory", cost),
        ("dpo", "accounts_payable", cost),
    ):
        ratio = divide(averages[key], denominator)
        metrics[name + "_days"] = days * ratio if ratio is not None else None
    dso, dio, dpo = (metrics[k + "_days"] for k in ("dso", "dio", "dpo"))
    metrics["cash_conversion_cycle_days"] = (
        dso + dio - dpo if dso is not None and dio is not None and dpo is not None else None
    )
    for key in ("revenue", "accounts_receivable", "inventory"):
        old = prior if key == "revenue" else sheets.get(prior.fiscal_date) if prior else None
        base = read(old, key, "prior_year_")
        ratio = divide(revenue if key == "revenue" else balances[key], base)
        metrics[key + "_yoy"] = ratio - 1 if ratio is not None else None
        if key != "revenue":
            rev = metrics["revenue_yoy"]
            metrics[key + "_vs_revenue_pp"] = (
                100 * (ratio - 1 - rev) if ratio is not None and rev is not None else None
            )
    for key, v in metrics.items():
        if v is None:
            exclusions[key] = "missing_or_incompatible_input_or_nonpositive_denominator"
    return QualityPeriod(
        fiscal_start=start,
        fiscal_date=end,
        period_kind=income.period_kind,
        currency=income.currency,
        days=days,
        earnings_field=earnings_field,
        inputs=inputs,
        metrics=metrics,
        operating_to_net=profit_bridge,
        net_to_cash=cash_bridge,
        exclusions=exclusions,
    )


def _run(observations: dict[str, float | None]) -> QuarterRun:
    values = list(observations.values())
    recurring = 0
    for v in values:
        if v is None or v == 0:
            break
        recurring += 1
    streak = 0
    for v in values:
        if v is None or v <= 0:
            break
        streak += 1
    return QuarterRun(
        observations=observations,
        nonzero_quarters=sum(v is not None and v != 0 for v in values),
        nonzero_streak=recurring,
        positive_streak=streak,
        status="unknown"
        if not values or values[0] is None
        else "nonpositive"
        if not streak
        else "consecutive_positive"
        if streak >= 2
        else "positive_unconfirmed"
        if len(values) == 1 or values[1] is None
        else "single_positive",
    )


def build_quality(
    trends: list[TrendPeriod],
    incomes: list[IncomeStatement],
    sheets: dict[date, BalanceSheet],
    flows: list[CashFlow],
    *,
    client: OneFinanceClient | None = None,
    no_cache: bool = False,
) -> EarningsQuality:
    by_end: dict[tuple[str, date], IncomeStatement] = {
        (r.period_kind, r.fiscal_date): r for r in incomes
    }
    cash: dict[tuple[str, date], CashFlow] = {(r.period_kind, r.fiscal_date): r for r in flows}
    resolver: FilingCashAdjustmentResolver | None = None
    if client is not None and trends:
        from onefinance.core.filing_cash_adjustments import FilingCashAdjustmentResolver

        symbol = by_end[(trends[0].period_kind, trends[0].fiscal_date)].symbol
        resolver = FilingCashAdjustmentResolver(client, symbol, no_cache=no_cache)
    periods = []
    for t in trends:
        key = (t.period_kind, t.fiscal_date)
        prior = (
            by_end.get((t.period_kind, t.comparisons["yoy"])) if "yoy" in t.comparisons else None
        )
        periods.append(_period(by_end[key], prior, cash.get(key), sheets, resolver=resolver))

    quarters = [p for p in periods if p.period_kind == "quarterly"]
    gaps = [
        {"after": older.fiscal_date, "before": newer.fiscal_start}
        for newer, older in zip(quarters, quarters[1:])
        if older.fiscal_date + _DAY != newer.fiscal_start
    ]
    recent: list[QualityPeriod] = []
    coverage = []
    latest = max([p.fiscal_date for p in periods] + list(sheets) + [r.fiscal_date for r in flows])
    if not quarters or latest > quarters[0].fiscal_date:
        coverage.append("missing_latest_quarter")
    else:
        for p in quarters[:4]:
            if recent and (
                p.fiscal_date + _DAY != recent[-1].fiscal_start or p.currency != recent[-1].currency
            ):
                break
            recent.append(p)
    if len(recent) < 4:
        coverage.append("fewer_than_four_contiguous_quarters")
    headline = ("operating_income", "net_income", "operating_cash_flow", "free_cash_flow")
    extra_effects = list(
        dict.fromkeys(
            k
            for p in recent
            for k in p.net_to_cash.effects
            if k not in _NONCASH and k not in _WORKING
        )
    )
    series = {}
    for field in (*headline, *_NONCASH, *_WORKING, *extra_effects):
        values: dict[str, float | None] = {}
        for p in recent:
            if field == "operating_income":
                value = p.operating_to_net.start
            elif field == "net_income":
                value = p.net_to_cash.start
            elif field == "operating_cash_flow":
                value = p.net_to_cash.end
            elif field == "free_cash_flow":
                value = p.metrics[field]
            else:
                value = p.net_to_cash.effects.get(field)
            values[p.fiscal_date.isoformat()] = value
        series[field] = _run(values)
        if field in headline:
            changes = {}
            for newer, older in zip(recent, recent[1:]):
                day = newer.fiscal_date.isoformat()
                a, b = values[day], values[older.fiscal_date.isoformat()]
                comparable = field != "net_income" or newer.earnings_field == older.earnings_field
                changes[day] = a - b if comparable and a is not None and b is not None else None
            series[field + "_qoq_change"] = _run(changes)
    return EarningsQuality(periods=periods, quarters=series, gaps=gaps, coverage=coverage)
