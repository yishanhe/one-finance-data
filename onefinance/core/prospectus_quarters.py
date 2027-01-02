"""Reconcile a missing first half across dated SEC registration statements."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING

from onefinance.core.errors import FinanceError
from onefinance.core.exhibits import document
from onefinance.core.models import ProspectusCoverage, SecFiling, StatementCitation
from onefinance.core.prospectus import _scaled, parse_prospectus
from onefinance.core.units import Statement
from onefinance.providers._quarters import discrete_quarters

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

_MAX_DRAFTS = 6


def _registration(
    client: OneFinanceClient, filing: SecFiling, no_cache: bool
) -> tuple[str | None, str]:
    """The cover page can reference other offerings or leave the number blank."""
    assert filing.url and filing.accession
    match = re.fullmatch(
        r"https://www\.sec\.gov/Archives/edgar/data/(\d{1,10})/(\d{18})/[^/]+", filing.url
    )
    if (
        not match
        or match[1].zfill(10) != filing.cik
        or match[2] != filing.accession.replace("-", "")
    ):
        return None, filing.url
    path = filing.url.rsplit("/", 1)[0] + f"/{filing.accession}-index.html"
    index = document(client, filing, path, no_cache)
    numbers = set(re.findall(r"\bFile No\.?\s*:\s*(333-\d+)\b", " ".join(index.text.split()), re.I))
    return (numbers.pop() if len(numbers) == 1 else None), path


def _same_line(refs: list[StatementCitation]) -> bool:
    first = refs[0]
    return all(
        ref.cell
        and ref.cik == first.cik
        and ref.unit == first.unit
        and ref.source_field == first.source_field
        and not re.search(r"\b(?:restated|revised|recast)\b", " ".join(ref.cell.headers), re.I)
        for ref in refs
    )


def _match_fields(
    current: Statement,
    half: Statement,
    base: Statement,
    prior_base: Statement,
    conflicts: dict[str, list[StatementCitation]],
) -> frozenset[str]:
    matched = set()
    for field, latest in current.citations.items():
        if not latest.cell or not all(field in row.citations for row in (half, base, prior_base)):
            continue
        previous = half.citations[field]
        a, b = base.citations[field], prior_base.citations[field]
        if not _same_line([latest, previous, a, b]):
            continue
        if _scaled(a) != _scaled(b):
            conflicts[field] = [b, a]
            continue
        if field not in conflicts:
            matched.add(field)
    return frozenset(matched)


def review_quarter(
    client: OneFinanceClient,
    filing: SecFiling,
    rows: list[Statement],
    statement: str,
    no_cache: bool,
    vintages: bool,
) -> tuple[Statement | None, ProspectusCoverage | None]:
    """Only bridge the newest Q3 when there is no direct quarter or same-document half."""
    current = max(
        (r for r in rows if r.period_kind == "ytd"), key=lambda r: r.fiscal_date, default=None
    )
    if not current or any(
        r.period_kind == "quarterly" and r.fiscal_date >= current.fiscal_date for r in rows
    ):
        return None, None
    anchor = "revenue" if statement == "income" else "operating_cash_flow"
    end = current.fiscal_date
    coverage = ProspectusCoverage(
        latest_cumulative_end=end, cumulative_citation=current.citations[anchor]
    )

    def gap(reason: str) -> tuple[None, ProspectusCoverage]:
        return None, coverage.model_copy(update={"gap_reason": reason})

    if current.fiscal_quarter != 3:
        return gap("missing_comparable_first_quarter")
    if any(
        r.fiscal_start == current.fiscal_start and r.period_kind == "ytd" and r.fiscal_quarter == 2
        for r in rows
    ):
        return gap("incompatible_first_half")
    if not current.currency_confirmed:
        return gap("unconfirmed_currency")
    if not (
        current.fiscal_start
        and filing.accepted_at
        and filing.accession
        and filing.url
        and filing.cik
    ):
        return gap("unverified_prospectus")
    base = next(
        (
            r
            for r in rows
            if r.period_kind == "annual"
            and r.fiscal_date == current.fiscal_start - timedelta(days=1)
        ),
        None,
    )
    if not base or not base.currency_confirmed or base.currency != current.currency:
        return gap("no_comparable_annual_baseline")
    try:
        candidates = client.get_sec_filings(
            filing.symbol, form="S-1,S-1/A", provider="edgar", no_cache=no_cache
        )
        accepted = filing.accepted_at
        drafts = sorted(
            (
                f
                for f in candidates
                if f.cik == filing.cik
                and f.form_type in {"S-1", "S-1/A"}
                and f.source == "edgar"
                and f.symbol == filing.symbol
                and f.accession
                and f.url
                and f.accepted_at
                and f.accepted_at < filing.accepted_at
                and f.filing_date <= filing.filing_date
            ),
            key=lambda f: f.accepted_at or accepted,
            reverse=True,
        )
        if not drafts:
            return gap("missing_comparable_first_half")
        number, url = _registration(client, filing, no_cache)
        coverage = coverage.model_copy(update={"registration_number": number, "index_urls": [url]})
        if not number:
            return gap("unverified_registration")
        for draft in drafts[:_MAX_DRAFTS]:
            assert draft.url and draft.accession
            other, index = _registration(client, draft, no_cache)
            coverage.index_urls.append(index)
            coverage.checked_drafts.append(draft.accession)
            if other != number:
                return gap("registration_mismatch")
            doc = document(client, draft, draft.url, no_cache)
            if (doc.symbol, doc.form_type, doc.url, doc.filing_date, doc.source) != (
                filing.symbol,
                draft.form_type,
                draft.url,
                draft.filing_date,
                "edgar",
            ):
                return gap("unverified_draft")
            prior = parse_prospectus(draft, doc, statement, current.as_of)
            for row in prior:
                if (
                    row.period_kind != "ytd"
                    or row.fiscal_date != end
                    or row.fiscal_start != current.fiscal_start
                ):
                    continue
                for field, ref in row.citations.items():
                    final = current.citations.get(field)
                    if (
                        ref.cell
                        and final
                        and final.cell
                        and (ref.unit != final.unit or _scaled(ref) != _scaled(final))
                    ):
                        coverage.conflicts[field] = [ref, final]
            if anchor in coverage.conflicts:
                return gap("revised_cumulative_values")
            half = next(
                (
                    r
                    for r in prior
                    if r.period_kind == "ytd"
                    and r.fiscal_quarter == 2
                    and r.fiscal_start == current.fiscal_start
                    and r.fiscal_year == current.fiscal_year
                ),
                None,
            )
            if not half:
                continue
            coverage = coverage.model_copy(update={"half_accession": draft.accession})
            prior_base = next(
                (
                    r
                    for r in prior
                    if r.period_kind == "annual"
                    and r.fiscal_date == base.fiscal_date
                    and r.fiscal_start == base.fiscal_start
                ),
                None,
            )
            if not prior_base:
                return gap("no_comparable_annual_baseline")
            if any(
                not r.currency_confirmed or r.currency != current.currency
                for r in (half, prior_base)
            ):
                return gap("incompatible_draft_currency")
            fields = _match_fields(current, half, base, prior_base, coverage.conflicts)
            coverage = coverage.model_copy(
                update={
                    "excluded_fields": sorted(
                        field
                        for field, ref in current.citations.items()
                        if ref.cell and field not in fields
                    )
                }
            )
            if anchor not in fields:
                return gap(
                    "conflicting_annual_values"
                    if anchor in coverage.conflicts
                    else "incompatible_draft_line"
                )
            if vintages:
                half = half.model_copy(
                    update={"vintages": {k: [v] for k, v in half.citations.items() if v.cell}}
                )
                current = current.model_copy(
                    update={"vintages": {k: [v] for k, v in current.citations.items() if v.cell}}
                )
            quarters = discrete_quarters(
                [], [half, current], [], vintages=vintages, reconciled_draft_fields=fields
            )
            if not quarters:
                return gap("incompatible_draft_period")
            coverage = coverage.model_copy(update={"matched_annual_end": base.fiscal_date})
            return quarters[0].model_copy(update={"prospectus_coverage": coverage}), coverage
        return gap("draft_limit" if len(drafts) > _MAX_DRAFTS else "missing_comparable_first_half")
    except FinanceError as exc:
        return gap(f"draft_lookup:{exc.effective_code}")
