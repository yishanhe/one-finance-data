"""Accounting and governance events: an EDGAR evidence index (R058).

Auditor switches (8-K Item 4.01), nonreliance notices (Item 4.02),
management transitions (Item 5.02), amendments (8-K/A, 10-K/A,
10-Q/A, DEF 14A/A), material-weakness disclosure in 10-K/10-Q and
related-party disclosure state in 10-K/DEF 14A are indexed from the
issuer's EDGAR submissions (bounded archives, R132 coverage) and a
bounded number of primary documents.

Evidence and conclusions stay separate: every event cites its
accession, form, item, filing date, event/period date and a verbatim
excerpt with its span in the document text, and records only the
wording the filing itself uses (``dismissed``, ``resigned``,
``should no longer be relied upon``, ``identified a material
weakness``, ``remediated``). ``conclusion`` is always null — this
index never states that a company's accounting is or is not a
problem — and ``stated_severity`` is set only when the filing's own
severity term (material weakness / significant deficiency) appears.
A related-party *change* is reported only as a disclosure-state flip
(explicit none versus disclosed transactions) between consecutive
parsed filings of the same form family, with both citations.
Caller supplements are preserved separately and never merged.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.models import FinanceModel, SecFiling, SecSubmissionsCoverage

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type Kind = Literal[
    "auditor_change",
    "nonreliance",
    "management_transition",
    "amendment",
    "material_weakness",
    "related_party_change",
]

_FORMS = "8-K,8-K/A,10-K,10-K/A,10-Q,10-Q/A,DEF 14A,DEF 14A/A"
_ITEM_KINDS: dict[str, Kind] = {
    "4.01": "auditor_change",
    "4.02": "nonreliance",
    "5.02": "management_transition",
}
_WS = re.compile(r"\s+")


class Supplement(FinanceModel):
    kind: Label
    event_date: date | None = None
    filing_date: date | None = None
    description: Label
    source: Label
    definition: Label


class AccountingInputs(FinanceModel):
    supplements: list[Supplement] = Field(default_factory=list)
    include_provider: bool = True


class Evidence(FinanceModel):
    accession: str | None
    form_type: str
    item: str | None
    filing_date: date
    event_date: date | None  # 8-K report date / fiscal period end.
    excerpt: str | None
    span_start: int | None  # Offsets into the flattened document text.
    span_end: int | None
    url: str | None


class Event(FinanceModel):
    kind: Kind
    stated_wording: str | None  # The filing's own verb/term, verbatim-ish.
    stated_severity: str | None  # Only when the filing states the term.
    predecessor_auditor: str | None = None
    successor_auditor: str | None = None
    persons: list[str] = Field(default_factory=list)
    detail: str | None = None
    conclusion: str | None = None  # Always null: evidence, not a verdict.
    evidence: Evidence
    prior_evidence: Evidence | None = None  # For related-party flips.


class Coverage(FinanceModel):
    filings_scanned: int
    filings_by_form: dict[str, int]
    documents_parsed: int
    documents_failed: int
    documents_skipped_bounded: int
    categories_searched: list[str]
    events_total: int
    events_returned: int
    notes: list[str]


class AccountingEvents(FinanceModel):
    symbol: str
    status: Status
    events: list[Event]  # Filing-date descending, paged.
    supplements: list[Supplement]
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    submissions_coverage: SecSubmissionsCoverage | None
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.coverage.filings_scanned else [],
            rows=len(self.events),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _flat(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _excerpt(flat: str, start: int, end: int, context: int = 320) -> tuple[str, int, int]:
    lo = max(0, start - context // 3)
    hi = min(len(flat), end + context)
    return flat[lo:hi].strip(), lo, hi


def _evidence(
    filing: SecFiling,
    item: str | None,
    flat: str | None,
    match: re.Match[str] | None,
) -> Evidence:
    excerpt = span_start = span_end = None
    if flat is not None and match is not None:
        excerpt, span_start, span_end = _excerpt(flat, match.start(), match.end())
    return Evidence(
        accession=filing.accession,
        form_type=filing.form_type,
        item=item,
        filing_date=filing.filing_date,
        event_date=filing.period_end,
        excerpt=excerpt,
        span_start=span_start,
        span_end=span_end,
        url=filing.url,
    )


_ITEM_HEADING = re.compile(r"Item\s+(4\.01|4\.02|5\.02)\b[^.]{0,120}", re.I)
_AUDITOR_VERBS = ("dismissed", "resigned", "declined to stand for re-election", "engaged")
_FIRM = r"([A-Z][A-Za-z&.,' -]{2,60}?(?:LLP|LLC|P\.C\.|Inc\.|& Co\.?|Company))"
_PERSON = re.compile(
    r"(?:appointed|elected|named|resignation of|departure of|retirement of|"
    r"terminated the employment of)\s+([A-Z][a-z]+(?:\s+[A-Z]\.)?\s+[A-Z][a-z]+)",
)


def _auditor_fields(flat: str) -> tuple[str | None, str | None, str | None]:
    lowered = flat.lower()
    wording = next((v for v in _AUDITOR_VERBS if v in lowered), None)
    if wording is None and "letter of resignation" in lowered:
        wording = "resigned"
    if wording is None and "appointed" in lowered:
        wording = "appointed"
    predecessor = successor = None
    match = re.search(
        rf"(?:dismissed|resignation of|resigned[,:]?)\s+(?:its independent[^.]*?,\s*)?{_FIRM}",
        flat,
    ) or re.search(
        rf"{_FIRM}\s+(?:\([^)]*\)\s+)?(?:resigned|was dismissed|has resigned"
        r"|sent[^.]{0,80}letter of resignation)",
        flat,
    )
    if match:
        predecessor = match.group(1).strip(" ,")
    match = re.search(
        rf"(?:engaged|appointed|selected)\s+{_FIRM}\s+(?:\([^)]*\)\s+)?as\s+"
        r"(?:the Company.s\s+|its\s+)?(?:new\s+)?"
        r"independent registered public accounting firm",
        flat,
    )
    if match:
        successor = match.group(1).strip(" ,")
    return wording, predecessor, successor


def parse_8k(filing: SecFiling, text: str | None) -> list[Event]:
    """Events from one 8-K's item codes, with excerpts when parsed."""
    flat = _flat(text) if text else None
    events: list[Event] = []
    for item in filing.items:
        kind = _ITEM_KINDS.get(item)
        if kind is None:
            continue
        match = None
        if flat:
            match = next((m for m in _ITEM_HEADING.finditer(flat) if m.group(1) == item), None)
        wording = predecessor = successor = None
        persons: list[str] = []
        detail = None
        if flat and kind == "auditor_change":
            wording, predecessor, successor = _auditor_fields(flat)
        elif flat and kind == "nonreliance":
            wording = (
                "should no longer be relied upon"
                if "no longer be relied upon" in flat.lower()
                else None
            )
            periods = re.findall(
                r"(?:fiscal years?|years? ended|quarters? ended)[^.]{0,80}", flat, re.I
            )
            detail = periods[0].strip() if periods else None
        elif flat and kind == "management_transition":
            persons = list(dict.fromkeys(_PERSON.findall(flat)))[:8]
            lowered = flat.lower()
            wording = next(
                (
                    w
                    for w in ("resigned", "retired", "appointed", "elected", "terminated")
                    if w in lowered
                ),
                None,
            )
        events.append(
            Event(
                kind=kind,
                stated_wording=wording,
                stated_severity=None,
                predecessor_auditor=predecessor,
                successor_auditor=successor,
                persons=persons,
                detail=detail,
                evidence=_evidence(filing, item, flat, match),
            )
        )
    return events


