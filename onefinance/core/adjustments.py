"""Distinguish issuer reconciliations from vendor-normalized income."""

from __future__ import annotations

from datetime import date, datetime
from math import isclose
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, FiniteFloat, TypeAdapter, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.guidance import GuidanceHistory, release_history
from onefinance.core.models import (
    CashFlow,
    Currency,
    FinanceModel,
    IncomeStatement,
    SecFiling,
    StatementCitation,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Adjustment(FinanceModel):
    category: Literal["exceptional", "amortization", "sbc", "tax", "other"]
    label: str = Field(min_length=1)
    amount: FiniteFloat
    citation: str = Field(min_length=1)


BridgeMetric = Literal["eps_basic", "eps_diluted", "net_income", "ebit", "ebitda"]


class Disclosure(FinanceModel):
    symbol: str
    fiscal_date: date
    currency: Currency
    metric: BridgeMetric
    reported: FiniteFloat
    adjusted: FiniteFloat
    citation: str = Field(min_length=1)
    items: list[Adjustment] = Field(min_length=1)


class IssuerBridge(FinanceModel):
    filing: SecFiling
    url: str
    period: str
    disclosures: list[Disclosure]
    unverified: list[dict[str, Any]]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            data_quality="complete" if self.disclosures and not self.unverified else "partial",
        )


class Reconciliation(FinanceModel):
    disclosure: Disclosure
    calculated: float
    residual: float
    status: str


class AdjustmentPeriod(FinanceModel):
    fiscal_date: date
    currency: str
    reported: dict[str, float | None]
    vendor_normalized: dict[str, float | None]
    context: dict[str, float | None]
    citations: dict[str, StatementCitation]
    issuer: dict[str, Reconciliation]
    exclusions: dict[str, str]


class RepeatedAdjustment(FinanceModel):
    metric: str
    currency: str
    category: str
    label: str
    observations: dict[str, list[Adjustment]]


def _repeated(periods: list[AdjustmentPeriod]) -> list[RepeatedAdjustment]:
    """Count distinct reconciled fiscal ends. Do not infer continuity across releases."""
    groups: dict[tuple[str, str, str, str], dict[str, list[Adjustment]]] = {}
    for row in periods:
        for metric, check in row.issuer.items():
            if check.status != "reconciled":
                continue
            for item in check.disclosure.items:
                if item.amount:
                    key = (metric, row.currency, item.category, item.label)
                    groups.setdefault(key, {}).setdefault(row.fiscal_date.isoformat(), []).append(
                        item
                    )
    return [
        RepeatedAdjustment(
            metric=metric,
            currency=currency,
            category=category,
            label=label,
            observations=observations,
        )
        for (metric, currency, category, label), observations in groups.items()
        if len(observations) >= 2
    ]


