"""Special situations calendar (R067).

Spin-offs, lockup expiries, shareholder votes, investor days,
conferences, regulatory decisions and restructurings, each with
actual terms or a labeled estimate for its date:

- Filing events are parsed from a bounded set of EDGAR primary
  documents (8-K, 10-12B, DEF 14A/DEFA14A, S-1/424B4) and cited by
  accession, form, item and verbatim excerpt. A filing-stated date is
  ``actual_terms``; a date derived from stated terms (prospectus date
  plus a lock-up term) is ``labeled_estimate`` with the derivation in
  ``estimate_basis``. A keyword hit with no date and no terms yields
  an event with ``event_date`` null — no date is invented.
- Caller events (a PDUFA date, a conference, lockup terms from a
  prospectus the caller holds) must carry non-empty ``terms`` for an
  actual date or an ``estimate_basis`` for an estimated one; a bare
  date is rejected.
- ``announced_date`` (filing date for filing events) is kept separate
  from ``event_date``. With ``as_of``, only events announced on or
  before that date are returned, so terms published later never pose
  as known earlier; exclusions are counted in coverage.

This is a per-symbol, long-horizon, terms-carrying calendar. It is
deliberately separate from the watchlist catalyst calendar
(``get_catalyst_calendar``, a 31-day multi-symbol window), but uses
the same confirmation vocabulary: actual terms map to ``confirmed``,
labeled estimates to ``estimated``, unknown dates to ``unknown``.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.models import FinanceModel, SecFiling, SecSubmissionsCoverage

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type Kind = Literal[
    "spin_off",
    "lockup_expiry",
    "shareholder_vote",
    "investor_day",
    "conference",
    "regulatory_decision",
    "restructuring",
]
type DateStatus = Literal["actual_terms", "labeled_estimate", "unknown_date"]

_FORMS = "8-K,8-K/A,10-12B,10-12B/A,DEF 14A,DEFA14A,PRE 14A,S-1,S-1/A,424B4"
_WS = re.compile(r"\s+")
_MONTHS = {
    name: i
    for i, name in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ),
        1,
    )
}
_DATE_RE = re.compile(
    r"(January|February|March|April|May|June|July|August|September|October|"
    r"November|December)\s+(\d{1,2}),\s+(\d{4})",
    re.I,
)


class CallerEvent(FinanceModel):
    kind: Kind
    title: Label
    event_date: date | None = None
    announced_date: date | None = None
    source: Label
    definition: Label
    terms: dict[str, Any] = Field(default_factory=dict)
    estimate_basis: str | None = None

    @model_validator(mode="after")
    def _check(self) -> CallerEvent:
        if self.event_date is not None and not self.terms and not self.estimate_basis:
            raise ValueError(
                "event_date requires actual terms or an estimate_basis; a bare date is not accepted"
            )
        return self


class SpecialSituationsInputs(FinanceModel):
    events: list[CallerEvent] = Field(default_factory=list, max_length=100)
    include_provider: bool = True


class Event(FinanceModel):
    kind: Kind
    title: str
    event_date: date | None
    date_status: DateStatus
    confirmation: Literal["confirmed", "estimated", "unknown"]
    estimate_basis: str | None
    announced_date: date | None  # Filing date, or caller-stated.
    terms: dict[str, Any]
    source_type: Literal["filing", "caller"]
    source: str | None = None
    definition: str | None = None
    accession: str | None = None
    form_type: str | None = None
    item: str | None = None
    excerpt: str | None = None
    span_start: int | None = None
    span_end: int | None = None
    url: str | None = None
    notes: list[str] = Field(default_factory=list)


class Coverage(FinanceModel):
    filings_scanned: int
    filings_by_form: dict[str, int]
    documents_parsed: int
    documents_failed: int
    documents_skipped_bounded: int
    categories_searched: list[str]
    events_total: int
    events_returned: int
    excluded_announced_after_as_of: int
    excluded_unknown_announced: int
    excluded_outside_window: int
    notes: list[str]


class SpecialSituations(FinanceModel):
    symbol: str
    status: Status
    as_of: date | None
    events: list[Event]  # Event date ascending, unknown dates last.
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    submissions_coverage: SecSubmissionsCoverage | None
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.coverage.documents_parsed else [],
            rows=len(self.events),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _flat(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _parse_date(match: re.Match[str]) -> date | None:
    try:
        return date(int(match.group(3)), _MONTHS[match.group(1).casefold()], int(match.group(2)))
    except ValueError:
        return None


def _dates_near(flat: str, start: int, end: int, window: int = 320) -> list[date]:
    # Dates stated after the keyword phrase; an earlier date in the
    # same paragraph belongs to a different term.
    found = []
    for match in _DATE_RE.finditer(flat[end : end + window]):
        parsed = _parse_date(match)
        if parsed:
            found.append(parsed)
    return found


def _date_after(flat: str, pattern: str) -> date | None:
    match = re.search(pattern, flat, re.I)
    if not match:
        return None
    dates = _dates_near(flat, match.start(), match.end(), window=200)
    if dates:
        return dates[0]
    # "March 18, 2024 (the record date)" states the date first.
    before = list(_DATE_RE.finditer(flat[max(0, match.start() - 60) : match.start()]))
    return _parse_date(before[-1]) if before else None


def _excerpt(flat: str, match: re.Match[str]) -> tuple[str, int, int]:
    lo = max(0, match.start() - 160)
    hi = min(len(flat), match.end() + 320)
    return flat[lo:hi].strip(), lo, hi


def _event(
    filing: SecFiling,
    kind: Kind,
    title: str,
    event_date: date | None,
    date_status: DateStatus,
    terms: dict[str, Any],
    flat: str,
    match: re.Match[str],
    *,
    item: str | None = None,
    estimate_basis: str | None = None,
    notes: list[str] | None = None,
) -> Event:
    excerpt, lo, hi = _excerpt(flat, match)
    return Event(
        kind=kind,
        title=title,
        event_date=event_date,
        date_status=date_status,
        confirmation=(
            "confirmed"
            if date_status == "actual_terms"
            else "estimated"
            if date_status == "labeled_estimate"
            else "unknown"
        ),
        estimate_basis=estimate_basis,
        announced_date=filing.filing_date,
        terms=terms,
        source_type="filing",
        accession=filing.accession,
        form_type=filing.form_type,
        item=item,
        excerpt=excerpt,
        span_start=lo,
        span_end=hi,
        url=filing.url,
        notes=notes or [],
    )


_RATIO = (
    re.compile(
        r"(\d+(?:\.\d+)?)\s+shares?\s+of\s+[^.]{0,80}?for\s+(?:each|every)\s+"
        r"(?:(\d+(?:\.\d+)?)\s+shares?|share\b)",
        re.I,
    ),
    re.compile(
        r"(one|two|three)\s+shares?\s+of\s+[^.]{0,80}?for\s+(?:each|every)\s+"
        r"(?:(\d+(?:\.\d+)?|one|two|three|four|five|ten)\s+shares?|share\b)",
        re.I,
    ),
)
_WORD_NUM = {"one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0, "ten": 10.0}


def _spin_off(filing: SecFiling, flat: str) -> Event | None:
    match = re.search(r"spin[-\s]?(?:off|out)\b", flat, re.I)
    is_form = filing.form_type.upper().startswith("10-12B")
    if match is None and not is_form:
        return None
    if match is None:
        match = re.search(r"registration statement|form 10", flat, re.I)
        if match is None:
            return None
    terms: dict[str, Any] = {}
    for pattern in _RATIO:
        ratio = pattern.search(flat)
        if ratio:
            numerator = _WORD_NUM.get(ratio.group(1).casefold())
            denominator = (
                _WORD_NUM.get(ratio.group(2).casefold(), None)
                if ratio.group(2) and ratio.group(2).isalpha()
                else float(ratio.group(2))
                if ratio.group(2)
                else 1.0
            )
            terms["distribution_ratio"] = (
                numerator if numerator is not None else float(ratio.group(1))
            ) / (denominator or 1.0)
            terms["distribution_ratio_text"] = ratio.group(0)[:200]
            break
    record = _date_after(flat, r"record date")
    distribution = (
        _date_after(flat, r"distribution date")
        or _date_after(
            flat,
            r"distribution.{0,320}?(?:expected to occur|was effective|will occur|"
            r"occur prior to).{0,80}?\bon",
        )
        or _date_after(flat, r"completed the[^.]{0,80}?distribution")
    )
    ex_date = _date_after(flat, r"ex[-\s]distribution date|ex[-\s]date")
    for key, value in (
        ("record_date", record),
        ("distribution_date", distribution),
        ("ex_date", ex_date),
    ):
        if value:
            terms[key] = value.isoformat()
    name = re.search(
        r"spin[-\s]?(?:off|out)\s+of\s+(?:its\s+|the\s+)?([A-Z][A-Za-z0-9&.,' -]{2,60}?)"
        r"(?:\s+business|\s+segment|,|\.|;)",
        flat,
    )
    if name:
        terms["spin_off_business"] = name.group(1).strip()
    event_date = distribution or ex_date or record
    has_terms = bool(terms.get("distribution_ratio") or distribution or ex_date or is_form)
    if not has_terms and not (
        filing.form_type.upper().startswith("8-K") and record and "distribution" in flat.casefold()
    ):
        # A proxy mentioning a past spin-off beside its own meeting
        # record date is not a spin-off event.
        return None
    return _event(
        filing,
        "spin_off",
        "Spin-off" + (f" of {terms['spin_off_business']}" if "spin_off_business" in terms else ""),
        event_date,
        "actual_terms" if event_date else "unknown_date",
        terms,
        flat,
        match,
        notes=[] if event_date else ["no distribution/record/ex date stated in this document"],
    )


_LOCKUP_DAYS = re.compile(r"lock[-\s]?up[^.]{0,240}?(\d{2,3})\s*(?:calendar\s+)?days", re.I)
_LOCKUP_SHARES = re.compile(
    r"([\d,]{4,})\s+shares[^.]{0,120}?subject to (?:the\s+)?lock[-\s]?up", re.I
)


def _lockup(filing: SecFiling, flat: str) -> Event | None:
    match = re.search(r"lock[-\s]?up\b", flat, re.I)
    if match is None:
        return None
    terms: dict[str, Any] = {}
    shares = _LOCKUP_SHARES.search(flat)
    if shares:
        terms["shares_locked"] = int(shares.group(1).replace(",", ""))
    # Percent of float needs a float denominator the filing rarely
    # states beside the lockup; it stays unknown, never assumed.
    terms["pct_float"] = None
    explicit = _date_after(
        flat, r"lock[-\s]?up (?:period )?(?:will )?expir\w*|expiration of the lock[-\s]?up"
    )
    days_match = _LOCKUP_DAYS.search(flat)
    if explicit:
        terms["expiry_basis"] = "stated expiry date"
        return _event(
            filing, "lockup_expiry", "Lockup expiry", explicit, "actual_terms", terms, flat, match
        )
    if days_match and filing.form_type.upper() in ("S-1", "S-1/A", "424B4"):
        days = int(days_match.group(1))
        terms["lockup_days"] = days
        terms["prospectus_date_proxy"] = filing.filing_date.isoformat()
        return _event(
            filing,
            "lockup_expiry",
            "Lockup expiry",
            filing.filing_date + timedelta(days=days),
            "labeled_estimate",
            terms,
            flat,
            match,
            estimate_basis=(
                f"derived: this filing date {filing.filing_date} (proxy for the "
                f"prospectus date) plus the stated {days}-day lock-up term; the "
                "final prospectus date, early release and extension are not "
                "reflected, so an S-1 row is superseded by the 424B4 row"
            ),
        )
    if terms.get("shares_locked"):
        return _event(
            filing,
            "lockup_expiry",
            "Lockup expiry",
            None,
            "unknown_date",
            terms,
            flat,
            match,
            notes=["shares locked stated, but no expiry date or lock-up term in this document"],
        )
    return None


_PROPOSAL = re.compile(
    r"Proposal\s+(?:No\.\s*)?(\d{1,2})\s*[:.\-—]\s*([A-Z][^.]{4,120}?)(?:\.|\s{2,}|$)",
    re.I,
)


def _vote(filing: SecFiling, flat: str) -> Event | None:
    if not filing.form_type.upper().startswith(("DEF 14A", "DEFA14A", "PRE 14A")):
        return None
    match = re.search(r"(annual|special) meeting of (?:stockholders|shareholders)", flat, re.I)
    if match is None:
        match = re.search(r"annual meeting", flat, re.I)
    if match is None:
        return None
    meeting = _date_after(
        flat,
        r"(?:annual|special) meeting[^.]{0,160}?(?:will be held|to be held|held) on",
    ) or _date_after(flat, r"meeting date")
    proposals: list[str] = []
    seen: set[str] = set()
    for proposal in _PROPOSAL.finditer(flat):
        title = _WS.sub(" ", proposal.group(2)).strip(" -—")
        # Table-of-contents rows append page numbers and the next
        # proposal heading; cut them and drop voting-card junk.
        title = re.split(r"\s+\d{1,3}\s+Proposal No\b", title)[0]
        title = re.sub(r"\s+\d{1,3}$", "", title).strip()
        if re.search(
            r"following proposals are considered|for against abstain|non-routine matters",
            title,
            re.I,
        ):
            continue
        key = f"{proposal.group(1)}:{title.casefold()}"
        if key not in seen and len(title) >= 8:
            seen.add(key)
            proposals.append(f"Proposal {proposal.group(1)}: {title}")
        if len(proposals) >= 12:
            break
    record = _date_after(flat, r"record date")
    if meeting is None and filing.form_type.upper() == "DEFA14A":
        return None
    terms: dict[str, Any] = {"proposals": proposals}
    if record:
        terms["record_date"] = record.isoformat()
    vote_notes = []
    if not meeting:
        vote_notes.append("meeting date not extracted from this document")
    if not proposals:
        vote_notes.append("proposals not extracted from this document")
    return _event(
        filing,
        "shareholder_vote",
        "Shareholder meeting",
        meeting,
        "actual_terms" if meeting else "unknown_date",
        terms,
        flat,
        match,
        notes=vote_notes,
    )


def _investor_event(filing: SecFiling, flat: str) -> list[Event]:
    events: list[Event] = []
    match = re.search(r"investor day", flat, re.I)
    if match:
        dates = _dates_near(flat, match.start(), match.end())
        future = [d for d in dates if d >= filing.filing_date]
        event_date = future[0] if future else (dates[0] if dates else None)
        events.append(
            _event(
                filing,
                "investor_day",
                "Investor day",
                event_date,
                "actual_terms" if event_date else "unknown_date",
                {},
                flat,
                match,
                notes=[] if event_date else ["announced without a stated date in this document"],
            )
        )
    match = re.search(
        r"(?:participate|present|host|attend)[^.]{0,120}?investor conference"
        r"|investor conference[^.]{0,80}?(?:participate|present)",
        flat,
        re.I,
    )
    if match:
        dates = _dates_near(flat, match.start(), match.end())
        future = [d for d in dates if d >= filing.filing_date]
        event_date = future[0] if future else None
        if event_date:
            events.append(
                _event(
                    filing,
                    "conference",
                    "Investor conference",
                    event_date,
                    "actual_terms",
                    {},
                    flat,
                    match,
                )
            )
    return events


def _regulatory(filing: SecFiling, flat: str) -> Event | None:
    match = re.search(r"PDUFA|target action date|prescription drug user fee act", flat, re.I)
    if match is None:
        return None
    dates = _dates_near(flat, match.start(), match.end())
    future = [d for d in dates if d >= filing.filing_date]
    event_date = future[0] if future else (dates[0] if dates else None)
    terms: dict[str, Any] = {"agency": "FDA", "decision": "PDUFA target action date"}
    return _event(
        filing,
        "regulatory_decision",
        "FDA PDUFA decision",
        event_date,
        "actual_terms" if event_date else "unknown_date",
        terms,
        flat,
        match,
        notes=[] if event_date else ["PDUFA mentioned without a stated date in this document"],
    )


_CHARGES = re.compile(
    r"\$\s*([\d,]+(?:\.\d+)?)\s*(billion|million)\b[^.]{0,120}?"
    r"(?:charge|restructuring|costs?)"
    r"|(?:charge|restructuring)[^.]{0,120}?\$\s*([\d,]+(?:\.\d+)?)\s*(billion|million)\b",
    re.I,
)


def _restructuring(filing: SecFiling, flat: str) -> Event | None:
    item = "2.05" if "2.05" in filing.items else None
    match = re.search(r"Item\s+2\.05\b[^.]{0,120}", flat, re.I) if item else None
    if match is None and item:
        match = re.search(r"restructuring", flat, re.I)
    if match is None:
        return None
    terms: dict[str, Any] = {}
    charges = _CHARGES.search(flat)
    if charges:
        amount = charges.group(1) or charges.group(3)
        scale = charges.group(2) or charges.group(4)
        terms["charges_amount"] = float(amount.replace(",", "")) * (
            1e9 if scale.casefold() == "billion" else 1e6
        )
        terms["charges_currency"] = "USD"
        terms["charges_text"] = charges.group(0)[:200]
    workforce = re.search(
        r"(?:reduc\w+|eliminat\w+)[^.]{0,80}?([\d,]+)\s+(?:positions|jobs|employees)",
        flat,
        re.I,
    )
    if workforce:
        terms["positions_affected"] = int(workforce.group(1).replace(",", ""))
    completion = _date_after(
        flat, r"(?:expected to be |to be )?completed by|completion (?:is )?expected"
    )
    if completion:
        terms["expected_completion_date"] = completion.isoformat()
        return _event(
            filing,
            "restructuring",
            "Restructuring (8-K Item 2.05)",
            completion,
            "labeled_estimate",
            terms,
            flat,
            match,
            item=item,
            estimate_basis="issuer-stated expected completion date in the Item 2.05 disclosure",
        )
    return _event(
        filing,
        "restructuring",
        "Restructuring (8-K Item 2.05)",
        None,
        "unknown_date",
        terms,
        flat,
        match,
        item=item,
        notes=["no completion date stated; announced_date is the 8-K filing date"],
    )


def parse_special(filing: SecFiling, text: str | None) -> list[Event]:
    """Special-situation events from one filing's primary document."""
    if not text:
        # Item codes alone still index a restructuring, without a date.
        if "2.05" in filing.items:
            return [
                Event(
                    kind="restructuring",
                    title="Restructuring (8-K Item 2.05)",
                    event_date=None,
                    date_status="unknown_date",
                    confirmation="unknown",
                    estimate_basis=None,
                    announced_date=filing.filing_date,
                    terms={},
                    source_type="filing",
                    accession=filing.accession,
                    form_type=filing.form_type,
                    item="2.05",
                    url=filing.url,
                    notes=["document outside the parse bound; item code only"],
                )
            ]
        return []
    flat = _flat(text)
    events: list[Event] = []
    for parsed in (
        _spin_off(filing, flat),
        _lockup(filing, flat),
        _vote(filing, flat),
        _regulatory(filing, flat),
        _restructuring(filing, flat),
    ):
        if parsed is not None:
            events.append(parsed)
    events.extend(_investor_event(filing, flat))
    return events