_MW = re.compile(r"material weakness(?:es)?", re.I)
_MW_NONE = re.compile(
    r"(?:no|not identified any|did not identify any|were no|there were no)"
    r"[^.]{0,60}material weakness",
    re.I,
)
_MW_IDENTIFIED = re.compile(
    r"(?:identified|existed|exists|concluded[^.]{0,80})[^.]{0,80}material weakness"
    r"|material weakness[^.]{0,40}(?:existed|was identified|were identified)",
    re.I,
)
_MW_REMEDIATED = re.compile(
    r"material weakness[^.]{0,80}remediat|remediat[^.]{0,80}material weakness", re.I
)


def material_weakness_state(flat: str) -> tuple[str, re.Match[str] | None]:
    """Disclosure state as worded: identified / remediated / none / mentioned."""
    if match := _MW_IDENTIFIED.search(flat):
        if _MW_REMEDIATED.search(flat):
            return "identified_and_remediation_described", match
        return "identified", match
    if match := _MW_REMEDIATED.search(flat):
        return "remediated", match
    if match := _MW_NONE.search(flat):
        return "explicit_none", match
    if match := _MW.search(flat):
        return "mentioned", match
    return "not_mentioned", None


_RELATED_HEADINGS = (
    "Certain Relationships and Related Transactions",
    "Transactions with Related Persons",
    "Related Person Transactions",
    "Related Party Transactions",
    "Related party transactions",
)
_RELATED_NONE = re.compile(
    r"there were no (?:related[- ]party|related person) transactions"
    r"|no related[- ]party transactions (?:were|that)"
    r"|did not (?:engage in|enter into) any related[- ]party transaction",
    re.I,
)