class AdjustmentBridge(FinanceModel):
    symbol: str
    periods: list[AdjustmentPeriod]
    sources: list[str]
    fetched_at: datetime
    errors: dict[str, str]
    repeated_adjustments: list[RepeatedAdjustment] = Field(default_factory=list)
    release: IssuerBridge | None = None
    guidance: GuidanceHistory | None = None

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.errors
            or any(p.exclusions for p in self.periods)
            or (self.release and self.release.unverified)
            or (self.guidance and self.guidance.metadata()["data_quality"] == "partial")
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def build_adjustments(
    client: OneFinanceClient,
    symbol: str,
    limit: int,
    no_cache: bool,
    disclosures: list[dict[str, Any]] | dict[str, Any] | None,
    period: str | None = None,
    *,
    release: str | None = None,
    exhibit: str | None = None,
    with_guidance: bool = False,
    interval: str | None = None,
) -> AdjustmentBridge:
    symbol = normalize_symbol(symbol)
    if period not in (None, "annual", "quarterly"):
        raise InvalidArgumentError("Choose annual or quarterly.")
    if not 1 <= limit <= 20:
        raise InvalidArgumentError("Choose 1–20 periods.")
    bridge = None
    guidance = None
    if release is not None:
        from onefinance.core.exhibits import earnings_release
        from onefinance.core.reconciliations import parse_reconciliations
        from onefinance.core.release_guidance import _interval, parse_guidance

        if disclosures is not None:
            raise InvalidArgumentError("Choose release or saved disclosures.")
        supplied_interval = _interval(interval)
        filing, doc = earnings_release(client, symbol, release, exhibit, no_cache)
        bridge = parse_reconciliations(filing, doc, period or "quarterly")
        if with_guidance or interval is not None:
            guidance = release_history(symbol, parse_guidance(filing, doc, supplied_interval))
    elif exhibit is not None or with_guidance or interval is not None:
        raise InvalidArgumentError("Select a release for exhibit or guidance options.")
    try:
        if isinstance(disclosures, dict):
            payload = disclosures.get("data", disclosures)
            if not isinstance(payload, dict) or payload.get("period") not in (
                "annual",
                "quarterly",
            ):
                raise InvalidArgumentError("Expected a saved reconciliation with a period.")
            if period is not None and period != payload["period"]:
                raise InvalidArgumentError("Match period to reconciliations.")
            period = payload["period"]
            if "filing" in payload:
                bridge = IssuerBridge.model_validate(payload)
            if not isinstance(payload.get("disclosures"), list):
                raise InvalidArgumentError("Supply a JSON array of disclosures.")
            disclosures = payload["disclosures"]
        if bridge:
            if bridge.filing.symbol != symbol:
                raise InvalidArgumentError("Release symbol mismatch.")
            period = bridge.period
            supplied = bridge.disclosures
        else:
            supplied = TypeAdapter(list[Disclosure]).validate_python(disclosures or [])
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Invalid disclosure. Supply signed, cited adjustment items."
        ) from exc
    period = period or "annual"
    if any(normalize_symbol(d.symbol) != symbol for d in supplied) or len(
        {(d.fiscal_date, d.metric) for d in supplied}
    ) != len(supplied):
        raise InvalidArgumentError(
            "Disclosures require a matching ticker and unique period/metric."
        )
    errors = {}
    try:
        income = [
            r
            for r in client.get_financials(
                symbol, "income", period, provider="yfinance", no_cache=no_cache
            )
            if isinstance(r, IncomeStatement) and r.period_kind == period
        ]
    except FinanceError as exc:
        if not bridge:
            raise
        errors["income"] = exc.effective_code
        income = []
    if not income and not bridge:
        raise InsufficientDataError("No matching income statements.")
    requested = {d.fiscal_date for d in supplied}
    missing = requested - {r.fiscal_date for r in income}
    if missing and not bridge:
        raise InvalidArgumentError("Disclosure must match an available fiscal end exactly.")
    if not income:
        errors.setdefault("income", "INSUFFICIENT_DATA")
    for end in missing:
        errors[f"income.{end}"] = "MISSING_FISCAL_END"
    # The release often compares the current quarter to the fifth latest row.
    # Prefer disclosed ends before filling remaining slots with recent context.
    income.sort(key=lambda r: (r.fiscal_date in requested, r.fiscal_date), reverse=True)
    income = sorted(income[:limit], key=lambda r: r.fiscal_date, reverse=True)
    cash: dict[date, CashFlow] = {}
    if income:
        try:
            cash = {
                r.fiscal_date: r
                for r in client.get_financials(
                    symbol, "cashflow", period, provider="yfinance", no_cache=no_cache
                )
                if isinstance(r, CashFlow) and r.period_kind == period
            }
        except FinanceError as exc:
            errors["cashflow"] = exc.effective_code
    periods = []
    stamps = [r.fetched_at for r in income]
    if bridge:
        stamps.append(bridge.fetched_at)
    for row in income:
        reported = {k: getattr(row, k) for k in ("eps_diluted", "ebit", "ebitda")}
        for d in supplied:
            if d.fiscal_date == row.fiscal_date:
                reported[d.metric] = getattr(row, d.metric)
        normalized = {k: getattr(row, k) for k in ("normalized_income", "normalized_ebitda")}
        context = {
            k: getattr(row, k)
            for k in ("unusual_items", "unusual_tax_effect", "intangible_amortization")
        }
        refs = {
            k: v
            for k, v in row.citations.items()
            if k in reported or k in normalized or k in context
        }
        context["stock_based_compensation"] = None
        excluded = {}
        cf = cash.get(row.fiscal_date)
        if not row.currency_confirmed:
            excluded["currency"] = "unconfirmed"
        if cf and cf.currency_confirmed and row.currency_confirmed and cf.currency == row.currency:
            stamps.append(cf.fetched_at)
            if "stock_based_compensation" in cf.citations:
                context["stock_based_compensation"] = cf.stock_based_compensation
                refs["stock_based_compensation"] = cf.citations["stock_based_compensation"]
        for field, value in {**reported, **normalized, **context}.items():
            if value is None:
                excluded[field] = "missing_or_incompatible"
        issuer = {}
        for d in supplied:
            if d.fiscal_date != row.fiscal_date:
                continue
            if not row.currency_confirmed or d.currency != row.currency:
                if not bridge:
                    raise InvalidArgumentError("Disclosure currency is unconfirmed or mismatched.")
                excluded["issuer." + d.metric] = "unverified_currency"
                continue
            base = reported[d.metric]
            result = d.reported + sum(item.amount for item in d.items)
            tol = 0.005
            if base is None:
                status = "unverified_base"
            elif not isclose(d.reported, base, abs_tol=tol, rel_tol=1e-12):
                status = "base_mismatch"
            elif not isclose(result, d.adjusted, abs_tol=tol, rel_tol=1e-12):
                status = "unreconciled"
            else:
                status = "reconciled"
            issuer[d.metric] = Reconciliation(
                disclosure=d, calculated=result, residual=d.adjusted - result, status=status
            )
        for field in reported:
            if "issuer." + field not in excluded and (
                field not in issuer or issuer[field].status != "reconciled"
            ):
                excluded["issuer." + field] = (
                    issuer[field].status if field in issuer else "no_disclosure"
                )
        periods.append(
            AdjustmentPeriod(
                fiscal_date=row.fiscal_date,
                currency=row.currency,
                reported=reported,
                vendor_normalized=normalized,
                context=context,
                citations=refs,
                issuer=issuer,
                exclusions=excluded,
            )
        )
    sources = ["yfinance"] if income else []
    if release is not None:
        sources.append("edgar")
    elif supplied or bridge:
        sources.append("caller")
    return AdjustmentBridge(
        symbol=symbol,
        periods=periods,
        repeated_adjustments=_repeated(periods),
        sources=sources,
        release=bridge,
        guidance=guidance,
        fetched_at=min(stamps),
        errors=errors,
    )
