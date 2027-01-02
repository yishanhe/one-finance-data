"""Reproducible passage changes between two EDGAR filing sections."""

from __future__ import annotations

from datetime import date, datetime
from difflib import SequenceMatcher
from itertools import accumulate
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ConfigDict

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.filing_history import filing_history, predecessor_excerpt
from onefinance.core.models import FinanceModel, SecFiling
from onefinance.providers._filing_text import SECTIONS, extract_section

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class SectionSource(FinanceModel):
    cik: str | None
    predecessor_excerpt: str | None
    accession: str
    filing_date: date
    period_end: date | None
    url: str
    title: str
    total_chars: int
    fetched_at: datetime


class Passage(FinanceModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    start: int
    end: int
    text: str


class PassageChange(FinanceModel):
    kind: Literal["changed", "removed", "added"]
    before: Passage
    after: Passage


class FilingDiff(FinanceModel):
    symbol: str
    form: str
    section: str
    before: SectionSource
    after: SectionSource
    filing_history: dict[str, Any]
    total_changes: int
    offset: int
    next_offset: int | None
    changes: list[PassageChange]

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            data_quality="partial" if self.filing_history["warnings"] else "complete",
        )


def changes(old: str, new: str) -> list[PassageChange]:
    left, right = old.splitlines(keepends=True), new.splitlines(keepends=True)
    x = list(accumulate(map(len, left), initial=0))
    y = list(accumulate(map(len, right), initial=0))
    return [
        PassageChange(
            kind="changed" if tag == "replace" else "added" if tag == "insert" else "removed",
            before=Passage(start=x[a], end=x[b], text=old[x[a] : x[b]]),
            after=Passage(start=y[c], end=y[d], text=new[y[c] : y[d]]),
        )
        for tag, a, b, c, d in SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
        if tag != "equal"
    ]


def _source(
    client: OneFinanceClient, filing: SecFiling, section: str, no_cache: bool
) -> tuple[SectionSource, str]:
    assert filing.url and filing.accession
    doc = document(client, filing, filing.url, no_cache)
    found = extract_section(doc.text, *SECTIONS[filing.form_type][section])
    if found is None:
        raise InsufficientDataError(f"No standard {section} heading in {filing.accession}.")
    if found.incorporated:
        raise InsufficientDataError(f"{section} incorporated by reference in {filing.accession}.")
    return SectionSource(
        cik=filing.cik,
        predecessor_excerpt=predecessor_excerpt(doc.text),
        accession=filing.accession,
        filing_date=filing.filing_date,
        period_end=filing.period_end,
        url=doc.url,
        title=found.title,
        total_chars=len(found.text),
        fetched_at=doc.fetched_at,
    ), found.text


def build_filing_diff(
    client: OneFinanceClient,
    symbol: str,
    *,
    form: str,
    section: str,
    before: str | None,
    before_cik: str | None,
    after: str | None,
    offset: int,
    limit: int,
    no_cache: bool,
) -> FilingDiff:
    from onefinance.core.client import _pick_filing

    form = form.strip().upper()
    if form not in SECTIONS or section not in SECTIONS["10-Q"]:
        raise InvalidArgumentError("Use a 10-K or 10-Q and a comparable section.")
    if offset < 0 or not 1 <= limit <= 100:
        raise InvalidArgumentError("Use offset >= 0 and limit between 1 and 100.")
    if before_cik is not None and (
        not before
        or not before_cik.isascii()
        or not before_cik.isdecimal()
        or len(before_cik) > 10
        or not int(before_cik)
    ):
        raise InvalidArgumentError(
            "Provide an earlier accession and a 1-10 digit nonzero before_cik."
        )
    symbol = normalize_symbol(symbol)
    recent = client.get_sec_filings(symbol, form=form, provider="edgar", no_cache=no_cache)
    recent = client._with_archived(recent, symbol, form, after, no_cache)
    if not before_cik:
        recent = client._with_archived(recent, symbol, form, before, no_cache)
    filings = [f for f in recent if f.form_type == form and f.accession and f.url]
    newer, _ = _pick_filing(filings, after)
    if not newer:
        raise InsufficientDataError(
            "No matching later report. Pass after to search older SEC archives."
        )
    candidates = filings if before is not None else filings[filings.index(newer) + 1 :]
    if before_cik:
        cik = before_cik.zfill(10)
        earlier = client.get_sec_filings(
            "CIK" + cik, form=form, provider="edgar", no_cache=no_cache
        )
        candidates = [
            f
            for f in client._with_archived(earlier, "CIK" + cik, form, before, no_cache)
            if f.cik == cik and f.accession and f.url and f.form_type == form
        ]
    older, _ = _pick_filing(candidates, before)
    if not older:
        raise InsufficientDataError(
            "No matching earlier report. Pass before to search older SEC archives."
        )
    if older.accession == newer.accession or older.filing_date >= newer.filing_date:
        raise InvalidArgumentError("Choose distinct reports with before filed earlier than after.")
    first, left = _source(client, older, section, no_cache)
    second, right = _source(client, newer, section, no_cache)
    edits = changes(left, right)
    end = offset + limit
    return FilingDiff(
        symbol=symbol,
        form=form,
        section=section,
        filing_history=filing_history([older, newer], form, 2)["filing_history"],
        before=first,
        after=second,
        offset=offset,
        next_offset=end if end < len(edits) else None,
        total_changes=len(edits),
        changes=edits[offset:end],
    )