def related_party_state(flat: str) -> tuple[str, re.Match[str] | None]:
    """explicit_none / disclosed / section_present / not_found, as worded."""
    if match := _RELATED_NONE.search(flat):
        return "explicit_none", match
    for heading in _RELATED_HEADINGS:
        if match := re.search(re.escape(heading), flat, re.I):
            window = flat[match.end() : match.end() + 1500]
            if re.search(r"\$[\d,]+|entered into|agreement with", window, re.I):
                return "disclosed", match
            return "section_present", match
    return "not_found", None


_AMENDMENT_NOTE = re.compile(r"(?:explanatory note|amendment no\.?\s*\d+)[^.]{0,240}", re.I)


def _amendment_event(filing: SecFiling, text: str | None) -> Event:
    flat = _flat(text) if text else None
    match = _AMENDMENT_NOTE.search(flat) if flat else None
    return Event(
        kind="amendment",
        stated_wording=match.group(0).strip()[:200] if match else None,
        stated_severity=None,
        detail=f"amends {filing.form_type.removesuffix('/A')}",
        evidence=_evidence(filing, None, flat, match),
    )


def build_accounting_events(
    client: OneFinanceClient,
    symbol: str,
    *,
    since: date | None = None,
    until: date | None = None,
    limit: int = 50,
    offset: int = 0,
    max_documents: int = 12,
    max_archives: int = 8,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> AccountingEvents:
    symbol = normalize_symbol(symbol)
    for name, value, lo, hi in (
        ("limit", limit, 1, 200),
        ("offset", offset, 0, 10000),
        ("max_documents", max_documents, 0, 30),
        ("max_archives", max_archives, 0, 50),
    ):
        if isinstance(value, bool) or not lo <= value <= hi:
            raise InvalidArgumentError(f"Use {name} between {lo} and {hi}.")
    if since and until and since > until:
        raise InvalidArgumentError("since must not be after until.")
    try:
        parsed = AccountingInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    limitations = [
        "evidence index only: conclusion is always null and no event "
        "states that accounting is or is not a problem",
        "material-weakness and related-party states are the filings' "
        "own wording, matched by phrase; absence of a phrase is "
        "reported as not_mentioned/not_found, not as a clean bill",
        "8-K item codes come from EDGAR submissions metadata; "
        "excerpts need the document inside the max_documents bound",
    ]
    errors: dict[str, str] = {}
    notes: list[str] = []
    filings: list[SecFiling] = []
    submissions_coverage = None
    fetched_at: datetime | None = None
    if parsed.include_provider:
        try:
            found = client.get_sec_filing_history(
                symbol,
                form=_FORMS,
                since=since,
                until=until,
                max_archives=max_archives,
                no_cache=no_cache,
            )
            filings = [
                f
                for f in found.filings
                if (since is None or f.filing_date >= since)
                and (until is None or f.filing_date <= until)
            ]
            submissions_coverage = found.coverage
            if filings:
                fetched_at = max(f.fetched_at for f in filings)
        except FinanceError as exc:
            errors["submissions"] = exc.effective_code
    else:
        notes.append("include_provider is false; only supplements were returned")

    filings.sort(key=lambda f: (f.filing_date, f.accession or ""), reverse=True)
    by_form: dict[str, int] = {}
    for filing in filings:
        by_form[filing.form_type.upper()] = by_form.get(filing.form_type.upper(), 0) + 1

    # Document budget: target-item 8-Ks and amendments first, then the
    # newest 10-K/10-Q/DEF 14A pairs for weakness/related-party state.
    def _priority(filing: SecFiling) -> tuple[int, date]:
        form = filing.form_type.upper()
        if form.startswith("8-K") and set(filing.items) & {"4.01", "4.02"}:
            rank = 0
        elif form.endswith("/A") or form in ("10-K", "DEF 14A"):
            rank = 1
        elif form == "10-Q" or (form.startswith("8-K") and "5.02" in filing.items):
            rank = 2
        else:
            rank = 3
        return rank, filing.filing_date

    candidates = [f for f in filings if f.url and _priority(f)[0] < 3]
    candidates.sort(key=_priority, reverse=True)
    # Newest first within each rank, ranks in order.
    candidates.sort(key=lambda f: _priority(f)[0])
    chosen = candidates[:max_documents]
    skipped = len(candidates) - len(chosen)
    texts: dict[str, str] = {}
    failed = 0
    for filing in chosen:
        try:
            doc = document(client, filing, filing.url or "", no_cache)
            texts[filing.accession or filing.url or ""] = doc.text
        except FinanceError as exc:
            failed += 1
            errors[f"document:{filing.accession or filing.form_type}"] = exc.effective_code

    events: list[Event] = []
    # Related-party / weakness state per form family, newest first;
    # flips compare consecutive parsed filings.
    related_seen: dict[str, tuple[str, Evidence]] = {}
    for filing in filings:
        form = filing.form_type.upper()
        text = texts.get(filing.accession or filing.url or "")
        if form.startswith("8-K"):
            events.extend(parse_8k(filing, text))
        if form.endswith("/A"):
            events.append(_amendment_event(filing, text))
        if text and form in ("10-K", "10-K/A", "10-Q", "10-Q/A"):
            flat = _flat(text)
            state, match = material_weakness_state(flat)
            if state != "not_mentioned":
                events.append(
                    Event(
                        kind="material_weakness",
                        stated_wording=state,
                        stated_severity="material weakness",
                        detail=f"{form} disclosure state as worded",
                        evidence=_evidence(filing, None, flat, match),
                    )
                )
        if text and form in ("10-K", "10-K/A", "DEF 14A", "DEF 14A/A"):
            flat = _flat(text)
            state, match = related_party_state(flat)
            family = "DEF 14A" if form.startswith("DEF") else "10-K"
            evidence = _evidence(filing, None, flat, match)
            # Filings run newest first: a stored entry is the newer
            # filing, this one its predecessor.
            newer = related_seen.get(family)
            if newer is not None:
                newer_state, newer_evidence = newer
                if {newer_state, state} == {"explicit_none", "disclosed"}:
                    events.append(
                        Event(
                            kind="related_party_change",
                            stated_wording=f"{newer_state} after {state}",
                            stated_severity=None,
                            detail=f"{family} related-party disclosure state flip",
                            evidence=newer_evidence,
                            prior_evidence=evidence,
                        )
                    )
            # Only decided states join the chain; a filing without a
            # readable section does not break consecutiveness.
            if state in ("explicit_none", "disclosed"):
                related_seen[family] = (state, evidence)

    events.sort(
        key=lambda e: (e.evidence.filing_date, e.evidence.accession or "", e.kind),
        reverse=True,
    )
    total = len(events)
    page = events[offset : offset + limit]
    if skipped:
        notes.append(
            f"{skipped} candidate documents were outside the "
            f"max_documents={max_documents} bound and were not parsed; "
            "their 8-K item events still appear without excerpts"
        )
    if submissions_coverage is not None and not submissions_coverage.request_satisfied:
        notes.append("submissions search was not fully satisfied; see submissions_coverage gaps")
    status: Status = (
        "unavailable"
        if not filings and parsed.include_provider
        else "partial"
        if errors or skipped
        else "ok"
    )
    return AccountingEvents(
        symbol=symbol,
        status=status,
        events=page,
        supplements=parsed.supplements,
        coverage=Coverage(
            filings_scanned=len(filings),
            filings_by_form=by_form,
            documents_parsed=len(texts),
            documents_failed=failed,
            documents_skipped_bounded=skipped,
            categories_searched=[
                "auditor_change (8-K 4.01)",
                "nonreliance (8-K 4.02)",
                "management_transition (8-K 5.02)",
                "amendment (8-K/A, 10-K/A, 10-Q/A, DEF 14A/A)",
                "material_weakness (10-K/10-Q wording)",
                "related_party_change (10-K/DEF 14A state flip)",
            ],
            events_total=total,
            events_returned=len(page),
            notes=notes,
        ),
        limitations=limitations,
        errors=errors,
        submissions_coverage=submissions_coverage,
        fetched_at=fetched_at,
    )
