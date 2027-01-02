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


def resolve_balance_debt(
    sheet: BalanceSheet | None,
    *,
    expected_symbol: str | None = None,
    expected_currency: str | None = None,
    expected_date: date | None = None,
) -> DebtBalanceEvidence:
    """Resolve debt for one balance-sheet date with explicit evidence or exclusions."""
    row_error = _validate_sheet(sheet, expected_symbol, expected_currency, expected_date)
    if row_error is not None:
        return row_error
    assert sheet is not None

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
    return DebtBalanceEvidence(
        fiscal_date=sheet.fiscal_date,
        currency=sheet.currency,
        observed=observed,
        citations=citations,
        reconciled=tuple(reconciled),
        warnings=warnings,
        status=status,
        value=value if status == "complete" else None,
        basis=("reported" if len(inputs) == 1 else "derived") if status == "complete" else None,
        formula=formula if status == "complete" else None,
        inputs=inputs if status == "complete" else (),
        missing=missing,
        exclusion=exclusion,
        conflicts=tuple(conflicts),
    )


def resolve_roic_debt(
    opening: BalanceSheet | None,
    closing: BalanceSheet | None,
    *,
    fiscal_start: date,
    fiscal_date: date,
    symbol: str,
    currency: str,
) -> RoicDebtEvidence:
    """Resolve paired opening and closing debt balances for one fiscal year."""
    opening_date = fiscal_start - timedelta(days=1)
    open_ev = resolve_balance_debt(
        opening, expected_symbol=symbol, expected_currency=currency, expected_date=opening_date
    )
    close_ev = resolve_balance_debt(
        closing, expected_symbol=symbol, expected_currency=currency, expected_date=fiscal_date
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