def build_special_situations(
    client: OneFinanceClient,
    symbol: str,
    *,
    since: date | None = None,
    until: date | None = None,
    as_of: date | None = None,
    limit: int = 50,
    offset: int = 0,
    max_documents: int = 12,
    max_archives: int = 8,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> SpecialSituations:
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
        parsed = SpecialSituationsInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    limitations = [
        "every date carries actual terms or a labeled estimate; a "
        "keyword hit without a date or terms keeps event_date null",
        "announced_date is separate from event_date; with as_of, "
        "events announced later are excluded and counted, never "
        "backdated into earlier knowledge",
        "lockup percent of float stays null unless the caller states "
        "it; a derived lockup expiry is a labeled estimate",
        "separate from the 31-day watchlist catalyst calendar; "
        "confirmation vocabulary matches it (confirmed/estimated/unknown)",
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
        notes.append("include_provider is false; only caller events were returned")

    filings.sort(key=lambda f: (f.filing_date, f.accession or ""), reverse=True)
    by_form: dict[str, int] = {}
    for filing in filings:
        by_form[filing.form_type.upper()] = by_form.get(filing.form_type.upper(), 0) + 1

    def _priority(filing: SecFiling) -> int:
        form = filing.form_type.upper()
        if form.startswith("10-12B") or form.startswith("DEF") or form == "DEFA14A":
            return 0
        if form.startswith("8-K") and "2.05" in filing.items:
            return 0
        if form in ("S-1", "S-1/A", "424B4", "PRE 14A"):
            return 1
        if form.startswith("8-K") and set(filing.items) & {"7.01", "8.01", "1.01", "2.01"}:
            return 2
        return 3

    candidates = [f for f in filings if f.url and _priority(f) < 3]
    candidates.sort(key=lambda f: (_priority(f), -f.filing_date.toordinal()))
    chosen = candidates[:max_documents]
    skipped = len(candidates) - len(chosen)
    chosen_keys = {(f.accession, f.url) for f in chosen}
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
    for filing in filings:
        if (filing.accession, filing.url) in chosen_keys or "2.05" in filing.items:
            events.extend(parse_special(filing, texts.get(filing.accession or filing.url or "")))
    for caller in parsed.events:
        caller_status: DateStatus = (
            "unknown_date"
            if caller.event_date is None
            else "labeled_estimate"
            if caller.estimate_basis
            else "actual_terms"
        )
        events.append(
            Event(
                kind=caller.kind,
                title=caller.title,
                event_date=caller.event_date,
                date_status=caller_status,
                confirmation=(
                    "confirmed"
                    if caller_status == "actual_terms"
                    else "estimated"
                    if caller_status == "labeled_estimate"
                    else "unknown"
                ),
                estimate_basis=caller.estimate_basis,
                announced_date=caller.announced_date,
                terms=caller.terms,
                source_type="caller",
                source=caller.source,
                definition=caller.definition,
            )
        )

    excluded_after = excluded_unknown = excluded_window = 0
    kept: list[Event] = []
    for event in events:
        if as_of is not None:
            if event.announced_date is None:
                excluded_unknown += 1
                continue
            if event.announced_date > as_of:
                excluded_after += 1
                continue
        if (since or until) and event.source_type == "caller":
            if (
                event.event_date is None
                or (since and event.event_date < since)
                or (until and event.event_date > until)
            ):
                excluded_window += 1
                continue
        kept.append(event)
    kept.sort(
        key=lambda e: (
            e.event_date is None,
            e.event_date or date.max,
            e.announced_date or date.max,
            e.kind,
        )
    )
    total = len(kept)
    page = kept[offset : offset + limit]
    if skipped:
        notes.append(
            f"{skipped} candidate documents were outside the "
            f"max_documents={max_documents} bound and were not parsed; "
            "Item 2.05 restructurings still appear without excerpts"
        )
    if submissions_coverage is not None and not submissions_coverage.request_satisfied:
        notes.append("submissions search was not fully satisfied; see submissions_coverage gaps")
    status: Status = (
        "unavailable"
        if not filings and parsed.include_provider and not parsed.events
        else "partial"
        if errors or skipped
        else "ok"
    )
    return SpecialSituations(
        symbol=symbol,
        status=status,
        as_of=as_of,
        events=page,
        coverage=Coverage(
            filings_scanned=len(filings),
            filings_by_form=by_form,
            documents_parsed=len(texts),
            documents_failed=failed,
            documents_skipped_bounded=skipped,
            categories_searched=[
                "spin_off (10-12B, 8-K distribution terms)",
                "lockup_expiry (S-1/424B4 lock-up terms, stated expiry)",
                "shareholder_vote (DEF 14A meeting date and proposals)",
                "investor_day / conference (8-K announcements)",
                "regulatory_decision (PDUFA target action date)",
                "restructuring (8-K Item 2.05 charges)",
            ],
            events_total=total,
            events_returned=len(page),
            excluded_announced_after_as_of=excluded_after,
            excluded_unknown_announced=excluded_unknown,
            excluded_outside_window=excluded_window,
            notes=notes,
        ),
        limitations=limitations,
        errors=errors,
        submissions_coverage=submissions_coverage,
        fetched_at=fetched_at,
    )
