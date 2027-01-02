"""Market size and theme exposure (R065).

Caller-sourced market size/growth is linked to what a filing actually
documents, with the evidence grades kept strictly apart:

- ``documented_dollar``: filed segment revenue, geography revenue or
  customer-concentration disclosure, cited by accession. Only this
  grade yields a theme exposure percent (share of consolidated
  revenue) and only this grade can enter an implied share of market.
- ``text_mention``: a theme keyword hit in the filing text, with a
  verbatim excerpt and span. Mentions carry no amount and no percent;
  a mention is never converted into exposure.
- Caller relationships (customers, suppliers, competitors) are
  preserved as caller assertions, optionally with a caller-sourced
  dollar amount, and are checked for a filing mention when provider
  data is included. No relationship is inferred from text alone.

Market sizes are caller-sourced only: source, source date,
definition, geography and unit are preserved verbatim, rows from
different sources are never merged or averaged, and conflicting rows
for the same theme/year/geography are disclosed side by side. An
implied share of market (documented revenue / sourced market size)
is computed only when year, geography, definition comparability and
unit all align; otherwise it is ``partial`` with the reasons listed
and no share. Growth is preserved as stated; a CAGR is derived only
from points sharing one source, definition, geography and unit.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.models import FinanceModel, SecFiling
from onefinance.core.segments import SegmentPeriod, segment_periods

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type Grade = Literal["documented_dollar", "text_mention_only", "no_evidence"]
type RelKind = Literal["customer", "supplier", "competitor"]

_WS = re.compile(r"\s+")
_GLOBAL_GEO = {"global", "worldwide", "world", "total", "all geographies", "all"}
_UNIT_SCALE = (
    ("trillion", 1e12),
    ("billion", 1e9),
    ("million", 1e6),
    ("thousand", 1e3),
)


class ThemeInput(FinanceModel):
    name: Label
    keywords: list[Label] = Field(default_factory=list, max_length=10)
    # Caller assertion mapping this theme onto filed segment members
    # (substring match on the XBRL member name). Without a mapping a
    # theme can only ever be a text mention.
    segment_members: list[Label] = Field(default_factory=list, max_length=20)
    geography_members: list[Label] = Field(default_factory=list, max_length=20)


class MarketSizeInput(FinanceModel):
    theme: Label
    source: Label
    source_date: date
    definition: Label
    geography: Label
    unit: Label  # e.g. "USD" or "USD billions"; preserved verbatim.
    year: int = Field(ge=1990, le=2100)
    size: float = Field(gt=0)
    growth_pct: float | None = None
    growth_period: str | None = None
    # Caller assertion that the definition is comparable to filed
    # segment revenue; without it no implied share is computed.
    comparable_to_segment_revenue: bool = False
    url: str | None = None

    @model_validator(mode="after")
    def _check(self) -> MarketSizeInput:
        if not math.isfinite(self.size):
            raise ValueError("size must be finite")
        if self.growth_pct is not None and not self.growth_period:
            raise ValueError("growth_pct requires growth_period")
        if self.growth_pct is not None and not math.isfinite(self.growth_pct):
            raise ValueError("growth_pct must be finite")
        return self


class RelationshipInput(FinanceModel):
    kind: RelKind
    name: Label
    theme: str | None = None
    source: Label
    definition: Label
    dollar_amount: float | None = None
    currency: str | None = None
    period_end: date | None = None
    accession: str | None = None

    @model_validator(mode="after")
    def _check(self) -> RelationshipInput:
        if self.dollar_amount is not None:
            if not math.isfinite(self.dollar_amount):
                raise ValueError("dollar_amount must be finite")
            if not self.currency or self.period_end is None:
                raise ValueError("dollar_amount requires currency and period_end")
        return self


class ThemeExposureInputs(FinanceModel):
    themes: list[ThemeInput] = Field(default_factory=list, max_length=20)
    market_sizes: list[MarketSizeInput] = Field(default_factory=list, max_length=50)
    relationships: list[RelationshipInput] = Field(default_factory=list, max_length=50)
    include_provider: bool = True


class DocumentedExposure(FinanceModel):
    basis: Literal["segment_revenue", "geography_revenue", "customer_concentration"]
    member: str | None
    amount: float | None  # Null for a filed concentration percent.
    derived_amount: float | None = None  # pct x consolidated, labeled.
    currency: str | None
    share_of_consolidated_pct: float | None
    growth_pct: float | None = None
    period_start: date | None
    period_end: date | None
    accession: str | None
    form_type: str | None
    filing_date: date | None
    tag: str | None = None
    mapping_basis: Literal["caller_mapping", "filed_member_name", "filed_disclosure"]
    excerpt: str | None = None
    stated_period: str | None = None  # e.g. "fiscal year 2025" as worded.


class TextMention(FinanceModel):
    keyword: str
    accession: str | None
    form_type: str
    filing_date: date
    excerpt: str
    span_start: int
    span_end: int
    match_count_total: int  # Hits in the searched document(s).
    amount: float | None = None  # Always null: a mention is not dollars.
    exposure_pct: float | None = None  # Always null, never derived.


class ThemeRow(FinanceModel):
    theme: str
    mapping_basis: Literal["caller_mapping", "filed_segment_default"]
    evidence_grade: Grade
    documented: list[DocumentedExposure]
    documented_total_amount: float | None
    documented_total_basis: Literal["segment_revenue", "geography_revenue"] | None
    documented_share_pct: float | None  # Only from documented dollars.
    currency: str | None
    period_start: date | None
    period_end: date | None
    mentions: list[TextMention]
    mention_count_total: int
    unmatched_segment_members: list[str]
    unmatched_geography_members: list[str]
    notes: list[str]


class ImpliedShare(FinanceModel):
    theme: str
    status: Literal["aligned", "partial", "unavailable"]
    implied_share_pct: float | None  # Only when status is aligned.
    documented_amount: float | None
    market_size_base: float | None  # size scaled to base currency units.
    alignment: dict[str, bool | None]
    reasons: list[str]


class MarketSizeRow(FinanceModel):
    theme: str
    source: str
    source_date: date
    definition: str
    geography: str
    unit: str
    unit_scale: float | None
    year: int
    size: float
    size_base: float | None
    growth_pct: float | None
    growth_period: str | None
    comparable_to_segment_revenue: bool
    url: str | None
    conflict_group: str | None
    implied: ImpliedShare


class GrowthPoint(FinanceModel):
    year: int
    size: float
    size_base: float | None


class GrowthSeries(FinanceModel):
    theme: str
    source: str
    definition: str
    geography: str
    unit: str
    points: list[GrowthPoint]
    cagr_pct: float | None  # Derived only within one source/definition.
    cagr_basis: str | None
    notes: list[str]


class MarketConflict(FinanceModel):
    conflict_group: str
    theme: str
    year: int
    geography: str
    rows: list[dict[str, Any]]  # source/definition/size kept side by side.
    note: str


class RelationshipRow(FinanceModel):
    kind: RelKind
    name: str
    theme: str | None
    source: str
    definition: str
    dollar_amount: float | None
    currency: str | None
    period_end: date | None
    accession: str | None
    evidence_grade: Literal["caller_sourced_dollar", "caller_asserted"]
    verified_in_filing: bool | None  # None when provider data is off.
    filing_mention: TextMention | None


class Coverage(FinanceModel):
    form: str
    filings_scanned: int
    documents_parsed: int
    segment_periods_found: int
    business_period: str | None
    geography_period: str | None
    themes: int
    mentions_total: int
    notes: list[str]


class ThemeExposure(FinanceModel):
    symbol: str
    status: Status
    themes: list[ThemeRow]
    market_sizes: list[MarketSizeRow]
    growth_series: list[GrowthSeries]
    conflicts: list[MarketConflict]
    relationships: list[RelationshipRow]
    customer_concentration: list[DocumentedExposure]
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.coverage.documents_parsed else [],
            rows=len(self.themes),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _flat(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _unit_scale(unit: str) -> float | None:
    lowered = unit.casefold()
    for word, scale in _UNIT_SCALE:
        if word in lowered:
            return scale
    # A bare currency unit is already in base units.
    if re.search(r"\b(usd|eur|gbp|jpy|cny|dollars?)\b", lowered):
        return 1.0
    return None


def _member_key(member: str) -> str:
    local = member.split(":")[-1]
    local = re.sub(r"(Segment)?Member$", "", local)
    return re.sub(r"[^a-z0-9]", "", local.casefold())


def _matches(pattern: str, member: str | None) -> bool:
    if not member:
        return False
    if pattern.casefold() in member.casefold():
        return True
    key = re.sub(r"[^a-z0-9]", "", pattern.casefold())
    return bool(key) and key in _member_key(member)


def _latest_period(
    periods: list[SegmentPeriod], axis: str, match: SegmentPeriod | None = None
) -> SegmentPeriod | None:
    rows = [
        p
        for p in periods
        if p.axis == axis
        and p.metric in ("revenue", "revenue_net_of_interest")
        and p.duplicate_of_table is None
        and p.members
    ]
    if match is not None:
        rows = [
            p
            for p in rows
            if (p.start, p.end, p.accession) == (match.start, match.end, match.accession)
        ]
    if not rows:
        return None
    # Latest period end, then the longest (annual over quarterly) span.
    return max(rows, key=lambda p: (p.end, (p.end - p.start).days, p.accession))


_CUSTOMER_PCT = (
    re.compile(
        r"(?:one (?:direct )?customer|another (?:direct )?customer|"
        r"a single (?:direct )?customer|customer [A-Z]\b|"
        r"(?:two|three|four|five) (?:direct )?customers|"
        r"(?:our|the) (?:\w+ )?largest (?:direct )?customers?|"
        r"a limited number of customers)"
        r"[^.]{0,200}?(\d+(?:\.\d+)?)\s*%\s*of\s+(?:our\s+|the\s+)?"
        r"(?:total\s+)?(?:net\s+)?(?:revenue|sales)",
        re.I,
    ),
    re.compile(
        r"(\d+(?:\.\d+)?)\s*%\s*of\s+(?:our\s+|the\s+)?(?:total\s+)?(?:net\s+)?"
        r"(?:revenue|sales)[^.]{0,160}?(?:from|attributable to|generated by)\s+"
        r"(?:one|a single|our largest|the largest)\s+customer",
        re.I,
    ),
)


def customer_concentration(
    filing: SecFiling,
    text: str,
    consolidated: float | None,
    currency: str | None,
    period: SegmentPeriod | None,
) -> list[DocumentedExposure]:
    """Filed customer-concentration percents, verbatim excerpt cited."""
    flat = _flat(text)
    found: dict[tuple[float, str | None], DocumentedExposure] = {}
    for pattern in _CUSTOMER_PCT:
        for match in pattern.finditer(flat):
            pct = float(match.group(1))
            if not 0 < pct <= 100:
                continue
            lo = max(0, match.start() - 120)
            excerpt = flat[lo : match.end() + 160].strip()
            # The same disclosure repeats across sections, and prior
            # fiscal years sit beside the current one: dedupe on the
            # stated period and never derive dollars for a prior year
            # from the current consolidated total.
            years = re.findall(
                r"fiscal year (\d{4})", flat[max(0, match.start() - 200) : match.start()], re.I
            )
            stated = years[-1] if years else None
            stated_period = f"fiscal year {stated}" if stated else None
            current = stated is None or period is None or int(stated) == period.end.year
            found.setdefault(
                (pct, stated_period),
                DocumentedExposure(
                    basis="customer_concentration",
                    member=None,
                    amount=None,
                    derived_amount=(
                        pct / 100 * consolidated
                        if current and consolidated and consolidated > 0
                        else None
                    ),
                    stated_period=stated_period,
                    currency=currency,
                    share_of_consolidated_pct=pct,
                    period_start=period.start if period else None,
                    period_end=period.end if period else filing.period_end,
                    accession=filing.accession,
                    form_type=filing.form_type,
                    filing_date=filing.filing_date,
                    mapping_basis="filed_disclosure",
                    excerpt=excerpt,
                ),
            )
    return list(found.values())[:10]


def _mentions(
    filing: SecFiling, text: str, keyword: str, cap: int = 3
) -> tuple[list[TextMention], int]:
    # Short keywords (AI, EV) match case-sensitively on word bounds so
    # ordinary words never count as a theme mention.
    flags = 0 if len(keyword) <= 3 else re.I
    pattern = re.compile(rf"\b{re.escape(keyword)}\b", flags)
    hits = list(pattern.finditer(text))
    rows = []
    for match in hits[:cap]:
        lo = max(0, match.start() - 160)
        hi = min(len(text), match.end() + 160)
        rows.append(
            TextMention(
                keyword=keyword,
                accession=filing.accession,
                form_type=filing.form_type,
                filing_date=filing.filing_date,
                excerpt=_flat(text[lo:hi]),
                span_start=lo,
                span_end=hi,
                match_count_total=len(hits),
            )
        )
    return rows, len(hits)


def _documented_from_period(
    period: SegmentPeriod,
    patterns: list[str],
    basis: Literal["segment_revenue", "geography_revenue"],
    filing: SecFiling | None,
    mapping: Literal["caller_mapping", "filed_member_name"],
) -> tuple[list[DocumentedExposure], list[str]]:
    rows: list[DocumentedExposure] = []
    unmatched: list[str] = []
    seen: set[str] = set()
    for pattern in patterns:
        matched = [m for m in period.members if _matches(pattern, m.member)]
        if not matched:
            unmatched.append(pattern)
        for member in matched:
            if (member.member or "") in seen:
                continue
            seen.add(member.member or "")
            rows.append(
                DocumentedExposure(
                    basis=basis,
                    member=member.member,
                    amount=member.value,
                    currency=period.currency,
                    share_of_consolidated_pct=member.mix_pct,
                    growth_pct=member.growth_pct,
                    period_start=period.start,
                    period_end=period.end,
                    accession=period.accession,
                    form_type=filing.form_type if filing else None,
                    filing_date=filing.filing_date if filing else None,
                    tag=member.tag,
                    mapping_basis=mapping,
                )
            )
    return rows, unmatched


def _implied(
    row: MarketSizeInput,
    size_base: float | None,
    theme: ThemeRow | None,
    geography_members: list[str],
) -> ImpliedShare:
    if theme is None:
        return ImpliedShare(
            theme=row.theme,
            status="unavailable",
            implied_share_pct=None,
            documented_amount=None,
            market_size_base=size_base,
            alignment={},
            reasons=["theme is not defined in themes and matches no filed segment"],
        )
    amount = theme.documented_total_amount
    if amount is None or theme.period_end is None:
        return ImpliedShare(
            theme=row.theme,
            status="unavailable",
            implied_share_pct=None,
            documented_amount=None,
            market_size_base=size_base,
            alignment={},
            reasons=["no documented dollar exposure for this theme; mentions never convert"],
        )
    reasons: list[str] = []
    year_aligned = row.year == theme.period_end.year
    if not year_aligned:
        reasons.append(
            f"market year {row.year} != documented period end year "
            f"{theme.period_end.year} ({theme.period_start} to {theme.period_end})"
        )
    geo = row.geography.strip().casefold()
    if theme.documented_total_basis == "geography_revenue":
        geography_aligned = any(
            _matches(row.geography, d.member) or geo in (d.member or "").casefold()
            for d in theme.documented
            if d.basis == "geography_revenue"
        ) or bool(geography_members and geo in {g.casefold() for g in geography_members})
    else:
        geography_aligned = geo in _GLOBAL_GEO
    if not geography_aligned:
        reasons.append(
            f"market geography {row.geography!r} does not match the documented "
            f"{theme.documented_total_basis} scope"
        )
    definition_aligned = row.comparable_to_segment_revenue
    if not definition_aligned:
        reasons.append(
            "caller did not assert the market definition is comparable to "
            "filed segment revenue (comparable_to_segment_revenue)"
        )
    unit_aligned = (
        size_base is not None
        and theme.currency is not None
        and theme.currency.casefold() in row.unit.casefold()
    )
    if not unit_aligned:
        reasons.append(f"market unit {row.unit!r} does not establish base {theme.currency} units")
    alignment = dict(
        year=year_aligned,
        geography=geography_aligned,
        definition=definition_aligned,
        unit=unit_aligned,
    )
    if reasons or size_base is None or size_base <= 0:
        return ImpliedShare(
            theme=row.theme,
            status="partial",
            implied_share_pct=None,
            documented_amount=amount,
            market_size_base=size_base,
            alignment=alignment,
            reasons=reasons or ["market size base is unknown"],
        )
    return ImpliedShare(
        theme=row.theme,
        status="aligned",
        implied_share_pct=amount / size_base * 100,
        documented_amount=amount,
        market_size_base=size_base,
        alignment=alignment,
        reasons=[],
    )


def build_theme_exposure(
    client: OneFinanceClient,
    symbol: str,
    *,
    form: str = "10-K",
    filings: int = 1,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> ThemeExposure:
    symbol = normalize_symbol(symbol)
    form = form.strip().upper()
    if form not in ("10-K", "10-Q"):
        raise InvalidArgumentError("Use form 10-K or 10-Q for theme exposure.")
    if isinstance(filings, bool) or not 1 <= filings <= 3:
        raise InvalidArgumentError("Use filings between 1 and 3.")
    try:
        parsed = ThemeExposureInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    names = [t.name.casefold() for t in parsed.themes]
    if len(names) != len(set(names)):
        raise InvalidArgumentError("Theme names must be distinct.")

    limitations = [
        "market size and growth are caller-sourced only and preserved "
        "verbatim; different sources are never merged or averaged",
        "documented dollar exposure (filed segment/geography revenue, "
        "customer concentration) is separate from text mentions; only "
        "documented dollars yield an exposure percent or implied share",
        "theme-to-segment mapping and definition comparability are "
        "caller assertions, labeled as such; relationships are never "
        "inferred from filing text alone",
    ]
    errors: dict[str, str] = {}
    notes: list[str] = []
    docs: list[tuple[SecFiling, str, str | None]] = []
    fetched_at: datetime | None = None
    filings_scanned = 0
    if parsed.include_provider:
        try:
            rows = client.get_sec_filings(symbol, form=form, provider="edgar", no_cache=no_cache)
            chosen = [f for f in rows if f.form_type.upper() == form and f.url][:filings]
            filings_scanned = len(chosen)
            for filing in chosen:
                try:
                    doc = document(client, filing, filing.url or "", no_cache)
                    docs.append((filing, doc.text, doc.html))
                    fetched_at = max(fetched_at or doc.fetched_at, doc.fetched_at)
                except FinanceError as exc:
                    errors[f"document:{filing.accession or form}"] = exc.effective_code
            if not chosen:
                notes.append(f"no {form} filing with a primary document was returned")
        except FinanceError as exc:
            errors["filings"] = exc.effective_code
    else:
        notes.append("include_provider is false; no filed evidence was searched")

    periods: list[SegmentPeriod] = []
    filing_by_accession: dict[str, SecFiling] = {}
    for filing, _text, html in docs:
        if filing.accession:
            filing_by_accession[filing.accession] = filing
        if html:
            periods.extend(segment_periods(html, filing.accession or "", filing.cik))
    business = _latest_period(periods, "business")
    geography = _latest_period(periods, "geography", match=business) if business else None
    if business and geography is None and _latest_period(periods, "geography"):
        notes.append("geography revenue period does not match the business period; not combined")
    consolidated = None
    currency = None
    for period in (business, geography):
        if period is not None:
            currency = currency or period.currency
            if period.consolidated is not None:
                consolidated = period.consolidated.value
                break

    concentration: list[DocumentedExposure] = []
    if docs:
        filing, text, _html = docs[0]
        concentration = customer_concentration(filing, text, consolidated, currency, business)

    theme_inputs = list(parsed.themes)
    default_themes = False
    if not theme_inputs and business is not None:
        default_themes = True
        for member in business.members:
            if member.member:
                theme_inputs.append(
                    ThemeInput(
                        name=member.member.split(":")[-1]
                        .removesuffix("SegmentMember")
                        .removesuffix("Member"),
                        segment_members=[member.member],
                    )
                )
        notes.append("no caller themes; one theme per filed business segment member")

    themes: list[ThemeRow] = []
    mentions_total = 0
    for theme in theme_inputs:
        mapping: Literal["caller_mapping", "filed_member_name"] = (
            "filed_member_name" if default_themes else "caller_mapping"
        )
        documented: list[DocumentedExposure] = []
        unmatched_seg: list[str] = []
        unmatched_geo: list[str] = []
        seg_rows: list[DocumentedExposure] = []
        geo_rows: list[DocumentedExposure] = []
        if business is not None and theme.segment_members:
            seg_rows, unmatched_seg = _documented_from_period(
                business,
                theme.segment_members,
                "segment_revenue",
                filing_by_accession.get(business.accession),
                mapping,
            )
        elif theme.segment_members:
            unmatched_seg = list(theme.segment_members)
        if geography is not None and theme.geography_members:
            geo_rows, unmatched_geo = _documented_from_period(
                geography,
                theme.geography_members,
                "geography_revenue",
                filing_by_accession.get(geography.accession),
                mapping,
            )
        elif theme.geography_members:
            unmatched_geo = list(theme.geography_members)
        documented.extend(seg_rows)
        documented.extend(geo_rows)
        # A concentration disclosure joins a theme only when the theme
        # keyword appears in its own excerpt; otherwise it stays
        # company-wide in customer_concentration.
        for crow in concentration:
            if crow.excerpt and any(
                re.search(rf"\b{re.escape(k)}\b", crow.excerpt, re.I) for k in theme.keywords
            ):
                documented.append(crow)
        theme_notes: list[str] = []
        if seg_rows and geo_rows:
            theme_notes.append(
                "segment and geography dollars overlap; the total uses "
                "segment revenue only to avoid double counting"
            )
        total: float | None = None
        total_basis: Literal["segment_revenue", "geography_revenue"] | None = None
        share: float | None = None
        chosen_rows = seg_rows or geo_rows
        if chosen_rows:
            total_basis = "segment_revenue" if seg_rows else "geography_revenue"
            total = sum(r.amount or 0.0 for r in chosen_rows)
            if consolidated and consolidated > 0:
                share = total / consolidated * 100
            elif all(r.share_of_consolidated_pct is not None for r in chosen_rows):
                share = sum(r.share_of_consolidated_pct or 0.0 for r in chosen_rows)
        mentions: list[TextMention] = []
        mention_count = 0
        for keyword in theme.keywords:
            for filing, text, _html in docs:
                mrows, count = _mentions(filing, text, keyword)
                mentions.extend(mrows)
                mention_count += count
        mentions_total += mention_count
        grade: Grade = (
            "documented_dollar"
            if total is not None
            else "text_mention_only"
            if mention_count
            else "no_evidence"
        )
        if grade == "text_mention_only":
            theme_notes.append("text mentions only; exposure percent stays null")
        period = business if seg_rows else geography if geo_rows else None
        themes.append(
            ThemeRow(
                theme=theme.name,
                mapping_basis="filed_segment_default" if default_themes else "caller_mapping",
                evidence_grade=grade,
                documented=documented,
                documented_total_amount=total,
                documented_total_basis=total_basis,
                documented_share_pct=share,
                currency=currency if total is not None else None,
                period_start=period.start if period else None,
                period_end=period.end if period else None,
                mentions=mentions,
                mention_count_total=mention_count,
                unmatched_segment_members=unmatched_seg,
                unmatched_geography_members=unmatched_geo,
                notes=theme_notes,
            )
        )

    # Conflicting market rows: same theme/year/geography, kept apart.
    groups: dict[tuple[str, int, str], list[int]] = {}
    for i, mrow in enumerate(parsed.market_sizes):
        groups.setdefault((mrow.theme.casefold(), mrow.year, mrow.geography.casefold()), []).append(
            i
        )
    conflict_of: dict[int, str] = {}
    conflicts: list[MarketConflict] = []
    for key, indexes in groups.items():
        distinct = {
            (
                parsed.market_sizes[i].source,
                parsed.market_sizes[i].definition,
                parsed.market_sizes[i].size,
                parsed.market_sizes[i].unit,
            )
            for i in indexes
        }
        if len(indexes) > 1 and len(distinct) > 1:
            group_id = f"{key[0]}-{key[1]}-{key[2]}"
            for i in indexes:
                conflict_of[i] = group_id
            first = parsed.market_sizes[indexes[0]]
            conflicts.append(
                MarketConflict(
                    conflict_group=group_id,
                    theme=first.theme,
                    year=first.year,
                    geography=first.geography,
                    rows=[
                        dict(
                            source=parsed.market_sizes[i].source,
                            source_date=parsed.market_sizes[i].source_date.isoformat(),
                            definition=parsed.market_sizes[i].definition,
                            unit=parsed.market_sizes[i].unit,
                            size=parsed.market_sizes[i].size,
                            growth_pct=parsed.market_sizes[i].growth_pct,
                            growth_period=parsed.market_sizes[i].growth_period,
                        )
                        for i in indexes
                    ],
                    note="conflicting sourced rows are disclosed side by side, never merged",
                )
            )

    theme_by_name = {t.theme.casefold(): t for t in themes}
    input_by_name = {t.name.casefold(): t for t in theme_inputs}
    market_rows: list[MarketSizeRow] = []
    for i, mrow in enumerate(parsed.market_sizes):
        scale = _unit_scale(mrow.unit)
        size_base = mrow.size * scale if scale is not None else None
        theme_row = theme_by_name.get(mrow.theme.casefold())
        geo_members = (
            input_by_name[mrow.theme.casefold()].geography_members
            if mrow.theme.casefold() in input_by_name
            else []
        )
        market_rows.append(
            MarketSizeRow(
                theme=mrow.theme,
                source=mrow.source,
                source_date=mrow.source_date,
                definition=mrow.definition,
                geography=mrow.geography,
                unit=mrow.unit,
                unit_scale=scale,
                year=mrow.year,
                size=mrow.size,
                size_base=size_base,
                growth_pct=mrow.growth_pct,
                growth_period=mrow.growth_period,
                comparable_to_segment_revenue=mrow.comparable_to_segment_revenue,
                url=mrow.url,
                conflict_group=conflict_of.get(i),
                implied=_implied(mrow, size_base, theme_row, geo_members),
            )
        )

    series_groups: dict[tuple[str, ...], list[MarketSizeInput]] = {}
    for mrow in parsed.market_sizes:
        series_groups.setdefault(
            (mrow.theme, mrow.source, mrow.definition, mrow.geography, mrow.unit), []
        ).append(mrow)
    growth_series: list[GrowthSeries] = []
    for (theme_name, source, definition, geo, unit), srows in series_groups.items():
        points = [
            GrowthPoint(
                year=r.year,
                size=r.size,
                size_base=r.size * scale if (scale := _unit_scale(r.unit)) is not None else None,
            )
            for r in sorted(srows, key=lambda r: r.year)
        ]
        cagr = None
        basis = None
        series_notes: list[str] = []
        years = [p.year for p in points]
        if len(points) >= 2 and len(set(years)) == len(years):
            first_point, last_point = points[0], points[-1]
            span = last_point.year - first_point.year
            if span > 0 and first_point.size > 0 and last_point.size > 0:
                cagr = ((last_point.size / first_point.size) ** (1 / span) - 1) * 100
                basis = "derived_same_source_definition_geography_unit"
        elif len(points) >= 2:
            series_notes.append("duplicate years within one source; CAGR not derived")
        growth_series.append(
            GrowthSeries(
                theme=theme_name,
                source=source,
                definition=definition,
                geography=geo,
                unit=unit,
                points=points,
                cagr_pct=cagr,
                cagr_basis=basis,
                notes=series_notes,
            )
        )

    relationships: list[RelationshipRow] = []
    for rel in parsed.relationships:
        mention = None
        verified: bool | None = None
        if docs:
            verified = False
            for filing, text, _html in docs:
                mrows, count = _mentions(filing, text, rel.name, cap=1)
                if count:
                    verified = True
                    mention = mrows[0]
                    break
        relationships.append(
            RelationshipRow(
                kind=rel.kind,
                name=rel.name,
                theme=rel.theme,
                source=rel.source,
                definition=rel.definition,
                dollar_amount=rel.dollar_amount,
                currency=rel.currency,
                period_end=rel.period_end,
                accession=rel.accession,
                evidence_grade=(
                    "caller_sourced_dollar" if rel.dollar_amount is not None else "caller_asserted"
                ),
                verified_in_filing=verified,
                filing_mention=mention,
            )
        )

    partial = bool(
        errors
        or conflicts
        or not parsed.include_provider
        or any(t.evidence_grade != "documented_dollar" for t in themes)
        or any(t.unmatched_segment_members or t.unmatched_geography_members for t in themes)
        or any(r.implied.status != "aligned" for r in market_rows)
    )
    status: Status = (
        "unavailable"
        if parsed.include_provider and not docs and not themes and not market_rows
        else "partial"
        if partial or not themes
        else "ok"
    )
    return ThemeExposure(
        symbol=symbol,
        status=status,
        themes=themes,
        market_sizes=market_rows,
        growth_series=growth_series,
        conflicts=conflicts,
        relationships=relationships,
        customer_concentration=concentration,
        coverage=Coverage(
            form=form,
            filings_scanned=filings_scanned,
            documents_parsed=len(docs),
            segment_periods_found=len(periods),
            business_period=(
                f"{business.start} to {business.end} ({business.accession})" if business else None
            ),
            geography_period=(
                f"{geography.start} to {geography.end} ({geography.accession})"
                if geography
                else None
            ),
            themes=len(themes),
            mentions_total=mentions_total,
            notes=notes,
        ),
        limitations=limitations,
        errors=errors,
        fetched_at=fetched_at,
    )
