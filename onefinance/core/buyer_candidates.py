"""Buyer candidates: disclosed peers and adjacent companies (R097).

Candidates (caller-declared disclosed peers / adjacent companies,
optionally plus provider-suggested peers) are scored on three
separate components, each with its evidence and formula stated:
sector fit (provider sector/industry taxonomy plus caller segment
overlap evidence), balance-sheet capacity (cash plus leverage
headroom at a caller-set maximum leverage, against a stated deal
size assumption), and verified prior acquisitions (caller records
with sources, plus the candidate's own cited deal filings from
R095). A component with missing inputs is null, never zero: no
verified acquisition record found means unverified, not none. The
composite renormalises caller weights over present components and
discloses completeness. The ranking is a screening aid with
reasons and missing factors; it never concludes that a candidate
should or will acquire the target.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import BalanceSheet, CashFlow, FinanceModel, IncomeStatement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type CandidateSource = Literal["disclosed_peer", "adjacent", "caller", "provider_peer"]


class PriorAcquisitionInput(FinanceModel):
    target_name: Label
    announced_date: date | None = None
    status: Literal["closed", "announced", "terminated", "unknown"] = "unknown"
    source: Label  # where the record is verified


class CandidateInput(FinanceModel):
    symbol: Label
    source: CandidateSource = "caller"
    source_detail: str | None = None  # e.g. filing peer group, comps set
    segment_overlap: str | None = None  # caller evidence of segment overlap
    prior_acquisitions: list[PriorAcquisitionInput] = Field(default_factory=list)


class DealSizeInput(FinanceModel):
    equity_value: float = Field(gt=0)
    currency: str = "USD"
    source: Label


class WeightsInput(FinanceModel):
    sector_fit: float = Field(default=0.4, ge=0)
    capacity: float = Field(default=0.4, ge=0)
    prior_acquisitions: float = Field(default=0.2, ge=0)


class BuyerInputs(FinanceModel):
    candidates: list[CandidateInput] = Field(default_factory=list, max_length=30)
    include_disclosed_peers: bool = True  # provider-suggested peers, if served
    deal_size: DealSizeInput | None = None
    weights: WeightsInput = Field(default_factory=WeightsInput)
    max_leverage: float = Field(default=4.0, gt=0, le=10)  # x EBITDA headroom cap
    prior_lookback_years: int = Field(default=10, ge=1, le=30)
    max_documents: int = Field(default=8, ge=0, le=40)  # per candidate, R095 bound
    include_provider: bool = True


class ComponentScore(FinanceModel):
    score: float | None  # 0-100, null when inputs are missing (never 0-filled)
    formula: str
    reasons: list[str]
    missing_factors: list[str]


class AcquisitionRecord(FinanceModel):
    target_name: str | None
    announced_date: date | None
    closed_date: date | None
    status: str
    source: str
    accession: str | None = None


class CandidateRow(FinanceModel):
    symbol: str
    name: str | None
    source: CandidateSource
    source_detail: str | None
    sector: str | None
    industry: str | None
    market_cap: float | None
    sector_fit: ComponentScore
    capacity: ComponentScore
    capacity_dollars: float | None
    capacity_coverage: float | None  # capacity_dollars / deal size
    prior_acquisitions: ComponentScore
    acquisition_records: list[AcquisitionRecord]
    composite_score: float | None
    completeness: float  # fraction of total weight present, 0-1
    rank: int | None
    reasons: list[str]
    missing_factors: list[str]
    errors: dict[str, str]


class TargetProfile(FinanceModel):
    symbol: str
    name: str | None
    sector: str | None
    industry: str | None
    market_cap: float | None
    deal_size: float | None
    deal_size_basis: str
    deal_size_source: str | None


class Coverage(FinanceModel):
    candidates_supplied: int
    candidates_ranked: int
    disclosed_peers_found: int
    disclosed_peers_error: str | None
    provider_calls: int
    weights_used: dict[str, float]  # normalised
    max_leverage: float
    notes: list[str]


class BuyerCandidates(FinanceModel):
    symbol: str
    status: Status
    target: TargetProfile
    candidates: list[CandidateRow]  # ranked first, unranked last
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted(
                {r.source for r in self.candidates if r.source == "provider_peer"}
                | ({"edgar"} if any(r.acquisition_records for r in self.candidates) else set())
            ),
            rows=len(self.candidates),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


class _Fetcher:
    def __init__(self, client: OneFinanceClient, include: bool, no_cache: bool) -> None:
        self.client = client
        self.include = include
        self.no_cache = no_cache
        self.calls = 0
        self.fetched_at: datetime | None = None

    def _stamp(self, when: datetime | None) -> None:
        if when and (self.fetched_at is None or when > self.fetched_at):
            self.fetched_at = when

    def info(self, symbol: str) -> Any:
        self.calls += 1
        info = self.client.get_info(symbol, no_cache=self.no_cache)
        self._stamp(info.fetched_at)
        return info

    def statements(self, symbol: str, statement: str, period: str) -> list[Any]:
        self.calls += 1
        rows = self.client.get_financials(symbol, statement, period, no_cache=self.no_cache)
        for row in rows:
            self._stamp(row.fetched_at)
        return rows


def _sector_fit(target: TargetProfile, cand: CandidateInput, info: Any) -> ComponentScore:
    formula = (
        "same industry 100, same sector 60, different sector 20; "
        "caller segment-overlap evidence raises a different-sector "
        "candidate to 50"
    )
    if info is None or not info.sector or not target.sector:
        return ComponentScore(
            score=None,
            formula=formula,
            reasons=[],
            missing_factors=["sector/industry taxonomy unavailable for target or candidate"],
        )
    reasons = [
        f"target {target.sector} / {target.industry or 'industry unknown'} vs "
        f"candidate {info.sector} / {info.industry or 'industry unknown'} "
        f"(taxonomy source {info.source})"
    ]
    if target.industry and info.industry and info.industry == target.industry:
        score = 100.0
        reasons.append("same industry")
    elif info.sector == target.sector:
        score = 60.0
        reasons.append("same sector, different industry")
    else:
        score = 20.0
        reasons.append("different sector")
        if cand.segment_overlap:
            score = 50.0
            reasons.append(f"caller segment-overlap evidence: {cand.segment_overlap}")
    if cand.segment_overlap and score >= 60:
        reasons.append(f"caller segment-overlap evidence: {cand.segment_overlap}")
    return ComponentScore(score=score, formula=formula, reasons=reasons, missing_factors=[])


def _ebitda(fetch: _Fetcher, symbol: str, errors: dict[str, str]) -> tuple[float | None, str]:
    try:
        rows = fetch.statements(symbol, "income", "ltm")
    except FinanceError as exc:
        errors["ltm_income"] = exc.effective_code
        return None, "LTM income unavailable"
    income = next((r for r in rows if isinstance(r, IncomeStatement)), None)
    if income is None:
        return None, "no LTM income row"
    if income.ebitda is not None:
        return income.ebitda, f"LTM EBITDA as reported to {income.fiscal_date}"
    try:
        cf_rows = fetch.statements(symbol, "cashflow", "ltm")
    except FinanceError as exc:
        errors["ltm_cashflow"] = exc.effective_code
        return None, "LTM cash flow unavailable for depreciation & amortisation"
    cash = next((r for r in cf_rows if isinstance(r, CashFlow)), None)
    dna = cash.depreciation_and_amortization if cash else None
    if (
        dna is None
        and cash
        and cash.depreciation is not None
        and cash.intangible_amortization is not None
    ):
        dna = cash.depreciation + cash.intangible_amortization
    dna_basis = ""
    if dna is None or cash is None or cash.fiscal_date != income.fiscal_date:
        try:
            annual_rows = fetch.statements(symbol, "cashflow", "annual")
        except FinanceError as exc:
            errors["annual_cashflow"] = exc.effective_code
            annual_rows = []
        annual = next((r for r in annual_rows if isinstance(r, CashFlow)), None)
        dna = annual.depreciation_and_amortization if annual else None
        if dna is None:
            return None, "depreciation & amortisation unavailable (LTM and annual)"
        dna_basis = f" with annual D&A to {annual.fiscal_date if annual else '?'} (mixed periods)"
    if income.operating_income is not None:
        return (
            income.operating_income + dna,
            f"operating income + depreciation & amortisation, "
            f"LTM to {income.fiscal_date}{dna_basis}",
        )
    if income.pretax_income is not None and income.interest_expense is not None:
        return (
            income.pretax_income + income.interest_expense + dna,
            f"pretax + interest + depreciation & amortisation, "
            f"LTM to {income.fiscal_date}{dna_basis}",
        )
    return None, "operating income and pretax/interest untagged"


def _capacity(
    fetch: _Fetcher,
    symbol: str,
    deal_size: float | None,
    max_leverage: float,
    market_cap: float | None,
    errors: dict[str, str],
) -> tuple[ComponentScore, float | None, float | None]:
    formula = (
        "capacity = cash + short-term investments + max(0, "
        f"{max_leverage}x EBITDA - net debt); score = min(100, 50 x "
        "capacity / deal size)"
    )
    missing: list[str] = []
    if deal_size is None:
        missing.append("deal size assumption unavailable")
    balance: BalanceSheet | None = None
    for period in ("quarterly", "ltm"):
        try:
            rows = fetch.statements(symbol, "balance", period)
        except FinanceError as exc:
            errors[f"balance_{period}"] = exc.effective_code
            continue
        balance = next((r for r in rows if isinstance(r, BalanceSheet)), None)
        if balance is not None:
            break
    cash_available = debt = net_debt = None
    debt_basis = ""
    if balance is None:
        missing.append("balance sheet unavailable")
    else:
        if balance.cash_and_equivalents is not None:
            cash_available = balance.cash_and_equivalents + (balance.short_term_investments or 0.0)
        else:
            missing.append("cash and equivalents not tagged")
        if balance.net_debt is not None:
            net_debt, debt_basis = balance.net_debt, "net debt as filed"
        elif balance.total_debt is not None and cash_available is not None:
            debt, debt_basis = balance.total_debt, "total debt"
            net_debt = debt - cash_available
        elif balance.long_term_debt is not None and cash_available is not None:
            debt = balance.long_term_debt
            debt_basis = "long-term debt incl. current maturities (no total debt tagged)"
            net_debt = debt - cash_available
        elif balance.noncurrent_debt is not None and cash_available is not None:
            debt = balance.noncurrent_debt
            debt_basis = "noncurrent debt only (current maturities untagged; net debt understated)"
            net_debt = debt - cash_available
        elif (
            balance.long_term_debt_and_leases_incl_current is not None
            and cash_available is not None
        ):
            debt = balance.long_term_debt_and_leases_incl_current
            debt_basis = "long-term debt and leases incl. current (lease-inclusive)"
            net_debt = debt - cash_available
        else:
            missing.append("debt not tagged (total, long-term or noncurrent)")
    ebitda, ebitda_basis = _ebitda(fetch, symbol, errors)
    if ebitda is None:
        missing.append(f"EBITDA unavailable: {ebitda_basis}")
    elif ebitda <= 0:
        missing.append("EBITDA nonpositive; leverage headroom not meaningful")
        ebitda = None
    if missing or cash_available is None or net_debt is None or ebitda is None or deal_size is None:
        return (
            ComponentScore(score=None, formula=formula, reasons=[], missing_factors=missing),
            None,
            None,
        )
    headroom = max(0.0, max_leverage * ebitda - net_debt)
    capacity = cash_available + headroom
    coverage = capacity / deal_size
    reasons = [
        f"cash available {cash_available:,.0f} + leverage headroom {headroom:,.0f} "
        f"({max_leverage}x EBITDA {ebitda:,.0f} [{ebitda_basis}] - net debt "
        f"{net_debt:,.0f} [{debt_basis}, balance {balance.fiscal_date if balance else '?'}]) "
        f"= capacity {capacity:,.0f}, {coverage:.2f}x deal size {deal_size:,.0f}"
    ]
    if market_cap:
        reasons.append(f"market cap {market_cap:,.0f} is {market_cap / deal_size:.1f}x deal size")
    return (
        ComponentScore(
            score=min(100.0, 50.0 * coverage),
            formula=formula,
            reasons=reasons,
            missing_factors=[],
        ),
        capacity,
        coverage,
    )


def _prior_acquisitions(
    fetch: _Fetcher,
    cand: CandidateInput,
    lookback_years: int,
    max_documents: int,
    errors: dict[str, str],
) -> tuple[ComponentScore, list[AcquisitionRecord]]:
    formula = (
        "verified records only: min(100, 40 + 20 per additional closed "
        "deal + 10 per announced/pending deal); no record found is "
        "unverified (null), never zero"
    )
    records = [
        AcquisitionRecord(
            target_name=r.target_name,
            announced_date=r.announced_date,
            closed_date=None,
            status=r.status,
            source=r.source,
        )
        for r in cand.prior_acquisitions
    ]
    searched = False
    if fetch.include and max_documents > 0:
        fetch.calls += 1
        try:
            events = fetch.client.get_public_deal_events(
                cand.symbol,
                since=(date.today() - timedelta(days=365 * lookback_years)).isoformat(),
                max_documents=max_documents,
                no_cache=fetch.no_cache,
            )
            searched = True
            fetch._stamp(events.fetched_at)
            for deal in events.deals:
                buyer = (deal.buyer or "").lower()
                if "registrant" not in buyer:
                    continue  # candidate was the target, not the buyer
                if deal.status not in ("closed", "pending"):
                    continue
                accession = next(
                    (s.accession for s in deal.steps if s.kind in ("closed", "announced")),
                    None,
                )
                records.append(
                    AcquisitionRecord(
                        target_name=deal.counterparty,
                        announced_date=deal.announced_date,
                        closed_date=deal.closed_date,
                        status=deal.status,
                        source="edgar deal filings (R095)",
                        accession=accession,
                    )
                )
        except FinanceError as exc:
            errors["prior_acquisitions"] = exc.effective_code
    deduped: list[AcquisitionRecord] = []
    for record in records:
        name = (record.target_name or "").lower()
        if any(
            name
            and (
                name in (kept.target_name or "").lower() or (kept.target_name or "").lower() in name
            )
            for kept in deduped
        ):
            continue  # same deal from caller and filings counts once
        deduped.append(record)
    records = deduped
    if not records:
        reason = (
            "no verified prior acquisitions found in the searched filings; "
            "unverified is not evidence of none"
            if searched
            else "prior acquisitions not searched and none caller-supplied; unverified"
        )
        return (
            ComponentScore(
                score=None,
                formula=formula,
                reasons=[reason],
                missing_factors=["verified prior acquisition record"],
            ),
            records,
        )
    closed = sum(1 for r in records if r.status == "closed")
    pending = sum(1 for r in records if r.status in ("announced", "pending"))
    score = min(100.0, 40.0 + 20.0 * max(0, closed - 1) + 10.0 * pending)
    if closed == 0 and pending == 0:
        score = 40.0
    reasons = [f"{closed} verified closed and {pending} announced/pending acquisition(s) as buyer"]
    if pending and searched:
        reasons.append(
            "pending status is per the bounded filing search; a "
            "termination filing outside the bound would not show"
        )
    reasons += [
        f"{r.target_name or 'unnamed target'} ({r.status}"
        + (f", announced {r.announced_date}" if r.announced_date else "")
        + f", source {r.source})"
        for r in records[:5]
    ]
    return (
        ComponentScore(score=score, formula=formula, reasons=reasons, missing_factors=[]),
        records,
    )


def build_buyer_candidates(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> BuyerCandidates:
    symbol = normalize_symbol(symbol)
    try:
        parsed = BuyerInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    weight_total = (
        parsed.weights.sector_fit + parsed.weights.capacity + parsed.weights.prior_acquisitions
    )
    if weight_total <= 0:
        raise InvalidArgumentError("At least one component weight must be positive.")
    weights = {
        "sector_fit": parsed.weights.sector_fit / weight_total,
        "capacity": parsed.weights.capacity / weight_total,
        "prior_acquisitions": parsed.weights.prior_acquisitions / weight_total,
    }
    fetch = _Fetcher(client, parsed.include_provider, no_cache)
    errors: dict[str, str] = {}
    notes: list[str] = []

    target_info = None
    if parsed.include_provider:
        try:
            target_info = fetch.info(symbol)
        except FinanceError as exc:
            errors["target_info"] = exc.effective_code
    deal_size = deal_size_source = None
    deal_size_basis = "unavailable"
    if parsed.deal_size is not None:
        deal_size = parsed.deal_size.equity_value
        deal_size_source = parsed.deal_size.source
        deal_size_basis = "caller-stated deal equity value assumption"
    elif parsed.include_provider:
        fetch.calls += 1
        try:
            ev = client.get_enterprise_value(symbol, no_cache=no_cache)
            fetch._stamp(ev.fetched_at)
            if ev.equity_value:
                deal_size = ev.equity_value
                deal_size_source = ev.equity_source
                deal_size_basis = (
                    "target current equity value as the deal-size assumption "
                    "(no premium or assumed debt included)"
                )
        except FinanceError as exc:
            errors["target_equity_value"] = exc.effective_code
    target = TargetProfile(
        symbol=symbol,
        name=target_info.name if target_info else None,
        sector=target_info.sector if target_info else None,
        industry=target_info.industry if target_info else None,
        market_cap=target_info.market_cap if target_info else None,
        deal_size=deal_size,
        deal_size_basis=deal_size_basis,
        deal_size_source=deal_size_source,
    )

    candidates = list(parsed.candidates)
    peers_found = 0
    peers_error: str | None = None
    if parsed.include_disclosed_peers and parsed.include_provider:
        fetch.calls += 1
        try:
            peers = client.get_peers(symbol, no_cache=no_cache)
            known = {normalize_symbol(c.symbol) for c in candidates} | {symbol}
            for peer in peers:
                fetch._stamp(peer.fetched_at)
                if peer.symbol not in known:
                    candidates.append(
                        CandidateInput(
                            symbol=peer.symbol,
                            source="provider_peer",
                            source_detail=f"provider-suggested peer ({peer.source})",
                        )
                    )
                    known.add(peer.symbol)
                    peers_found += 1
        except FinanceError as exc:
            peers_error = exc.effective_code
            notes.append(
                "provider-suggested peers unavailable "
                f"({peers_error}); disclosed peers must be caller-supplied "
                "from a filing peer group or comps set"
            )
    if not candidates:
        raise InvalidArgumentError(
            "Supply candidates in inputs.candidates (disclosed peers or "
            "adjacent companies); no provider peers were available."
        )

    rows: list[CandidateRow] = []
    for cand in candidates:
        cand_symbol = normalize_symbol(cand.symbol)
        row_errors: dict[str, str] = {}
        info = None
        if parsed.include_provider:
            try:
                info = fetch.info(cand_symbol)
            except FinanceError as exc:
                row_errors["info"] = exc.effective_code
        sector_fit = _sector_fit(target, cand, info)
        if parsed.include_provider:
            capacity, capacity_dollars, coverage = _capacity(
                fetch,
                cand_symbol,
                deal_size,
                parsed.max_leverage,
                info.market_cap if info else None,
                row_errors,
            )
        else:
            capacity = ComponentScore(
                score=None,
                formula="capacity needs balance sheet and EBITDA",
                reasons=[],
                missing_factors=["provider data disabled (include_provider is false)"],
            )
            capacity_dollars = coverage = None
        prior, records = _prior_acquisitions(
            fetch, cand, parsed.prior_lookback_years, parsed.max_documents, row_errors
        )
        components = {
            "sector_fit": sector_fit,
            "capacity": capacity,
            "prior_acquisitions": prior,
        }
        present = {k: c.score for k, c in components.items() if c.score is not None}
        completeness = sum(weights[k] for k in present)
        composite = (
            sum(weights[k] * score for k, score in present.items()) / completeness
            if present and completeness > 0
            else None
        )
        reasons = [r for c in components.values() for r in c.reasons]
        missing = [m for c in components.values() for m in c.missing_factors]
        if cand.source_detail:
            reasons.insert(0, f"candidate source: {cand.source} — {cand.source_detail}")
        rows.append(
            CandidateRow(
                symbol=cand_symbol,
                name=info.name if info else None,
                source=cand.source,
                source_detail=cand.source_detail,
                sector=info.sector if info else None,
                industry=info.industry if info else None,
                market_cap=info.market_cap if info else None,
                sector_fit=sector_fit,
                capacity=capacity,
                capacity_dollars=capacity_dollars,
                capacity_coverage=coverage,
                prior_acquisitions=prior,
                acquisition_records=records,
                composite_score=composite,
                completeness=completeness,
                rank=None,
                reasons=reasons,
                missing_factors=missing,
                errors=row_errors,
            )
        )
    ranked = sorted(
        (r for r in rows if r.composite_score is not None),
        key=lambda r: (-(r.composite_score or 0), -r.completeness, r.symbol),
    )
    ranked = [row.model_copy(update={"rank": i}) for i, row in enumerate(ranked, start=1)]
    ordered = ranked + [r for r in rows if r.composite_score is None]
    status: Status = (
        "ok"
        if ranked and all(r.completeness == 1 for r in ranked) and not errors
        else "partial"
        if ranked
        else "unavailable"
    )
    return BuyerCandidates(
        symbol=symbol,
        status=status,
        target=target,
        candidates=ordered,
        coverage=Coverage(
            candidates_supplied=len(parsed.candidates),
            candidates_ranked=len(ranked),
            disclosed_peers_found=peers_found,
            disclosed_peers_error=peers_error,
            provider_calls=fetch.calls,
            weights_used=weights,
            max_leverage=parsed.max_leverage,
            notes=notes + ([] if parsed.include_provider else ["include_provider is false"]),
        ),
        limitations=[
            "ranking is a screening aid from stated formulas and "
            "weights; it does not conclude that any candidate should "
            "or will acquire the target",
            "capacity is formula headroom (cash plus leverage room "
            "at the stated maximum leverage), not a financing "
            "commitment; ratings, covenants, antitrust and board "
            "intent are missing factors unless caller-supplied",
            "sector/industry taxonomy is provider-defined and may "
            "differ from filing segment disclosure",
            "prior-acquisition search is bounded by lookback and "
            "max_documents; no record found is unverified, not none",
        ],
        errors=errors,
        fetched_at=fetch.fetched_at,
    )
