"""Reference observations for a single issuer and completed US session."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from math import isclose
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, FiniteFloat, TypeAdapter, ValidationError

from onefinance.cache.manager import price_bar_is_settled
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.identity import Listing
from onefinance.core.models import (
    CashFlow,
    FinanceModel,
    IncomeStatement,
    ProspectusCoverage,
    StatementCitation,
)
from onefinance.core.prospectus import parse_prospectus, prospectus_document
from onefinance.core.prospectus_quarters import review_quarter
from onefinance.core.series import daily_window
from onefinance.core.units import Statement
from onefinance.providers._quarters import discrete_quarters
from onefinance.providers.edgar import reuse_statement_documents

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_ET = ZoneInfo("America/New_York")
_CIK = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/(\d{1,10})/")
_FIELDS = {
    "income": ("revenue", "operating_income", "net_income"),
    "cashflow": ("operating_cash_flow", "capital_expenditure"),
}


class Observation(FinanceModel):
    evidence_id: str
    metric: str
    basis: Literal["session_close", "quarterly", "annual", "ytd"]
    effective_date: date
    period_start: date | None = None
    available_at: datetime | None
    fetched_at: datetime
    source: str
    currency: str | None
    value: FiniteFloat
    split_adjusted: bool | None = None
    citations: list[str] = []
    prospectus_citation: StatementCitation | None = None
    formula: str | None = None
    issues: list[str] = []


class Claim(FinanceModel):
    """A reported amount or the change in percent from another observation."""

    symbol: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    value: FiniteFloat
    prior_id: str | None = None
    issuer: str | None = None
    cik: str | None = None
    exchange: str | None = None
    currency: str | None = None
    effective_date: date | None = None
    available_at: AwareDatetime | None = None


class ClaimCheck(FinanceModel):
    claim: Claim
    expected: float | None
    matched: bool | None
    reason: str | None


class SnapshotEvidence(FinanceModel):
    fetched_at: datetime | None
    session: date
    cutoff: datetime
    listing: Listing
    observations: list[Observation]
    prospectus_coverage: dict[str, ProspectusCoverage] = {}
    checks: list[ClaimCheck]
    issues: list[str]
    sources: list[str]

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.issues
            or any(review.gap_reason for review in self.prospectus_coverage.values())
            or any(o.issues for o in self.observations)
            or any(c.matched is not True for c in self.checks)
        )
        return dict(data_quality="partial" if partial else "complete", sources=self.sources)


def _prospectus_flows(
    client: OneFinanceClient,
    listing: Listing,
    cutoff: datetime,
    no_cache: bool,
    issues: list[str],
    coverage: dict[str, ProspectusCoverage],
) -> dict[str, list[Statement]]:
    """Use the selected filing and independently reconciled first halves."""
    if not listing.cik:
        issues.append("prospectus:unverified_filer")
        return {}
    try:
        filing, doc = prospectus_document(client, listing.symbol, cutoff.date(), no_cache)
    except FinanceError as exc:
        issues.append(f"prospectus:{exc.effective_code}")
        return {}
    if not filing.accepted_at or not filing.accepted_at.tzinfo:
        issues.append("prospectus:unknown_acceptance")
        return {}
    if filing.accepted_at > cutoff or filing.filing_date > cutoff.date():
        issues.append("prospectus:future_input")
        return {}
    match = _CIK.match(doc.url)
    if (
        not match
        or match[1].zfill(10) != listing.cik
        or filing.cik != listing.cik
        or filing.symbol != listing.symbol
        or filing.source != "edgar"
        or filing.form_type not in {"S-1", "S-1/A", "424B4"}
        or doc.symbol != listing.symbol
        or doc.source != "edgar"
        or doc.url != filing.url
        or doc.form_type != filing.form_type
        or doc.filing_date != filing.filing_date
        or not filing.accession
        or doc.url.split("/")[-2] != filing.accession.replace("-", "")
    ):
        issues.append("prospectus:unverified_filing")
        return {}
    flows = {}
    for statement in _FIELDS:
        try:
            rows = parse_prospectus(filing, doc, statement, cutoff.date())
        except FinanceError as exc:
            issues.append(f"prospectus.{statement}:{exc.effective_code}")
            continue
        bridge, review = review_quarter(client, filing, rows, statement, no_cache, False)
        if bridge:
            rows.append(bridge)
        if review:
            coverage[statement] = review
        annual = [r for r in rows if r.period_kind == "annual"]
        ytd = [r for r in rows if r.period_kind == "ytd"]
        quarterly = [r for r in rows if r.period_kind == "quarterly"]
        cumulative = ytd + [r for r in quarterly if r.fiscal_quarter == 1]
        flows[statement] = (
            annual + ytd + discrete_quarters(quarterly, cumulative, annual, vintages=False)
        )
    return flows


def _fiscal_observation(
    row: IncomeStatement | CashFlow,
    metric: str,
    value: float,
    ref: StatementCitation,
    listing: Listing,
    cutoff: datetime,
) -> Observation:
    facts = list(ref.components.values()) or [ref]
    issues = []
    times = []
    urls = []
    prospectus = any(fact.form in {"S-1", "S-1/A", "424B4"} for fact in facts)
    if row.symbol != listing.symbol or row.source != "edgar":
        issues.append("issuer_or_source_mismatch")
    if not row.currency_confirmed or row.currency != ref.unit:
        issues.append("unverified_currency")
    if row.fiscal_start is None or ref.start != row.fiscal_start or ref.end != row.fiscal_date:
        issues.append("unverified_period")
    for fact in facts:
        if prospectus and (
            not fact.cell
            or fact.raw_value is None
            or fact.cik != listing.cik
            or not fact.accession
            or not fact.cell.headers
            or not fact.cell.displayed
            or fact.cell.multiplier <= 0
        ):
            issues.append("unverified_cell")
        match = _CIK.match(fact.url or "")
        if not match or match[1].zfill(10) != listing.cik:
            issues.append("unverified_filer" if not match or not listing.cik else "conflicting_cik")
        if fact.filed and fact.filed > cutoff.date():
            issues.append("future_input")
        if fact.url:
            urls.append(fact.url)
        if fact.accepted_at and fact.accepted_at.tzinfo:
            times.append(fact.accepted_at)
        else:
            issues.append("unknown_acceptance")
        if fact.unit != ref.unit:
            issues.append("unit_mismatch")
    available = max(times) if len(times) == len(facts) else None
    if row.fiscal_date > cutoff.date() or any(t > cutoff for t in times):
        issues.append("future_input")
    assert row.period_kind in ("annual", "quarterly", "ytd")
    return Observation(
        evidence_id=f"{row.symbol}.{metric}.{row.period_kind}.{row.fiscal_date}",
        metric=metric,
        basis=row.period_kind,
        effective_date=row.fiscal_date,
        period_start=row.fiscal_start,
        available_at=available,
        fetched_at=row.fetched_at,
        source=row.source,
        currency=row.currency,
        value=value,
        citations=sorted(set(urls)),
        prospectus_citation=ref if prospectus else None,
        formula=ref.formula,
        issues=sorted(set(issues)),
    )


def _change(current: Observation, prior: Observation) -> tuple[float | None, str | None]:
    if (
        current.metric != prior.metric
        or current.basis != prior.basis
        or current.basis == "ytd"
        or current.currency != prior.currency
    ):
        return None, "incompatible_basis"
    if prior.issues:
        return None, prior.issues[0]
    if current.period_start is None or prior.period_start is None:
        return None, "unknown_period"
    if current.period_start - prior.effective_date != timedelta(days=1):
        return None, "nonconsecutive_periods"
    lo, hi = (75, 105) if current.basis == "quarterly" else (350, 380)
    if any(
        not lo <= (r.effective_date - start).days + 1 <= hi
        for r, start in ((current, current.period_start), (prior, prior.period_start))
    ):
        return None, "irregular_period"
    if prior.value <= 0:
        return None, "nonpositive_base"
    return 100 * (current.value / prior.value - 1), None


def _missing_half(total: Observation) -> str | None:
    if not total.prospectus_citation or total.issues or not total.period_start:
        return None
    start, end = total.period_start, total.effective_date
    # A 40-week total alone cannot locate the extra week.
    if (
        (end - start).days + 1 in (273, 280)
        and total.prospectus_citation.cell
        and any("week" in h.lower() for h in total.prospectus_citation.cell.headers)
    ):
        return f"missing_comparable_first_half:from_{start}"
    if (end.year - start.year) * 12 + end.month - start.month != 8:
        return None
    year, month = divmod(start.year * 12 + start.month - 1 + 6, 12)
    half_end = date(year, month + 1, 1) - timedelta(days=1)
    return f"missing_comparable_first_half:{start}/{half_end}"


def check_claim(
    claim: Claim,
    listing: Listing,
    cutoff: datetime,
    refs: dict[str, Observation],
    gaps: dict[str, str],
) -> ClaimCheck:
    def unknown(reason: str) -> ClaimCheck:
        return ClaimCheck(claim=claim, expected=None, matched=None, reason=reason)

    if claim.symbol.upper() != listing.symbol:
        return unknown("symbol_mismatch")
    if claim.issuer is not None and (
        not listing.name or claim.issuer.casefold() != listing.name.casefold()
    ):
        return unknown("issuer_name_unverified")
    if claim.cik and claim.cik.zfill(10) != listing.cik:
        return unknown("conflicting_cik")
    if not listing.cik or not listing.exchange or not listing.currency:
        return unknown("unresolved_identity")
    if claim.exchange and claim.exchange.upper() != listing.exchange.upper():
        return unknown("listing_mismatch")
    if claim.available_at and claim.available_at > cutoff:
        return unknown("future_input")
    ref = refs.get(claim.evidence_id)
    if not ref:
        return unknown(gaps.get(claim.evidence_id, "missing_evidence"))
    if ref.issues:
        return unknown(ref.issues[0])
    if claim.available_at and ref.available_at and claim.available_at < ref.available_at:
        return unknown("not_yet_available")
    if claim.currency and claim.currency.upper() != ref.currency:
        return unknown("currency_mismatch")
    if claim.effective_date and claim.effective_date != ref.effective_date:
        return unknown("date_mismatch")
    expected = ref.value
    if claim.prior_id is not None:
        prior = refs.get(claim.prior_id)
        if not prior:
            return unknown(gaps.get(claim.prior_id, "missing_comparison"))
        pct, reason = _change(ref, prior)
        if pct is None:
            return unknown(reason or "unknown_change")
        expected = pct
    matches = isclose(expected, claim.value, rel_tol=0, abs_tol=0.005)
    return ClaimCheck(
        claim=claim,
        expected=expected,
        matched=matches,
        reason=None if matches else "value_mismatch",
    )


def build_evidence(
    client: OneFinanceClient,
    symbol: str,
    as_of: str,
    claims: list[dict[str, Any]] | None,
    no_cache: bool,
    prospectus: bool = False,
) -> SnapshotEvidence:
    if not as_of:
        raise InvalidArgumentError("Use a date for as_of.")
    start, session = daily_window(as_of, 10)
    cutoff = datetime.combine(session, time(16), _ET)
    try:
        submitted = TypeAdapter(list[Claim]).validate_python(claims if claims is not None else [])
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Each claim needs symbol, evidence_id and finite value."
        ) from exc
    identity = client.get_identity([symbol], no_cache=no_cache)
    listing = identity.rows[0]
    issues = list(listing.warnings)
    issues.extend(f"identity.{key}:{code}" for key, code in listing.errors.items())
    if listing.symbol != symbol:
        issues.append("symbol_mismatch")
        listing = listing.model_copy(update={"cik": None})
    if not listing.cik or not listing.exchange or not listing.currency:
        issues.append("unresolved_identity")
    observations = []
    try:
        bars = client.get_price_history(symbol, start, session, no_cache=no_cache)
        latest = max(
            (b for b in bars if b.date <= session and b.symbol == symbol),
            key=lambda b: b.date,
            default=None,
        )
        if any(b.date > session or b.symbol != symbol for b in bars):
            issues.append("unexpected_bar")
        if latest:
            flags = []
            if latest.close <= 0 or not latest.low <= latest.close <= latest.high:
                flags.append("invalid_close")
            if sum(b.date == latest.date and b.symbol == symbol for b in bars) > 1:
                flags.append("duplicate_close")
            if latest.date != session:
                flags.append("stale_close")
            if not price_bar_is_settled(latest):
                flags.append("unsettled_close")
            observations.append(
                Observation(
                    evidence_id=f"{symbol}.close.{latest.date}",
                    metric="close",
                    basis="session_close",
                    effective_date=latest.date,
                    available_at=datetime.combine(latest.date, time(16), _ET),
                    fetched_at=latest.fetched_at,
                    source=latest.source,
                    currency=listing.currency,
                    value=latest.close,
                    split_adjusted=latest.split_adjusted,
                    issues=flags,
                )
            )
        else:
            issues.append("missing_close")
    except FinanceError as exc:
        issues.append(f"price:{exc.effective_code}")
    quarter_ids: set[str] = set()
    reviews: dict[str, ProspectusCoverage] = {}
    with reuse_statement_documents():
        supplements = (
            _prospectus_flows(client, listing, cutoff, no_cache, issues, reviews)
            if prospectus
            else {}
        )
        for statement, fields in _FIELDS.items():
            extra = supplements.get(statement, [])
            periods = [("discrete", "quarterly"), ("annual", "annual")]
            if any(r.period_kind == "ytd" for r in extra):
                periods.append(("ytd", "ytd"))
            for period, kind in periods:
                label = f"{statement}.{kind}"
                selected = {r.fiscal_date: r for r in extra if r.period_kind == kind}
                try:
                    periodic = client.get_financials(
                        symbol,
                        statement,
                        period,
                        provider="edgar",
                        as_of=session,
                        no_cache=no_cache,
                    )
                except FinanceError as exc:
                    prefix = "periodic." if extra else ""
                    issues.append(f"{prefix}{label}:{exc.effective_code}")
                    if not selected:
                        continue
                else:
                    # A periodic filing supersedes the whole row, never individual cells.
                    selected.update((r.fiscal_date, r) for r in periodic if r.period_kind == kind)
                if kind == "quarterly" and extra:
                    review = reviews.get(statement)
                    if review and selected:
                        latest_statement = selected[max(selected)]
                        if (
                            latest_statement.fiscal_date >= review.latest_cumulative_end
                            and not latest_statement.prospectus_coverage
                        ):
                            del reviews[statement]
                    # An older explicit quarter outside the display window is not missing.
                    quarter_ids.update(
                        f"{symbol}.{field}.quarterly.{r.fiscal_date}"
                        for r in selected.values()
                        for field in fields
                        if field in r.citations and getattr(r, field, None) is not None
                    )
                recent = sorted(
                    (r for r in selected.values() if isinstance(r, (IncomeStatement, CashFlow))),
                    key=lambda r: r.fiscal_date,
                    reverse=True,
                )[:2]
                if kind != "ytd" and len(recent) < 2:
                    issues.append(f"{label}:insufficient_history")
                if (
                    kind != "ytd"
                    and len(recent) == 2
                    and recent[0].fiscal_start != recent[1].fiscal_date + timedelta(days=1)
                ):
                    issues.append(f"{label}:nonconsecutive_periods")
                for row in recent:
                    for metric in fields:
                        ref = row.citations.get(metric)
                        v = getattr(row, metric, None)
                        if v is None or ref is None:
                            issues.append(f"{label}.{row.fiscal_date}:{metric}_missing")
                            continue
                        obs = _fiscal_observation(row, metric, v, ref, listing, cutoff)
                        if (
                            "future_input" in obs.issues
                            or "conflicting_cik" in obs.issues
                            or "issuer_or_source_mismatch" in obs.issues
                        ):
                            issues.append(f"{obs.evidence_id}:{','.join(obs.issues)}")
                            continue
                        observations.append(obs)
    refs = {o.evidence_id: o for o in observations}
    gaps = {}
    for o in observations:
        if o.basis == "ytd":
            quarter = o.evidence_id.replace(".ytd.", ".quarterly.")
            if quarter not in quarter_ids and (reason := _missing_half(o)):
                gaps[quarter] = reason
                issues.append(f"{quarter}:{reason}")
    fetched = [o.fetched_at for o in observations]
    if identity.fetched_at:
        fetched.append(identity.fetched_at)
    return SnapshotEvidence(
        fetched_at=min(fetched, default=None),
        session=session,
        cutoff=cutoff,
        listing=listing,
        observations=observations,
        prospectus_coverage=reviews,
        issues=sorted(set(issues)),
        sources=sorted(set(identity.sources) | {o.source for o in observations}),
        checks=[check_claim(c, listing, cutoff, refs, gaps) for c in submitted],
    )
