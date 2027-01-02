"""Check independently routed statement rows without merging their evidence."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime
from math import isfinite
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, StatementCitation
from onefinance.core.units import Statement, comparable_values

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class CalendarLink(FinanceModel):
    issuer_end: date
    calendar_end: date
    evidence_statement: str
    citations: dict[str, dict[str, StatementCitation]]
    fetched_at: datetime


class PeriodCheck(FinanceModel):
    calendar_link: CalendarLink | None = None
    fiscal_date: date
    observations: dict[str, Statement]
    matched: list[str]
    outlays: dict[str, dict[str, float]]
    differences: dict[str, float]
    exclusions: dict[str, str]
    period_exclusion: str | None


class StatementCheck(FinanceModel):
    symbol: str
    statement: str
    period: str
    primary: str
    secondary: str
    tolerance_pct: float
    periods: list[PeriodCheck]
    errors: dict[str, str]
    fetched_at: datetime
    sources: list[str]

    def metadata(self) -> dict[str, Any]:
        partial = any(p.period_exclusion or p.exclusions or p.differences for p in self.periods)
        return dict(
            sources=self.sources,
            data_quality="partial" if partial else "complete",
            compared=sum(len(p.matched) + len(p.differences) for p in self.periods),
            disagreements=sum(len(p.differences) for p in self.periods),
        )


def _calendar_links(
    client: OneFinanceClient,
    symbol: str,
    statement: str,
    period: str,
    by_date: dict[date, dict[str, Statement]],
    issuer_dates: set[date],
    errors: dict[str, str],
    no_cache: bool,
) -> dict[date, CalendarLink]:
    """Require independent, cited observations on a different statement."""
    candidates = {}
    for end, rows in by_date.items():
        issuer = rows.get("edgar")
        if len(rows) != 1 or not issuer or issuer.period_basis != "issuer":
            continue
        for label, other in by_date.items():
            calendar = other.get("yfinance")
            if (
                len(other) == 1
                and calendar
                and calendar.period_basis == "calendar"
                and label.day == monthrange(label.year, label.month)[1]
                and abs((label - end).days) < 7
                and sum(abs((d - label).days) < 7 for d in issuer_dates) == 1
                and issuer.period_kind == calendar.period_kind
                and issuer.period_kind in {period, "instant"}
                and issuer.currency_confirmed
                and calendar.currency_confirmed
                and issuer.currency == calendar.currency
            ):
                candidates[end] = label
    if not candidates:
        return {}

    # Never use the line being checked to decide whether its period matches.
    if statement == "balance":
        witness, fields = "income", ("revenue", "operating_income")
    else:
        witness, fields = "balance", ("total_assets", "cash_and_equivalents")
    evidence: dict[str, dict[date, Statement]] = {}
    for source in ("edgar", "yfinance"):
        discrete = source == "edgar" and period == "quarterly" and witness == "income"
        try:
            observed = client.get_financials(
                symbol,
                witness,
                "discrete" if discrete else period,
                provider=source,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            errors[f"calendar_link.{source}"] = exc.effective_code
            return {}
        if any(r.symbol != symbol or r.source != source for r in observed):
            errors[f"calendar_link.{source}"] = "SOURCE_OR_SYMBOL_MISMATCH"
            return {}
        evidence[source] = {r.fiscal_date: r for r in observed}
        if len(evidence[source]) != len(observed):
            errors[f"calendar_link.{source}"] = "AMBIGUOUS_FISCAL_DATE"
            return {}
    links = {}
    for end, label in candidates.items():
        filed = evidence["edgar"].get(end)
        vendor = evidence["yfinance"].get(label)
        target = by_date[end]["edgar"]
        if not filed or not vendor or filed.currency != target.currency:
            continue
        if (
            filed.period_kind != ("instant" if witness == "balance" else period)
            or vendor.period_kind != filed.period_kind
        ):
            continue
        if filed.period_basis != "issuer" or vendor.period_basis != "calendar":
            continue
        try:
            amounts = [comparable_values([filed, vendor], k) for k in fields]
        except InsufficientDataError:
            continue
        if any(x != y or not x for x, y in amounts) or amounts[0] == amounts[1]:
            continue
        refs = {r.source: {k: r.citations[k] for k in fields} for r in (filed, vendor)}
        if any(
            ref.end != row.fiscal_date
            or ref.formula
            or ref.raw_value != getattr(row, key)
            or not ref.source_field
            or (ref.start and row.fiscal_start and ref.start != row.fiscal_start)
            for row in (filed, vendor)
            for key, ref in refs[row.source].items()
        ):
            continue
        accessions = {c.accession for c in refs["edgar"].values()}
        if (
            len(accessions) != 1
            or None in accessions
            or not any(
                c.components.get("current", c).accession in accessions
                for c in target.citations.values()
            )
        ):
            continue
        links[end] = CalendarLink(
            issuer_end=end,
            calendar_end=label,
            evidence_statement=witness,
            citations=refs,
            fetched_at=min(filed.fetched_at, vendor.fetched_at),
        )
    return links


def check_period(
    end: date,
    observations: dict[str, Statement],
    tolerance_pct: float,
    link: CalendarLink | None = None,
) -> PeriodCheck:
    rows = list(observations.values())
    differences: dict[str, float] = {}
    matched: list[str] = []
    exclusions: dict[str, str] = {}
    outlays: dict[str, dict[str, float]] = {}
    reason = None
    kinds = {r.period_kind for r in rows}
    starts = {r.fiscal_start for r in rows if r.fiscal_start}
    if len(rows) != 2:
        reason = "unmatched_fiscal_date"
    elif len(kinds) != 1 or kinds & {"unknown", "stub"}:
        reason = "incompatible_period_kind"
    elif len(starts) > 1 or ("ytd" in kinds and any(not r.fiscal_start for r in rows)):
        reason = "incompatible_period_start"
    else:
        left, right = rows
        left_end = left.fiscal_date if link else end
        right_end = right.fiscal_date if link else end
        fields = left.citations.keys() | right.citations.keys()
        if not fields:
            reason = "no_citations"
        for key in sorted(fields):
            a, b = left.citations.get(key), right.citations.get(key)
            if not a or not b:
                exclusions[key] = "missing_observation"
                continue
            fact_starts = {d for d in (a.start, b.start, *starts) if d}
            if a.end != left_end or b.end != right_end or len(fact_starts) > 1:
                exclusions[key] = "incompatible_fact_dates"
                continue
            try:
                x, y = comparable_values(rows, key)
            except InsufficientDataError as exc:
                exclusions[key] = exc.message
                continue
            if key == "total_equity":
                # EDGAR and Finnhub may use the consolidated tag when parent data is absent.
                gross = {
                    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                    "Total Equity Gross Minority Interest",
                }
                if (a.source_field in gross) != (b.source_field in gross):
                    exclusions[key] = "different_equity_scope"
                    continue
            if key == "net_ppe":
                # Some vendor Net PPE totals include the operating lease ROU asset.
                lease_a = getattr(left, "operating_lease_rou_asset", None)
                lease_b = getattr(right, "operating_lease_rou_asset", None)
                if (lease_a and x + lease_a == y) or (lease_b and y + lease_b == x):
                    exclusions[key] = "possible_operating_lease_inclusion"
                    continue
            if key == "dividends_paid":
                scopes = set()
                for ref in (a, b):
                    fact = ref.components.get("current", ref)
                    field = fact.source_field or ""
                    scopes.add("CommonStock" in field or field == "Common Stock Dividend Paid")
                if len(scopes) > 1:
                    exclusions[key] = "different_dividend_scope"
                    continue
            if key == "change_in_working_capital" and "changeInOperatingAssets" in (
                a.source_field,
                b.source_field,
            ):
                exclusions[key] = "operating_assets_only"
                continue
            if key in {"dividends_paid", "common_stock_repurchased"}:
                # Normalize cash movements to positive outlays without hiding reversals.
                if left.source in {"fmp", "yfinance"}:
                    x = -x
                if right.source in {"fmp", "yfinance"}:
                    y = -y
                outlays[key] = {left.source: x, right.source: y}
            if abs(x - y) > max(abs(x), abs(y)) * tolerance_pct / 100:
                differences[key] = x - y
            else:
                matched.append(key)
    return PeriodCheck(
        calendar_link=link,
        fiscal_date=end,
        observations=observations,
        matched=matched,
        outlays=outlays,
        differences=differences,
        exclusions=exclusions,
        period_exclusion=reason,
    )


def statement_check(
    client: OneFinanceClient,
    symbol: str,
    statement: str,
    period: str,
    primary: str,
    secondary: str | None,
    limit: int,
    tolerance_pct: float,
    no_cache: bool,
) -> StatementCheck:
    symbol = normalize_symbol(symbol)
    if statement not in {"income", "balance", "cashflow"} or period not in {"annual", "quarterly"}:
        raise InvalidArgumentError("Choose income, balance or cashflow and annual or quarterly.")
    if not 1 <= limit <= 20 or not isfinite(tolerance_pct) or not 0 <= tolerance_pct <= 100:
        raise InvalidArgumentError("Use limit 1–20 and tolerance_pct 0–100.")
    if secondary is None:
        candidates = client.providers.candidates("financials")
        secondary = next(
            (
                p
                for p in ("fmp", "yfinance", "edgar", "finnhub", "alpha_vantage")
                if p in candidates and p != primary
            ),
            None,
        )
    if not primary or not secondary or primary.strip().lower() == secondary.strip().lower():
        raise InvalidArgumentError("Choose two distinct statement providers.")
    errors: dict[str, str] = {}
    by_date: dict[date, dict[str, Statement]] = {}
    issuer_dates: set[date] = set()
    for source in (primary, secondary):
        discrete = source == "edgar" and period == "quarterly" and statement != "balance"
        try:
            rows = client.get_financials(
                symbol,
                statement,
                "discrete" if discrete else period,
                provider=source,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            errors[source] = exc.effective_code
            continue
        if not rows:
            errors[source] = "DATA_NOT_FOUND"
            continue
        if any(r.source != source or r.symbol != symbol for r in rows):
            errors[source] = "SOURCE_OR_SYMBOL_MISMATCH"
            continue
        if len({r.fiscal_date for r in rows}) != len(rows):
            errors[source] = "AMBIGUOUS_FISCAL_DATE"
            continue
        if source == "edgar":
            issuer_dates = {r.fiscal_date for r in rows}
        for row in sorted(rows, key=lambda r: r.fiscal_date, reverse=True)[:limit]:
            by_date.setdefault(row.fiscal_date, {})[source] = row
    if not by_date:
        raise InsufficientDataError(
            "No independent statements available: "
            + ", ".join(f"{k}={v}" for k, v in errors.items())
        )
    links = _calendar_links(
        client, symbol, statement, period, by_date, issuer_dates, errors, no_cache
    )
    for end, link in links.items():
        combined = {**by_date[end], **by_date.pop(link.calendar_end)}
        by_date[end] = {primary: combined[primary], secondary: combined[secondary]}
    periods = [
        check_period(end, by_date[end], tolerance_pct, links.get(end))
        for end in sorted(by_date, reverse=True)
    ]
    stamps = [row.fetched_at for p in periods for row in p.observations.values()]
    stamps.extend(link.fetched_at for link in links.values())
    return StatementCheck(
        symbol=symbol,
        statement=statement,
        period=period,
        primary=primary,
        secondary=secondary,
        tolerance_pct=tolerance_pct,
        periods=periods,
        errors=errors,
        fetched_at=min(stamps),
        sources=sorted({s for p in periods for s in p.observations}),
    )
