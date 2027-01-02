"""Peer read-through evidence: what reporting peers disclosed (R046).

The caller names a target, its peers and one driver (a product, demand
or margin theme, with the caller's definition preserved verbatim).
For the target and each peer this gathers only disclosed evidence
about that driver from the existing surfaces: provider earnings
actuals, the latest 8-K guidance release, filed segment results
(R050), filed operating metrics (R051) and caller-authorized
transcript evidence (R044), plus caller evidence rows whose source
and definition are kept verbatim.

Companies are ordered by release order (latest reported earnings
date, then guidance release, then filing date), exposure is shown
from filed segment revenue share when a segment can be matched to
the driver and disclosed as unmapped when it cannot, and the same
metric is laid side by side only under one unit and one definition:
rows whose definitions differ stay in separate comparison groups and
are never merged or averaged.

No read-through conclusion is produced. ``inference`` is explicitly
left to the agent: it carries no conclusion field value, only the
evidence and its comparability labels.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Kind = Literal["earnings", "guidance", "segment", "operating_metric", "transcript", "caller"]
type Direction = Literal["up", "down", "flat", "unknown"]

MAX_PEERS = 8
_MAX_EVIDENCE_PER_COMPANY = 60


class Driver(FinanceModel):
    """The caller-defined driver; name and definition are verbatim."""

    name: Label
    definition: Label
    keywords: list[Label] = Field(default_factory=list)


class CallerEvidence(FinanceModel):
    """One caller evidence row for one company; never redefined here."""

    symbol: Label
    kind: Kind = "caller"
    metric: Label
    value: Finite | None = None
    low: Finite | None = None
    high: Finite | None = None
    unit: Label
    direction: Direction | None = None
    period_label: Label | None = None
    period_end: date | None = None
    reported_at: date | None = None
    source: Label
    definition: Label
    quote: Label | None = None
    accession: Label | None = None
    span_start: Annotated[int, Field(ge=0)] | None = None
    span_end: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (self.low is None) != (self.high is None):
            raise ValueError("low and high must be supplied together")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("low must not exceed high")
        if self.value is not None and self.low is not None:
            raise ValueError("supply either value or low/high, not both")
        if self.span_start is not None and self.span_end is not None:
            if self.span_end <= self.span_start:
                raise ValueError("span_end must exceed span_start")
        return self


class ExposureMapping(FinanceModel):
    """Caller mapping from the driver to one filed segment member."""

    symbol: Label
    segment_member: Label
    source: Label
    definition: Label


class CallerTranscript(FinanceModel):
    """Caller-authorized transcript inputs for one company (R044 shape)."""

    symbol: Label
    inputs: dict[str, Any]


class PeerReadThroughInputs(FinanceModel):
    driver: Driver | None = None
    peers: list[Label] = Field(default_factory=list)
    evidence: list[CallerEvidence] = Field(default_factory=list)
    exposure: list[ExposureMapping] = Field(default_factory=list)
    transcripts: list[CallerTranscript] = Field(default_factory=list)
    include_provider: bool = True


class EvidenceItem(FinanceModel):
    """One disclosed fact, cited; direction only on a stated basis."""

    kind: Kind
    metric: str
    value: float | None
    low: float | None
    high: float | None
    unit: str | None  # None: the source states no unit; never assumed.
    direction: Direction
    direction_basis: str | None
    period_label: str | None
    period_start: date | None
    period_end: date | None
    reported_at: date | None
    source: str
    definition: str | None
    citation: str | None
    accession: str | None
    excerpt: str | None
    span_start: int | None
    span_end: int | None
    keyword_match: bool
    matched_keywords: list[str]
    issues: list[str]


class SegmentExposure(FinanceModel):
    member: str
    revenue: float | None
    revenue_share_pct: float | None  # Filed mix; None when not computable.
    growth_pct: float | None
    operating_income: float | None
    currency: str
    period_start: date
    period_end: date
    accession: str
    driver_mapped: bool
    mapping_source: str | None
    mapping_definition: str | None


class Exposure(FinanceModel):
    status: Literal["mapped", "unmapped", "unavailable"]
    basis: str
    segments: list[SegmentExposure]
    driver_revenue_share_pct: float | None
    issues: list[str]


class CompanyEvidence(FinanceModel):
    symbol: str
    role: Literal["target", "peer"]
    latest_report_date: date | None
    latest_fiscal_date: date | None
    guidance_release_at: datetime | None
    latest_filing_date: date | None
    next_report_date: date | None
    next_report_is_estimate: bool | None
    evidence: list[EvidenceItem]
    exposure: Exposure
    errors: dict[str, str]


class ReleaseSlot(FinanceModel):
    order: int  # 1 = reported first; None-dated companies sort last.
    symbol: str
    role: Literal["target", "peer"]
    reported_at: date | None
    basis: str
    days_vs_target: int | None  # Negative: reported before the target.
    next_report_date: date | None


class ComparisonValue(FinanceModel):
    symbol: str
    value: float | None
    low: float | None
    high: float | None
    direction: Direction
    period_end: date | None
    reported_at: date | None
    source: str
    citation: str | None


class ComparisonGroup(FinanceModel):
    """Same metric, unit and definition only; unlike rows never merge."""

    metric: str
    unit: str | None
    definition: str | None
    comparable: bool
    comparability_notes: list[str]
    values: list[ComparisonValue]


class Inference(FinanceModel):
    status: Literal["left_to_agent"] = "left_to_agent"
    conclusion: None = None
    note: str


class PeerReadThrough(FinanceModel):
    target: str
    peers: list[str]
    driver: Driver
    search_terms: list[str]
    release_order: list[ReleaseSlot]
    companies: list[CompanyEvidence]
    comparison: list[ComparisonGroup]
    inference: Inference
    coverage: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        sources = sorted({item.source for company in self.companies for item in company.evidence})
        return dict(
            sources=sources,
            data_quality="complete" if not self.limitations and not self.errors else "partial",
        )


def _norm(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _matched(terms: list[str], *texts: str | None) -> list[str]:
    haystack = " ".join(t for t in texts if t).casefold()
    return [term for term in terms if term.casefold() in haystack]


def _direction(value: float | None, reference: float | None) -> Direction:
    if value is None or reference is None:
        return "unknown"
    if value > reference:
        return "up"
    if value < reference:
        return "down"
    return "flat"


def _item(**kwargs: Any) -> EvidenceItem:
    kwargs.setdefault("value", None)
    kwargs.setdefault("low", None)
    kwargs.setdefault("high", None)
    kwargs.setdefault("unit", None)
    kwargs.setdefault("direction", "unknown")
    kwargs.setdefault("direction_basis", None)
    kwargs.setdefault("period_label", None)
    kwargs.setdefault("period_start", None)
    kwargs.setdefault("period_end", None)
    kwargs.setdefault("reported_at", None)
    kwargs.setdefault("definition", None)
    kwargs.setdefault("citation", None)
    kwargs.setdefault("accession", None)
    kwargs.setdefault("excerpt", None)
    kwargs.setdefault("span_start", None)
    kwargs.setdefault("span_end", None)
    kwargs.setdefault("issues", [])
    return EvidenceItem(**kwargs)


def _earnings_items(
    client: OneFinanceClient, symbol: str, terms: list[str], no_cache: bool, fetched: list[datetime]
) -> tuple[list[EvidenceItem], Any]:
    records = client.get_earnings(symbol, no_cache=no_cache)
    fetched.extend(r.fetched_at for r in records)
    reported = [r for r in records if r.revenue_actual is not None or r.eps_actual is not None]
    reported.sort(key=lambda r: r.report_date or r.fiscal_date or date.min, reverse=True)
    items: list[EvidenceItem] = []
    for record in reported[:2]:
        for metric, actual, estimate in (
            ("revenue", record.revenue_actual, record.revenue_estimate),
            ("eps", record.eps_actual, record.eps_estimate),
        ):
            if actual is None:
                continue
            surprise = (actual / estimate - 1) * 100 if estimate not in (None, 0) else None
            items.append(
                _item(
                    kind="earnings",
                    metric=metric,
                    value=actual,
                    unit=None,
                    direction=_direction(actual, estimate),
                    direction_basis=(
                        "actual vs provider consensus estimate"
                        + (f" ({surprise:+.2f}%)" if surprise is not None else "")
                        if estimate is not None
                        else None
                    ),
                    period_end=record.fiscal_date,
                    reported_at=record.report_date,
                    source=record.source,
                    definition="provider earnings actual; the provider states no unit",
                    keyword_match=False,
                    matched_keywords=[],
                    issues=["provider_unit_unstated"],
                )
            )
    return items, (reported[0] if reported else None)


def _guidance_items(
    client: OneFinanceClient, symbol: str, terms: list[str], no_cache: bool, fetched: list[datetime]
) -> tuple[list[EvidenceItem], Any]:
    history = client.get_guidance(symbol, release="latest", no_cache=no_cache)
    if history.fetched_at:
        fetched.append(history.fetched_at)
    items: list[EvidenceItem] = []
    for revision in history.history:
        release = revision.release
        matched = _matched(terms, release.metric, release.excerpt)
        items.append(
            _item(
                kind="guidance",
                metric=release.metric,
                value=revision.midpoint,
                low=revision.low,
                high=revision.high,
                unit=release.unit,
                direction=_direction(revision.midpoint_change, 0.0)
                if revision.midpoint_change is not None
                else "unknown",
                direction_basis=(
                    "guidance midpoint vs prior release for the same period"
                    if revision.midpoint_change is not None
                    else None
                ),
                period_label=release.period_label,
                period_start=release.fiscal_start,
                period_end=release.fiscal_date,
                reported_at=release.as_of.date(),
                source="edgar",
                definition=release.basis,
                citation=release.citation,
                excerpt=release.excerpt,
                keyword_match=bool(matched),
                matched_keywords=matched,
            )
        )
    if history.release is not None:
        for candidate in history.release.candidates:
            if candidate.review_reason is None and history.history:
                continue  # Already represented as a parsed revision.
            matched = _matched(terms, candidate.excerpt)
            if not matched and history.history:
                continue
            items.append(
                _item(
                    kind="guidance",
                    metric="guidance_candidate",
                    unit=None,
                    reported_at=(
                        history.release.accepted_at.date() if history.release.accepted_at else None
                    ),
                    source="edgar",
                    definition="unparsed guidance candidate from the latest 8-K release",
                    citation=candidate.citation,
                    accession=history.release.accession,
                    excerpt=candidate.excerpt,
                    span_start=candidate.start,
                    span_end=candidate.end,
                    keyword_match=bool(matched),
                    matched_keywords=matched,
                    issues=[candidate.review_reason] if candidate.review_reason else [],
                )
            )
    return items, history


def _segment_evidence(
    client: OneFinanceClient,
    symbol: str,
    terms: list[str],
    mapping: ExposureMapping | None,
    no_cache: bool,
    fetched: list[datetime],
) -> tuple[list[EvidenceItem], Exposure, date | None]:
    filing = None
    last_error: FinanceError | None = None
    for form in ("10-Q", "10-K"):
        try:
            filing = client.get_filing_tables(
                symbol, form=form, scope="segments", limit=200, no_cache=no_cache
            )
            break
        except FinanceError as exc:
            last_error = exc
    if filing is None:
        assert last_error is not None
        raise last_error
    fetched.extend(f.fetched_at for f in filing.filings)
    filing_date = filing.filings[0].filing_date if filing.filings else None
    revenue = [
        s
        for s in filing.segments
        if s.axis == "business" and s.metric == "revenue" and s.duplicate_of_table is None
    ]
    if not revenue:
        return (
            [],
            Exposure(
                status="unavailable",
                basis="no business-segment revenue presentation in the latest filing",
                segments=[],
                driver_revenue_share_pct=None,
                issues=["no_segment_revenue"],
            ),
            filing_date,
        )
    # Latest period end; among those the shortest (discrete quarter) span.
    latest_end = max(s.end for s in revenue)
    period = min((s for s in revenue if s.end == latest_end), key=lambda s: (s.end - s.start).days)
    operating = next(
        (
            s
            for s in filing.segments
            if s.axis == "business"
            and s.metric == "operating_income"
            and s.start == period.start
            and s.end == period.end
            and s.currency == period.currency
            and s.duplicate_of_table is None
        ),
        None,
    )
    operating_by_member = (
        {m.member: m.value for m in operating.members if m.member} if operating else {}
    )
    wanted = _norm(mapping.segment_member) if mapping else None
    segments: list[SegmentExposure] = []
    items: list[EvidenceItem] = []
    for member in period.members:
        if not member.member:
            continue
        local = member.member.split(":")[-1]
        mapped = bool(wanted and wanted in (_norm(member.member), _norm(local)))
        segments.append(
            SegmentExposure(
                member=member.member,
                revenue=member.value,
                revenue_share_pct=member.mix_pct,
                growth_pct=member.growth_pct,
                operating_income=operating_by_member.get(member.member),
                currency=period.currency,
                period_start=period.start,
                period_end=period.end,
                accession=period.accession,
                driver_mapped=mapped,
                mapping_source=mapping.source if mapped and mapping else None,
                mapping_definition=mapping.definition if mapped and mapping else None,
            )
        )
        matched = _matched(terms, member.member, local)
        items.append(
            _item(
                kind="segment",
                metric=f"segment_revenue:{local}",
                value=member.value,
                unit=period.currency,
                direction=_direction(member.growth_pct, 0.0)
                if member.growth_pct is not None
                else "unknown",
                direction_basis=(
                    "filed segment revenue vs the prior-year comparative period"
                    if member.growth_pct is not None
                    else None
                ),
                period_start=period.start,
                period_end=period.end,
                reported_at=filing_date,
                source="edgar",
                definition=(
                    f"filed business-segment revenue; share of consolidated {member.mix_pct:.2f}%"
                    if member.mix_pct is not None
                    else "filed business-segment revenue; consolidated share not computable"
                ),
                citation=f"{period.accession} table {member.table} row {member.row}",
                accession=period.accession,
                keyword_match=bool(matched) or mapped,
                matched_keywords=matched,
                issues=[] if member.mix_pct is not None else ["share_not_computable"],
            )
        )
    mapped_rows = [s for s in segments if s.driver_mapped]
    if mapping is not None and not mapped_rows:
        exposure = Exposure(
            status="unavailable",
            basis=f"caller-mapped segment {mapping.segment_member!r} is not in the "
            "latest filed presentation; available members are listed",
            segments=segments,
            driver_revenue_share_pct=None,
            issues=["mapped_segment_not_found"],
        )
    elif mapped_rows:
        share = mapped_rows[0].revenue_share_pct
        exposure = Exposure(
            status="mapped",
            basis="caller mapping to a filed segment; share is filed segment "
            "revenue over consolidated revenue for the same period",
            segments=segments,
            driver_revenue_share_pct=share,
            issues=[] if share is not None else ["share_not_computable"],
        )
    else:
        exposure = Exposure(
            status="unmapped",
            basis="no caller segment mapping; filed segment shares are listed "
            "but none is claimed as driver exposure",
            segments=segments,
            driver_revenue_share_pct=None,
            issues=["exposure_unmapped"],
        )
    return items, exposure, filing_date


def _metric_items(
    client: OneFinanceClient, symbol: str, terms: list[str], no_cache: bool, fetched: list[datetime]
) -> tuple[list[EvidenceItem], list[str]]:
    filing = client.get_filing_tables(
        symbol, form="10-Q", scope="metrics", limit=200, no_cache=no_cache
    )
    fetched.extend(f.fetched_at for f in filing.filings)
    filing_date = filing.filings[0].filing_date if filing.filings else None
    available = sorted({m.metric for m in filing.metrics})
    items: list[EvidenceItem] = []
    for metric in filing.metrics:
        for row in metric.rows:
            matched = _matched(terms, metric.metric, row.label, row.title)
            if not matched:
                continue
            for value in row.values[:2]:
                items.append(
                    _item(
                        kind="operating_metric",
                        metric=metric.metric,
                        value=value.amount,
                        unit=value.marker,
                        period_label="; ".join(value.headers) or None,
                        reported_at=filing_date,
                        source="edgar",
                        definition=f"filed operating metric as displayed: {row.label}",
                        citation=f"{metric.accession} table {row.table} row {row.row}",
                        accession=metric.accession,
                        excerpt=value.displayed,
                        keyword_match=True,
                        matched_keywords=matched,
                        issues=["as_displayed_not_rescaled"],
                    )
                )
        for passage in metric.passages:
            matched = _matched(terms, metric.metric, passage.text)
            if not matched:
                continue
            items.append(
                _item(
                    kind="operating_metric",
                    metric=metric.metric,
                    reported_at=filing_date,
                    source="edgar",
                    definition=f"filed {passage.kind} passage for {metric.metric}",
                    citation=metric.accession,
                    accession=metric.accession,
                    excerpt=passage.text.strip()[:2000],
                    span_start=passage.start,
                    span_end=passage.end,
                    keyword_match=True,
                    matched_keywords=matched,
                )
            )
    return items, available


def _transcript_items(
    client: OneFinanceClient,
    symbol: str,
    supplied: CallerTranscript,
    terms: list[str],
    no_cache: bool,
) -> list[EvidenceItem]:
    evidence = client.get_transcript_evidence(symbol, inputs=supplied.inputs, no_cache=no_cache)
    items: list[EvidenceItem] = []
    for segment in evidence.segments:
        matched = _matched(terms, segment.text)
        if not matched:
            continue
        items.append(
            _item(
                kind="transcript",
                metric="transcript_turn",
                period_label=evidence.title,
                reported_at=evidence.call_date,
                source=evidence.source,
                definition=evidence.definition
                or "caller-authorized transcript turn mentioning a driver keyword",
                citation=(
                    f"{segment.speaker or 'unknown speaker'} ({segment.section})"
                    + (f" at {segment.timestamp}" if segment.timestamp else "")
                ),
                excerpt=segment.text.strip()[:2000],
                span_start=segment.span_start,
                span_end=segment.span_end,
                keyword_match=True,
                matched_keywords=matched,
            )
        )
    for promise in evidence.promises:
        matched = _matched(terms, promise.metric, promise.quote)
        if not matched:
            continue
        items.append(
            _item(
                kind="transcript",
                metric=promise.metric or "transcript_promise",
                value=promise.value,
                low=promise.low,
                high=promise.high,
                unit=promise.unit,
                period_label=promise.period_label,
                period_end=promise.period_end,
                reported_at=evidence.call_date,
                source=evidence.source,
                definition=promise.definition
                or "guidance-like promise extracted from the caller transcript",
                citation=(
                    f"{promise.speaker or 'unknown speaker'} ({promise.section})"
                    if promise.section
                    else promise.speaker
                ),
                excerpt=promise.quote,
                span_start=promise.span_start,
                span_end=promise.span_end,
                keyword_match=True,
                matched_keywords=matched,
            )
        )
    return items


def _comparison(companies: list[CompanyEvidence]) -> list[ComparisonGroup]:
    groups: dict[tuple[str, str | None, str | None], list[tuple[str, EvidenceItem]]] = {}
    for company in companies:
        for item in company.evidence:
            if item.value is None and item.low is None:
                continue
            key = (_norm(item.metric), item.unit, _norm(item.definition) or None)
            groups.setdefault(key, []).append((company.symbol, item))
    output: list[ComparisonGroup] = []
    for (metric, unit, definition), rows in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2] or "")
    ):
        symbols = {symbol for symbol, _ in rows}
        if len(symbols) < 2:
            continue
        # One row per company: the latest reported.
        chosen: dict[str, EvidenceItem] = {}
        for symbol, item in rows:
            current = chosen.get(symbol)
            if current is None or (item.reported_at or date.min) >= (
                current.reported_at or date.min
            ):
                chosen[symbol] = item
        notes: list[str] = []
        period_ends = {i.period_end for i in chosen.values() if i.period_end}
        if len(period_ends) > 1:
            notes.append(
                "fiscal period ends differ across companies: "
                + ", ".join(sorted(str(d) for d in period_ends))
            )
        if unit is None:
            notes.append("no source states a unit; values are compared as reported only")
        if definition is None:
            notes.append("no definition stated; comparability is not established")
        directions = {i.direction for i in chosen.values()}
        if "unknown" in directions:
            notes.append("direction is unknown for at least one company on its stated basis")
        output.append(
            ComparisonGroup(
                metric=rows[0][1].metric,
                unit=unit,
                definition=rows[0][1].definition,
                comparable=unit is not None and definition is not None,
                comparability_notes=notes,
                values=[
                    ComparisonValue(
                        symbol=symbol,
                        value=item.value,
                        low=item.low,
                        high=item.high,
                        direction=item.direction,
                        period_end=item.period_end,
                        reported_at=item.reported_at,
                        source=item.source,
                        citation=item.citation,
                    )
                    for symbol, item in sorted(chosen.items())
                ],
            )
        )
    return output


def build_peer_read_through(
    client: OneFinanceClient,
    symbol: str,
    peers: list[str] | None = None,
    *,
    driver: str | None = None,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> PeerReadThrough:
    target = normalize_symbol(symbol)
    try:
        parsed = PeerReadThroughInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    if (
        parsed.driver is not None
        and driver is not None
        and _norm(driver) != _norm(parsed.driver.name)
    ):
        raise InvalidArgumentError("driver argument and inputs.driver.name disagree.")
    if parsed.driver is None:
        if not driver or not driver.strip():
            raise InvalidArgumentError(
                "Name the driver: pass driver= or inputs.driver with a caller definition."
            )
        driver_model = Driver(
            name=driver.strip(),
            definition="caller-named driver; no definition supplied, so keyword "
            "matches are textual only",
            keywords=[driver.strip()],
        )
    else:
        driver_model = parsed.driver
    terms = list(dict.fromkeys([driver_model.name, *driver_model.keywords]))
    terms = [t for t in terms if t.strip()]

    peer_list: list[str] = []
    for raw in [*(peers or []), *parsed.peers]:
        peer = normalize_symbol(raw)
        if peer == target:
            raise InvalidArgumentError(f"Peer {peer} is the target itself.")
        if peer not in peer_list:
            peer_list.append(peer)
    if not peer_list:
        raise InvalidArgumentError("Supply at least one peer (peers= or inputs.peers).")
    if len(peer_list) > MAX_PEERS:
        raise InvalidArgumentError(f"At most {MAX_PEERS} peers per read-through.")
    companies_wanted = [target, *peer_list]

    mappings: dict[str, ExposureMapping] = {}
    for mapping in parsed.exposure:
        key = normalize_symbol(mapping.symbol)
        if key not in companies_wanted:
            raise InvalidArgumentError(f"Exposure mapping for {key}, not a listed company.")
        if key in mappings:
            raise InvalidArgumentError(f"Duplicate exposure mapping for {key}.")
        mappings[key] = mapping
    transcripts: dict[str, CallerTranscript] = {}
    for supplied in parsed.transcripts:
        key = normalize_symbol(supplied.symbol)
        if key not in companies_wanted:
            raise InvalidArgumentError(f"Transcript for {key}, not a listed company.")
        if key in transcripts:
            raise InvalidArgumentError(f"Duplicate transcript for {key}.")
        transcripts[key] = supplied
    caller_rows: dict[str, list[CallerEvidence]] = {s: [] for s in companies_wanted}
    for row in parsed.evidence:
        key = normalize_symbol(row.symbol)
        if key not in caller_rows:
            raise InvalidArgumentError(f"Caller evidence for {key}, not a listed company.")
        caller_rows[key].append(row)

    fetched: list[datetime] = []
    companies: list[CompanyEvidence] = []
    limitations: list[str] = []
    for company_symbol in companies_wanted:
        errors: dict[str, str] = {}
        items: list[EvidenceItem] = []
        latest_report: date | None = None
        latest_fiscal: date | None = None
        guidance_at: datetime | None = None
        filing_date: date | None = None
        next_date: date | None = None
        next_estimate: bool | None = None
        exposure = Exposure(
            status="unavailable",
            basis="provider evidence disabled or segment filing unavailable",
            segments=[],
            driver_revenue_share_pct=None,
            issues=["not_fetched"],
        )
        if parsed.include_provider:
            try:
                found, latest = _earnings_items(client, company_symbol, terms, no_cache, fetched)
                items.extend(found)
                if latest is not None:
                    latest_report, latest_fiscal = latest.report_date, latest.fiscal_date
            except FinanceError as exc:
                errors["earnings"] = exc.effective_code
            try:
                found, history = _guidance_items(client, company_symbol, terms, no_cache, fetched)
                items.extend(found)
                if history.release is not None:
                    guidance_at = history.release.accepted_at
                elif history.history:
                    guidance_at = max(r.release.as_of for r in history.history)
            except FinanceError as exc:
                errors["guidance"] = exc.effective_code
            try:
                found, exposure, filing_date = _segment_evidence(
                    client,
                    company_symbol,
                    terms,
                    mappings.get(company_symbol),
                    no_cache,
                    fetched,
                )
                items.extend(found)
            except FinanceError as exc:
                errors["segments"] = exc.effective_code
            try:
                found, available = _metric_items(client, company_symbol, terms, no_cache, fetched)
                items.extend(found)
                if not found:
                    limitations.append(
                        f"{company_symbol}: no filed operating metric mentions a "
                        f"driver keyword (available: {', '.join(available) or 'none'})"
                    )
            except FinanceError as exc:
                errors["operating_metrics"] = exc.effective_code
            try:
                entry = client.get_next_earnings(company_symbol, no_cache=no_cache)
                fetched.append(entry.fetched_at)
                next_date, next_estimate = entry.report_date, entry.date_is_estimate
            except FinanceError as exc:
                errors["next_earnings"] = exc.effective_code
        if company_symbol in transcripts:
            try:
                items.extend(
                    _transcript_items(
                        client,
                        company_symbol,
                        transcripts[company_symbol],
                        terms,
                        no_cache,
                    )
                )
            except FinanceError as exc:
                errors["transcript"] = exc.effective_code
        for row in caller_rows[company_symbol]:
            matched = _matched(terms, row.metric, row.quote, row.definition)
            items.append(
                _item(
                    kind=row.kind,
                    metric=row.metric,
                    value=row.value,
                    low=row.low,
                    high=row.high,
                    unit=row.unit,
                    direction=row.direction or "unknown",
                    direction_basis="caller-stated direction" if row.direction else None,
                    period_label=row.period_label,
                    period_end=row.period_end,
                    reported_at=row.reported_at,
                    source=row.source,
                    definition=row.definition,
                    accession=row.accession,
                    excerpt=row.quote,
                    span_start=row.span_start,
                    span_end=row.span_end,
                    keyword_match=bool(matched),
                    matched_keywords=matched,
                )
            )
        # Driver-relevant first, then most recently reported; cap disclosed.
        items.sort(key=lambda i: (not i.keyword_match, -(i.reported_at or date.min).toordinal()))
        if len(items) > _MAX_EVIDENCE_PER_COMPANY:
            limitations.append(
                f"{company_symbol}: evidence capped at {_MAX_EVIDENCE_PER_COMPANY} "
                f"of {len(items)} items, keyword matches first"
            )
            items = items[:_MAX_EVIDENCE_PER_COMPANY]
        if exposure.status != "mapped":
            limitations.append(
                f"{company_symbol}: driver exposure is {exposure.status}; "
                "no segment share is claimed as driver exposure"
            )
        companies.append(
            CompanyEvidence(
                symbol=company_symbol,
                role="target" if company_symbol == target else "peer",
                latest_report_date=latest_report,
                latest_fiscal_date=latest_fiscal,
                guidance_release_at=guidance_at,
                latest_filing_date=filing_date,
                next_report_date=next_date,
                next_report_is_estimate=next_estimate,
                evidence=items,
                exposure=exposure,
                errors=errors,
            )
        )

    if not any(c.evidence for c in companies):
        raise InsufficientDataError(
            f"No disclosed peer evidence for {target} on driver {driver_model.name!r}"
        )

    def release_key(company: CompanyEvidence) -> tuple[int, date, str]:
        when = (
            company.latest_report_date
            or (company.guidance_release_at.date() if company.guidance_release_at else None)
            or company.latest_filing_date
        )
        return (0 if when else 1, when or date.max, company.symbol)

    ordered = sorted(companies, key=release_key)
    target_company = next(c for c in companies if c.symbol == target)
    target_when = release_key(target_company)[1]
    release_order: list[ReleaseSlot] = []
    for index, company in enumerate(ordered, 1):
        when = release_key(company)[1]
        basis = (
            "latest reported earnings date"
            if company.latest_report_date
            else "latest guidance release date"
            if company.guidance_release_at
            else "latest segment filing date"
            if company.latest_filing_date
            else "no dated release found; sorted last"
        )
        release_order.append(
            ReleaseSlot(
                order=index,
                symbol=company.symbol,
                role=company.role,
                reported_at=when if when != date.max else None,
                basis=basis,
                days_vs_target=(
                    (when - target_when).days
                    if when != date.max and target_when != date.max
                    else None
                ),
                next_report_date=company.next_report_date,
            )
        )

    comparison = _comparison(companies)
    if not comparison:
        limitations.append(
            "no metric is disclosed by two or more companies under one unit "
            "and definition, so the comparison table is empty"
        )
    keyword_hits = sum(1 for c in companies for i in c.evidence if i.keyword_match)
    if keyword_hits == 0:
        limitations.append(
            "no evidence mentions a driver keyword; earnings and segment rows "
            "are company context, not driver disclosure"
        )
    limitations.append(
        "keyword matching is textual; a match does not establish that the "
        "disclosure is about the caller's driver definition"
    )
    coverage = [
        f"{len(companies)} companies ({target} + {len(peer_list)} peers), "
        f"{sum(len(c.evidence) for c in companies)} evidence items, "
        f"{keyword_hits} mentioning a driver keyword",
        "release order is by latest reported earnings date, then guidance "
        "release, then segment filing date",
        "comparison groups share one metric, unit and definition; unlike "
        "definitions stay separate and are never merged or averaged",
        "no read-through conclusion is computed; inference is left to the agent",
    ]
    errors = {f"{c.symbol}:{name}": code for c in companies for name, code in c.errors.items()}
    return PeerReadThrough(
        target=target,
        peers=peer_list,
        driver=driver_model,
        search_terms=terms,
        release_order=release_order,
        companies=companies,
        comparison=comparison,
        inference=Inference(
            note="Evidence and comparability only. Whether peer disclosure "
            "reads through to the target is the agent's inference, using "
            "release order, exposure share and definition match above."
        ),
        coverage=coverage,
        limitations=limitations,
        errors=errors,
        fetched_at=min(fetched) if fetched else None,
    )
