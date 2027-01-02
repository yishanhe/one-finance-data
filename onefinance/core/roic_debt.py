"""Debt balance evidence checks for fiscal-year ROIC without guessing missing debt.

Validates cited instant balance-sheet debt fields, checks reported totals against
non-overlapping same-filing decompositions and subset bounds, and reports missing
opening or closing components explicitly. Never adds overlapping lines, treats
omitted debt as zero, infers completeness from a ticker, or equates commercial
paper with all short-term borrowings.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Literal

from pydantic import Field

from onefinance.core.borrowing_notes import (
    BorrowingNoteEvidence,
    BorrowingNoteResolver,
    LeaseLiabilityEvidence,
)
from onefinance.core.models import BalanceSheet, FinanceModel, StatementCitation
from onefinance.core.units import unit_matches

DEBT_FIELDS = (
    "total_debt",
    "current_debt",
    "short_term_borrowings",
    "commercial_paper",
    "long_term_debt",
    "current_maturities",
    "noncurrent_debt",
)
_LEASE_FIELDS = ("finance_lease_liability", "operating_lease_liability")
_REL_TOLERANCE = 0.005  # Matches onefinance.core.quality._compare.

_DERIVED_TOTALS: tuple[tuple[str, ...], ...] = (
    ("current_debt", "noncurrent_debt"),
    ("short_term_borrowings", "long_term_debt"),
    ("short_term_borrowings", "current_maturities", "noncurrent_debt"),
)
_EXACT_IDENTITIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("long_term_debt", ("current_maturities", "noncurrent_debt")),
    ("current_debt", ("short_term_borrowings", "current_maturities")),
    *(("total_debt", parts) for parts in _DERIVED_TOTALS),
)
_BASE_BOUNDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("commercial_paper",), "short_term_borrowings"),
    (("commercial_paper",), "current_debt"),
    (("short_term_borrowings",), "current_debt"),
    (("current_maturities",), "current_debt"),
    (("current_maturities",), "long_term_debt"),
    (("noncurrent_debt",), "long_term_debt"),
    *(((f,), "total_debt") for f in DEBT_FIELDS[1:]),
    (("commercial_paper", "current_maturities"), "current_debt"),
    (("commercial_paper", "long_term_debt"), "total_debt"),
    (("commercial_paper", "current_maturities", "noncurrent_debt"), "total_debt"),
)


class DebtConflict(FinanceModel):
    """Disagreement between reported debt totals, components or bounds."""

    relation: str
    fields: tuple[str, ...]
    reported: float
    expected: float
    difference: float
    tolerance: float


class DebtBalanceEvidence(FinanceModel):
    """Resolved debt balance and evidence for one balance-sheet date."""

    fiscal_date: date | None
    currency: str | None
    status: Literal["complete", "incomplete", "conflict", "invalid", "missing"]
    value: float | None = None
    basis: Literal["reported", "derived"] | None = None
    formula: str | None = None
    inputs: tuple[str, ...] = ()
    observed: dict[str, float] = Field(default_factory=dict)
    citations: dict[str, StatementCitation] = Field(default_factory=dict)
    missing: tuple[str, ...] = ()
    exclusion: str | None = None
    conflicts: tuple[DebtConflict, ...] = ()
    invalid_fields: dict[str, str] = Field(default_factory=dict)
    reconciled: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    leases: LeaseLiabilityEvidence | None = None
    note_evidence: BorrowingNoteEvidence | None = None


class RoicDebtEvidence(FinanceModel):
    """Paired opening and closing debt evidence for one fiscal year."""

    fiscal_start: date
    fiscal_date: date
    opening_date: date
    opening: DebtBalanceEvidence
    closing: DebtBalanceEvidence
    complete: bool
    missing_sides: tuple[Literal["opening", "closing"], ...] = ()
    exclusion: str | None = None


def _tol(a: float, b: float) -> float:
    return _REL_TOLERANCE * max(abs(a), abs(b))


def _filing_context_issue(
    fields: tuple[str, ...], citations: dict[str, StatementCitation]
) -> str | None:
    """Require matching non-empty CIK/accession and consistent form across summed parts."""
    refs = [citations[k] for k in fields]
    if any(not r.cik or not r.accession for r in refs):
        return "unverified_filing_context"
    if (
        len({r.cik for r in refs}) > 1
        or len({r.accession for r in refs}) > 1
        or len({r.form for r in refs}) > 1
    ):
        return "mixed_debt_context"
    return None


def _conflict(
    relation: str, fields: tuple[str, ...], reported: float, expected: float
) -> DebtConflict:
    tol = _tol(reported, expected)
    return DebtConflict(
        relation=relation,
        fields=fields,
        reported=reported,
        expected=expected,
        difference=reported - expected,
        tolerance=tol,
    )


def _diagnose_missing(observed: dict[str, float]) -> tuple[tuple[str, ...], str]:
    if not observed:
        return ("total_debt",), "no_debt_facts_reported"
    has_lt = "long_term_debt" in observed or (
        "current_maturities" in observed and "noncurrent_debt" in observed
    )
    if (
        "current_debt" in observed
        and "long_term_debt" in observed
        and "noncurrent_debt" not in observed
        and "short_term_borrowings" not in observed
    ):
        return (
            "noncurrent_debt",
            "short_term_borrowings",
        ), "overlapping_current_and_long_term_debt"
    if has_lt:
        reason = (
            "commercial_paper_without_short_term_borrowings"
            if "commercial_paper" in observed
            else "missing_short_term_borrowings"
        )
        return ("short_term_borrowings",), reason
    if "current_debt" in observed or (
        "short_term_borrowings" in observed and "current_maturities" in observed
    ):
        return ("noncurrent_debt",), "missing_noncurrent_debt"
    if "short_term_borrowings" in observed and "noncurrent_debt" in observed:
        return ("current_maturities",), "missing_current_maturities"
    if "short_term_borrowings" in observed:
        return ("long_term_debt",), "missing_long_term_debt"
    if "noncurrent_debt" in observed:
        return ("current_debt",), "missing_current_debt"
    if "current_maturities" in observed:
        return (
            "short_term_borrowings",
            "noncurrent_debt",
        ), "missing_short_term_and_noncurrent_debt"
    return ("short_term_borrowings", "long_term_debt"), "commercial_paper_only"


def _validate_sheet(
    sheet: BalanceSheet | None,
    expected_symbol: str | None,
    expected_currency: str | None,
    expected_date: date | None,
) -> DebtBalanceEvidence | None:
    if sheet is None:
        return DebtBalanceEvidence(
            fiscal_date=expected_date,
            currency=expected_currency,
            status="missing",
            missing=("balance_sheet",),
            exclusion="missing_balance_sheet",
        )
    reason = (
        "mismatched_symbol"
        if expected_symbol is not None and sheet.symbol != expected_symbol
        else "mismatched_currency"
        if expected_currency is not None and sheet.currency != expected_currency
        else "mismatched_balance_date"
        if expected_date is not None and sheet.fiscal_date != expected_date
        else "non_instant_balance_sheet"
        if sheet.period_kind != "instant"
        else "unconfirmed_currency"
        if not sheet.currency_confirmed
        else None
    )
    if reason is None:
        return None
    return DebtBalanceEvidence(
        fiscal_date=sheet.fiscal_date,
        currency=sheet.currency,
        status="invalid",
        missing=("balance_sheet",),
        exclusion=reason,
    )


def _collect_facts(
    sheet: BalanceSheet,
) -> tuple[dict[str, float], dict[str, StatementCitation], dict[str, str]]:
    observed: dict[str, float] = {}
    citations: dict[str, StatementCitation] = {}
    invalid: dict[str, str] = {}
    for field in DEBT_FIELDS:
        raw, ref = getattr(sheet, field), sheet.citations.get(field)
        if raw is None and ref is None:
            continue
        reason = (
            "citation_without_value"
            if raw is None
            else "non_finite_value"
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw)
            else "negative_debt_value"
            if float(raw) < 0
            else "missing_citation"
            if ref is None
            else "mismatched_fact_date"
            if ref.end != sheet.fiscal_date
            else "duration_fact_on_balance_sheet"
            if ref.start is not None
            else "unit_mismatch"
            if not unit_matches(field, ref.unit, sheet.currency)
            else None
        )
        if reason is not None:
            invalid[field] = reason
        else:
            assert ref is not None
            observed[field] = float(raw)
            citations[field] = ref
    return observed, citations, invalid


def _check_identities_and_bounds(
    observed: dict[str, float], citations: dict[str, StatementCitation]
) -> tuple[list[str], list[DebtConflict]]:
    reconciled: list[str] = []
    conflicts: list[DebtConflict] = []
    for parent, parts in _EXACT_IDENTITIES:
        if parent not in observed or any(k not in observed for k in parts):
            continue
        if _filing_context_issue((parent, *parts), citations) is not None:
            continue
        reported, expected = observed[parent], sum(observed[k] for k in parts)
        relation = f"{parent} == {' + '.join(parts)}"
        if abs(reported - expected) <= _tol(reported, expected):
            reconciled.append(relation)
        else:
            conflicts.append(_conflict(relation, (parent, *parts), reported, expected))

    bounds = list(_BASE_BOUNDS)
    if "long_term_debt" not in observed and "current_maturities" not in observed:
        bounds.extend(
            [
                (("commercial_paper", "noncurrent_debt"), "total_debt"),
                (("short_term_borrowings", "noncurrent_debt"), "total_debt"),
            ]
        )
    if "noncurrent_debt" not in observed:
        bounds.append((("short_term_borrowings", "current_maturities"), "total_debt"))
    for parts, parent in bounds:
        if parent not in observed or any(k not in observed for k in parts):
            continue
        if _filing_context_issue((parent, *parts), citations) is not None:
            continue
        lower, par_val = sum(observed[k] for k in parts), observed[parent]
        if lower > par_val + _tol(par_val, lower):
            relation = f"{' + '.join(parts)} <= {parent}"
            conflicts.append(_conflict(relation, (*parts, parent), lower, par_val))
    return reconciled, conflicts


def _extract_sheet_leases(sheet: BalanceSheet) -> LeaseLiabilityEvidence | None:
    vals: dict[str, float] = {}
    refs: dict[str, StatementCitation] = {}
    for field in _LEASE_FIELDS:
        raw, ref = getattr(sheet, field, None), sheet.citations.get(field)
        if (
            raw is None
            or ref is None
            or isinstance(raw, bool)
            or not isinstance(raw, (int, float))
            or not math.isfinite(raw)
            or float(raw) < 0
            or ref.end != sheet.fiscal_date
            or ref.start is not None
            or not unit_matches(field, ref.unit, sheet.currency)
        ):
            continue
        vals[field] = float(raw)
        refs[field] = ref
    if not vals:
        return None
    return LeaseLiabilityEvidence(
        finance_lease_liability=vals.get("finance_lease_liability"),
        operating_lease_liability=vals.get("operating_lease_liability"),
        overlap_reason="not_verified_in_filing_notes",
        citations=refs,
    )


def _merge_leases(
    sheet_leases: LeaseLiabilityEvidence | None, note_leases: LeaseLiabilityEvidence | None
) -> LeaseLiabilityEvidence | None:
    if note_leases is None:
        return sheet_leases
    if sheet_leases is None:
        return note_leases
    conflicts: list[str] = []
    for field in _LEASE_FIELDS:
        s_val = getattr(sheet_leases, field)
        n_val = getattr(note_leases, field)
        if s_val is not None and n_val is not None and abs(s_val - n_val) > _tol(s_val, n_val):
            conflicts.append(f"conflicting_{field}_amount")
    if not conflicts:
        return note_leases
    reason = ";".join(
        dict.fromkeys(
            [*([note_leases.overlap_reason] if note_leases.overlap_reason else []), *conflicts]
        )
    )
    return note_leases.model_copy(
        update={
            "finance_lease_debt_overlap": (
                "unknown"
                if "conflicting_finance_lease_liability_amount" in conflicts
                else note_leases.finance_lease_debt_overlap
            ),
            "operating_lease_debt_overlap": (
                "unknown"
                if "conflicting_operating_lease_liability_amount" in conflicts
                else note_leases.operating_lease_debt_overlap
            ),
            "overlap_reason": reason,
        }
    )


def _note_debt_resolution(
    note: BorrowingNoteEvidence,
    sheet_observed: dict[str, float],
) -> tuple[float, tuple[str, ...], str, dict[str, StatementCitation]] | None:
    """Build a single-accession debt total from verified borrowing-note evidence."""
    if note.scope_status != "verified_complete" or not note.cik or not note.accession:
        return None
    obs = note.observed
    refs = note.citations
    # Never mix accessions or issuers when closing a debt gap from a footnote.
    for key, val in obs.items():
        if key not in sheet_observed:
            continue
        if abs(sheet_observed[key] - val) > _tol(sheet_observed[key], val):
            return None

    def _same_ctx(keys: tuple[str, ...]) -> bool:
        return all(
            k in refs
            and refs[k].cik == note.cik
            and refs[k].accession == note.accession
            and refs[k].end == note.fiscal_date
            and refs[k].start is None
            for k in keys
        )

    def _lt_inputs() -> tuple[str, ...] | None:
        if "long_term_debt" in obs and _same_ctx(("long_term_debt",)):
            return ("long_term_debt",)
        if (
            "current_maturities" in obs
            and "noncurrent_debt" in obs
            and _same_ctx(("current_maturities", "noncurrent_debt"))
        ):
            return ("current_maturities", "noncurrent_debt")
        return None

    if note.short_term_scope == "commercial_paper_exhausts":
        lt = _lt_inputs()
        if "commercial_paper" not in obs or not _same_ctx(("commercial_paper",)) or lt is None:
            return None
        inputs = ("commercial_paper", *lt)
        cite_keys = tuple(dict.fromkeys((*inputs, *("current_maturities", "noncurrent_debt"))))
    elif note.short_term_scope == "reported_short_term":
        lt = _lt_inputs()
        if (
            "short_term_borrowings" not in obs
            or not _same_ctx(("short_term_borrowings",))
            or lt is None
        ):
            return None
        inputs = ("short_term_borrowings", *lt)
        cite_keys = tuple(dict.fromkeys((*inputs, *("current_maturities", "noncurrent_debt"))))
    elif note.short_term_scope == "explicit_zero":
        lt = _lt_inputs()
        if lt is not None:
            inputs = lt
            cite_keys = tuple(dict.fromkeys((*inputs, *("current_maturities", "noncurrent_debt"))))
        elif note.basis == "explicit_debt_note_no_debt" and not any(v > 0 for v in obs.values()):
            return 0.0, (), "explicit_no_debt", {}
        else:
            return None
    else:
        return None

    used_refs = {k: refs[k] for k in cite_keys if k in refs and _same_ctx((k,))}
    if any(k not in used_refs for k in inputs):
        return None
    if (
        "long_term_debt" in used_refs
        and "current_maturities" in used_refs
        and "noncurrent_debt" in used_refs
    ):
        lt_sum = obs["current_maturities"] + obs["noncurrent_debt"]
        if abs(obs["long_term_debt"] - lt_sum) > _tol(obs["long_term_debt"], lt_sum):
            return None
    total = sum(obs[k] for k in inputs)
    return total, inputs, " + ".join(inputs), used_refs


def resolve_balance_debt(
    sheet: BalanceSheet | None,
    *,
    expected_symbol: str | None = None,
    expected_currency: str | None = None,
    expected_date: date | None = None,
    note_resolver: BorrowingNoteResolver | None = None,
    check_leases: bool = False,
) -> DebtBalanceEvidence:
    """Resolve debt for one balance-sheet date with explicit evidence or exclusions."""
    row_error = _validate_sheet(sheet, expected_symbol, expected_currency, expected_date)
    if row_error is not None:
        return row_error
    assert sheet is not None

    leases = _extract_sheet_leases(sheet)
    observed, citations, invalid = _collect_facts(sheet)
    if invalid:
        first = next(iter(invalid))
        return DebtBalanceEvidence(
            fiscal_date=sheet.fiscal_date,
            currency=sheet.currency,
            status="invalid",
            observed=observed,
            citations=citations,
            invalid_fields=invalid,
            missing=tuple(invalid),
            exclusion=f"invalid_debt_component:{first}:{invalid[first]}",
            leases=leases,
        )

    warnings = tuple(
        f"mixed_filing_{attr}:{','.join(sorted(citations))}"
        for attr in ("accession", "form", "cik")
        if len({getattr(ref, attr) for ref in citations.values()}) > 1
    )
    reconciled, conflicts = _check_identities_and_bounds(observed, citations)
    context_issues: list[str] = []
    candidates: list[tuple[str, ...]] = []
    if "total_debt" in observed:
        # The reported total was already checked against its component sums.
        candidates.append(("total_debt",))
    else:
        for parts in _DERIVED_TOTALS:
            if not all(k in observed for k in parts):
                continue
            if issue := _filing_context_issue(parts, citations):
                context_issues.append(issue)
            else:
                candidates.append(parts)

    inputs = candidates[0] if candidates else ()
    value = sum(observed[k] for k in inputs)
    formula = " + ".join(inputs)
    if candidates:
        for other in candidates[1:]:
            other_value = sum(observed[k] for k in other)
            if abs(value - other_value) > _tol(value, other_value):
                conflicts.append(
                    _conflict(
                        f"{formula} == {' + '.join(other)}",
                        tuple(dict.fromkeys((*inputs, *other))),
                        value,
                        other_value,
                    )
                )
        if len(inputs) > 1:
            # Apply the same lower bounds to an inferred balance as to a reported one.
            for parts, parent in _BASE_BOUNDS:
                if parent != "total_debt" or not all(k in observed for k in parts):
                    continue
                fields = tuple(dict.fromkeys((*parts, *inputs)))
                if _filing_context_issue(fields, citations):
                    continue
                lower = sum(observed[k] for k in parts)
                if lower > value + _tol(value, lower):
                    conflicts.append(
                        _conflict(f"{' + '.join(parts)} <= {formula}", fields, lower, value)
                    )

    status: Literal["complete", "conflict", "invalid", "incomplete"]
    exclusion = None
    missing: tuple[str, ...] = ()
    if conflicts:
        status, exclusion = "conflict", "conflicting_debt_totals"
    elif candidates:
        status = "complete"
    elif context_issues:
        status = "invalid"
        exclusion = (
            "mixed_debt_context"
            if "mixed_debt_context" in context_issues
            else "unverified_filing_context"
        )
    else:
        status = "incomplete"
        missing, exclusion = _diagnose_missing(observed)

    note_evidence: BorrowingNoteEvidence | None = None
    basis: Literal["reported", "derived"] | None = (
        ("reported" if len(inputs) == 1 else "derived") if status == "complete" else None
    )
    out_value: float | None = value if status == "complete" else None
    out_formula: str | None = formula if status == "complete" else None
    out_inputs: tuple[str, ...] = inputs if status == "complete" else ()
    out_citations = citations

    need_note = (
        note_resolver is not None
        and sheet.source == "edgar"
        and not conflicts
        and (
            status == "incomplete"
            or (status == "invalid" and exclusion == "mixed_debt_context")
            or (check_leases and leases is not None)
        )
    )
    if need_note:
        assert note_resolver is not None
        note_evidence = note_resolver.resolve(
            sheet, expected_date=expected_date, expected_currency=expected_currency
        )
        if note_evidence is not None:
            leases = _merge_leases(leases, note_evidence.leases)
            if note_evidence.scope_status == "unavailable":
                unavail = note_evidence.unavailability or "missing_document"
                warnings = (*warnings, f"borrowing_note_unavailable:{unavail}")
            elif note_evidence.scope_status == "conflict":
                status = "conflict"
                out_value = None
                basis = None
                out_formula = None
                out_inputs = ()
                exclusion = "conflicting_borrowing_note_evidence"
                reconciled.extend(note_evidence.reconciled)
            elif note_evidence.scope_status == "verified_complete" and status in (
                "incomplete",
                "invalid",
            ):
                resolved = _note_debt_resolution(note_evidence, observed)
                if resolved is not None:
                    out_value, out_inputs, out_formula, out_citations = resolved
                    status = "complete"
                    basis = "derived"
                    missing = ()
                    exclusion = None
                    reconciled.extend(note_evidence.reconciled)
                else:
                    reconciled.extend(note_evidence.reconciled)
            else:
                reconciled.extend(note_evidence.reconciled)

    return DebtBalanceEvidence(
        fiscal_date=sheet.fiscal_date,
        currency=sheet.currency,
        observed=observed,
        citations=out_citations,
        reconciled=tuple(dict.fromkeys(reconciled)),
        warnings=tuple(dict.fromkeys(warnings)),
        status=status,
        value=out_value,
        basis=basis,
        formula=out_formula,
        inputs=out_inputs,
        missing=missing,
        exclusion=exclusion,
        conflicts=tuple(conflicts),
        leases=leases,
        note_evidence=note_evidence,
    )


def resolve_roic_debt(
    opening: BalanceSheet | None,
    closing: BalanceSheet | None,
    *,
    fiscal_start: date,
    fiscal_date: date,
    symbol: str,
    currency: str,
    note_resolver: BorrowingNoteResolver | None = None,
    check_leases: bool = False,
) -> RoicDebtEvidence:
    """Resolve paired opening and closing debt balances for one fiscal year."""
    opening_date = fiscal_start - timedelta(days=1)
    open_ev = resolve_balance_debt(
        opening,
        expected_symbol=symbol,
        expected_currency=currency,
        expected_date=opening_date,
        note_resolver=note_resolver,
        check_leases=check_leases,
    )
    close_ev = resolve_balance_debt(
        closing,
        expected_symbol=symbol,
        expected_currency=currency,
        expected_date=fiscal_date,
        note_resolver=note_resolver,
        check_leases=check_leases,
    )
    sides: tuple[tuple[Literal["opening", "closing"], DebtBalanceEvidence], ...] = (
        ("opening", open_ev),
        ("closing", close_ev),
    )
    missing_sides = tuple(side for side, ev in sides if ev.value is None)
    complete = not missing_sides
    exclusion = (
        None
        if complete
        else ";".join(f"{side}_debt:{ev.exclusion}" for side, ev in sides if ev.value is None)
    )
    return RoicDebtEvidence(
        fiscal_start=fiscal_start,
        fiscal_date=fiscal_date,
        opening_date=opening_date,
        opening=open_ev,
        closing=close_ev,
        complete=complete,
        missing_sides=missing_sides,
        exclusion=exclusion,
    )
