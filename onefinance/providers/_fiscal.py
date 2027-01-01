"""Normalize issuer periods separately from reporting and ingestion dates."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any


def optional_date(raw: Any) -> date | None:
    """Keep the provider's date component, even when followed by a time."""
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def acceptance(raw: Any) -> datetime | None:
    """Only a timestamp with a published offset identifies an instant."""
    if not isinstance(raw, str):
        return None
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return stamp.astimezone(UTC) if stamp.tzinfo is not None else None


def issuer_period(year: Any, part: Any) -> dict[str, Any]:
    """Never promote a calendar end date to an issuer FY or quarter."""
    text = str(year)
    fy = (
        int(text)
        if len(text) == 4 and text.isascii() and text.isdigit() and text[0] != "0"
        else None
    )
    label = str(part).upper()
    if label in {"1", "2", "3", "4"}:
        label = "Q" + label
    q = int(label[1]) if label in {"Q1", "Q2", "Q3", "Q4"} else None
    known = fy is not None and (q is not None or label == "FY")
    return dict(
        period=f"{fy}-{label}" if known else "unknown",
        period_basis="issuer" if known else "unknown",
        fiscal_year=fy,
        fiscal_quarter=q,
    )


def statement_period(
    *,
    year: Any,
    part: Any,
    end: date,
    start: date | None = None,
    instant: bool = False,
    filed: date | None = None,
    accepted: Any = None,
    transition: bool = False,
) -> dict[str, Any]:
    """Classify the actual span. A 53-week year and a 14-week quarter are regular."""
    fields = issuer_period(year, part)
    if instant or (start is not None and start > end):
        start = None
    days = (end - start).days + 1 if start is not None else None
    if instant:
        kind = "instant"
    elif transition:
        kind = "stub"
    elif str(part).upper() == "FY":
        kind = "annual" if days is None or 350 <= days <= 380 else "stub"
    elif (q := fields["fiscal_quarter"]) is not None:
        if days is None or 80 <= days <= 100:
            kind = "quarterly"
        elif q > 1 and 80 * q <= days <= 100 * q:
            kind = "ytd"
        else:
            kind = "stub"
    else:
        kind = "unknown"
    return dict(
        **fields,
        fiscal_date=end,
        fiscal_start=start,
        period_days=days,
        period_kind=kind,
        filing_date=filed,
        accepted_at=acceptance(accepted),
        acceptance_time_raw=accepted if isinstance(accepted, str) and accepted.strip() else None,
    )
