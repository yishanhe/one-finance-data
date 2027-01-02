"""Public deal events: cited filing timeline, terms as stated (R095).

Announcement (8-K Item 1.01 merger/acquisition agreements), closing
(Item 2.01), termination (Item 1.02), amendments, merger proxies
(DEFM14A), tender offers (SC TO-T / SC 14D9) and deal communications
(425) are extracted from a bounded set of EDGAR documents and
returned as a chronological timeline grouped by counterparty.

Only what a filing states is reported: buyer/target roles carry
their textual basis, consideration keeps its structure (cash per
share, exchange ratio, mix, collar as disclosed), conditions and
termination terms cite their excerpt, and anything not extracted is
null with a reason. Total deal value is never computed from a
per-share price — shares-outstanding basis is usually unstated in
the announcement — and an aggregate value appears only when the
filing itself states one. Close status follows the latest decisive
filing (closed/terminated); silence is never read as a closing.
Caller supplements are preserved separately.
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
type StepKind = Literal[
    "announced",
    "amended",
    "proxy_filed",
    "tender_offer",
    "communication",
    "update",
    "closed",
    "terminated",
]

_FORMS = "8-K,8-K/A,DEFM14A,SC TO-T,SC TO-T/A,SC 14D9,425"
_WS = re.compile(r"\s+")
_MONTHS = {
    name: index
    for index, name in enumerate(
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
        start=1,
    )
}
_DATE_RE = re.compile(
    r"(January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+(\d{1,2}),\s+(\d{4})",
    re.I,
)


class Supplement(FinanceModel):
    kind: Label
    event_date: date | None = None
    description: Label
    source: Label
    definition: Label | None = None


class DealInputs(FinanceModel):
    supplements: list[Supplement] = Field(default_factory=list)
    include_provider: bool = True


class Consideration(FinanceModel):
    kind: Literal["cash", "stock", "mix", "unknown"]
    cash_per_share: float | None = None
    currency: str | None = None
    exchange_ratio: float | None = None
    aggregate_value_stated: float | None = None  # only as filed, never computed
    aggregate_value_text: str | None = None
    collar_text: str | None = None
    excerpt: str | None = None
    missing_reasons: list[str] = Field(default_factory=list)


class Conditions(FinanceModel):
    regulatory_approval: bool | None = None
    shareholder_approval: bool | None = None
    financing_condition: bool | None = None
    excerpt: str | None = None


class Termination(FinanceModel):
    fee_amount: float | None = None
    fee_currency: str | None = None
    fee_text: str | None = None
    outside_date: date | None = None
    outside_date_text: str | None = None
    excerpt: str | None = None


class DealStep(FinanceModel):
    kind: StepKind
    event_date: date | None  # agreement/closing date as stated, else period end
    filing_date: date
    form_type: str
    item: str | None
    accession: str | None
    counterparty: str | None
    buyer: str | None
    target: str | None
    role_basis: str | None
    consideration: Consideration | None = None
    conditions: Conditions | None = None
    termination: Termination | None = None
    stated_milestone: str | None = None
    excerpt: str | None
    span_start: int | None
    span_end: int | None
    url: str | None
    missing_reasons: list[str] = Field(default_factory=list)


class Deal(FinanceModel):
    counterparty: str | None
    buyer: str | None
    target: str | None
    role_basis: str | None
    status: Literal["announced", "pending", "closed", "terminated", "unknown"]
    status_basis: str
    announced_date: date | None
    closed_date: date | None
    terminated_date: date | None
    consideration: Consideration | None  # latest stated, cited in its step
    conditions: Conditions | None
    termination: Termination | None
    total_value_computed: float | None = None  # always null: basis unstated
    total_value_reason: str = (
        "not computed: shares-outstanding basis is not stated in the "
        "announcement filings; aggregate value is reported only as filed"
    )
    steps: list[DealStep]  # chronological


class Coverage(FinanceModel):
    filings_scanned: int
    filings_by_form: dict[str, int]
    documents_parsed: int
    documents_failed: int
    documents_skipped_bounded: int
    filings_without_deal_terms: int
    deals_returned: int
    steps_total: int
    steps_returned: int
    notes: list[str]


class PublicDealEvents(FinanceModel):
    symbol: str
    status: Status
    deals: list[Deal]
    timeline: list[DealStep]  # all steps, chronological, paged
    supplements: list[Supplement]
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    submissions_coverage: SecSubmissionsCoverage | None
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.coverage.filings_scanned else [],
            rows=len(self.timeline),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _flat(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _excerpt(flat: str, match: re.Match[str], context: int = 340) -> tuple[str, int, int]:
    lo = max(0, match.start() - context // 3)
    hi = min(len(flat), match.end() + context)
    return flat[lo:hi].strip(), lo, hi


def _parse_date(text: str) -> date | None:
    match = _DATE_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(3)), _MONTHS[match.group(1).lower()], int(match.group(2)))
    except ValueError:
        return None


def _money(text: str) -> float | None:
    match = re.search(r"\$([\d,]+(?:\.\d+)?)\s*(billion|million)?", text, re.I)
    if not match:
        return None
    value = float(match.group(1).replace(",", ""))
    if match.group(2):
        value *= 1e9 if match.group(2).lower() == "billion" else 1e6
    return value


_NAME = r"([A-Z][A-Za-z0-9&,' -]{2,80}?)"
_ACQUISITION_OF = re.compile(
    rf"\b(?:completed|announced|entered into[^.]{{0,80}}?to acquire|agreed to acquire|"
    rf"will acquire|acquisition of)\s+(?:its\s+)?(?:previously announced\s+)?"
    rf"(?:acquisition of\s+)?{_NAME}(?:,|\s+\(|\s+pursuant|\s+for\s)",
    re.I,
)
_MERGER_SUB_INTO = re.compile(
    rf"\bMerger Sub (?:will merge|merged) with and into {_NAME}(?:,|\s+\(|\s+with\b)",
    re.I,
)
_AGREEMENT_WITH = re.compile(
    rf"\bAgreement and Plan of Merger[^.]{{0,160}}?\bwith {_NAME}(?:,|\s+\()",
    re.I,
)
_ACQUIRE_COMPANY = re.compile(
    r"\b([A-Z][A-Za-z0-9&' -]{2,60}?)\s+"
    r"(?:will acquire|agreed to acquire|has agreed to acquire)\s+"
    r"(?:the Company|us)\b",
    re.I,
)
_COMPANY_MERGES_INTO = re.compile(
    rf"\b(?:the Company|we) will merge (?:with and )?into {_NAME}(?:,|\s+\()",
    re.I,
)
_TENDER_FOR = re.compile(
    rf"\boffer to purchase[^.]{{0,120}}?shares of {_NAME} Common Stock",
    re.I,
)


def _plausible_name(name: str) -> bool:
    # re.I makes [A-Z] match lowercase; transcripts yield fragments
    # like "that they were going to file" (CVX 425s live 2027-01-02).
    if not name or not name[0].isupper():
        return False
    lowered = f" {name.lower()} "
    return not any(
        word in lowered
        for word in (" they ", " were ", " was ", " going ", " filed ", " interview ")
    )


def _clean_name(name: str) -> str:
    cleaned = name.strip(" ,.")
    cleaned = re.sub(r"\s+(?:a|an|the)\s+(?:Delaware|Nevada|California).*$", "", cleaned)
    return cleaned.strip(" ,.")


def extract_roles(flat: str, symbol: str) -> tuple[str | None, str | None, str | None, str | None]:
    """(counterparty, buyer, target, role_basis) as worded, else nulls."""
    registrant = f"registrant ({symbol})"
    if match := _ACQUIRE_COMPANY.search(flat):
        buyer = _clean_name(match.group(1))
        if _plausible_name(buyer):
            return buyer, buyer, registrant, "counterparty stated to acquire the Company"
    if match := _COMPANY_MERGES_INTO.search(flat):
        buyer = _clean_name(match.group(1))
        if _plausible_name(buyer):
            return buyer, buyer, registrant, "Company stated to merge into counterparty"
    if match := _MERGER_SUB_INTO.search(flat):
        target = _clean_name(match.group(1))
        if _plausible_name(target):
            return (
                target,
                registrant,
                target,
                "registrant merger subsidiary merges into target",
            )
    if match := _ACQUISITION_OF.search(flat):
        target = _clean_name(match.group(1))
        if target.lower() not in ("the company", "us", "its") and _plausible_name(target):
            return target, registrant, target, "registrant acquisition of counterparty"
    if match := _TENDER_FOR.search(flat):
        target = _clean_name(match.group(1))
        if _plausible_name(target):
            return target, registrant, target, "tender offer for counterparty shares"
    if match := _AGREEMENT_WITH.search(flat):
        counterparty = _clean_name(match.group(1))
        if _plausible_name(counterparty):
            return counterparty, None, None, "merger agreement party; roles not stated"
    return None, None, None, None


_CASH_PER_SHARE = (
    re.compile(r"converted into the right to receive \$([\d,]+\.\d{2,4})\s+in cash", re.I),
    re.compile(r"\$([\d,]+\.\d{2,4})\s+(?:in cash\s+)?per share", re.I),
    re.compile(r"cash consideration of \$([\d,]+\.\d{2,4})", re.I),
    re.compile(r"offer price of \$([\d,]+\.\d{2,4})\s+per share", re.I),
)
_EXCHANGE_RATIO = (
    re.compile(r"right to receive ([\d]+\.\d+)\s+shares", re.I),
    re.compile(r"exchange ratio of ([\d]+\.\d+)", re.I),
    re.compile(r"in cash and ([\d]+\.\d+)\s+shares", re.I),
    re.compile(r"([\d]+\.\d+)\s+shares of [A-Z][^.]{0,60}?for each share", re.I),
    re.compile(r"right to receive ([\d]+\.\d+)\s*\(the [\"“]Exchange Ratio", re.I),
    re.compile(r"([\d]+\.\d+)\s+shares \(the [\"“]Exchange Ratio", re.I),
)
_AGGREGATE = re.compile(
    r"(aggregate (?:consideration|value|purchase price|transaction value)"
    r"[^.]{0,80}?\$(?:[\d,]+(?:\.\d+)?)\s*(?:billion|million)?)",
    re.I,
)
_COLLAR = re.compile(r"[^.]{0,160}\bcollar\b[^.]{0,200}", re.I)


def extract_consideration(flat: str) -> Consideration | None:
    cash = None
    cash_match = None
    for pattern in _CASH_PER_SHARE:
        if cash_match := pattern.search(flat):
            # Par value per share is not consideration.
            window = flat[max(0, cash_match.start() - 60) : cash_match.end() + 20]
            if "par value" in window.lower():
                cash_match = None
                continue
            cash = float(cash_match.group(1).replace(",", ""))
            break
    ratio = None
    ratio_match = None
    for pattern in _EXCHANGE_RATIO:
        if ratio_match := pattern.search(flat):
            ratio = float(ratio_match.group(1))
            break
    aggregate_match = _AGGREGATE.search(flat)
    collar_match = _COLLAR.search(flat)
    if cash is None and ratio is None and aggregate_match is None:
        return None
    kind: Literal["cash", "stock", "mix", "unknown"] = (
        "mix"
        if cash is not None and ratio is not None
        else "cash"
        if cash is not None
        else "stock"
        if ratio is not None
        else "unknown"
    )
    anchor = cash_match or ratio_match or aggregate_match
    reasons = []
    if cash is None and kind in ("stock", "unknown"):
        reasons.append("cash_per_share_not_stated")
    if ratio is None and kind in ("cash", "unknown"):
        reasons.append("exchange_ratio_not_stated")
    return Consideration(
        kind=kind,
        cash_per_share=cash,
        currency="USD" if cash is not None else None,
        exchange_ratio=ratio,
        aggregate_value_stated=(_money(aggregate_match.group(1)) if aggregate_match else None),
        aggregate_value_text=aggregate_match.group(1) if aggregate_match else None,
        collar_text=collar_match.group(0).strip() if collar_match else None,
        excerpt=_excerpt(flat, anchor)[0] if anchor else None,
        missing_reasons=reasons,
    )


_CONDITIONS = re.compile(r"[^.]{0,80}subject to[^.]{0,40}conditions[^.]{0,600}", re.I)


def extract_conditions(flat: str) -> Conditions | None:
    match = _CONDITIONS.search(flat)
    lowered = flat.lower()
    if match is None and "financing condition" not in lowered:
        return None
    window = (match.group(0) if match else "").lower()
    financing: bool | None = None
    if "not subject to a financing condition" in lowered or ("no financing condition" in lowered):
        financing = False
    elif "financing condition" in lowered or "subject to financing" in window:
        financing = True
    return Conditions(
        regulatory_approval=(
            True
            if re.search(
                r"regulatory (?:approval|approvals|clearance)|hsr|antitrust|"
                r"governmental (?:approval|consent)",
                window,
            )
            else None
        ),
        shareholder_approval=(
            True if re.search(r"(?:stockholder|shareholder) approval", window) else None
        ),
        financing_condition=financing,
        excerpt=match.group(0).strip() if match else None,
    )


_FEE = re.compile(r"termination fee of (\$[\d,]+(?:\.\d+)?\s*(?:billion|million)?)", re.I)
_OUTSIDE = re.compile(
    r"(?:outside date|end date)[^.]{0,120}?"
    r"((?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{1,2},\s+\d{4})",
    re.I,
)
_NOT_CONSUMMATED_BY = re.compile(
    r"not (?:been )?consummated (?:on or )?by\s+"
    r"((?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{1,2},\s+\d{4})",
    re.I,
)


def extract_termination(flat: str) -> Termination | None:
    fee_match = _FEE.search(flat)
    outside_match = _OUTSIDE.search(flat) or _NOT_CONSUMMATED_BY.search(flat)
    if fee_match is None and outside_match is None:
        return None
    anchor = fee_match or outside_match
    return Termination(
        fee_amount=_money(fee_match.group(1)) if fee_match else None,
        fee_currency="USD" if fee_match else None,
        fee_text=fee_match.group(0) if fee_match else None,
        outside_date=_parse_date(outside_match.group(1)) if outside_match else None,
        outside_date_text=outside_match.group(0) if outside_match else None,
        excerpt=_excerpt(flat, anchor)[0] if anchor else None,
    )


_DEAL_WORDS = re.compile(
    r"merger agreement|agreement and plan of merger|acquisition|tender offer|"
    r"business combination",
    re.I,
)
_AMENDED = re.compile(
    r"amendment no\.?\s*\d+\s+to the (?:merger|acquisition) agreement|"
    r"amended (?:merger|acquisition) agreement",
    re.I,
)
# Past-tense only: announcement 8-Ks describe termination *rights*
# ("termination of the Merger Agreement under certain circumstances")
# and must not read as a termination event (COF live 2027-01-02).
_TERMINATED = re.compile(
    r"(?:merger|acquisition) agreement (?:was|has been) terminated|"
    r"(?:has |have )?terminated the (?:merger|acquisition) agreement|"
    r"termination of the (?:merger|acquisition) agreement (?:was|is) effective",
    re.I,
)
# Past-tense only: "closing of the Merger" appears in future-looking
# update filings and must not read as a closing (COF live 2027-01-02).
_CLOSED = re.compile(
    r"completed (?:its |the )?(?:previously announced )?(?:acquisition|merger)|"
    r"merger (?:was|has been) consummated|"
    r"(?:acquisition|merger|transaction) (?:has )?closed\b",
    re.I,
)
_MILESTONES = (
    (
        "regulatory_approval_received",
        re.compile(r"received (?:all )?(?:required )?regulatory approval", re.I),
    ),
    (
        "shareholder_approval_received",
        re.compile(r"(?:stockholders|shareholders) (?:have )?approved", re.I),
    ),
    ("expected_close_stated", re.compile(r"expected to close", re.I)),
    ("tender_offer_commenced", re.compile(r"commenced (?:a |the )?tender offer", re.I)),
    ("tender_offer_expired", re.compile(r"tender offer (?:has )?expired", re.I)),
)


def classify_step(filing: SecFiling, flat: str) -> tuple[StepKind, str | None] | None:
    """Step kind from form/items plus stated wording; None = no deal terms."""
    form = filing.form_type.upper()
    items = set(filing.items)
    milestone = next((name for name, pattern in _MILESTONES if pattern.search(flat)), None)
    if form.startswith("8-K") and "1.02" in items and _TERMINATED.search(flat):
        return "terminated", milestone
    if form.startswith("8-K") and "2.01" in items and _DEAL_WORDS.search(flat):
        return "closed", milestone
    if _TERMINATED.search(flat) and form.startswith("8-K"):
        return "terminated", milestone
    if _AMENDED.search(flat):
        return "amended", milestone
    if form == "DEFM14A":
        return ("proxy_filed", milestone) if _DEAL_WORDS.search(flat) else None
    if form.startswith("SC TO") or form == "SC 14D9":
        return "tender_offer", milestone
    if form == "425":
        return ("communication", milestone) if _DEAL_WORDS.search(flat) else None
    if form.startswith("8-K"):
        if "1.01" in items and _DEAL_WORDS.search(flat):
            return "announced", milestone
        if _CLOSED.search(flat):
            return "closed", milestone
        if _DEAL_WORDS.search(flat) and milestone:
            return "update", milestone
        if "1.01" in items:
            return None  # material agreement, no deal wording found
    return None


_AGREEMENT_DATE = re.compile(
    r"On ((?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{1,2},\s+\d{4}),[^.]{0,200}?"
    r"(?:entered into|completed|consummated|terminated)",
    re.I,
)


def parse_deal_filing(filing: SecFiling, text: str | None, symbol: str) -> DealStep | None:
    if not text:
        return None
    flat = _flat(text)
    classified = classify_step(filing, flat)
    if classified is None:
        return None
    kind, milestone = classified
    counterparty, buyer, target, role_basis = extract_roles(flat, symbol)
    consideration = extract_consideration(flat)
    conditions = extract_conditions(flat)
    termination = extract_termination(flat)
    anchor = _DEAL_WORDS.search(flat) or _CLOSED.search(flat) or _TERMINATED.search(flat)
    excerpt = span_start = span_end = None
    if anchor:
        excerpt, span_start, span_end = _excerpt(flat, anchor)
    date_match = _AGREEMENT_DATE.search(flat)
    event_date = _parse_date(date_match.group(1)) if date_match else filing.period_end
    reasons = []
    if counterparty is None:
        reasons.append("counterparty_not_extracted")
    if buyer is None or target is None:
        reasons.append("buyer_target_roles_not_stated")
    if consideration is None and kind in ("announced", "closed", "tender_offer"):
        reasons.append("consideration_not_extracted")
    if conditions is None and kind == "announced":
        reasons.append("conditions_not_extracted")
    if termination is None and kind == "announced":
        reasons.append("termination_terms_not_extracted")
    items = [i for i in filing.items if i in ("1.01", "1.02", "2.01", "8.01")]
    return DealStep(
        kind=kind,
        event_date=event_date,
        filing_date=filing.filing_date,
        form_type=filing.form_type,
        item=items[0] if items else None,
        accession=filing.accession,
        counterparty=counterparty,
        buyer=buyer,
        target=target,
        role_basis=role_basis,
        consideration=consideration,
        conditions=conditions,
        termination=termination,
        stated_milestone=milestone,
        excerpt=excerpt,
        span_start=span_start,
        span_end=span_end,
        url=filing.url,
        missing_reasons=reasons,
    )


def _merge_termination(ordered: list[DealStep]) -> Termination | None:
    """Latest stated fee and outside date, each from its own step."""
    terms = [s.termination for s in ordered if s.termination]
    if not terms:
        return None
    fee = next((t for t in reversed(terms) if t.fee_amount is not None), None)
    outside = next((t for t in reversed(terms) if t.outside_date is not None), None)
    latest = terms[-1]
    return Termination(
        fee_amount=fee.fee_amount if fee else None,
        fee_currency=fee.fee_currency if fee else None,
        fee_text=fee.fee_text if fee else None,
        outside_date=outside.outside_date if outside else None,
        outside_date_text=outside.outside_date_text if outside else None,
        excerpt=latest.excerpt,
    )


def _group_deals(steps: list[DealStep]) -> list[Deal]:
    groups: dict[str, list[DealStep]] = {}
    for step in steps:
        key = (step.counterparty or "unknown counterparty").lower()
        # Short names (Discover) group with long names containing them.
        matched = next(
            (existing for existing in groups if existing in key or key in existing),
            key,
        )
        groups.setdefault(matched, []).append(step)
    deals: list[Deal] = []
    for group in groups.values():
        ordered = sorted(group, key=lambda s: (s.filing_date, s.accession or ""))
        decisive = [s for s in ordered if s.kind in ("closed", "terminated")]
        if decisive:
            last = decisive[-1]
            status: Literal["announced", "pending", "closed", "terminated", "unknown"] = (
                "closed" if last.kind == "closed" else "terminated"
            )
            basis = f"latest decisive filing {last.accession} ({last.form_type})"
        elif any(s.kind == "announced" for s in ordered):
            status = "pending"
            basis = "announced with no closing/termination filing in the searched window"
        else:
            status = "unknown"
            basis = "no announcement or decisive filing in the searched window"

        def latest_text(field: str) -> str | None:
            return next(
                (getattr(s, field) for s in reversed(ordered) if getattr(s, field)),
                None,
            )

        latest_consideration = next(
            (s.consideration for s in reversed(ordered) if s.consideration), None
        )
        latest_conditions = next((s.conditions for s in reversed(ordered) if s.conditions), None)
        named = next((s for s in reversed(ordered) if s.counterparty), None)
        deals.append(
            Deal(
                counterparty=named.counterparty if named else None,
                buyer=latest_text("buyer"),
                target=latest_text("target"),
                role_basis=latest_text("role_basis"),
                status=status,
                status_basis=basis,
                announced_date=next(
                    (s.event_date or s.filing_date for s in ordered if s.kind == "announced"),
                    None,
                ),
                closed_date=next(
                    (
                        s.event_date or s.filing_date
                        for s in reversed(ordered)
                        if s.kind == "closed"
                    ),
                    None,
                ),
                terminated_date=next(
                    (
                        s.event_date or s.filing_date
                        for s in reversed(ordered)
                        if s.kind == "terminated"
                    ),
                    None,
                ),
                consideration=latest_consideration,
                conditions=latest_conditions,
                termination=_merge_termination(ordered),
                steps=ordered,
            )
        )
    return sorted(
        deals,
        key=lambda d: max((s.filing_date for s in d.steps), default=date.min),
        reverse=True,
    )


def build_public_deal_events(
    client: OneFinanceClient,
    symbol: str,
    *,
    since: date | None = None,
    until: date | None = None,
    as_of: date | None = None,
    limit: int = 100,
    offset: int = 0,
    max_documents: int = 16,
    max_archives: int = 8,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> PublicDealEvents:
    symbol = normalize_symbol(symbol)
    for name, value, lo, hi in (
        ("limit", limit, 1, 500),
        ("offset", offset, 0, 10000),
        ("max_documents", max_documents, 0, 40),
        ("max_archives", max_archives, 0, 50),
    ):
        if isinstance(value, bool) or not lo <= value <= hi:
            raise InvalidArgumentError(f"Use {name} between {lo} and {hi}.")
    if since and until and since > until:
        raise InvalidArgumentError("since must not be after until.")
    try:
        parsed = DealInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    errors: dict[str, str] = {}
    notes: list[str] = []
    filings: list[SecFiling] = []
    submissions_coverage = None
    fetched_at: datetime | None = None
    effective_until = min([d for d in (until, as_of) if d], default=None)
    if parsed.include_provider:
        try:
            found = client.get_sec_filing_history(
                symbol,
                form=_FORMS,
                since=since,
                until=effective_until,
                max_archives=max_archives,
                no_cache=no_cache,
            )
            filings = [
                f
                for f in found.filings
                if (since is None or f.filing_date >= since)
                and (effective_until is None or f.filing_date <= effective_until)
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

    # Document budget: decisive/announcement filings first, then
    # proxies/tender offers, then communications.
    def _priority(filing: SecFiling) -> int:
        form = filing.form_type.upper()
        items = set(filing.items)
        if form.startswith("8-K") and items & {"1.01", "1.02", "2.01"}:
            return 0
        if form in ("DEFM14A", "SC TO-T", "SC TO-T/A", "SC 14D9"):
            return 1
        if form.startswith("8-K") and "8.01" in items:
            return 2
        if form == "425":
            return 3
        return 4

    candidates = [f for f in filings if f.url and _priority(f) < 4]
    # Newest first within each rank, ranks in order.
    candidates.sort(key=lambda f: _priority(f))
    chosen = candidates[:max_documents]
    skipped = len(candidates) - len(chosen)
    steps: list[DealStep] = []
    parsed_count = failed = without_terms = 0
    for filing in chosen:
        try:
            doc = document(client, filing, filing.url or "", no_cache)
            parsed_count += 1
        except FinanceError as exc:
            failed += 1
            errors[f"document:{filing.accession or filing.form_type}"] = exc.effective_code
            continue
        step = parse_deal_filing(filing, doc.text, symbol)
        if step is None:
            without_terms += 1
        else:
            steps.append(step)
    if skipped:
        notes.append(
            f"{skipped} candidate filings were outside the "
            f"max_documents={max_documents} bound and were not parsed; "
            "narrow since/until or raise the bound for a full timeline"
        )
    if submissions_coverage is not None and not submissions_coverage.request_satisfied:
        notes.append("submissions search was not fully satisfied; see submissions_coverage gaps")

    steps.sort(key=lambda s: (s.filing_date, s.accession or ""))
    deals = _group_deals(steps)
    page = steps[offset : offset + limit]
    status: Status = (
        "unavailable"
        if not filings and parsed.include_provider
        else "partial"
        if errors or skipped
        else "ok"
    )
    return PublicDealEvents(
        symbol=symbol,
        status=status,
        deals=deals,
        timeline=page,
        supplements=parsed.supplements,
        coverage=Coverage(
            filings_scanned=len(filings),
            filings_by_form=by_form,
            documents_parsed=parsed_count,
            documents_failed=failed,
            documents_skipped_bounded=skipped,
            filings_without_deal_terms=without_terms,
            deals_returned=len(deals),
            steps_total=len(steps),
            steps_returned=len(page),
            notes=notes,
        ),
        limitations=[
            "terms are extracted only as stated in the bounded "
            "documents; null fields carry missing_reasons and are "
            "never inferred from other filings or market data",
            "total deal value is not computed from per-share "
            "consideration (shares-outstanding basis unstated); an "
            "aggregate appears only when the filing states one",
            "status follows the latest decisive filing in the "
            "searched window; no closing filing found means pending "
            "or unknown, never closed by silence",
            "425 communications and 8.01 updates join the timeline "
            "only with deal wording or a stated milestone; the "
            "max_documents bound may omit older communications",
        ],
        errors=errors,
        submissions_coverage=submissions_coverage,
        fetched_at=fetched_at,
    )
