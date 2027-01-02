"""Funding and investor history from authorized round-level rows (R100).

No funding database is connected and none is scraped: rounds are
caller-authorized rows only, each with a required ``source`` and
``license`` (a row missing either is rejected, so an unlicensed
Crunchbase-style source cannot be passed off as data). Investor and
recipient roles, round type and funding terms are preserved verbatim;
a normalized role category rides alongside, never replacing the
caller's wording. Unknown amounts, valuations and terms stay null,
never zero-filled, and a valuation without a stated pre/post-money
basis is flagged, not assumed.

Deduplication is explicit. Rows sharing a dedup key — the caller's
``dedup_key`` when supplied, else normalized recipient identity plus
round date plus normalized round type — merge into one round:
investors union by normalized name, sources accumulate, and any
conflicting amount, valuation, investor role or term value is listed
side by side with the merged value null. Conflicts are never averaged
or silently resolved. Cumulative raised sums only complete,
non-conflicting amounts per currency, with the missing/conflicting
counts stated.

Parent links come from recipient parent fields and caller entity
rows; an entity with more than one distinct parent is a disclosed
conflict, and chains stop at cycles with the cycle flagged.

Coverage gaps are reported, not hidden: rows supplied vs deduplicated
rounds, the caller's declared universe when supplied (coverage ratio
only then), and the share of rounds missing amount, valuation,
investors or terms.

SEC Form D is an optional filing-sourced supplement: for
caller-supplied CIKs, EDGAR ``D``/``D/A`` filings are listed with
accession and date. A Form D is a Regulation D exemption notice for
an offering, not a funding round — amounts are not parsed from it
and it never merges into the round timeline. No investment
conclusion is made.
"""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Amount = Annotated[float, Field(allow_inf_nan=False)]
Currency = Annotated[str, Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")]

_ROLE_CATEGORIES = (
    ("lead", ("lead", "co-lead", "colead", "lead investor")),
    ("angel", ("angel",)),
    ("strategic", ("strategic", "corporate", "cvc")),
    ("participant", ("participant", "participating", "follow-on", "existing")),
)


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _role_category(role: str | None) -> str:
    if not role:
        return "unknown"
    lowered = role.strip().lower()
    for category, needles in _ROLE_CATEGORIES:
        if any(needle in lowered for needle in needles):
            return category
    return "other"


class InvestorInput(FinanceModel):
    name: str = Field(min_length=1)
    entity_id: str | None = None
    role: str | None = None  # preserved verbatim
    amount: Amount | None = Field(default=None, gt=0)
    currency: Currency | None = None


class RecipientInput(FinanceModel):
    name: str = Field(min_length=1)
    entity_id: str | None = None
    cik: str | None = None
    role: str | None = None  # preserved verbatim, e.g. issuer/subsidiary/spv
    parent_name: str | None = None
    parent_entity_id: str | None = None


class FundingRoundInput(FinanceModel):
    recipient: RecipientInput
    round_date: date | None = None
    date_basis: Literal["announced", "closed", "filed", "unknown"] = "unknown"
    round_type: str | None = None  # preserved verbatim, e.g. "Series A"
    amount: Amount | None = Field(default=None, gt=0)
    currency: Currency | None = None
    valuation_amount: Amount | None = Field(default=None, gt=0)
    valuation_basis: Literal["pre_money", "post_money", "unknown"] = "unknown"
    valuation_currency: Currency | None = None
    investors: list[InvestorInput] = []
    terms: dict[str, Any] = {}  # caller fields preserved verbatim
    dedup_key: str | None = None
    external_id: str | None = None
    source: str = Field(min_length=1)
    license: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> FundingRoundInput:
        if self.amount is not None and self.currency is None:
            raise ValueError("currency is required when amount is supplied")
        if self.valuation_amount is not None and self.valuation_currency is None:
            raise ValueError("valuation_currency is required when valuation_amount is supplied")
        if len(self.investors) > 200:
            raise ValueError("at most 200 investors per round")
        return self


class EntityLinkInput(FinanceModel):
    name: str = Field(min_length=1)
    entity_id: str | None = None
    parent_name: str = Field(min_length=1)
    parent_entity_id: str | None = None
    relation: str | None = None  # preserved verbatim
    source: str = Field(min_length=1)
    license: str = Field(min_length=1)


class FundingHistoryInputs(FinanceModel):
    rounds: list[FundingRoundInput] = Field(min_length=1)
    entities: list[EntityLinkInput] = []
    declared_round_count: int | None = Field(default=None, ge=0)
    declared_recipient_count: int | None = Field(default=None, ge=0)
    coverage_note: str | None = None
    form_d_ciks: list[str] = []
    as_of: date | None = None  # rounds after this date excluded and counted
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> FundingHistoryInputs:
        if len(self.rounds) > 500:
            raise ValueError("at most 500 round rows")
        if len(self.entities) > 500:
            raise ValueError("at most 500 entity rows")
        if len(self.form_d_ciks) > 20:
            raise ValueError("at most 20 Form D CIKs")
        for cik in self.form_d_ciks:
            digits = cik.strip().upper().removeprefix("CIK")
            if not digits.isdigit() or not int(digits):
                raise ValueError(f"invalid CIK: {cik!r}")
        return self


class InvestorRow(FinanceModel):
    name: str
    entity_id: str | None
    role: str | None  # verbatim; null when sources conflict or unsupplied
    role_values: list[str]
    role_category: str
    amount: float | None
    currency: str | None


class FundingConflict(FinanceModel):
    field: str
    values: list[str]  # side by side, never averaged or resolved


class FundingRound(FinanceModel):
    dedup_key: str
    recipient_name: str
    recipient_entity_id: str | None
    recipient_cik: str | None
    recipient_role: str | None
    parent_chain: list[str]
    round_date: date | None
    date_basis: str
    round_type: str | None
    amount: float | None  # null when missing or conflicting
    amount_values: list[float]
    currency: str | None
    valuation_amount: float | None
    valuation_values: list[float]
    valuation_basis: str
    valuation_currency: str | None
    investors: list[InvestorRow]
    terms: dict[str, Any]  # verbatim; conflicting keys removed, see conflicts
    sources: list[str]
    licenses: list[str]
    external_ids: list[str]
    row_count: int
    conflicts: list[FundingConflict]


class CurrencyTotal(FinanceModel):
    currency: str
    total: float
    rounds_included: int
    rounds_missing_or_conflicting: int


class RecipientSummary(FinanceModel):
    recipient_name: str
    recipient_entity_id: str | None
    parent_chain: list[str]
    rounds: int
    first_round_date: date | None
    last_round_date: date | None
    cumulative_raised: list[CurrencyTotal]
    unique_investors: int


class InvestorHistory(FinanceModel):
    name: str
    entity_id: str | None
    roles: list[str]
    role_categories: list[str]
    recipients: list[str]
    rounds: int
    participation_totals: list[CurrencyTotal]


class ParentLink(FinanceModel):
    entity_name: str
    entity_id: str | None
    parent_name: str
    parent_entity_id: str | None
    relation: str | None
    sources: list[str]


class FormDFiling(FinanceModel):
    cik: str
    filing_date: date
    form_type: str
    accession: str | None
    url: str | None
    note: str


class FundingCoverage(FinanceModel):
    rows_supplied: int
    rounds_deduplicated: int
    duplicate_rows_merged: int
    rounds_excluded_after_as_of: int
    declared_round_count: int | None
    declared_recipient_count: int | None
    recipients_observed: int
    round_coverage_ratio: float | None  # only vs a caller-declared universe
    missing_amount_rounds: int
    missing_valuation_rounds: int
    missing_investor_rounds: int
    missing_terms_rounds: int
    missing_date_rounds: int
    conflicting_rounds: int
    coverage_note: str | None
    gaps: list[str]


class FundingHistoryReport(FinanceModel):
    status: Literal["ok", "partial"]
    as_of: date | None
    rounds: list[FundingRound]
    recipients: list[RecipientSummary]
    investors: list[InvestorHistory]
    parent_links: list[ParentLink]
    parent_conflicts: list[FundingConflict]
    form_d_filings: list[FormDFiling]
    form_d_errors: list[str]
    coverage: FundingCoverage
    illustrative: bool
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        sources = sorted({s for r in self.rounds for s in r.sources})
        return dict(
            sources=sources,
            rows=len(self.rounds),
            partial=self.status != "ok",
        )


def _dedup_key(row: FundingRoundInput) -> str:
    if row.dedup_key:
        return f"caller:{row.dedup_key}"
    recipient = row.recipient.entity_id or _norm_name(row.recipient.name)
    when = row.round_date.isoformat() if row.round_date else "undated"
    kind = _norm_name(row.round_type) if row.round_type else "untyped"
    return f"{recipient}|{when}|{kind}"


def _distinct(values: list[Any]) -> list[Any]:
    out: list[Any] = []
    for value in values:
        if value is not None and value not in out:
            out.append(value)
    return out


def _merge_group(key: str, rows: list[FundingRoundInput]) -> FundingRound:
    conflicts: list[FundingConflict] = []

    def merged(field: str, values: list[Any]) -> Any:
        distinct = _distinct(values)
        if len(distinct) > 1:
            conflicts.append(FundingConflict(field=field, values=[str(v) for v in distinct]))
            return None
        return distinct[0] if distinct else None

    first = rows[0].recipient
    amount_values = sorted({r.amount for r in rows if r.amount is not None})
    currencies = _distinct([r.currency for r in rows if r.amount is not None])
    amount: float | None = None
    if len(amount_values) == 1 and len(currencies) == 1:
        amount = amount_values[0]
    elif len(amount_values) > 1 or len(currencies) > 1:
        conflicts.append(
            FundingConflict(
                field="amount",
                values=[f"{v:g} {c}" for v in amount_values for c in currencies],
            )
        )
    valuation_values = sorted({r.valuation_amount for r in rows if r.valuation_amount is not None})
    valuation_currencies = _distinct(
        [r.valuation_currency for r in rows if r.valuation_amount is not None]
    )
    valuation_bases = _distinct([r.valuation_basis for r in rows if r.valuation_amount is not None])
    valuation: float | None = None
    if len(valuation_values) == 1 and len(valuation_currencies) == 1:
        valuation = valuation_values[0]
    elif len(valuation_values) > 1 or len(valuation_currencies) > 1:
        conflicts.append(
            FundingConflict(
                field="valuation_amount",
                values=[f"{v:g} {c}" for v in valuation_values for c in valuation_currencies],
            )
        )
    if len(valuation_bases) > 1:
        conflicts.append(
            FundingConflict(field="valuation_basis", values=[str(b) for b in valuation_bases])
        )

    investor_groups: dict[str, list[InvestorInput]] = {}
    for row in rows:
        for investor in row.investors:
            ident = investor.entity_id or _norm_name(investor.name)
            investor_groups.setdefault(ident, []).append(investor)
    investors: list[InvestorRow] = []
    for group in investor_groups.values():
        roles = _distinct([i.role for i in group])
        amounts = sorted({i.amount for i in group if i.amount is not None})
        inv_currencies = _distinct([i.currency for i in group if i.amount is not None])
        inv_amount = amounts[0] if len(amounts) == 1 and len(inv_currencies) <= 1 else None
        if len(roles) > 1:
            conflicts.append(
                FundingConflict(
                    field=f"investor_role:{group[0].name}", values=[str(r) for r in roles]
                )
            )
        if len(amounts) > 1:
            conflicts.append(
                FundingConflict(
                    field=f"investor_amount:{group[0].name}",
                    values=[f"{v:g}" for v in amounts],
                )
            )
        role = roles[0] if len(roles) == 1 else None
        investors.append(
            InvestorRow(
                name=group[0].name,
                entity_id=_distinct([i.entity_id for i in group])[0]
                if _distinct([i.entity_id for i in group])
                else None,
                role=role,
                role_values=[str(r) for r in roles],
                role_category=_role_category(role),
                amount=inv_amount,
                currency=inv_currencies[0] if len(inv_currencies) == 1 else None,
            )
        )
    investors.sort(key=lambda i: _norm_name(i.name))

    terms: dict[str, Any] = {}
    term_keys = sorted({k for r in rows for k in r.terms})
    for term_key in term_keys:
        values = _distinct([r.terms.get(term_key) for r in rows if term_key in r.terms])
        if len(values) == 1:
            terms[term_key] = values[0]
        elif len(values) > 1:
            conflicts.append(
                FundingConflict(field=f"terms.{term_key}", values=[str(v) for v in values])
            )

    return FundingRound(
        dedup_key=key,
        recipient_name=first.name,
        recipient_entity_id=merged("recipient_entity_id", [r.recipient.entity_id for r in rows]),
        recipient_cik=merged("recipient_cik", [r.recipient.cik for r in rows]),
        recipient_role=merged("recipient_role", [r.recipient.role for r in rows]),
        parent_chain=[],
        round_date=merged("round_date", [r.round_date for r in rows]),
        date_basis=merged("date_basis", [r.date_basis for r in rows]) or "unknown",
        round_type=merged("round_type", [r.round_type for r in rows]),
        amount=amount,
        amount_values=amount_values,
        currency=currencies[0] if len(currencies) == 1 else None,
        valuation_amount=valuation,
        valuation_values=valuation_values,
        valuation_basis=valuation_bases[0] if len(valuation_bases) == 1 else "unknown",
        valuation_currency=valuation_currencies[0] if len(valuation_currencies) == 1 else None,
        investors=investors,
        terms=terms,
        sources=sorted({r.source for r in rows}),
        licenses=sorted({r.license for r in rows}),
        external_ids=sorted({r.external_id for r in rows if r.external_id}),
        row_count=len(rows),
        conflicts=conflicts,
    )


def _parent_map(
    inputs: FundingHistoryInputs,
) -> tuple[list[ParentLink], list[FundingConflict], dict[str, str]]:
    """Parent links, conflicts, and normalized-name -> parent name map."""
    raw: dict[str, list[tuple[str, str | None, str | None, str | None, str]]] = {}
    for row in inputs.rounds:
        recipient = row.recipient
        if recipient.parent_name:
            raw.setdefault(_norm_name(recipient.name), []).append(
                (
                    recipient.name,
                    recipient.entity_id,
                    recipient.parent_name,
                    recipient.parent_entity_id,
                    row.source,
                )
            )
    for entity in inputs.entities:
        raw.setdefault(_norm_name(entity.name), []).append(
            (
                entity.name,
                entity.entity_id,
                entity.parent_name,
                entity.parent_entity_id,
                entity.source,
            )
        )
    relations: dict[str, str | None] = {}
    for entity in inputs.entities:
        relations[_norm_name(entity.name)] = entity.relation

    links: list[ParentLink] = []
    conflicts: list[FundingConflict] = []
    parent_of: dict[str, str] = {}
    for norm, entries in sorted(raw.items()):
        parents = _distinct([e[2] for e in entries])
        if len(parents) > 1:
            conflicts.append(
                FundingConflict(field=f"parent:{entries[0][0]}", values=[str(p) for p in parents])
            )
            continue
        parent_of[norm] = parents[0]
        links.append(
            ParentLink(
                entity_name=entries[0][0],
                entity_id=_distinct([e[1] for e in entries])[0]
                if _distinct([e[1] for e in entries])
                else None,
                parent_name=parents[0],
                parent_entity_id=_distinct([e[3] for e in entries])[0]
                if _distinct([e[3] for e in entries])
                else None,
                relation=relations.get(norm),
                sources=sorted({e[4] for e in entries}),
            )
        )
    return links, conflicts, parent_of


def _chain(name: str, parent_of: dict[str, str]) -> tuple[list[str], bool]:
    chain: list[str] = []
    seen = {_norm_name(name)}
    current = name
    cycle = False
    while _norm_name(current) in parent_of:
        parent = parent_of[_norm_name(current)]
        if _norm_name(parent) in seen:
            cycle = True
            break
        chain.append(parent)
        seen.add(_norm_name(parent))
        current = parent
    return chain, cycle


def build_funding_history(
    client: OneFinanceClient,
    inputs: dict[str, Any] | None,
    *,
    no_cache: bool = False,
) -> FundingHistoryReport:
    if inputs is None:
        raise InvalidArgumentError(
            "funding-history requires caller inputs with authorized round rows "
            "(source/license required per row)."
        )
    try:
        parsed = FundingHistoryInputs.model_validate(inputs)
    except ValidationError as exc:
        raise InvalidArgumentError(
            f"Invalid funding-history inputs: {exc.errors()[0]['msg']}"
        ) from exc

    excluded = 0
    rows = parsed.rounds
    if parsed.as_of is not None:
        kept = [r for r in rows if r.round_date is None or r.round_date <= parsed.as_of]
        excluded = len(rows) - len(kept)
        rows = kept
        if not rows:
            raise InvalidArgumentError("No round rows on or before as_of.")

    groups: dict[str, list[FundingRoundInput]] = {}
    for row in rows:
        groups.setdefault(_dedup_key(row), []).append(row)
    rounds = [_merge_group(key, group) for key, group in groups.items()]

    links, parent_conflicts, parent_of = _parent_map(parsed)
    cycle_names: list[str] = []
    for round_ in rounds:
        chain, cycle = _chain(round_.recipient_name, parent_of)
        object.__setattr__(round_, "parent_chain", chain)
        if cycle and round_.recipient_name not in cycle_names:
            cycle_names.append(round_.recipient_name)
    rounds.sort(
        key=lambda r: (r.round_date is None, r.round_date or date.min, _norm_name(r.recipient_name))
    )

    recipients: list[RecipientSummary] = []
    by_recipient: dict[str, list[FundingRound]] = {}
    for round_ in rounds:
        ident = round_.recipient_entity_id or _norm_name(round_.recipient_name)
        by_recipient.setdefault(ident, []).append(round_)
    for group in by_recipient.values():
        totals: dict[str, CurrencyTotal] = {}
        missing_by_currency: dict[str, int] = {}
        for round_ in group:
            if round_.amount is not None and round_.currency:
                existing = totals.get(round_.currency)
                totals[round_.currency] = CurrencyTotal(
                    currency=round_.currency,
                    total=(existing.total if existing else 0.0) + round_.amount,
                    rounds_included=(existing.rounds_included if existing else 0) + 1,
                    rounds_missing_or_conflicting=0,
                )
            elif round_.currency:
                missing_by_currency[round_.currency] = (
                    missing_by_currency.get(round_.currency, 0) + 1
                )
        cumulative = [
            CurrencyTotal(
                currency=t.currency,
                total=t.total,
                rounds_included=t.rounds_included,
                rounds_missing_or_conflicting=missing_by_currency.get(t.currency, 0),
            )
            for t in sorted(totals.values(), key=lambda t: t.currency)
        ]
        dates = [r.round_date for r in group if r.round_date]
        recipients.append(
            RecipientSummary(
                recipient_name=group[0].recipient_name,
                recipient_entity_id=group[0].recipient_entity_id,
                parent_chain=group[0].parent_chain,
                rounds=len(group),
                first_round_date=min(dates) if dates else None,
                last_round_date=max(dates) if dates else None,
                cumulative_raised=cumulative,
                unique_investors=len(
                    {i.entity_id or _norm_name(i.name) for r in group for i in r.investors}
                ),
            )
        )
    recipients.sort(key=lambda r: _norm_name(r.recipient_name))

    investor_groups: dict[str, list[tuple[FundingRound, InvestorRow]]] = {}
    for round_ in rounds:
        for investor in round_.investors:
            ident = investor.entity_id or _norm_name(investor.name)
            investor_groups.setdefault(ident, []).append((round_, investor))
    investors: list[InvestorHistory] = []
    for entries in investor_groups.values():
        totals_map: dict[str, CurrencyTotal] = {}
        missing_map: dict[str, int] = {}
        for _, investor in entries:
            if investor.amount is not None and investor.currency:
                existing = totals_map.get(investor.currency)
                totals_map[investor.currency] = CurrencyTotal(
                    currency=investor.currency,
                    total=(existing.total if existing else 0.0) + investor.amount,
                    rounds_included=(existing.rounds_included if existing else 0) + 1,
                    rounds_missing_or_conflicting=0,
                )
            elif investor.currency:
                missing_map[investor.currency] = missing_map.get(investor.currency, 0) + 1
        investors.append(
            InvestorHistory(
                name=entries[0][1].name,
                entity_id=entries[0][1].entity_id,
                roles=sorted({r for _, i in entries for r in i.role_values}),
                role_categories=sorted({i.role_category for _, i in entries}),
                recipients=sorted({r.recipient_name for r, _ in entries}),
                rounds=len(entries),
                participation_totals=[
                    CurrencyTotal(
                        currency=t.currency,
                        total=t.total,
                        rounds_included=t.rounds_included,
                        rounds_missing_or_conflicting=missing_map.get(t.currency, 0),
                    )
                    for t in sorted(totals_map.values(), key=lambda t: t.currency)
                ],
            )
        )
    investors.sort(key=lambda i: (-i.rounds, _norm_name(i.name)))

    form_d: list[FormDFiling] = []
    form_d_errors: list[str] = []
    for cik in parsed.form_d_ciks:
        digits = cik.strip().upper().removeprefix("CIK")
        symbol = f"CIK{int(digits):010d}"
        try:
            filings = client.get_sec_filings(symbol, form="D,D/A", no_cache=no_cache)
        except FinanceError as exc:
            form_d_errors.append(f"{symbol}: {exc.code}")
            continue
        for filing in filings:
            form_d.append(
                FormDFiling(
                    cik=symbol,
                    filing_date=filing.filing_date,
                    form_type=filing.form_type,
                    accession=filing.accession,
                    url=filing.url,
                    note="Regulation D exemption notice for an offering; "
                    "not a funding round, amounts not parsed",
                )
            )
    form_d.sort(key=lambda f: (f.cik, f.filing_date))

    missing_amount = sum(1 for r in rounds if r.amount is None)
    missing_valuation = sum(1 for r in rounds if r.valuation_amount is None)
    missing_investors = sum(1 for r in rounds if not r.investors)
    missing_terms = sum(1 for r in rounds if not r.terms)
    missing_dates = sum(1 for r in rounds if r.round_date is None)
    conflicting = sum(1 for r in rounds if r.conflicts)
    gaps: list[str] = []
    if parsed.declared_round_count is None:
        gaps.append("no caller-declared round universe; coverage ratio unknown")
    elif len(rounds) < parsed.declared_round_count:
        gaps.append(f"{parsed.declared_round_count - len(rounds)} declared rounds not supplied")
    if missing_amount:
        gaps.append(f"{missing_amount} rounds missing or conflicting amount")
    if missing_valuation:
        gaps.append(f"{missing_valuation} rounds missing valuation")
    if missing_investors:
        gaps.append(f"{missing_investors} rounds missing investors")
    if missing_terms:
        gaps.append(f"{missing_terms} rounds missing funding terms")
    if missing_dates:
        gaps.append(f"{missing_dates} rounds missing round date")
    if conflicting:
        gaps.append(f"{conflicting} rounds with conflicting source values")
    if parent_conflicts:
        gaps.append(f"{len(parent_conflicts)} entities with conflicting parents")
    if cycle_names:
        gaps.append(f"parent cycle involving: {', '.join(sorted(cycle_names))}")
    if form_d_errors:
        gaps.append("Form D lookup failed for some CIKs; see form_d_errors")

    coverage = FundingCoverage(
        rows_supplied=len(parsed.rounds),
        rounds_deduplicated=len(rounds),
        duplicate_rows_merged=len(rows) - len(rounds),
        rounds_excluded_after_as_of=excluded,
        declared_round_count=parsed.declared_round_count,
        declared_recipient_count=parsed.declared_recipient_count,
        recipients_observed=len(recipients),
        round_coverage_ratio=(
            len(rounds) / parsed.declared_round_count if parsed.declared_round_count else None
        ),
        missing_amount_rounds=missing_amount,
        missing_valuation_rounds=missing_valuation,
        missing_investor_rounds=missing_investors,
        missing_terms_rounds=missing_terms,
        missing_date_rounds=missing_dates,
        conflicting_rounds=conflicting,
        coverage_note=parsed.coverage_note,
        gaps=gaps,
    )

    missing: list[str] = []
    if missing_amount:
        missing.append("amount")
    if missing_valuation:
        missing.append("valuation")
    if missing_investors:
        missing.append("investors")
    if missing_terms:
        missing.append("terms")
    if parsed.declared_round_count is None:
        missing.append("declared_universe")

    disclosures = [
        "caller-authorized round rows only; no funding database connected or scraped",
        "roles, round type and terms preserved verbatim; unknown stays null",
        "dedup by caller dedup_key or recipient+date+round_type; "
        "conflicts listed side by side, never averaged",
        "cumulative raised sums complete non-conflicting amounts per currency only",
    ]
    if parsed.form_d_ciks:
        disclosures.append(
            "Form D filings are Regulation D exemption notices, not rounds; "
            "listed separately, amounts not parsed"
        )
    if parsed.illustrative:
        disclosures.append("illustrative caller sample, not market data")

    partial = bool(gaps or form_d_errors or excluded or parsed.declared_round_count is None)
    return FundingHistoryReport(
        status="partial" if partial else "ok",
        as_of=parsed.as_of,
        rounds=rounds,
        recipients=recipients,
        investors=investors,
        parent_links=links,
        parent_conflicts=parent_conflicts,
        form_d_filings=form_d,
        form_d_errors=form_d_errors,
        coverage=coverage,
        illustrative=parsed.illustrative,
        missing=missing,
        disclosures=disclosures,
    )
