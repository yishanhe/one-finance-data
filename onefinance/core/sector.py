"""Compare a statement line within a dated, caller-defined sector."""

from __future__ import annotations

from collections import Counter
from datetime import date
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import Field, model_validator

from onefinance.core.comps import _percentile
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.membership import Day, Interval, Label, Membership
from onefinance.core.models import Currency, FinanceModel, Symbol
from onefinance.core.series import daily_window
from onefinance.core.units import FOREIGN_FORMS, Statement, statement_unit, unit_matches

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

LINES = {
    "income": (
        "revenue",
        "cost_of_revenue",
        "gross_profit",
        "operating_income",
        "net_income",
        "net_income_attributable",
        "net_income_common",
        "research_and_development",
        "sga_expenses",
        "pretax_income",
        "interest_expense",
        "income_tax_expense",
        "eps_basic",
        "eps_diluted",
        "weighted_avg_shares_basic",
        "weighted_avg_shares_diluted",
    ),
    "balance": ("total_assets", "total_liabilities", "total_equity", "inventory"),
    "cashflow": (
        "operating_cash_flow",
        "capital_expenditure",
        "free_cash_flow",
        "stock_based_compensation",
        "common_stock_repurchased",
        "dividends_paid",
    ),
}
Row = dict[str, Any]


