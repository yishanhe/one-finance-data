"""Coverage of a returned SEC filing window, without assuming issuer continuity."""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling, SecSubmissionsResult


def form_types(form: str) -> tuple[str, ...]:
    forms = tuple(dict.fromkeys(part.strip().upper() for part in form.split(",")))
    if "" in forms:
        raise InvalidArgumentError("Supply one or more comma-separated SEC forms.")
    return forms


def predecessor_excerpt(text: str) -> str | None:
    """Return a lead for manual review. A mention alone cannot establish succession."""
    match = re.search(
        r"\b(?:our predecessor|predecessor (?:company|entity|registrant)"
        r"|successor (?:issuer|registrant)|(?:we|the company) (?:is|are|became) "
        r"(?:the )?successor to)\b",
        text,
        re.I,
    )
    return text[max(0, match.start() - 100) : match.end() + 160] if match else None


def filing_history(
    rows: list[SecFiling], form: str | None, requested: int | None
) -> dict[str, Any]:
    """Check periodic report spacing inside the requested window only."""
    forms = set(form_types(form)) if form else {"10-K", "10-Q"}
    periodic = forms & {"10-K", "10-Q"}
    reports = [r for r in rows if r.form_type in periodic]
    warnings = []
    if not rows or (requested is not None and len(rows) < requested):
        warnings.append("fewer_filings_than_requested")
    if any(not r.cik or not r.accession for r in rows):
        warnings.append("missing_filer_or_accession")
    if any(not r.period_end for r in reports):
        warnings.append("missing_report_period")
    ciks = sorted({r.cik for r in rows if r.cik})
    if len(ciks) > 1:
        warnings.append("multiple_filers")
    # Q4 normally appears only in the annual filing. Allow 53-week years.
    max_days = 110 if len(periodic) == 2 else 205 if "10-Q" in periodic else 385
    gaps = []
    dated = sorted(
        (r for r in reports if r.period_end),
        key=lambda r: r.period_end or r.filing_date,
    )
    for earlier, later in pairwise(dated):
        assert earlier.period_end and later.period_end
        if (later.period_end - earlier.period_end).days > max_days:
            gaps.append(
                dict(
                    before_cik=earlier.cik,
                    after_cik=later.cik,
                    before=earlier.accession,
                    after=later.accession,
                    start=earlier.period_end.isoformat(),
                    end=later.period_end.isoformat(),
                )
            )
    if gaps:
        warnings.append("possible_period_gap")
    return {
        "filing_history": dict(scope="returned_rows", ciks=ciks, gaps=gaps, warnings=warnings),
        **({"data_quality": "partial"} if warnings else {}),
    }


def archive_history(
    result: SecSubmissionsResult, form: str | None, requested: int | None
) -> dict[str, Any]:
    """Add archive coverage. An unread archive in the request makes the result partial.

    Pass None for *requested* when dates or an accession bound the search. A limit
    is then only a cap, so fewer rows are not a warning.
    """
    coverage = result.coverage
    return {
        **filing_history(result.filings, form, requested),
        "submissions_coverage": coverage.model_dump(mode="json"),
        **({"data_quality": "partial"} if coverage.gaps else {}),
    }
