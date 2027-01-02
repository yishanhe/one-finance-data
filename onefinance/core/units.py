"""Comparable statement units and conservative cross-period arithmetic."""

from __future__ import annotations

from collections.abc import Sequence

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import BalanceSheet, CashFlow, IncomeStatement, StatementFact

type Statement = IncomeStatement | BalanceSheet | CashFlow

FOREIGN_FORMS = {"20-F", "20-F/A", "6-K", "6-K/A"}


def foreign_filing(row: Statement) -> bool:
    """True when facts use an issuer's ordinary-share basis from a 20-F or 6-K."""
    return any(ref.form in FOREIGN_FORMS for ref in row.citations.values())


def statement_unit(field: str, currency: str) -> str:
    if field.startswith(("weighted_avg_shares_", "shares_")):
        return "shares"
    if field.startswith("eps_"):
        return f"{currency}/shares"
    return currency


def unit_matches(field: str, unit: str, currency: str) -> bool:
    """Finnhub uses usd/share, EDGAR USD/shares."""
    actual = unit.upper()
    if actual.endswith("/SHARE"):
        actual += "S"
    return actual == statement_unit(field, currency).upper()


def comparable_values(rows: Sequence[Statement], field: str) -> tuple[float, ...]:
    """Read a single metric for one issuer, refusing unsafe unit conversions.

    Dates and period lengths still need to match the caller's calculation.
    Per-share values and share counts need a common documented split basis.
    """
    if not rows:
        raise InsufficientDataError("No statement rows")
    first = rows[0]
    basis: str | None = None
    values = []
    for row in rows:
        if row.symbol != first.symbol or type(row) is not type(first):
            raise InsufficientDataError("Incompatible issuer or statement")
        ref = row.citations.get(field)
        value = getattr(row, field, None)
        if ref is None or not isinstance(value, float):
            raise InsufficientDataError(f"Missing value or citation for {field}")
        unit = statement_unit(field, row.currency)
        if not unit_matches(field, ref.unit, row.currency):
            raise InsufficientDataError(f"Incompatible unit for {field}")
        if unit != "shares" and (row.currency != first.currency or not row.currency_confirmed):
            raise InsufficientDataError(f"Different or unconfirmed currency for {field}")
        if unit != row.currency:
            if not ref.split_basis or (basis is not None and ref.split_basis != basis):
                raise InsufficientDataError(f"Different or unknown split basis for {field}")
            basis = ref.split_basis
        values.append(value)
    return tuple(values)


def same_concept(facts: Sequence[StatementFact]) -> bool:
    """For untagged prospectus cells require the same actual line in one filing."""
    first = facts[0]
    if first.tag:
        return all(f.tag == first.tag for f in facts)
    return bool(first.cik and first.accession and first.source_field) and all(
        f.cell
        and f.cik == first.cik
        and f.accession == first.accession
        and f.source_field == first.source_field
        for f in facts
    )
