"""Conservative EDGAR debt and lease footnote checks for ROIC debt scope.

Parses inline XBRL balance sheets, debt disclosures, and lease placement notes
within a single issuer CIK and accession. Commercial paper alone never proves
short-term borrowing completeness; completeness or zero borrowings require
explicit same-filing evidence. Finance and operating leases are always preserved
separately with overlap classification and never added to debt balances.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from lxml import etree  # type: ignore[import-untyped]
from lxml import html as lxml_html
from pydantic import Field

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.filing_grid import Cell, Grid, cell_amount, grids, inline_amount
from onefinance.core.models import (
    BalanceSheet,
    FinanceModel,
    SecFiling,
    StatementCell,
    StatementCitation,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type UnavailabilityReason = Literal["provider_failure", "missing_document", "parse_failure"]
type ScopeStatus = Literal[
    "verified_complete", "verified_partial", "conflict", "unverified", "unavailable"
]
type ShortTermScope = Literal[
    "commercial_paper_exhausts",
    "explicit_zero",
    "reported_short_term",
    "unverified",
    "conflict",
]
type OverlapStatus = Literal["disjoint", "overlaps_debt", "unknown"]

_REL_TOLERANCE = 0.005
_REASON_PRIORITY: dict[UnavailabilityReason, int] = {
    "provider_failure": 3,
    "parse_failure": 2,
    "missing_document": 1,
}
_SCALE_WORDS = {"thousands": 3, "millions": 6, "billions": 9}
_SCALE_RE = re.compile(r"\bin\s+(thousands|millions|billions)\b", re.I)
_EXCEPT_RE = re.compile(r"\bexcept\b[^)]*", re.I)
_ZERO_FORMATS = frozenset({"", "fixed-zero", "zerodash"})
_ZERO_WORD_VALUES = frozenset({"no", "none", "zero"})
_BLOCK_TAGS = frozenset(
    {"div", "p", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6"}
)
_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(\d{1,2}),?\s+(20\d\d)\b",
    re.I,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_ST_DEBT_CAPTION_RE = re.compile(r"^short[- ]term (?:debt|borrowings?|debt and borrowings?)$", re.I)
_ST_SUBSECTION_RE = re.compile(r"\bshort[- ]term (?:debt|borrowings?)\b", re.I)
_OTHER_ST_ROW_RE = re.compile(
    r"\b(?:lines? of credit|revolving|revolvers?|notes? payable|bank (?:debt|loans?|borrowings?)|"
    r"other short[- ]term|short[- ]term (?:debt|borrowings?|loans?|notes?)|borrowings?)\b",
    re.I,
)
_NON_BORROWING_ROW_RE = re.compile(
    r"\b(?:current portion|current maturities|long[- ]term|lease|accounts? payable|"
    r"deferred|unearned|tax|compensation|accrued|commercial paper)\b",
    re.I,
)
_CP_ONLY_PROSE_RE = re.compile(
    r"(?:short[- ]term (?:debt|borrowings?)\s+(?:consists?|consisted|comprises?|comprised|"
    r"is comprised|was comprised)\s+(?:solely|exclusively|only|entirely)\s+of\s+commercial paper|"
    r"commercial paper\s+(?:is|was|represents?|represented)\s+(?:our|the company's|the)\s+only\s+"
    r"short[- ]term (?:debt|borrowing)|"
    r"no other short[- ]term (?:debt|borrowings?)(?:\s+\w+){0,5}\s+outstanding)",
    re.I,
)
_EXPLICIT_NO_ST_RE = re.compile(
    r"\bno\s+short[- ]term\s+(?:debt|borrowings?)\b(?:\s+\w+){0,6}\s*(?:issued|outstanding|drawn)?|"
    r"\bno\s+borrowings?\s+(?:issued\s+or\s+)?outstanding\b",
    re.I,
)
_EXPLICIT_NO_DEBT_RE = re.compile(
    r"\bno\s+(?:short[- ]term\s+or\s+long[- ]term\s+)?debt\s+(?:issued\s+or\s+)?outstanding\b|"
    r"\bhad\s+no\s+debt\b",
    re.I,
)
# A zero balance under one facility does not exclude other borrowings.
_FACILITY_SCOPE_RE = re.compile(
    r"\b(?:facilit(?:y|ies)|agreements?|programs?|lines? of credit|credit lines?|revolvers?|"
    r"revolving|indentures?)\b",
    re.I,
)
_OTHER_ST_PROSE_RE = re.compile(
    r"\b(?:revolving credit|credit facilit(?:y|ies)|line of credit|bank (?:loans?|borrowings?)|"
    r"other short[- ]term (?:debt|borrowings?)|notes? payable)\b",
    re.I,
)
_NEGATED_DRAW_RE = re.compile(
    r"\b(?:no|zero|none|undrawn|nothing)\s+(?:\w+\s+){0,4}"
    r"(?:borrowings?|amounts?|debt|loans?|balance|drawn|outstanding)\b|"
    r"\bno\s+(?:amounts?|borrowings?|loans?)\s+(?:were\s+)?(?:drawn|outstanding)\b|"
    r"\b\$0(?:\.0+)?\s+(?:outstanding|drawn)\b",
    re.I,
)
_DEBT_TEXT_BLOCK_TAGS = frozenset(
    {
        "us-gaap:DebtDisclosureTextBlock",
        "us-gaap:ShortTermDebtTextBlock",
        "us-gaap:LongTermDebtTextBlock",
    }
)
_DEBT_TAG_MAP: dict[str, str] = {
    "us-gaap:DebtLongtermAndShorttermCombinedAmount": "total_debt",
    "us-gaap:DebtCurrent": "current_debt",
    "us-gaap:ShortTermBorrowings": "short_term_borrowings",
    "us-gaap:CommercialPaper": "commercial_paper",
    "us-gaap:LongTermDebt": "long_term_debt",
    "us-gaap:LongTermDebtCurrent": "current_maturities",
    "us-gaap:LongTermDebtNoncurrent": "noncurrent_debt",
}
_OTHER_ST_SENTINEL_TAGS = frozenset(
    {
        "us-gaap:LineOfCredit",
        "us-gaap:LinesOfCreditCurrent",
        "us-gaap:OtherShortTermBorrowings",
        "us-gaap:NotesPayableCurrent",
        "us-gaap:ShortTermBankLoansAndNotesPayable",
        "us-gaap:ShortTermNonBankLoansAndNotesPayable",
        "us-gaap:LoansPayableCurrent",
        "us-gaap:ConvertibleDebtCurrent",
        "us-gaap:BridgeLoan",
    }
)
_COMBINED_DEBT_LEASE_TAGS = frozenset(
    {
        "us-gaap:LongTermDebtAndCapitalLeaseObligations",
        "us-gaap:LongTermDebtAndCapitalLeaseObligationsCurrent",
        "us-gaap:LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "us-gaap:DebtAndCapitalLeaseObligations",
    }
)
_ANCHOR_TAG_MAP: dict[str, str] = {
    "us-gaap:LiabilitiesCurrent": "LiabilitiesCurrent",
    "us-gaap:OtherLiabilitiesCurrent": "OtherLiabilitiesCurrent",
    "us-gaap:Liabilities": "Liabilities",
}
_LEASE_TAG_MAP: dict[str, tuple[str, str]] = {
    "us-gaap:FinanceLeaseLiability": ("finance", "total"),
    "us-gaap:FinanceLeaseLiabilityCurrent": ("finance", "current"),
    "us-gaap:FinanceLeaseLiabilityNoncurrent": ("finance", "noncurrent"),
    "us-gaap:OperatingLeaseLiability": ("operating", "total"),
    "us-gaap:OperatingLeaseLiabilityCurrent": ("operating", "current"),
    "us-gaap:OperatingLeaseLiabilityNoncurrent": ("operating", "noncurrent"),
}
_EXTENSIBLE_LEASE_MAP: dict[str, tuple[str, str]] = {
    f"us-gaap:{tag.split(':')[1]}StatementOfFinancialPositionExtensibleList": spec
    for tag, spec in _LEASE_TAG_MAP.items()
}
_NON_DEBT_LOCATIONS = frozenset(
    {
        "OtherLiabilitiesCurrent",
        "OtherLiabilitiesNoncurrent",
        "OtherCurrentLiabilitiesMember",
        "OtherNoncurrentLiabilitiesMember",
        "OtherLiabilities",
        "AccruedLiabilitiesCurrent",
        "AccruedLiabilitiesAndOtherLiabilities",
        "FinanceLeaseLiability",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
        "OperatingLeaseLiability",
        "OperatingLeaseLiabilityCurrent",
        "OperatingLeaseLiabilityNoncurrent",
        "OperatingLeaseLiabilitiesMember",
        "FinanceLeaseLiabilitiesMember",
    }
)
_CURRENT_LOCATIONS = frozenset(
    {
        "OtherLiabilitiesCurrent",
        "OtherCurrentLiabilitiesMember",
        "AccruedLiabilitiesCurrent",
        "FinanceLeaseLiabilityCurrent",
        "OperatingLeaseLiabilityCurrent",
    }
)
_NONCURRENT_LOCATIONS = frozenset(
    {
        "OtherLiabilitiesNoncurrent",
        "OtherNoncurrentLiabilitiesMember",
        "FinanceLeaseLiabilityNoncurrent",
        "OperatingLeaseLiabilityNoncurrent",
    }
)
_DEBT_LOCATION_RE = re.compile(
    r"Debt|Borrowing|NotesPayable|LineOfCredit|CapitalLeaseObligation", re.I
)
_BS_LOCATION_AXIS = "dimension:us-gaap:BalanceSheetLocationAxis"
_NOTE_HEADING_RE = re.compile(r"\bNote\s+\d+\s*[–—-]\s*Debt\b", re.I)
_NEXT_NOTE_RE = re.compile(r"\bNote\s+\d+\s*[–—-]\s*[A-Z]", re.I)


class _FilingParseError(Exception):
    """Raised only when lxml fails to parse a filing HTML document."""


class LeaseLinePlacement(FinanceModel):
    """Verified balance-sheet line placement for a lease liability component."""

    line_item: str
    classification: Literal["non_debt", "debt", "unknown"]
    amount: float | None = None
    citation: StatementCitation | None = None


class LeaseLiabilityEvidence(FinanceModel):
    """Separate finance and operating lease liabilities and debt-overlap status."""

    finance_lease_liability: float | None = None
    finance_lease_current: float | None = None
    finance_lease_noncurrent: float | None = None
    operating_lease_liability: float | None = None
    operating_lease_current: float | None = None
    operating_lease_noncurrent: float | None = None
    finance_lease_debt_overlap: OverlapStatus = "unknown"
    operating_lease_debt_overlap: OverlapStatus = "unknown"
    overlap_reason: str | None = None
    placements: tuple[LeaseLinePlacement, ...] = ()
    citations: dict[str, StatementCitation] = Field(default_factory=dict)


class BorrowingNoteEvidence(FinanceModel):
    """Cited debt-note borrowing scope and lease-overlap evidence for one date."""

    accession: str | None = None
    cik: str | None = None
    form: str | None = None
    filed: date | None = None
    fiscal_date: date
    currency: str
    scope_status: ScopeStatus
    short_term_scope: ShortTermScope = "unverified"
    short_term_borrowings: float | None = None
    basis: str | None = None
    observed: dict[str, float] = Field(default_factory=dict)
    citations: dict[str, StatementCitation] = Field(default_factory=dict)
    reconciled: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    excerpts: tuple[str, ...] = ()
    leases: LeaseLiabilityEvidence | None = None
    unavailability: UnavailabilityReason | None = None


@dataclass(frozen=True, slots=True)
class _BalanceSnapshot:
    evidence: BorrowingNoteEvidence
    anchors: dict[str, float] = field(default_factory=dict)
    other_st_sentinels: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _AccessionSnapshots:
    snapshots: Mapping[tuple[date, str], _BalanceSnapshot] = field(default_factory=dict)
    unavailability: UnavailabilityReason | None = None


@dataclass
class _DateBucket:
    debt: dict[str, tuple[float, StatementCitation, bool]] = field(default_factory=dict)
    anchors: dict[str, float] = field(default_factory=dict)
    sentinels: dict[str, float] = field(default_factory=dict)
    combined_debt_lease: set[str] = field(default_factory=set)
    bs_cp_caption_is_st_debt: bool = False
    bs_other_st_rows: list[str] = field(default_factory=list)
    bs_standalone_leases: set[tuple[str, str]] = field(default_factory=set)
    lease_totals: dict[tuple[str, str], tuple[float, StatementCitation]] = field(
        default_factory=dict
    )
    lease_locations: dict[str, list[tuple[str, float, StatementCitation]]] = field(
        default_factory=lambda: {"finance": [], "operating": []}
    )
    prose_cp_facts: list[tuple[float, int | None]] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def _tol(a: float, b: float) -> float:
    return _REL_TOLERANCE * max(abs(a), abs(b))


def _norm_text(text: str) -> str:
    return " ".join(text.replace("\u200b", "").replace("\xa0", " ").split())


def _spaced_text(node: object) -> str:
    parts: list[str] = []
    for event, elem in etree.iterwalk(node, events=("start", "end")):
        if event == "start":
            if elem.tag in _BLOCK_TAGS:
                parts.append(" ")
            if elem.text:
                parts.append(elem.text)
        else:
            if elem.tag in _BLOCK_TAGS:
                parts.append(" ")
            if elem.tail:
                parts.append(elem.tail)
    return _norm_text("".join(parts))


def _fact_amount(raw: dict[str, str]) -> float | None:
    amount = inline_amount(raw)
    if amount is not None:
        return amount
    if raw.get("xsi:nil") in ("true", "1"):
        return None
    fmt = raw.get("format", "").split(":")[-1].lower()
    txt = _norm_text(raw.get("numeric_text", "")).lower()
    if fmt == "numwordsen" and txt in _ZERO_WORD_VALUES:
        return 0.0
    return None


def _parse_iso_instant(raw: dict[str, str]) -> date | None:
    if "instant" not in raw or "startdate" in raw or "enddate" in raw:
        return None
    try:
        return date.fromisoformat(raw["instant"])
    except ValueError:
        return None


def _dims(raw: dict[str, str]) -> list[str]:
    return [k for k in raw if k.startswith("dimension:")]


def _fact_base_ok(
    raw: dict[str, str], cik: str, *, allow_bs_location_axis: bool = False
) -> tuple[date, str] | None:
    ident = raw.get("identifier", "")
    if not ident.isdigit() or ident.zfill(10) != cik:
        return None
    instant = _parse_iso_instant(raw)
    currency = raw.get("unit", "").removeprefix("iso4217:")
    if instant is None or not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    dim_keys = _dims(raw)
    if dim_keys and not (allow_bs_location_axis and dim_keys == [_BS_LOCATION_AXIS]):
        return None
    return instant, currency


def _table_scale(grid: Grid, stop_row: int) -> tuple[str | None, int | None] | None:
    exponents: set[int] = set()
    label_text: str | None = None
    for text in (grid.title, *(c.text for row in grid.rows[:stop_row] for c in row)):
        cleaned = _EXCEPT_RE.sub("", text)
        for match in _SCALE_RE.finditer(cleaned):
            label_text = label_text or match.group(0)
            exponents.add(_SCALE_WORDS[match.group(1).lower()])
    if len(exponents) > 1:
        return None
    if exponents:
        return label_text, next(iter(exponents))
    return None, None


def _cell_unit(
    raw: dict[str, str], currency: str, table_scale: tuple[str | None, int | None]
) -> tuple[str, int] | None:
    scale_str = raw.get("scale", "0")
    if not (scale_str.isdigit() and scale_str.isascii()) or (scale := int(scale_str)) > 12:
        return None
    label, exp = table_scale
    if exp is not None and exp != scale:
        return None
    return (label or (currency if scale == 0 else f"10^{scale} {currency}"), 10**scale)


def _table_fact_value(
    row: list[Cell],
    cell: Cell,
    raw: dict[str, str],
    *,
    allow_subtract_display: bool = False,
) -> tuple[float, str] | None:
    raw_val = _fact_amount(raw)
    if raw_val is None or not math.isfinite(raw_val) or raw_val < 0:
        return None
    prev = next((c for c in row if c.column + c.colspan == cell.column and not c.facts), None)
    nxt = next((c for c in row if c.column == cell.column + cell.colspan and not c.facts), None)
    displayed = cell.text.strip()
    prev_txt = prev.text.strip() if prev is not None else ""
    if prev_txt in {"(", "$(", "($"} and "(" not in displayed:
        displayed = "(" + displayed
    elif prev_txt in {"-", "−"} and not displayed.startswith(("-", "−", "(")):
        displayed = "-" + displayed
    if nxt is not None and nxt.text.strip() == ")" and ")" not in displayed:
        displayed += ")"

    cleaned = displayed.replace("\xa0", " ")
    disp_num = cell_amount([cell.model_copy(update={"text": cleaned})], cell.column)
    if disp_num is None:
        return None
    if disp_num < 0 and not allow_subtract_display:
        return None
    compact = cleaned.replace(",", "").replace("$", "").replace(" ", "").replace("−", "-")
    fmt = raw.get("format", "").split(":")[-1]
    if raw_val == 0.0 and disp_num == 0.0 and compact in {"—", "–", "-"} and fmt in _ZERO_FORMATS:
        return 0.0, displayed
    unsigned = (
        compact[1:-1] if compact.startswith("(") and compact.endswith(")") else compact.lstrip("+-")
    )
    raw_text = raw.get("numeric_text", "").replace(" ", "").replace(",", "")
    if not raw_text:
        return None
    try:
        if Decimal(unsigned) != Decimal(raw_text):
            return None
    except InvalidOperation:
        return None
    return 0.0 if raw_val == 0.0 else raw_val, displayed


def _citation(
    grid: Grid,
    row_label: str,
    cell: Cell,
    raw: dict[str, str],
    *,
    filing: SecFiling,
    cik: str,
    instant: date,
    currency: str,
    raw_val: float,
    displayed: str,
    unit_label: str,
    multiplier: int,
) -> StatementCitation:
    return StatementCitation(
        unit=currency,
        cik=cik,
        source_field=_norm_text(row_label),
        raw_value=raw_val,
        end=instant,
        tag=raw.get("name", ""),
        form=filing.form_type,
        filed=filing.filing_date,
        accepted_at=filing.accepted_at,
        accession=filing.accession,
        url=filing.url,
        cell=StatementCell(
            table=grid.number,
            row=cell.row,
            column=cell.column,
            headers=grid.headings(cell.row, cell.column),
            displayed=displayed,
            unit_label=unit_label,
            multiplier=multiplier,
        ),
    )


def _local_ref(value: str) -> str:
    return value.rsplit("#", 1)[-1].rsplit(":", 1)[-1].strip()


def _classify_location(name: str) -> Literal["non_debt", "debt", "unknown"]:
    local = _local_ref(name)
    if local in _NON_DEBT_LOCATIONS:
        return "non_debt"
    if _DEBT_LOCATION_RE.search(local):
        return "debt"
    return "unknown"


def _extract_hidden_and_prose(
    markup: str, cik: str
) -> tuple[dict[tuple[date, str, str], list[str]], str]:
    clean_markup = re.sub(r"^\s*<\?xml[^>]*\?>", "", markup)
    root = lxml_html.fromstring(clean_markup, parser=lxml_html.HTMLParser(remove_comments=True))
    contexts: dict[str, tuple[str, date | None, list[str]]] = {}
    for ctx in root.xpath("//*[@id]"):
        if ctx.tag != "xbrli:context":
            continue
        ident = ""
        instant: date | None = None
        has_duration = False
        dims: list[str] = []
        for child in ctx.iterdescendants():
            if child.tag == "xbrli:identifier":
                ident = _norm_text(child.text_content())
            elif child.tag == "xbrli:instant":
                try:
                    instant = date.fromisoformat(_norm_text(child.text_content()))
                except ValueError:
                    instant = None
            elif child.tag in ("xbrli:startdate", "xbrli:enddate"):
                has_duration = True
            elif child.get("dimension"):
                dims.append(child.get("dimension"))
        contexts[ctx.get("id")] = (ident, None if has_duration else instant, dims)

    extensible: dict[tuple[date, str, str], list[str]] = {}
    cont_by_id = {n.get("id"): n for n in root.iter("ix:continuation") if n.get("id")}
    debt_blocks: list[str] = []
    for node in root.iter("ix:nonnumeric"):
        name = node.get("name", "")
        if name in _EXTENSIBLE_LEASE_MAP:
            ctx = contexts.get(node.get("contextref", ""))
            if ctx is None:
                continue
            ident, instant, dims = ctx
            if not ident.isdigit() or ident.zfill(10) != cik or instant is None or dims:
                continue
            kind, part = _EXTENSIBLE_LEASE_MAP[name]
            targets = [_local_ref(tok) for tok in _norm_text(node.text_content()).split() if tok]
            if targets:
                extensible.setdefault((instant, kind, part), []).extend(targets)
        elif name in _DEBT_TEXT_BLOCK_TAGS:
            parts = [_spaced_text(node)]
            cont_id = node.get("continuedat")
            seen: set[str] = set()
            while cont_id and cont_id not in seen and cont_id in cont_by_id:
                seen.add(cont_id)
                cnode = cont_by_id[cont_id]
                parts.append(_spaced_text(cnode))
                cont_id = cnode.get("continuedat")
            combined = _norm_text(" ".join(p for p in parts if p))
            if combined:
                debt_blocks.append(combined)

    if debt_blocks:
        return extensible, " ".join(debt_blocks)

    for bad in root.xpath(
        "//script|//style|//*[local-name()='ix:header' or local-name()='ix:hidden']"
    ):
        bad.drop_tree()
    full_text = _spaced_text(root)
    for match in _NOTE_HEADING_RE.finditer(full_text):
        pre = full_text[max(0, match.start() - 32) : match.start()]
        if re.search(r"(?:refer to|see|in)\s+$", pre, re.I):
            continue
        snippet = full_text[match.start() : match.start() + 8000]
        nxt = _NEXT_NOTE_RE.search(snippet[25:])
        if nxt:
            snippet = snippet[: 25 + nxt.start()]
        debt_blocks.append(snippet)
    return extensible, " ".join(debt_blocks)


def _sentence_dates(sentence: str) -> set[date]:
    found: set[date] = set()
    for month, day, year in _DATE_RE.findall(sentence):
        try:
            found.add(datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y").date())
        except ValueError:
            continue
    return found


def _record_debt(
    bucket: _DateBucket, field_name: str, val: float, ref: StatementCitation, is_bs: bool
) -> None:
    existing = bucket.debt.get(field_name)
    if existing is None:
        bucket.debt[field_name] = (val, ref, is_bs)
        return
    old_val, _old_ref, old_bs = existing
    if abs(old_val - val) > _tol(old_val, val):
        bucket.conflicts.append(f"conflicting_same_filing_fact:{field_name}")
    elif is_bs and not old_bs:
        bucket.debt[field_name] = (val, ref, True)


def _record_lease_total(
    bucket: _DateBucket, kind: str, part: str, val: float, ref: StatementCitation
) -> None:
    key = (kind, part)
    existing = bucket.lease_totals.get(key)
    if existing is None:
        bucket.lease_totals[key] = (val, ref)
    elif abs(existing[0] - val) > _tol(existing[0], val):
        bucket.issues.append(f"conflicting_{kind}_lease_{part}")


def _build_lease_evidence(
    bucket: _DateBucket,
    extensible: dict[tuple[date, str, str], list[str]],
    fiscal_date: date,
) -> LeaseLiabilityEvidence | None:
    has_any = (
        bool(bucket.lease_totals)
        or bool(bucket.lease_locations["finance"])
        or bool(bucket.lease_locations["operating"])
        or bool(bucket.combined_debt_lease)
        or any(d == fiscal_date for d, _k, _p in extensible)
    )
    if not has_any:
        return None

    placements: list[LeaseLinePlacement] = []
    citations: dict[str, StatementCitation] = {}
    totals: dict[str, dict[str, float]] = {"finance": {}, "operating": {}}
    overlaps: dict[str, OverlapStatus] = {"finance": "unknown", "operating": "unknown"}
    reasons: list[str] = []

    for kind in ("finance", "operating"):
        kind_issue = False
        for part in ("total", "current", "noncurrent"):
            entry = bucket.lease_totals.get((kind, part))
            if entry is not None:
                totals[kind][part] = entry[0]
                key = f"{kind}_lease_liability" if part == "total" else f"{kind}_lease_{part}"
                citations[key] = entry[1]

        loc_entries = bucket.lease_locations[kind]
        if loc_entries:
            cur_sum = 0.0
            noncur_sum = 0.0
            all_cur_noncur = True
            for member, amt, ref in loc_entries:
                cls = _classify_location(member)
                placements.append(
                    LeaseLinePlacement(
                        line_item=member, classification=cls, amount=amt, citation=ref
                    )
                )
                if member in _CURRENT_LOCATIONS:
                    cur_sum += amt
                elif member in _NONCURRENT_LOCATIONS:
                    noncur_sum += amt
                else:
                    all_cur_noncur = False
            if all_cur_noncur and "current" not in totals[kind] and cur_sum > 0:
                totals[kind]["current"] = cur_sum
            if all_cur_noncur and "noncurrent" not in totals[kind] and noncur_sum > 0:
                totals[kind]["noncurrent"] = noncur_sum

        if (
            "total" not in totals[kind]
            and "current" in totals[kind]
            and "noncurrent" in totals[kind]
        ):
            totals[kind]["total"] = totals[kind]["current"] + totals[kind]["noncurrent"]
        elif (
            "total" in totals[kind]
            and "current" in totals[kind]
            and "noncurrent" in totals[kind]
            and abs(totals[kind]["total"] - (totals[kind]["current"] + totals[kind]["noncurrent"]))
            > _tol(totals[kind]["total"], totals[kind]["current"] + totals[kind]["noncurrent"])
        ):
            kind_issue = True
            reasons.append(f"unreconciled_{kind}_lease_components")

        if any(f"conflicting_{kind}_lease_" in iss for iss in bucket.issues):
            kind_issue = True
            reasons.append(f"conflicting_{kind}_lease_fact")

        # Collect line-item classifications from ExtensibleList and standalone BS rows.
        ext_classes: dict[str, list[Literal["non_debt", "debt", "unknown"]]] = {}
        for part in ("total", "current", "noncurrent"):
            targets = extensible.get((fiscal_date, kind, part), [])
            for tgt in targets:
                cls = _classify_location(tgt)
                ext_classes.setdefault(part, []).append(cls)
                placements.append(
                    LeaseLinePlacement(
                        line_item=tgt,
                        classification=cls,
                        amount=totals[kind].get(part),
                        citation=citations.get(
                            f"{kind}_lease_liability" if part == "total" else f"{kind}_lease_{part}"
                        ),
                    )
                )
            if (kind, part) in bucket.bs_standalone_leases:
                ext_classes.setdefault(part, []).append("non_debt")

        loc_classes = [_classify_location(m) for m, _a, _r in loc_entries]
        if (
            (kind == "finance" and bucket.combined_debt_lease)
            or "debt" in loc_classes
            or any("debt" in vals for vals in ext_classes.values())
        ):
            overlaps[kind] = "overlaps_debt"
            reasons.append(f"{kind}_lease_mapped_to_debt_line")
        elif kind_issue:
            overlaps[kind] = "unknown"
        elif loc_entries and all(cls == "non_debt" for cls in loc_classes):
            loc_total = sum(a for _m, a, _r in loc_entries)
            if "total" in totals[kind] and abs(loc_total - totals[kind]["total"]) <= _tol(
                loc_total, totals[kind]["total"]
            ):
                overlaps[kind] = "disjoint"
            else:
                overlaps[kind] = "unknown"
                reasons.append(f"{kind}_lease_location_sum_mismatch")
        elif (
            "total" in ext_classes
            and ext_classes["total"]
            and all(c == "non_debt" for c in ext_classes["total"])
        ):
            overlaps[kind] = "disjoint"
        elif (
            "current" in ext_classes
            and "noncurrent" in ext_classes
            and "current" in totals[kind]
            and "noncurrent" in totals[kind]
            and all(c == "non_debt" for c in ext_classes["current"])
            and all(c == "non_debt" for c in ext_classes["noncurrent"])
        ):
            overlaps[kind] = "disjoint"
        else:
            overlaps[kind] = "unknown"
            reasons.append(f"{kind}_lease_bs_line_unverified")

    return LeaseLiabilityEvidence(
        finance_lease_liability=totals["finance"].get("total"),
        finance_lease_current=totals["finance"].get("current"),
        finance_lease_noncurrent=totals["finance"].get("noncurrent"),
        operating_lease_liability=totals["operating"].get("total"),
        operating_lease_current=totals["operating"].get("current"),
        operating_lease_noncurrent=totals["operating"].get("noncurrent"),
        finance_lease_debt_overlap=overlaps["finance"],
        operating_lease_debt_overlap=overlaps["operating"],
        overlap_reason=";".join(dict.fromkeys(reasons)) if reasons else None,
        placements=tuple(placements),
        citations=citations,
    )


def _prose_agrees(bs_val: float, prose_facts: list[tuple[float, int | None]]) -> bool | None:
    if not prose_facts:
        return None
    for pval, decimals in prose_facts:
        round_tol = 0.5 * (10.0 ** (-decimals)) + 1.0 if decimals is not None else 0.0
        if abs(bs_val - pval) > max(_tol(bs_val, pval), round_tol):
            return False
    return True


def _evaluate_snapshot(
    filing: SecFiling,
    cik: str,
    fiscal_date: date,
    currency: str,
    bucket: _DateBucket,
    debt_prose: str,
    extensible: dict[tuple[date, str, str], list[str]],
) -> _BalanceSnapshot:
    observed = {k: v for k, (v, _ref, _bs) in bucket.debt.items()}
    citations = {k: ref for k, (_v, ref, _bs) in bucket.debt.items()}
    reconciled: list[str] = []
    issues = list(bucket.issues)
    excerpts: list[str] = []
    leases = _build_lease_evidence(bucket, extensible, fiscal_date)

    if bucket.conflicts:
        return _BalanceSnapshot(
            evidence=BorrowingNoteEvidence(
                accession=filing.accession,
                cik=cik,
                form=filing.form_type,
                filed=filing.filing_date,
                fiscal_date=fiscal_date,
                currency=currency,
                scope_status="conflict",
                short_term_scope="conflict",
                basis=bucket.conflicts[0],
                observed=observed,
                citations=citations,
                issues=tuple(dict.fromkeys([*bucket.conflicts, *issues])),
                leases=leases,
            ),
            anchors=dict(bucket.anchors),
            other_st_sentinels=dict(bucket.sentinels),
        )

    if (
        "long_term_debt" in observed
        and "current_maturities" in observed
        and "noncurrent_debt" in observed
    ):
        lt_sum = observed["current_maturities"] + observed["noncurrent_debt"]
        if abs(observed["long_term_debt"] - lt_sum) > _tol(observed["long_term_debt"], lt_sum):
            return _BalanceSnapshot(
                evidence=BorrowingNoteEvidence(
                    accession=filing.accession,
                    cik=cik,
                    form=filing.form_type,
                    filed=filing.filing_date,
                    fiscal_date=fiscal_date,
                    currency=currency,
                    scope_status="conflict",
                    short_term_scope="conflict",
                    basis="unreconciled_current_maturities",
                    observed=observed,
                    citations=citations,
                    issues=tuple(dict.fromkeys(["unreconciled_current_maturities", *issues])),
                    leases=leases,
                ),
                anchors=dict(bucket.anchors),
                other_st_sentinels=dict(bucket.sentinels),
            )
        reconciled.append("long_term_debt == current_maturities + noncurrent_debt")

    if "short_term_borrowings" in observed and "commercial_paper" in observed:
        if observed["commercial_paper"] > observed["short_term_borrowings"] + _tol(
            observed["short_term_borrowings"], observed["commercial_paper"]
        ):
            return _BalanceSnapshot(
                evidence=BorrowingNoteEvidence(
                    accession=filing.accession,
                    cik=cik,
                    form=filing.form_type,
                    filed=filing.filing_date,
                    fiscal_date=fiscal_date,
                    currency=currency,
                    scope_status="conflict",
                    short_term_scope="conflict",
                    basis="commercial_paper_exceeds_short_term_borrowings",
                    observed=observed,
                    citations=citations,
                    issues=tuple(
                        dict.fromkeys(["commercial_paper_exceeds_short_term_borrowings", *issues])
                    ),
                    leases=leases,
                ),
                anchors=dict(bucket.anchors),
                other_st_sentinels=dict(bucket.sentinels),
            )

    pos_sentinels = sorted(tag for tag, val in bucket.sentinels.items() if val > 0)
    if pos_sentinels:
        issues.extend(f"other_short_term_borrowing_fact_present:{tag}" for tag in pos_sentinels)
    if bucket.bs_other_st_rows:
        issues.append("other_short_term_borrowing_bs_row")

    sentences = [s for s in _SENTENCE_SPLIT_RE.split(debt_prose) if s] if debt_prose else []
    date_sentences = [s for s in sentences if fiscal_date in _sentence_dates(s)]
    has_st_subsection = bool(_ST_SUBSECTION_RE.search(debt_prose))
    other_st_draw = any(
        _OTHER_ST_PROSE_RE.search(s) and not _NEGATED_DRAW_RE.search(s) for s in date_sentences
    )
    if other_st_draw:
        issues.append("other_short_term_borrowing_disclosed_in_note")

    issuer_wide = [s for s in date_sentences if not _FACILITY_SCOPE_RE.search(s)]
    cp_only_hit = next((s for s in issuer_wide if _CP_ONLY_PROSE_RE.search(s)), None)
    no_st_hit = next((s for s in issuer_wide if _EXPLICIT_NO_ST_RE.search(s)), None)
    no_debt_hit = next((s for s in issuer_wide if _EXPLICIT_NO_DEBT_RE.search(s)), None)
    cp_prose_hit = next((s for s in date_sentences if "commercial paper" in s.lower()), None)
    blocked_other_st = bool(pos_sentinels or bucket.bs_other_st_rows or other_st_draw)

    prose_match = (
        _prose_agrees(observed["commercial_paper"], bucket.prose_cp_facts)
        if "commercial_paper" in observed
        else None
    )
    if prose_match is False:
        return _BalanceSnapshot(
            evidence=BorrowingNoteEvidence(
                accession=filing.accession,
                cik=cik,
                form=filing.form_type,
                filed=filing.filing_date,
                fiscal_date=fiscal_date,
                currency=currency,
                scope_status="conflict",
                short_term_scope="conflict",
                basis="conflicting_commercial_paper_note_amount",
                observed=observed,
                citations=citations,
                issues=tuple(dict.fromkeys(["conflicting_commercial_paper_note_amount", *issues])),
                leases=leases,
            ),
            anchors=dict(bucket.anchors),
            other_st_sentinels=dict(bucket.sentinels),
        )

    scope_status: ScopeStatus
    st_scope: ShortTermScope
    st_value: float | None = None
    basis: str | None = None

    if "short_term_borrowings" in observed:
        scope_status = "verified_complete"
        st_scope = "reported_short_term"
        st_value = observed["short_term_borrowings"]
        basis = "reported_short_term_borrowings"
    elif (cp_only_hit or no_st_hit or no_debt_hit) and blocked_other_st:
        scope_status = "conflict"
        st_scope = "conflict"
        basis = "conflicting_no_other_short_term_borrowing_disclosure"
        if cp_only_hit or no_st_hit or no_debt_hit:
            excerpts.append((cp_only_hit or no_st_hit or no_debt_hit or "")[:280])
    elif (
        "commercial_paper" in observed
        and bucket.bs_cp_caption_is_st_debt
        and not blocked_other_st
        and (has_st_subsection or cp_prose_hit is not None)
    ):
        scope_status = "verified_complete"
        st_scope = "commercial_paper_exhausts"
        st_value = observed["commercial_paper"]
        basis = "balance_sheet_short_term_debt_caption_and_note"
        reconciled.append("short_term_borrowings == commercial_paper (BS Short-term debt caption)")
        if cp_prose_hit is not None:
            excerpts.append(cp_prose_hit[:280])
    elif "commercial_paper" in observed and cp_only_hit is not None and not blocked_other_st:
        scope_status = "verified_complete"
        st_scope = "commercial_paper_exhausts"
        st_value = observed["commercial_paper"]
        basis = "explicit_debt_note_cp_only"
        reconciled.append("short_term_borrowings == commercial_paper (explicit debt note)")
        excerpts.append(cp_only_hit[:280])
    elif no_st_hit is not None and not blocked_other_st:
        pos_st = any(observed.get(k, 0.0) > 0 for k in ("commercial_paper", "current_debt"))
        if pos_st:
            scope_status = "conflict"
            st_scope = "conflict"
            basis = "conflicting_explicit_zero_short_term_disclosure"
        else:
            scope_status = "verified_complete"
            st_scope = "explicit_zero"
            st_value = 0.0
            basis = "explicit_debt_note_no_short_term_borrowings"
            reconciled.append("short_term_borrowings == 0 (explicit debt note)")
        excerpts.append(no_st_hit[:280])
    elif no_debt_hit is not None and not blocked_other_st:
        pos_any = any(v > 0 for v in observed.values())
        if pos_any:
            scope_status = "conflict"
            st_scope = "conflict"
            basis = "conflicting_explicit_no_debt_disclosure"
        else:
            scope_status = "verified_complete"
            st_scope = "explicit_zero"
            st_value = 0.0
            basis = "explicit_debt_note_no_debt"
            reconciled.append("total_debt == 0 (explicit debt note)")
        excerpts.append(no_debt_hit[:280])
    else:
        st_scope = "unverified"
        scope_status = "verified_partial" if (observed or leases is not None) else "unverified"
        if "commercial_paper" in observed:
            basis = "commercial_paper_only_no_exhaustiveness_evidence"
        elif any(
            k in observed for k in ("long_term_debt", "current_maturities", "noncurrent_debt")
        ):
            basis = "omitted_short_term_debt_not_disclosed_as_zero"
        else:
            basis = "no_borrowing_scope_evidence"

    return _BalanceSnapshot(
        evidence=BorrowingNoteEvidence(
            accession=filing.accession,
            cik=cik,
            form=filing.form_type,
            filed=filing.filing_date,
            fiscal_date=fiscal_date,
            currency=currency,
            scope_status=scope_status,
            short_term_scope=st_scope,
            short_term_borrowings=st_value,
            basis=basis,
            observed=observed,
            citations=citations,
            reconciled=tuple(reconciled),
            issues=tuple(dict.fromkeys(issues)),
            excerpts=tuple(excerpts),
            leases=leases,
        ),
        anchors=dict(bucket.anchors),
        other_st_sentinels=dict(bucket.sentinels),
    )


def extract_borrowing_notes(
    markup: str, filing: SecFiling
) -> dict[tuple[date, str], _BalanceSnapshot]:
    """Extract verified per-date borrowing scope and lease-overlap snapshots."""
    if not filing.cik or not filing.cik.isdigit() or not filing.accession:
        return {}
    cik = filing.cik.zfill(10)
    try:
        extensible, debt_prose = _extract_hidden_and_prose(markup, cik)
    except (etree.LxmlError, ValueError) as exc:
        raise _FilingParseError from exc

    buckets: dict[tuple[date, str], _DateBucket] = {}
    outside: list[dict[str, str]] = []
    grid_iter = grids(markup, resolve_facts=True, outside=outside)
    while True:
        try:
            grid = next(grid_iter)
        except StopIteration:
            break
        except (etree.LxmlError, ValueError) as exc:
            raise _FilingParseError from exc

        bs_tags = {raw.get("name", "") for row in grid.rows for cell in row for raw in cell.facts}
        is_bs = "us-gaap:LiabilitiesCurrent" in bs_tags and bool(
            {"us-gaap:Liabilities", "us-gaap:LiabilitiesAndStockholdersEquity"} & bs_tags
        )
        in_current_liab = False
        for r_idx, row in enumerate(grid.rows):
            row_label = _norm_text(row[0].text) if row else ""
            if is_bs:
                if re.search(r"\bcurrent liabilities\b", row_label, re.I) and "total" not in (
                    row_label.lower()
                ):
                    in_current_liab = True
                elif re.search(
                    r"\b(?:total current liabilities|non-?current liabilities)\b", row_label, re.I
                ):
                    in_current_liab = False
            scale_info = _table_scale(grid, r_idx + 1)
            row_has_st_debt_caption = is_bs and bool(_ST_DEBT_CAPTION_RE.fullmatch(row_label))
            row_is_other_st_candidate = (
                is_bs
                and in_current_liab
                and bool(_OTHER_ST_ROW_RE.search(row_label))
                and not _NON_BORROWING_ROW_RE.search(row_label)
            )
            row_matched_known_debt = False
            row_bs_dates: set[tuple[date, str]] = set()

            for cell in row:
                for raw in cell.facts:
                    tag = raw.get("name", "")
                    if tag in _LEASE_TAG_MAP:
                        dim_keys = _dims(raw)
                        has_bs_loc = dim_keys == [_BS_LOCATION_AXIS]
                        base = _fact_base_ok(raw, cik, allow_bs_location_axis=has_bs_loc)
                        if base is None or scale_info is None:
                            continue
                        instant, currency = base
                        unit_meta = _cell_unit(raw, currency, scale_info)
                        val_pair = _table_fact_value(row, cell, raw)
                        if unit_meta is None or val_pair is None:
                            continue
                        val, displayed = val_pair
                        unit_label, multiplier = unit_meta
                        ref = _citation(
                            grid,
                            row_label,
                            cell,
                            raw,
                            filing=filing,
                            cik=cik,
                            instant=instant,
                            currency=currency,
                            raw_val=val,
                            displayed=displayed,
                            unit_label=unit_label,
                            multiplier=multiplier,
                        )
                        bucket = buckets.setdefault((instant, currency), _DateBucket())
                        kind, part = _LEASE_TAG_MAP[tag]
                        if has_bs_loc:
                            bucket.lease_locations[kind].append(
                                (_local_ref(raw[_BS_LOCATION_AXIS]), val, ref)
                            )
                        else:
                            _record_lease_total(bucket, kind, part, val, ref)
                            if is_bs:
                                bucket.bs_standalone_leases.add((kind, part))
                        continue

                    base = _fact_base_ok(raw, cik)
                    if base is None:
                        continue
                    instant, currency = base
                    if is_bs:
                        row_bs_dates.add((instant, currency))
                    if tag in _COMBINED_DEBT_LEASE_TAGS:
                        buckets.setdefault(
                            (instant, currency), _DateBucket()
                        ).combined_debt_lease.add(tag)
                        continue
                    if (
                        tag not in _DEBT_TAG_MAP
                        and tag not in _OTHER_ST_SENTINEL_TAGS
                        and tag not in _ANCHOR_TAG_MAP
                    ):
                        continue
                    if scale_info is None:
                        continue
                    unit_meta = _cell_unit(raw, currency, scale_info)
                    allow_sub = (not is_bs) and tag == "us-gaap:LongTermDebtCurrent"
                    val_pair = _table_fact_value(row, cell, raw, allow_subtract_display=allow_sub)
                    if unit_meta is None or val_pair is None:
                        continue
                    val, displayed = val_pair
                    unit_label, multiplier = unit_meta
                    bucket = buckets.setdefault((instant, currency), _DateBucket())
                    if tag in _ANCHOR_TAG_MAP and is_bs:
                        bucket.anchors[_ANCHOR_TAG_MAP[tag]] = val
                    elif tag in _OTHER_ST_SENTINEL_TAGS:
                        bucket.sentinels[tag] = max(bucket.sentinels.get(tag, 0.0), val)
                        if is_bs:
                            row_matched_known_debt = True
                    elif tag in _DEBT_TAG_MAP:
                        ref = _citation(
                            grid,
                            row_label,
                            cell,
                            raw,
                            filing=filing,
                            cik=cik,
                            instant=instant,
                            currency=currency,
                            raw_val=val,
                            displayed=displayed,
                            unit_label=unit_label,
                            multiplier=multiplier,
                        )
                        _record_debt(bucket, _DEBT_TAG_MAP[tag], val, ref, is_bs)
                        if is_bs:
                            row_matched_known_debt = True
                            if tag == "us-gaap:CommercialPaper" and row_has_st_debt_caption:
                                bucket.bs_cp_caption_is_st_debt = True

            if row_is_other_st_candidate and not row_matched_known_debt:
                for key in row_bs_dates:
                    if not row_has_st_debt_caption:
                        buckets.setdefault(key, _DateBucket()).bs_other_st_rows.append(row_label)

    for raw in outside:
        tag = raw.get("name", "")
        if tag != "us-gaap:CommercialPaper":
            continue
        base = _fact_base_ok(raw, cik)
        if base is None:
            continue
        prose_val = _fact_amount(raw)
        if prose_val is None or not math.isfinite(prose_val) or prose_val < 0:
            continue
        dec_str = raw.get("decimals", "")
        decimals = int(dec_str) if re.fullmatch(r"-?\d+", dec_str) else None
        buckets.setdefault(base, _DateBucket()).prose_cp_facts.append((prose_val, decimals))

    return {
        (instant, currency): _evaluate_snapshot(
            filing, cik, instant, currency, bucket, debt_prose, extensible
        )
        for (instant, currency), bucket in buckets.items()
    }


def _accession_unrestated(
    prior: _BalanceSnapshot, newer: _BalanceSnapshot, sheet: BalanceSheet
) -> bool:
    for anchor, newer_val in newer.anchors.items():
        prior_val = prior.anchors.get(anchor)
        if prior_val is not None and abs(prior_val - newer_val) > _tol(prior_val, newer_val):
            return False
    for key in ("long_term_debt", "current_maturities", "noncurrent_debt", "total_debt"):
        if key in newer.evidence.observed and key in prior.evidence.observed:
            p_val, n_val = prior.evidence.observed[key], newer.evidence.observed[key]
            if abs(p_val - n_val) > _tol(p_val, n_val):
                return False
        s_val = getattr(sheet, key, None)
        if s_val is not None and key in prior.evidence.observed:
            p_val = prior.evidence.observed[key]
            if abs(p_val - float(s_val)) > _tol(p_val, float(s_val)):
                return False
    if any(val > 0 for val in newer.other_st_sentinels.values()):
        return False
    return True


class BorrowingNoteResolver:
    """Lazily fetch EDGAR 10-K/10-Q HTML per accession and cache only parsed snapshots."""

    def __init__(self, client: OneFinanceClient, symbol: str, *, no_cache: bool = False) -> None:
        self._client = client
        self._symbol = symbol
        self._no_cache = no_cache
        self._filings: dict[str, SecFiling] | None = None
        self._filings_error: UnavailabilityReason | None = None
        self._accessions: dict[str, _AccessionSnapshots] = {}

    def _ensure_filings(self) -> dict[str, SecFiling]:
        if self._filings is None:
            try:
                rows = self._client.get_sec_filings(
                    self._symbol, provider="edgar", no_cache=self._no_cache
                )
            except FinanceError:
                self._filings = {}
                self._filings_error = "provider_failure"
            else:
                self._filings = {
                    f.accession: f
                    for f in rows
                    if f.form_type.upper().startswith(("10-K", "10-Q")) and f.accession and f.url
                }
        return self._filings

    def _load_accession(self, accession: str) -> _AccessionSnapshots:
        if accession in self._accessions:
            return self._accessions[accession]
        filing = self._ensure_filings().get(accession)
        if self._filings_error is not None:
            entry = _AccessionSnapshots(unavailability=self._filings_error)
        elif filing is None or not filing.url:
            entry = _AccessionSnapshots(unavailability="missing_document")
        else:
            try:
                doc = document(self._client, filing, filing.url, self._no_cache)
            except InvalidArgumentError:
                entry = _AccessionSnapshots(unavailability="missing_document")
            except FinanceError:
                entry = _AccessionSnapshots(unavailability="provider_failure")
            else:
                if not doc.html or not doc.html.strip():
                    entry = _AccessionSnapshots(unavailability="missing_document")
                else:
                    try:
                        entry = _AccessionSnapshots(
                            snapshots=extract_borrowing_notes(doc.html, filing)
                        )
                    except _FilingParseError:
                        entry = _AccessionSnapshots(unavailability="parse_failure")
        self._accessions[accession] = entry
        return entry

    def _cited_accessions(self, sheet: BalanceSheet) -> list[str]:
        debt_fields = (
            "total_debt",
            "current_debt",
            "short_term_borrowings",
            "commercial_paper",
            "long_term_debt",
            "current_maturities",
            "noncurrent_debt",
        )
        refs = [sheet.citations[k] for k in debt_fields if k in sheet.citations]
        if not refs:
            refs = [
                sheet.citations[k]
                for k in ("total_liabilities", "current_liabilities")
                if k in sheet.citations
            ]
        by_acc: dict[str, date] = {}
        for ref in refs:
            if not ref.accession:
                continue
            filed = ref.filed or date.min
            if ref.accession not in by_acc or filed > by_acc[ref.accession]:
                by_acc[ref.accession] = filed
        if len(by_acc) > 1:
            # Resolve filing dates from the SEC index so missing ref.filed cannot invert ordering.
            filings = self._ensure_filings()
            for acc in list(by_acc):
                if acc in filings:
                    by_acc[acc] = max(by_acc[acc], filings[acc].filing_date)
        return sorted(by_acc, key=lambda acc: (by_acc[acc], acc), reverse=True)

    def resolve(
        self,
        sheet: BalanceSheet,
        *,
        expected_date: date | None = None,
        expected_currency: str | None = None,
    ) -> BorrowingNoteEvidence | None:
        """Resolve borrowing scope and lease-overlap evidence for one EDGAR balance sheet."""
        if sheet.source != "edgar":
            return None
        target_date = expected_date or sheet.fiscal_date
        target_currency = expected_currency or sheet.currency
        accessions = self._cited_accessions(sheet)
        if not accessions:
            return BorrowingNoteEvidence(
                fiscal_date=target_date,
                currency=target_currency,
                scope_status="unavailable",
                basis="missing_cited_accession",
                unavailability="missing_document",
            )

        best_error: UnavailabilityReason | None = None
        newest_snap: _BalanceSnapshot | None = None
        key = (target_date, target_currency)

        for idx, acc in enumerate(accessions):
            loaded = self._load_accession(acc)
            if loaded.unavailability is not None:
                if best_error is None or (
                    _REASON_PRIORITY[loaded.unavailability] > _REASON_PRIORITY[best_error]
                ):
                    best_error = loaded.unavailability
                continue
            snap = loaded.snapshots.get(key)
            if snap is None:
                continue
            ev = snap.evidence
            if idx == 0 or newest_snap is None:
                newest_snap = snap
                if ev.scope_status in ("verified_complete", "conflict"):
                    return ev
                continue
            if ev.scope_status == "verified_complete":
                if _accession_unrestated(snap, newest_snap, sheet):
                    return ev.model_copy(
                        update={
                            "reconciled": (
                                *ev.reconciled,
                                "prior_cited_accession_unrestated_vs_latest",
                            )
                        }
                    )
                newest_ev = newest_snap.evidence
                return newest_ev.model_copy(
                    update={
                        "issues": tuple(
                            dict.fromkeys(
                                [*newest_ev.issues, "prior_accession_superseded_by_restatement"]
                            )
                        )
                    }
                )

        if newest_snap is not None:
            return newest_snap.evidence
        return BorrowingNoteEvidence(
            fiscal_date=target_date,
            currency=target_currency,
            scope_status="unavailable",
            basis="cited_filing_unavailable" if best_error else "balance_date_not_found_in_filing",
            unavailability=best_error or "missing_document",
        )
