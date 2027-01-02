"""Ownership changes: 13F positions and 13D/13G timelines (R056).

13F holdings are read from the manager's own EDGAR submissions
(13F-HR and 13F-HR/A, bounded by ``max_filings`` and the R132 archive
search): the cover page gives the manager, report period (the holding
date), amendment state and table totals, and the information-table XML
gives each position with value and its unit, share type, put/call,
investment discretion and voting authority. Holding dates
(``period_end``) stay distinct from filing dates throughout.
Restatement amendments supersede earlier filings for the same period;
new-holdings amendments add positions. Entries, exits and share
changes compare aggregated positions (CUSIP + put/call + share type)
between the two most recent quarters.

Issuer-side coverage is separate: Schedule 13D/13G filings (current
SCHEDULE forms and legacy SC forms) are read from the issuer's
submissions as a bounded timeline, and an optional CUSIP runs one
bounded EDGAR full-text search for 13F information tables naming that
CUSIP. A liquid issuer has thousands of 13F filers in a quarter, so
the full-text result is a disclosed sample, never a holder census.
Caller-supplied position and beneficial-ownership rows are preserved
with source and definition and can drive the same quarter comparison
when provider fetching is off.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from lxml import etree  # type: ignore[import-untyped]
from pydantic import Field, ValidationError

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.models import (
    FinanceModel,
    SecFiling,
    SecFilingDocument,
    SecFullTextResult,
    SecSubmissionsCoverage,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.providers.edgar import SecEdgarProvider

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial", "unavailable"]

# 13F values are reported in dollars for filings submitted from
# 2023-01-03 (periods ending 2022-12-31 onward); earlier tables state
# thousands of dollars. The unit is disclosed per quarter either way.
_DOLLAR_VALUE_FROM = date(2022, 12, 31)


class CallerPosition(FinanceModel):
    manager: Label
    manager_cik: str | None = None
    issuer_name: Label
    cusip: str | None = None
    period_end: date
    filing_date: date | None = None
    shares: Finite | None = None
    share_type: str | None = None
    put_call: str | None = None
    value: Finite | None = None
    value_unit: Label | None = None
    source: Label
    definition: Label


class CallerBeneficial(FinanceModel):
    reporting_person: Label
    schedule: Literal["13D", "13G"]
    filing_date: date
    event_date: date | None = None
    aggregate_shares: Finite | None = None
    class_percent: Finite | None = None
    purpose: str | None = None
    source: Label
    definition: Label


class OwnershipInputs(FinanceModel):
    positions: list[CallerPosition] = Field(default_factory=list)
    beneficial: list[CallerBeneficial] = Field(default_factory=list)
    include_provider: bool = True


class Position(FinanceModel):
    manager_cik: str | None
    manager_name: str | None
    issuer_name: str
    cusip: str | None
    title_of_class: str | None
    value: float | None  # As displayed, in value_unit.
    value_unit: str | None
    value_usd: float | None  # Normalized dollars when the unit is known.
    shares: float | None
    share_type: str | None  # SH, PRN, ...
    put_call: str | None
    investment_discretion: list[str]
    other_managers: list[str]
    voting_sole: float | None
    voting_shared: float | None
    voting_none: float | None
    rows_aggregated: int
    weight_pct: float | None  # Share of the manager-quarter total value.
    period_end: date  # Holding date.
    filing_date: date
    accession: str | None
    form_type: str
    is_amendment: bool
    amendment_type: str | None
    url: str | None
    origin: Literal["edgar_13f", "edgar_fts_sample", "caller"] = "edgar_13f"


class QuarterSummary(FinanceModel):
    manager_cik: str | None
    manager_name: str | None
    period_end: date
    filing_dates: list[date]
    accessions: list[str]
    form_types: list[str]
    amendments: list[str]
    positions_count: int
    rows_count: int
    total_value_usd: float | None
    value_unit: str | None
    top1_pct: float | None
    top5_pct: float | None
    top10_pct: float | None
    hhi: float | None  # Sum of squared value weights, 0..1.
    table_entry_total: int | None
    table_value_total_displayed: float | None
    confidential_omitted: bool | None


class Change(FinanceModel):
    kind: Literal["entry", "exit", "increase", "decrease", "unchanged"]
    issuer_name: str
    cusip: str | None
    put_call: str | None
    share_type: str | None
    prior_period_end: date
    current_period_end: date
    prior_shares: float | None
    current_shares: float | None
    share_change: float | None
    share_change_pct: float | None
    prior_value_usd: float | None
    current_value_usd: float | None
    value_change_usd: float | None


class ReportingPerson(FinanceModel):
    name: str
    aggregate_shares: float | None
    class_percent: float | None
    sole_voting_power: float | None
    shared_voting_power: float | None
    sole_dispositive_power: float | None
    shared_dispositive_power: float | None
    person_type: str | None


class BeneficialFiling(FinanceModel):
    schedule: Literal["13D", "13G"]
    form_type: str
    is_amendment: bool
    amendment_no: str | None
    filing_date: date
    event_date: date | None
    accession: str | None
    issuer_name: str | None
    issuer_cik: str | None
    issuer_cusip: str | None
    reporting_persons: list[ReportingPerson]
    purpose_excerpt: str | None
    url: str | None
    parse_status: Literal["xml", "text", "unparsed"]
    parse_reason: str | None


class Coverage(FinanceModel):
    managers_searched: list[str]
    quarters_searched: list[str]
    filings_scanned: int
    amendments_seen: list[str]
    beneficial_filings_scanned: int
    fts_total_hits: int | None
    fts_sampled_managers: int
    unsearched: list[str]
    notes: list[str]


class OwnershipChanges(FinanceModel):
    symbol: str | None
    manager_cik: str | None
    cusip: str | None
    status: Status
    quarters: list[QuarterSummary]
    positions: list[Position]
    total_positions: int
    offset: int
    next_offset: int | None
    changes: list[Change]
    change_counts: dict[str, int]
    beneficial_filings: list[BeneficialFiling]
    caller_positions: list[CallerPosition]
    caller_beneficial: list[CallerBeneficial]
    coverage: Coverage
    limitations: list[str]
    missing: list[str]
    errors: dict[str, str]
    submissions_coverage: dict[str, SecSubmissionsCoverage]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.coverage.filings_scanned else [],
            rows=len(self.positions),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


# ---------------------------------------------------------------------------
# XML helpers (namespace-agnostic)
# ---------------------------------------------------------------------------


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _children(node: Any, name: str) -> list[Any]:
    return [child for child in node if _local(child.tag) == name.lower()]


def _find(node: Any, *path: str) -> Any | None:
    current = [node]
    for name in path:
        current = [child for item in current for child in _children(item, name)]
        if not current:
            return None
    return current[0]


def _text(node: Any, *path: str) -> str | None:
    found = _find(node, *path) if path else node
    if found is None:
        return None
    text = " ".join("".join(found.itertext()).split())
    return text or None


def _descendants(node: Any, name: str) -> list[Any]:
    return [item for item in node.iter() if _local(item.tag) == name.lower()]


def _float(text: str | None) -> float | None:
    if text is None:
        return None
    cleaned = text.replace(",", "").replace("$", "").strip()
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
        return None
    return float(cleaned)


def _parse_xml(raw: str) -> Any:
    return etree.fromstring(
        raw.encode(),
        parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
    )


def _value_unit(period_end: date) -> str:
    return "USD" if period_end >= _DOLLAR_VALUE_FROM else "USD thousands"


def _value_usd(value: float | None, unit: str | None) -> float | None:
    if value is None or unit is None:
        return None
    return value * 1000 if unit == "USD thousands" else value


# ---------------------------------------------------------------------------
# 13F parsing
# ---------------------------------------------------------------------------


class _Cover(FinanceModel):
    manager_name: str | None
    period_end: date | None
    is_amendment: bool
    amendment_no: str | None
    amendment_type: str | None
    table_entry_total: int | None
    table_value_total: float | None
    confidential_omitted: bool | None


def parse_13f_cover(raw: str) -> _Cover:
    root = _parse_xml(raw)
    period_text = _text(root, "formData", "coverPage", "reportCalendarOrQuarter") or _text(
        root, "headerData", "filerInfo", "periodOfReport"
    )
    period = None
    if period_text:
        for fmt in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
            try:
                period = datetime.strptime(period_text, fmt).date()
                break
            except ValueError:
                continue
    amendment = (_text(root, "formData", "coverPage", "isAmendment") or "").casefold()
    confidential = (
        _text(root, "formData", "summaryPage", "isConfidentialOmitted") or ""
    ).casefold()
    entry_total = _float(_text(root, "formData", "summaryPage", "tableEntryTotal"))
    return _Cover(
        manager_name=_text(root, "formData", "coverPage", "filingManager", "name"),
        period_end=period,
        is_amendment=amendment in {"true", "1", "y", "yes"},
        amendment_no=_text(root, "formData", "coverPage", "amendmentNo"),
        amendment_type=_text(root, "formData", "coverPage", "amendmentType"),
        table_entry_total=int(entry_total) if entry_total is not None else None,
        table_value_total=_float(_text(root, "formData", "summaryPage", "tableValueTotal")),
        confidential_omitted=(
            True
            if confidential in {"true", "1"}
            else False
            if confidential in {"false", "0"}
            else None
        ),
    )


def parse_13f_information_table(
    raw: str,
    *,
    manager_cik: str | None,
    manager_name: str | None,
    period_end: date,
    filing: SecFiling,
    is_amendment: bool,
    amendment_type: str | None,
    origin: Literal["edgar_13f", "edgar_fts_sample"] = "edgar_13f",
) -> list[Position]:
    """Parse one information table; rows stay unaggregated here."""
    root = _parse_xml(raw)
    unit = _value_unit(period_end)
    positions: list[Position] = []
    for row in _descendants(root, "infoTable"):
        issuer = _text(row, "nameOfIssuer")
        if not issuer:
            continue
        value = _float(_text(row, "value"))
        voting = _find(row, "votingAuthority")
        positions.append(
            Position(
                manager_cik=manager_cik,
                manager_name=manager_name,
                issuer_name=issuer,
                cusip=(_text(row, "cusip") or "").upper() or None,
                title_of_class=_text(row, "titleOfClass"),
                value=value,
                value_unit=unit,
                value_usd=_value_usd(value, unit),
                shares=_float(_text(row, "shrsOrPrnAmt", "sshPrnamt")),
                share_type=_text(row, "shrsOrPrnAmt", "sshPrnamtType"),
                put_call=_text(row, "putCall"),
                investment_discretion=(
                    [text] if (text := _text(row, "investmentDiscretion")) else []
                ),
                other_managers=(
                    [part.strip() for part in text.split(",") if part.strip()]
                    if (text := _text(row, "otherManager"))
                    else []
                ),
                voting_sole=_float(_text(voting, "Sole")) if voting is not None else None,
                voting_shared=_float(_text(voting, "Shared")) if voting is not None else None,
                voting_none=_float(_text(voting, "None")) if voting is not None else None,
                rows_aggregated=1,
                weight_pct=None,
                period_end=period_end,
                filing_date=filing.filing_date,
                accession=filing.accession,
                form_type=filing.form_type,
                is_amendment=is_amendment,
                amendment_type=amendment_type,
                url=filing.url,
                origin=origin,
            )
        )
    return positions


def aggregate_positions(positions: list[Position]) -> list[Position]:
    """Aggregate rows by CUSIP/issuer + put/call + share type, value-desc."""
    groups: dict[tuple[Any, ...], list[Position]] = defaultdict(list)
    for position in positions:
        key = (
            position.manager_cik,
            position.period_end,
            position.cusip or position.issuer_name.casefold(),
            position.put_call,
            position.share_type,
        )
        groups[key].append(position)
    total_by_quarter: dict[tuple[Any, ...], float] = defaultdict(float)
    for position in positions:
        if position.value_usd is not None:
            total_by_quarter[position.manager_cik, position.period_end] += position.value_usd
    aggregated: list[Position] = []
    for rows in groups.values():
        first = rows[0]

        def total(field: str) -> float | None:
            values = [getattr(row, field) for row in rows]
            return float(sum(values)) if all(value is not None for value in values) else None

        value_usd = total("value_usd")
        quarter_total = total_by_quarter.get((first.manager_cik, first.period_end)) or None
        aggregated.append(
            first.model_copy(
                update={
                    "value": total("value"),
                    "value_usd": value_usd,
                    "shares": total("shares"),
                    "investment_discretion": sorted(
                        {item for row in rows for item in row.investment_discretion}
                    ),
                    "other_managers": sorted({item for row in rows for item in row.other_managers}),
                    "voting_sole": total("voting_sole"),
                    "voting_shared": total("voting_shared"),
                    "voting_none": total("voting_none"),
                    "rows_aggregated": len(rows),
                    "weight_pct": (
                        100 * value_usd / quarter_total
                        if value_usd is not None and quarter_total
                        else None
                    ),
                }
            )
        )
    aggregated.sort(key=lambda p: (p.value_usd is None, -(p.value_usd or 0), p.issuer_name))
    return aggregated


def quarter_summary(
    period_end: date,
    raw_positions: list[Position],
    aggregated: list[Position],
    covers: list[tuple[SecFiling, _Cover]],
) -> QuarterSummary:
    values = [p.value_usd for p in aggregated if p.value_usd is not None]
    total = float(sum(values)) if values and len(values) == len(aggregated) else None
    weights = sorted((p.weight_pct or 0 for p in aggregated), reverse=True)

    def top(count: int) -> float | None:
        return float(sum(weights[:count])) if total else None

    latest_cover = covers[-1][1] if covers else None
    return QuarterSummary(
        manager_cik=aggregated[0].manager_cik if aggregated else None,
        manager_name=next((c.manager_name for _, c in covers if c.manager_name), None),
        period_end=period_end,
        filing_dates=sorted({f.filing_date for f, _ in covers}),
        accessions=[f.accession for f, _ in covers if f.accession],
        form_types=sorted({f.form_type for f, _ in covers}),
        amendments=[
            f.accession or f.form_type
            for f, cover in covers
            if cover.is_amendment or f.form_type.endswith("/A")
        ],
        positions_count=len(aggregated),
        rows_count=len(raw_positions),
        total_value_usd=total,
        value_unit=_value_unit(period_end),
        top1_pct=top(1),
        top5_pct=top(5),
        top10_pct=top(10),
        hhi=(float(sum((w / 100) ** 2 for w in weights)) if total else None),
        table_entry_total=latest_cover.table_entry_total if latest_cover else None,
        table_value_total_displayed=latest_cover.table_value_total if latest_cover else None,
        confidential_omitted=latest_cover.confidential_omitted if latest_cover else None,
    )


def _diff(
    before_value: float | None,
    after_value: float | None,
    before_exists: bool,
    after_exists: bool,
) -> float | None:
    """Difference treating a missing row as zero, unknown values as unknown."""
    if before_exists and before_value is None:
        return None
    if after_exists and after_value is None:
        return None
    return (after_value or 0.0) - (before_value or 0.0)


def compare_quarters(
    prior: list[Position], current: list[Position]
) -> tuple[list[Change], dict[str, int]]:
    def key(position: Position) -> tuple[Any, ...]:
        return (
            position.cusip or position.issuer_name.casefold(),
            position.put_call,
            position.share_type,
        )

    prior_by_key = {key(p): p for p in prior}
    current_by_key = {key(p): p for p in current}
    changes: list[Change] = []
    counts: dict[str, int] = defaultdict(int)
    for item_key in sorted(set(prior_by_key) | set(current_by_key), key=str):
        before, after = prior_by_key.get(item_key), current_by_key.get(item_key)
        reference = after or before
        assert reference is not None
        if before is None:
            kind: Literal["entry", "exit", "increase", "decrease", "unchanged"] = "entry"
        elif after is None:
            kind = "exit"
        elif before.shares is not None and after.shares is not None:
            kind = (
                "increase"
                if after.shares > before.shares
                else "decrease"
                if after.shares < before.shares
                else "unchanged"
            )
        else:
            kind = "unchanged"
        counts[kind] += 1
        share_change = _diff(
            before.shares if before else None,
            after.shares if after else None,
            before is not None,
            after is not None,
        )
        changes.append(
            Change(
                kind=kind,
                issuer_name=reference.issuer_name,
                cusip=reference.cusip,
                put_call=reference.put_call,
                share_type=reference.share_type,
                prior_period_end=(before or reference).period_end
                if before
                else current[0].period_end,
                current_period_end=(after or reference).period_end
                if after
                else prior[0].period_end,
                prior_shares=before.shares if before else None,
                current_shares=after.shares if after else None,
                share_change=share_change,
                share_change_pct=(
                    100 * share_change / before.shares
                    if share_change is not None and before and before.shares
                    else None
                ),
                prior_value_usd=before.value_usd if before else None,
                current_value_usd=after.value_usd if after else None,
                value_change_usd=_diff(
                    before.value_usd if before else None,
                    after.value_usd if after else None,
                    before is not None,
                    after is not None,
                ),
            )
        )
    order = {"entry": 0, "exit": 1, "increase": 2, "decrease": 3, "unchanged": 4}
    changes.sort(
        key=lambda c: (
            order[c.kind],
            -(abs(c.value_change_usd) if c.value_change_usd is not None else 0),
        )
    )
    return changes, dict(counts)


# ---------------------------------------------------------------------------
# 13D / 13G parsing
# ---------------------------------------------------------------------------


def _schedule(form_type: str) -> Literal["13D", "13G"]:
    return "13D" if "13D" in form_type.upper() else "13G"


def parse_beneficial_xml(raw: str, filing: SecFiling) -> BeneficialFiling:
    root = _parse_xml(raw)
    persons: list[ReportingPerson] = []
    for node in _descendants(root, "coverPageHeaderReportingPersonDetails"):
        name = _text(node, "reportingPersonName")
        if not name:
            continue
        owned = _find(node, "reportingPersonBeneficiallyOwnedNumberOfShares")
        persons.append(
            ReportingPerson(
                name=name,
                aggregate_shares=_float(
                    _text(node, "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")
                ),
                class_percent=_float(_text(node, "classPercent")),
                sole_voting_power=_float(_text(owned, "soleVotingPower"))
                if owned is not None
                else None,
                shared_voting_power=_float(_text(owned, "sharedVotingPower"))
                if owned is not None
                else None,
                sole_dispositive_power=_float(_text(owned, "soleDispositivePower"))
                if owned is not None
                else None,
                shared_dispositive_power=_float(_text(owned, "sharedDispositivePower"))
                if owned is not None
                else None,
                person_type=_text(node, "typeOfReportingPerson"),
            )
        )
    if not persons:
        # Item 4 fallback for schema variants without cover details.
        item4 = next(iter(_descendants(root, "item4")), None)
        if item4 is not None:
            persons.append(
                ReportingPerson(
                    name=_text(root, "item2", "filingPersonName") or "unknown",
                    aggregate_shares=_float(_text(item4, "amountBeneficiallyOwned")),
                    class_percent=_float(_text(item4, "classPercent")),
                    sole_voting_power=None,
                    shared_voting_power=None,
                    sole_dispositive_power=None,
                    shared_dispositive_power=None,
                    person_type=None,
                )
            )
    purpose = None
    for node in root.iter():
        if "purpose" in _local(node.tag):
            text = " ".join("".join(node.itertext()).split())
            if len(text) > 40:
                purpose = text[:1200]
                break
    event_text = _text(root, "formData", "coverPageHeader", "eventDateRequiresFilingThisStatement")
    event = None
    if event_text:
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
            try:
                event = datetime.strptime(event_text, fmt).date()
                break
            except ValueError:
                continue
    return BeneficialFiling(
        schedule=_schedule(filing.form_type),
        form_type=filing.form_type,
        is_amendment=filing.form_type.upper().endswith("/A"),
        amendment_no=_text(root, "formData", "coverPageHeader", "amendmentNo"),
        filing_date=filing.filing_date,
        event_date=event,
        accession=filing.accession,
        issuer_name=_text(root, "formData", "coverPageHeader", "issuerInfo", "issuerName"),
        issuer_cik=_text(root, "formData", "coverPageHeader", "issuerInfo", "issuerCik"),
        issuer_cusip=_text(
            root,
            "formData",
            "coverPageHeader",
            "issuerInfo",
            "issuerCusips",
            "issuerCusipNumber",
        ),
        reporting_persons=persons,
        purpose_excerpt=purpose,
        url=filing.url,
        parse_status="xml",
        parse_reason=None if persons else "no reporting-person block in the XML",
    )


def parse_beneficial_text(text: str, filing: SecFiling) -> BeneficialFiling:
    flat = " ".join(text.split())
    persons: list[ReportingPerson] = []
    seen: set[tuple[str, float | None]] = set()
    # Legacy cover blocks: name, aggregate amount, percent of class.
    for match in re.finditer(
        r"NAME OF REPORTING PERSON\s+(.+?)\s+2 CHECK THE APPROPRIATE BOX",
        flat,
        re.I,
    ):
        name = match.group(1).strip(" .")
        window = flat[match.end() : match.end() + 2500]
        aggregate_match = re.search(
            r"AGGREGATE AMOUNT BENEFICIALLY OWNED[^0-9]{0,80}([\d,]+)",
            window,
            re.I,
        )
        percent_match = re.search(
            r"PERCENT OF CLASS REPRESENTED BY AMOUNT IN ROW 9\s*"
            r"(\d+(?:\.\d+)?)\s*%",
            window,
            re.I,
        )
        aggregate = _float(aggregate_match.group(1)) if aggregate_match else None
        percent = float(percent_match.group(1)) if percent_match else None
        if (name.casefold(), percent) in seen or len(name) > 80:
            continue
        seen.add((name.casefold(), percent))
        persons.append(
            ReportingPerson(
                name=name,
                aggregate_shares=aggregate,
                class_percent=percent,
                sole_voting_power=None,
                shared_voting_power=None,
                sole_dispositive_power=None,
                shared_dispositive_power=None,
                person_type=None,
            )
        )
        if len(persons) >= 20:
            break
    if not persons:
        percent = None
        fallback_match = re.search(
            r"(?:percent of class|class percent)[^0-9%]{0,60}(\d+(?:\.\d+)?)\s*%",
            flat,
            re.I,
        )
        if fallback_match:
            percent = float(fallback_match.group(1))
        aggregate_match = re.search(
            r"aggregate amount beneficially owned[^0-9]{0,80}([\d,]+)", flat, re.I
        )
        aggregate = _float(aggregate_match.group(1)) if aggregate_match else None
        if percent is not None or aggregate is not None:
            persons.append(
                ReportingPerson(
                    name="unknown (legacy text filing)",
                    aggregate_shares=aggregate,
                    class_percent=percent,
                    sole_voting_power=None,
                    shared_voting_power=None,
                    sole_dispositive_power=None,
                    shared_dispositive_power=None,
                    person_type=None,
                )
            )
    purpose = None
    purpose_match = re.search(r"purpose of (?:the )?transaction", flat, re.I)
    if purpose_match:
        purpose = flat[purpose_match.start() : purpose_match.start() + 1200]
    cusip_match = re.search(r"CUSIP No\.?\s*([0-9A-Z]{9})", flat, re.I)
    return BeneficialFiling(
        schedule=_schedule(filing.form_type),
        form_type=filing.form_type,
        is_amendment=filing.form_type.upper().endswith("/A"),
        amendment_no=None,
        filing_date=filing.filing_date,
        event_date=filing.period_end,
        accession=filing.accession,
        issuer_name=None,
        issuer_cik=filing.cik,
        issuer_cusip=cusip_match.group(1).upper() if cusip_match else None,
        reporting_persons=persons,
        purpose_excerpt=purpose,
        url=filing.url,
        parse_status="text" if persons or purpose else "unparsed",
        parse_reason=None if persons else "legacy filing text has no parsed percent/aggregate",
    )


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


def _accession_root(filing: SecFiling) -> str | None:
    url = filing.url or ""
    match = re.match(r"(https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/)", url)
    return match.group(1) if match else None


def _fetch_document(
    client: OneFinanceClient, filing: SecFiling, url: str, no_cache: bool
) -> SecFilingDocument:
    return client._cached_fetch(
        cache_key=make_key("sec_filing_xml", url=url, symbol=filing.symbol),
        symbol=filing.symbol,
        endpoint="sec_filing_text",
        provider_name="edgar",
        no_cache=no_cache,
        fetch_fn=lambda p: p.get_sec_filing_text(filing.model_copy(update={"url": url})),
    )


def _information_table_urls(
    client: OneFinanceClient, filing: SecFiling, no_cache: bool
) -> list[str]:
    root = _accession_root(filing)
    if root is None or not filing.accession:
        return []
    base = filing.model_copy(update={"url": root + "primary_doc.xml"})
    index = document(client, base, root + f"{filing.accession}-index.html", no_cache)
    urls: list[str] = []
    for href in re.findall(r'href="([^"]+\.xml)"', index.html or "", re.I):
        if "/xsl" in href or href.endswith("primary_doc.xml"):
            continue
        url = href if href.startswith("https://") else "https://www.sec.gov" + href
        if url.startswith(root) and url not in urls:
            urls.append(url)
    return urls[:3]


def _caller_positions(rows: list[CallerPosition]) -> list[Position]:
    positions = []
    for row in rows:
        unit = row.value_unit
        positions.append(
            Position(
                manager_cik=row.manager_cik,
                manager_name=row.manager,
                issuer_name=row.issuer_name,
                cusip=row.cusip.upper() if row.cusip else None,
                title_of_class=None,
                value=row.value,
                value_unit=unit,
                value_usd=_value_usd(row.value, unit),
                shares=row.shares,
                share_type=row.share_type,
                put_call=row.put_call,
                investment_discretion=[],
                other_managers=[],
                voting_sole=None,
                voting_shared=None,
                voting_none=None,
                rows_aggregated=1,
                weight_pct=None,
                period_end=row.period_end,
                filing_date=row.filing_date or row.period_end,
                accession=None,
                form_type="caller",
                is_amendment=False,
                amendment_type=None,
                url=None,
                origin="caller",
            )
        )
    return positions


def build_ownership_changes(
    client: OneFinanceClient,
    symbol: str | None = None,
    *,
    manager_cik: str | None = None,
    cusip: str | None = None,
    quarters: int = 2,
    limit: int = 50,
    offset: int = 0,
    max_filings: int = 16,
    beneficial_limit: int = 8,
    max_archives: int = 8,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> OwnershipChanges:
    if symbol is not None:
        symbol = normalize_symbol(symbol)
    if manager_cik is not None:
        digits = manager_cik.strip().upper().removeprefix("CIK")
        if not digits.isdigit() or not 1 <= len(digits) <= 10 or not int(digits):
            raise InvalidArgumentError("manager_cik must be a CIK number.")
        manager_cik = digits.zfill(10)
    if cusip is not None:
        cusip = cusip.strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{9}", cusip):
            raise InvalidArgumentError("cusip must be 9 alphanumeric characters.")
    if not 1 <= quarters <= 8 or not 1 <= limit <= 200 or offset < 0:
        raise InvalidArgumentError("Use 1-8 quarters, limit 1-200 and offset >= 0.")
    if not 1 <= max_filings <= 50 or not 0 <= beneficial_limit <= 50:
        raise InvalidArgumentError("Use max_filings 1-50 and beneficial_limit 0-50.")
    if isinstance(max_archives, bool) or not 0 <= max_archives <= 50:
        raise InvalidArgumentError("Use 0 to 50 SEC archive files.")
    try:
        parsed = OwnershipInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if symbol is None and manager_cik is None and cusip is None and not parsed.positions:
        raise InvalidArgumentError(
            "Supply a symbol (13D/13G), manager_cik (13F portfolio), "
            "cusip (13F full-text sample) or caller positions."
        )

    errors: dict[str, str] = {}
    missing: list[str] = []
    notes: list[str] = []
    unsearched: list[str] = []
    submissions: dict[str, SecSubmissionsCoverage] = {}
    fetched: list[datetime] = []
    filings_scanned = 0
    amendments_seen: list[str] = []
    beneficial: list[BeneficialFiling] = []
    beneficial_scanned = 0
    fts_total: int | None = None
    fts_sampled = 0
    managers_searched: list[str] = []
    # period -> (covers, raw positions)
    by_period: dict[date, tuple[list[tuple[SecFiling, _Cover]], list[Position]]] = {}

    if parsed.include_provider and manager_cik is not None:
        managers_searched.append(manager_cik)
        try:
            found = client.get_sec_filing_history(
                f"CIK{manager_cik}",
                form="13F-HR,13F-HR/A",
                limit=max_filings,
                max_archives=max_archives,
                no_cache=no_cache,
            )
            submissions["manager"] = found.coverage
            filings = sorted(
                found.filings,
                key=lambda f: (f.filing_date, f.accession or ""),
                reverse=True,
            )
            # Newest first. The period is only certain after reading each
            # cover page; once the requested quarters are collected and a
            # cover shows an older period, no later (older-filed) filing
            # can amend a collected quarter, so stop.
            for filing in filings[:max_filings]:
                root = _accession_root(filing)
                if root is None:
                    errors[filing.accession or "unknown"] = "missing_document_url"
                    continue
                try:
                    cover_doc = _fetch_document(client, filing, root + "primary_doc.xml", no_cache)
                    fetched.append(cover_doc.fetched_at)
                    cover = parse_13f_cover(cover_doc.html or "")
                    period = cover.period_end or filing.period_end
                    if period is None:
                        errors[filing.accession or "unknown"] = "missing_period"
                        continue
                    if len(by_period) >= quarters and period < min(by_period):
                        break
                    rows: list[Position] = []
                    for url in _information_table_urls(client, filing, no_cache):
                        table_doc = _fetch_document(client, filing, url, no_cache)
                        fetched.append(table_doc.fetched_at)
                        try:
                            rows.extend(
                                parse_13f_information_table(
                                    table_doc.html or "",
                                    manager_cik=manager_cik,
                                    manager_name=cover.manager_name,
                                    period_end=period,
                                    filing=filing,
                                    is_amendment=cover.is_amendment
                                    or filing.form_type.endswith("/A"),
                                    amendment_type=cover.amendment_type,
                                )
                            )
                        except (ValueError, etree.XMLSyntaxError):
                            continue
                    filings_scanned += 1
                    if cover.is_amendment or filing.form_type.endswith("/A"):
                        amendments_seen.append(filing.accession or filing.form_type)
                    covers, existing = by_period.get(period, ([], []))
                    amendment_kind = (cover.amendment_type or "").casefold()
                    if not covers:
                        by_period[period] = ([(filing, cover)], rows)
                    elif cover.is_amendment and "new holdings" in amendment_kind:
                        # Confidential holdings released later: add, do not replace.
                        by_period[period] = ([*covers, (filing, cover)], [*existing, *rows])
                    elif (
                        covers[0][1].is_amendment
                        and "new holdings" in (covers[0][1].amendment_type or "").casefold()
                    ):
                        # Newer new-holdings amendment already collected;
                        # this older filing is its base holdings report.
                        by_period[period] = ([*covers, (filing, cover)], [*existing, *rows])
                    else:
                        # A newer filing for the period already superseded
                        # this older one (restatement or unstated amendment).
                        notes.append(
                            f"{period} filing {covers[0][0].accession} supersedes "
                            f"older filing {filing.accession} for the period"
                        )
                except FinanceError as exc:
                    errors[filing.accession or "unknown"] = exc.effective_code
                except (ValueError, etree.XMLSyntaxError):
                    errors[filing.accession or "unknown"] = "unparsed_cover"
        except FinanceError as exc:
            errors["manager_submissions"] = exc.effective_code

    if parsed.include_provider and symbol is not None and beneficial_limit:
        try:
            found = client.get_sec_filing_history(
                symbol,
                form=(
                    "SCHEDULE 13D,SCHEDULE 13D/A,SCHEDULE 13G,SCHEDULE 13G/A,"
                    "SC 13D,SC 13D/A,SC 13G,SC 13G/A"
                ),
                limit=beneficial_limit,
                max_archives=max_archives,
                no_cache=no_cache,
            )
            submissions["issuer"] = found.coverage
            for filing in found.filings[:beneficial_limit]:
                beneficial_scanned += 1
                if filing.form_type.upper().endswith("/A"):
                    amendments_seen.append(filing.accession or filing.form_type)
                root = _accession_root(filing)
                try:
                    if filing.url and filing.url.endswith("primary_doc.xml") and root:
                        doc = _fetch_document(client, filing, root + "primary_doc.xml", no_cache)
                        fetched.append(doc.fetched_at)
                        beneficial.append(parse_beneficial_xml(doc.html or "", filing))
                    elif filing.url:
                        doc = _fetch_document(client, filing, filing.url, no_cache)
                        fetched.append(doc.fetched_at)
                        beneficial.append(parse_beneficial_text(doc.text, filing))
                    else:
                        beneficial.append(
                            BeneficialFiling(
                                schedule=_schedule(filing.form_type),
                                form_type=filing.form_type,
                                is_amendment=filing.form_type.upper().endswith("/A"),
                                amendment_no=None,
                                filing_date=filing.filing_date,
                                event_date=filing.period_end,
                                accession=filing.accession,
                                issuer_name=None,
                                issuer_cik=filing.cik,
                                issuer_cusip=None,
                                reporting_persons=[],
                                purpose_excerpt=None,
                                url=None,
                                parse_status="unparsed",
                                parse_reason="filing has no primary document URL",
                            )
                        )
                except FinanceError as exc:
                    errors[filing.accession or "unknown"] = exc.effective_code
                except (ValueError, etree.XMLSyntaxError):
                    errors[filing.accession or "unknown"] = "unparsed_beneficial"
            beneficial.sort(key=lambda b: (b.filing_date, b.accession or ""), reverse=True)
        except FinanceError as exc:
            errors["issuer_submissions"] = exc.effective_code

    fts_positions: list[Position] = []
    if parsed.include_provider and cusip is not None and manager_cik is None:
        end = date.today()
        start = end - timedelta(days=220)
        try:
            result: SecFullTextResult = client._cached_fetch(
                cache_key=make_key("sec_13f_fts", symbol=cusip, start=start, end=end),
                symbol=cusip,
                endpoint="sec_filings",
                provider_name="edgar",
                no_cache=no_cache,
                fetch_fn=lambda p: cast("SecEdgarProvider", p).search_13f_information_tables(
                    cusip, start, end
                ),
            )
            fts_total = result.total
            hits = [hit for hit in result.hits if hit.file_type == "INFORMATION TABLE" and hit.id]
            fts_periods = sorted(
                {hit.period_ending for hit in hits if hit.period_ending},
                reverse=True,
            )
            latest_period = fts_periods[0] if fts_periods else None
            sampled = [hit for hit in hits if hit.period_ending == latest_period][:max_filings]
            notes.append(
                "full-text 13F sample is relevance-ordered and bounded; "
                f"{fts_total} total hits in the search window, "
                f"{len(sampled)} managers sampled for period {latest_period}"
            )
            for hit in sampled:
                accession = hit.accession or ""
                filename = str(hit.id).split(":", 1)[-1]
                cik = hit.ciks[0] if hit.ciks else None
                if not accession or not cik:
                    continue
                filing = SecFiling(
                    symbol=cusip,
                    filing_date=date.fromisoformat(hit.file_date or end.isoformat()),
                    form_type=hit.form or "13F-HR",
                    accession=accession,
                    cik=str(cik).zfill(10),
                    period_end=date.fromisoformat(latest_period) if latest_period else None,
                    url=(
                        "https://www.sec.gov/Archives/edgar/data/"
                        f"{int(cik)}/{accession.replace('-', '')}/{filename}"
                    ),
                    source="edgar",
                    fetched_at=datetime.now().astimezone(),
                )
                try:
                    doc = _fetch_document(client, filing, filing.url or "", no_cache)
                    fetched.append(doc.fetched_at)
                    rows = parse_13f_information_table(
                        doc.html or "",
                        manager_cik=str(cik).zfill(10),
                        manager_name=hit.display_names[0] if hit.display_names else None,
                        period_end=filing.period_end or filing.filing_date,
                        filing=filing,
                        is_amendment=filing.form_type.endswith("/A"),
                        amendment_type=None,
                        origin="edgar_fts_sample",
                    )
                    fts_positions.extend(row for row in rows if (row.cusip or "").upper() == cusip)
                    fts_sampled += 1
                    filings_scanned += 1
                    managers_searched.append(str(cik).zfill(10))
                except (FinanceError, ValueError, etree.XMLSyntaxError) as exc:
                    errors[accession] = (
                        exc.effective_code if isinstance(exc, FinanceError) else "unparsed_table"
                    )
        except FinanceError as exc:
            errors["full_text_search"] = exc.effective_code

    if not parsed.include_provider:
        unsearched.append("provider fetching disabled by caller")
    if symbol is not None and cusip is None and manager_cik is None:
        unsearched.append(
            "13F issuer reverse lookup needs a cusip (full-text sample) "
            "or manager_cik (portfolio); only 13D/13G were searched"
        )
    if manager_cik is None and cusip is not None:
        unsearched.append(
            "13F full-text sample covers a bounded relevance-ordered "
            "subset of managers for the latest period only"
        )

    # Caller positions join the same quarter machinery, labeled caller.
    caller_raw = _caller_positions(parsed.positions)
    for position in caller_raw:
        covers, existing = by_period.get(position.period_end, ([], []))
        by_period[position.period_end] = (covers, [*existing, position])

    periods = sorted(by_period, reverse=True)[:quarters]
    quarter_summaries: list[QuarterSummary] = []
    aggregated_by_period: dict[date, list[Position]] = {}
    for period in periods:
        covers, raw = by_period[period]
        aggregated = aggregate_positions(raw)
        aggregated_by_period[period] = aggregated
        quarter_summaries.append(quarter_summary(period, raw, aggregated, covers))

    if fts_positions and not periods:
        aggregated = aggregate_positions(fts_positions)
        period = max(p.period_end for p in fts_positions)
        aggregated_by_period[period] = aggregated
        periods = [period]
        quarter_summaries.append(quarter_summary(period, fts_positions, aggregated, []))

    latest_positions: list[Position] = []
    if periods:
        latest_positions = aggregated_by_period[periods[0]]
        if cusip is not None and manager_cik is not None:
            latest_positions = [p for p in latest_positions if (p.cusip or "").upper() == cusip]
    total_positions = len(latest_positions)
    page = latest_positions[offset : offset + limit]
    next_offset = offset + limit if offset + limit < total_positions else None

    changes: list[Change] = []
    change_counts: dict[str, int] = {}
    if len(periods) >= 2:
        current_period, prior_period = periods[0], periods[1]
        prior_rows = aggregated_by_period[prior_period]
        current_rows = aggregated_by_period[current_period]
        if cusip is not None and manager_cik is not None:
            prior_rows = [p for p in prior_rows if (p.cusip or "").upper() == cusip]
            current_rows = [p for p in current_rows if (p.cusip or "").upper() == cusip]
        changes, change_counts = compare_quarters(prior_rows, current_rows)
        # Entry/exit rows carry the compared periods, not their own.
        changes = [
            change.model_copy(
                update={
                    "prior_period_end": prior_period,
                    "current_period_end": current_period,
                }
            )
            for change in changes
        ]
        changes = changes[:limit]
    elif periods and not fts_positions:
        missing.append("changes: only one quarter available; no prior quarter compared")

    if manager_cik is not None and not periods:
        missing.append("13F positions: no readable 13F-HR filing for the manager")
    if symbol is not None and beneficial_limit and not beneficial:
        missing.append("13D/13G: no beneficial-ownership filing in the searched window")
    if cusip is not None and manager_cik is None and not fts_positions:
        missing.append("13F full-text sample: no sampled position for the cusip")

    status: Status = (
        "ok"
        if (periods or beneficial) and not missing and not errors
        else "partial"
        if periods or beneficial or parsed.positions or parsed.beneficial
        else "unavailable"
    )
    return OwnershipChanges(
        symbol=symbol,
        manager_cik=manager_cik,
        cusip=cusip,
        status=status,
        quarters=quarter_summaries,
        positions=page,
        total_positions=total_positions,
        offset=offset,
        next_offset=next_offset,
        changes=changes,
        change_counts=change_counts,
        beneficial_filings=beneficial,
        caller_positions=parsed.positions,
        caller_beneficial=parsed.beneficial,
        coverage=Coverage(
            managers_searched=sorted(set(managers_searched)),
            quarters_searched=[period.isoformat() for period in periods],
            filings_scanned=filings_scanned,
            amendments_seen=amendments_seen,
            beneficial_filings_scanned=beneficial_scanned,
            fts_total_hits=fts_total,
            fts_sampled_managers=fts_sampled,
            unsearched=unsearched,
            notes=notes,
        ),
        limitations=[
            "13F is quarter-end long holdings filed up to 45 days later; "
            "shorts, most derivatives beyond listed put/call rows and "
            "intra-quarter trades are not shown",
            "holding date (period_end) is distinct from filing_date",
            "value unit is USD from the 2022-12-31 period onward and "
            "USD thousands before; value_usd normalizes both",
            "confidential-treatment omissions and other-manager "
            "allocations follow the filing as displayed",
        ],
        missing=missing,
        errors=errors,
        submissions_coverage=submissions,
        fetched_at=max(fetched) if fetched else None,
    )