class Conversion(FinanceModel):
    """Dated caller evidence for one filing end and listed security."""

    symbol: Symbol
    cik: str = Field(pattern=r"^[0-9]{10}$")
    fiscal_date: Day
    known_from: Day
    source: Label
    currency: Currency
    usd_per_unit: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)
    fx_basis: Literal["period_average", "period_end"] | None = None
    shares_per_listed_unit: float | None = Field(
        default=None, strict=True, gt=0, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def validate_rates(self) -> Self:
        if (self.usd_per_unit is None) != (self.fx_basis is None):
            raise ValueError("Supply usd_per_unit and fx_basis together.")
        if self.currency == "USD" and self.usd_per_unit is not None:
            raise ValueError("USD amounts need no FX conversion.")
        if self.usd_per_unit is not None and self.known_from < self.fiscal_date:
            raise ValueError("FX evidence cannot predate the end of its period.")
        if self.usd_per_unit is None and self.shares_per_listed_unit is None:
            raise ValueError("Supply an FX rate or a listing ratio.")
        return self


class SectorMembership(Membership):
    conversions: list[Conversion] = Field(default_factory=list)


def _observation(
    member: Interval,
    rows: list[Statement],
    year: int,
    metric: str,
    statement: str,
    conversions: dict[tuple[str, date], Conversion],
) -> Row:
    base: Row = dict(symbol=member.symbol, issuer_id=member.issuer_id, cik=member.cik)
    kind = "instant" if statement == "balance" else "annual"
    candidates = [row for row in rows if row.fiscal_date.year == year and row.period_kind == kind]
    if len(candidates) != 1:
        return dict(base, missing_reason="multiple_periods" if candidates else "no_regular_period")
    row = candidates[0]
    base.update(fiscal_date=row.fiscal_date, fiscal_year=row.fiscal_year)
    value = getattr(row, metric)
    cite = row.citations.get(metric)
    if value is None or not isfinite(value):
        return dict(base, missing_reason="missing_value")
    if not cite:
        return dict(base, missing_reason="missing_citation")
    if not row.currency_confirmed or not unit_matches(metric, cite.unit, row.currency):
        return dict(base, missing_reason="incompatible_unit")
    evidence = {}
    for key in cite.inputs or (metric,):
        fact = row.citations.get(key)
        if not fact or not fact.accession or not fact.cik:
            return dict(base, missing_reason="missing_filing_identity")
        if base["cik"] and base["cik"] != fact.cik:
            return dict(base, missing_reason="issuer_mismatch")
        if fact.end != row.fiscal_date or fact.start != row.fiscal_start:
            return dict(base, missing_reason="period_mismatch")
        if not unit_matches(key, fact.unit, row.currency):
            return dict(base, missing_reason="incompatible_unit")
        base["cik"] = fact.cik
        evidence[key] = fact.model_dump(exclude_none=True, exclude_defaults=True)
    conversion = conversions.get((member.symbol, row.fiscal_date))
    unit = statement_unit(metric, row.currency)
    fx = row.currency != "USD" and unit != "shares"
    listing = cite.form in FOREIGN_FORMS and unit != row.currency
    if fx or listing:
        base.update(reported_value=value, reported_unit=unit)
        if conversion and (conversion.cik != base["cik"] or conversion.currency != row.currency):
            return dict(base, missing_reason="conversion_identity_mismatch")
        formula = "reported_value"
        if fx:
            basis = "period_end" if statement == "balance" else "period_average"
            if not conversion or not conversion.usd_per_unit or conversion.fx_basis != basis:
                return dict(base, missing_reason="fx_conversion_required")
            value *= conversion.usd_per_unit
            formula += " * usd_per_unit"
        if listing:
            if not conversion or not conversion.shares_per_listed_unit:
                return dict(base, missing_reason="listing_conversion_required")
            if unit == "shares":
                value /= conversion.shares_per_listed_unit
                formula += " / shares_per_listed_unit"
            else:
                value *= conversion.shares_per_listed_unit
                formula += " * shares_per_listed_unit"
        if not isfinite(value):
            return dict(base, missing_reason="invalid_converted_value")
        assert conversion is not None
        base.update(conversion=conversion.model_dump(exclude_none=True), conversion_formula=formula)
    return dict(base, value=value, derivation=cite.formula or "reported", evidence=evidence)


def _rank(rows: list[Row], metric: str, offset: int, limit: int) -> Row:
    # Two share classes can reference the same consolidated statements.
    counts = Counter(r["cik"] for r in rows if "value" in r)
    for row in rows:
        if "value" in row and counts[row["cik"]] > 1:
            row.pop("value")
            row["missing_reason"] = "duplicate_cik"
    missing = [r for r in rows if "missing_reason" in r]
    ranked = sorted((r for r in rows if "value" in r), key=lambda r: (-r["value"], r["symbol"]))
    values = [r["value"] for r in reversed(ranked)]
    stats = {
        name: _percentile(values, p)
        for name, p in (("min", 0), ("p25", 0.25), ("median", 0.5), ("p75", 0.75), ("max", 1))
    }
    q1, q3 = stats["p25"], stats["p75"]
    stats["iqr"] = q3 - q1 if q1 is not None and q3 is not None else None
    result: Row = dict(
        total=len(rows),
        ranked=len(ranked),
        missing=missing,
        statistics=stats,
        rows=ranked[offset : offset + limit],
        offset=offset,
        limit=limit,
        page_limited=offset > 0 or len(ranked) > limit,
        next_offset=offset + limit if len(ranked) > offset + limit else None,
    )
    for index, row in enumerate(ranked):
        tied = index and ranked[index - 1]["value"] == row["value"]
        row["rank"] = ranked[index - 1]["rank"] if tied else index + 1
    if metric == "revenue":
        total = sum(values)
        valid = total > 0 and min(values) >= 0
        for row in ranked:
            row["peer_revenue_share_pct"] = 100 * row["value"] / total if valid else None
        result["concentration"] = dict(
            basis="covered_peer_revenue_proxy",
            total_revenue=total if values else None,
            hhi=sum(r["peer_revenue_share_pct"] ** 2 for r in ranked) if valid else None,
            missing_reason=None if valid else "no_positive_total_or_negative_revenue",
        )
    return result


def compare_sector(
    client: OneFinanceClient,
    sector: str,
    membership: Row,
    years: list[int],
    known_at: str,
    *,
    industry: str | None,
    metric: str,
    offset: int,
    limit: int,
    no_cache: bool,
) -> Row:
    statement = next((name for name, fields in LINES.items() if metric in fields), None)
    if not statement:
        raise InvalidArgumentError("Unsupported sector metric. See sector in capabilities.")
    if not sector.strip() or (industry is not None and not industry.strip()):
        raise InvalidArgumentError("Supply a nonempty sector and industry filter.")
    if not isinstance(known_at, str) or not known_at:
        raise InvalidArgumentError("Supply a fixed known_at date for all comparison pages.")
    _, cutoff = daily_window(known_at, 0)
    if not 1 <= limit <= 100 or offset < 0:
        raise InvalidArgumentError("Use a nonnegative offset and limit 1–100.")
    if (
        not isinstance(years, list)
        or not 1 <= len(years) <= 10
        or any(type(y) is not int or not 1 <= y <= cutoff.year for y in years)
        or len(set(years)) != len(years)
    ):
        raise InvalidArgumentError("Supply 1–10 distinct calendar years through known_at.")
    roster = SectorMembership.parse(membership)
    conversions = {}
    for item in roster.conversions:
        if item.known_from > cutoff:
            continue
        key = item.symbol, item.fiscal_date
        if key in conversions:
            raise InvalidArgumentError("Supply one conversion per symbol and fiscal date.")
        conversions[key] = item
    groups = []
    fetched = {}
    failures = {}
    partial = roster.coverage != "complete"
    for year in years:
        day = min(date(year, 12, 31), cutoff)
        members = roster.members_on(day, cutoff)
        included = []
        unclassified = []
        for member in members.values():
            if member.sector and member.sector.casefold() != sector.strip().casefold():
                continue
            if not member.sector or (industry and not member.industry):
                unclassified.append(member.symbol)
                continue
            if (
                industry
                and member.industry
                and member.industry.casefold() != industry.strip().casefold()
            ):
                continue
            included.append(member)
        groups.append((day, included, unclassified))
    symbols = sorted({r.symbol for _, members_in_year, _ in groups for r in members_in_year})
    if len(symbols) > 100:
        raise InvalidArgumentError("Narrow the sector or industry to at most 100 distinct tickers.")
    for symbol in symbols:
        try:
            fetched[symbol] = client.get_financials(
                symbol, statement, "annual", as_of=cutoff, provider="edgar", no_cache=no_cache
            )
        except FinanceError as exc:
            failures[symbol] = exc.effective_code
    results = []
    for day, peers, unknown in groups:
        observations = [
            dict(
                symbol=m.symbol, issuer_id=m.issuer_id, cik=m.cik, missing_reason=failures[m.symbol]
            )
            if m.symbol in failures
            else _observation(m, fetched[m.symbol], day.year, metric, statement, conversions)
            for m in peers
        ]
        group = _rank(observations, metric, offset, limit)
        group.update(year=day.year, effective_at=day, unclassified=unknown)
        partial |= bool(unknown or group["missing"] or not peers)
        results.append(group)
    unit = statement_unit(metric, "USD")
    return dict(
        data=dict(
            sector=sector,
            industry=industry,
            known_at=cutoff,
            metric=metric,
            statement=statement,
            base_unit=unit,
            unit_group={"USD": "currency", "USD/shares": "per_share", "shares": "shares"}[unit],
            membership=roster.model_dump(exclude={"intervals", "conversions"}),
            years=results,
        ),
        metadata=dict(
            sources=(["edgar"] if fetched else []) + (["caller"] if conversions else []),
            requested=symbols,
            partial=partial,
            fetched_at=min(
                (row.fetched_at for rows in fetched.values() for row in rows), default=None
            ),
        ),
    )
